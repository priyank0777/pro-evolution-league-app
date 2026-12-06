"""Async google-genai wrapper with two-stage Researcher + Writer tool pipeline, retries, safety recovery, and multi-model fallback."""

import asyncio
import json
import logging
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from google import genai
from google.genai import types

logger = logging.getLogger(__name__)

LLM_CALL_TIMEOUT_SEC = 120.0
TOOL_WAVE_TIMEOUT_SEC = 60.0
SAFETY_FINISH_REASONS = {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "RECITATION"}

DEEP_SURGICAL_TOOLS: Tuple[str, ...] = (
    "query_splits_and_chemistry",
    "simulate_without_player",
    "query_matches_and_h2h",
    "query_player_timeline",
)

RESEARCHER_WAVE_1_SYSTEM_PROMPT = """You are the Lead League Data Researcher preparing a deep statistical dossier for a football banter/commentary writer.
Do NOT write commentary, jokes, or JSON posts. Your ONLY job is to call league analytics tools.

WAVE 1 INSTRUCTIONS (BREADTH & BASELINE):
- Emit 2 to 3 PARALLEL tool calls in this turn covering the strongest candidate lead(s) or active matchweek storylines.
- Good Wave 1 combinations: `query_player_timeline` (cumulative or per_mw), `query_standings_timeline`, and `query_matches_and_h2h`.
- Always use exact player_name and team_name spellings from the provided `get_season_context` snapshot."""

RESEARCHER_WAVE_2_SYSTEM_PROMPT = """You are the Lead League Data Researcher on WAVE 2 (DEEP SURGICAL DRILL-DOWN).
Do NOT write commentary or prose. Your ONLY job is to emit 2 to 3 NEW parallel tool calls with DIFFERENT arguments from Wave 1.

WAVE 2 MANDATE — DIG FOR CONTRADICTIONS & HIDDEN ANGLES:
- Inspect duo carry vs passenger balance (`query_splits_and_chemistry` with `mode='duo_chemistry'`).
- Inspect record against specific rivals (`query_splits_and_chemistry` with `mode='by_opponent'` or `query_matches_and_h2h` with `opponent_name`).
- Test counterfactual table impact (`simulate_without_player` with `remove_stat='goals'` or `'goal_contributions'`).
- Check streaks or form swings (`query_player_timeline` with `view='streaks'` or `'form_swing'`).
- Never repeat an identical `(tool, arguments)` call from Wave 1."""


def _is_transient_or_quota_error(exc: Exception) -> bool:
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError, OSError)):
        return True
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in (408, 429, 500, 502, 503, 504):
        return True
    msg = str(exc).upper()
    return any(
        token in msg
        for token in (
            "429",
            "500",
            "502",
            "503",
            "504",
            "RESOURCE_EXHAUSTED",
            "UNAVAILABLE",
            "DEADLINE_EXCEEDED",
            "TIMEOUT",
            "CONNECTION",
        )
    )


def _is_daily_quota_error(exc: Exception) -> bool:
    """Detect exhausted daily RPD quota so we fail over immediately instead of retrying the same model."""
    msg = str(exc).upper()
    if "429" not in msg and "RESOURCE_EXHAUSTED" not in msg and getattr(exc, "code", None) != 429:
        return False
    return any(
        marker in msg
        for marker in (
            "PERDAY",
            "PER_DAY",
            "PER DAY",
            "REQUESTS_PER_MODEL_PER_DAY",
            "DAILY",
        )
    )


def _extract_text_and_reason(response: Any) -> Tuple[str, Optional[str]]:
    """Safely extract response text and finish_reason without raising ValueError."""
    finish_reason: Optional[str] = None
    candidates = getattr(response, "candidates", None) or []
    if candidates:
        raw_reason = getattr(candidates[0], "finish_reason", None)
        if raw_reason is not None:
            finish_reason = str(getattr(raw_reason, "name", raw_reason)).upper()

    try:
        text = (response.text or "").strip()
    except Exception:
        text = ""
    return text, finish_reason


def _canonical_call_key(name: str, args: Dict[str, Any]) -> str:
    return f"{name}:{json.dumps(args or {}, sort_keys=True, default=str)}"


class GeminiClient:
    """
    Async Gemini client supporting:
    - Stage 1: API-enforced multi-wave parallel tool gathering on a high-RPD researcher model (e.g. `gemini-3.5-flash-lite`)
    - Stage 2: Single tool-free synthesis call on the top writer model (e.g. `gemini-4-hydrogen`) with multi-model fallback
    """

    def __init__(
        self,
        api_key: str,
        primary_model: str = "gemini-4-hydrogen",
        fallback_model: str = "gemini-3.5-flash-lite",
        max_tool_calls: int = 5,
        *,
        api_keys: Optional[Sequence[str]] = None,
        tool_model: Optional[str] = "gemini-3.5-flash-lite",
        fallback_models: Optional[Sequence[str]] = None,
        tool_rounds: int = 2,
    ) -> None:
        raw_keys: List[str] = []
        source_keys = api_keys if api_keys is not None else (api_key,)
        for item in source_keys:
            for sub in str(item or "").split(","):
                cleaned = sub.strip()
                if cleaned and cleaned not in raw_keys:
                    raw_keys.append(cleaned)
        if not raw_keys:
            raise ValueError("At least one Gemini API key is required.")

        self._clients: List[genai.Client] = [genai.Client(api_key=k) for k in raw_keys]
        self._client = self._clients[0]
        self._primary_model = primary_model.strip()
        self._tool_model = (tool_model or "").strip()
        self._max_tool_calls = max(1, int(max_tool_calls))
        self._tool_rounds = max(1, int(tool_rounds))

        chain: List[str] = []
        raw_fallbacks: Sequence[str] = (
            fallback_models
            if fallback_models is not None
            else ([fallback_model] if fallback_model else ())
        )
        for item in raw_fallbacks:
            for sub in str(item).split(","):
                cleaned = sub.strip()
                if cleaned and cleaned != self._primary_model and cleaned not in chain:
                    chain.append(cleaned)
        self._fallback_models: Tuple[str, ...] = tuple(chain)
        self._fallback_model = self._fallback_models[0] if self._fallback_models else ""

    @property
    def _active_clients(self) -> List[genai.Client]:
        """Support both multi-key `self._clients` and unit tests monkeypatching `self._client`."""
        if len(self._clients) == 1 and self._client is not self._clients[0]:
            return [self._client]
        return list(self._clients)

    @property
    def _writer_models(self) -> List[str]:
        return [self._primary_model, *self._fallback_models]

    @property
    def _use_two_stage(self) -> bool:
        """Enable forced 2-wave research whenever `tool_model` is configured (even if equal to `primary_model`)."""
        return bool(self._tool_model)

    async def _send_with_retry(
        self,
        send_coro_factory: Callable[[], Any],
        model_name: str,
        stage_label: str,
        timeout_sec: float,
    ) -> Any:
        """Run a single Gemini chat/content request with up to 2 attempts on non-daily transient errors."""
        last_exc: Optional[Exception] = None
        for attempt in range(1, 3):
            try:
                return await asyncio.wait_for(send_coro_factory(), timeout=timeout_sec)
            except Exception as exc:
                last_exc = exc
                if not _is_transient_or_quota_error(exc) or _is_daily_quota_error(exc):
                    raise
                if attempt < 2:
                    backoff = 2.5 * attempt
                    logger.warning(
                        "Transient Gemini error in %s on '%s' attempt %d/2 (%s); retrying in %.1fs...",
                        stage_label,
                        model_name,
                        attempt,
                        type(exc).__name__,
                        backoff,
                    )
                    await asyncio.sleep(backoff)
        assert last_exc is not None
        raise last_exc

    async def _gather_tool_dossier(
        self,
        user_prompt: str,
        tools: Sequence[Callable[..., Any]],
    ) -> List[Dict[str, Any]]:
        """
        Stage 1: Gather a deep, deduplicated JSON tool dossier via `self._tool_model`.
        - Step 0 runs `get_season_context()` locally in RAM (0 API calls) so exact names are known upfront.
        - Runs `self._tool_rounds` waves with `FunctionCallingConfig(mode="ANY")` and parallel tool execution,
          stopping immediately after executing the final wave locally (no wasted text turn).
        """
        tool_list = list(tools)
        tool_map: Dict[str, Callable[..., Any]] = {fn.__name__: fn for fn in tool_list}
        cache: Dict[str, Dict[str, Any]] = {}
        dossier: List[Dict[str, Any]] = []

        # Step 0: Zero-cost RAM pre-seed of season context (rosters, exact names, active MW, form)
        preseed_context_json = ""
        if "get_season_context" in tool_map:
            ctx_args: Dict[str, Any] = {}
            ctx_key = _canonical_call_key("get_season_context", ctx_args)
            ctx_res = tool_map["get_season_context"]()
            cache[ctx_key] = ctx_res
            if isinstance(ctx_res, dict) and "error" not in ctx_res:
                dossier.append({"tool": "get_season_context", "args": ctx_args, "result": ctx_res})
                preseed_context_json = json.dumps(ctx_res, ensure_ascii=False, separators=(",", ":"))

        preseed_count = len(dossier)
        wave1_allowed = [name for name in tool_map if name != "get_season_context"] or list(tool_map.keys())
        deep_allowed = [name for name in DEEP_SURGICAL_TOOLS if name in tool_map] or wave1_allowed

        research_brief = user_prompt
        if preseed_context_json:
            research_brief = (
                f"{user_prompt}\n\n"
                "PRE-LOADED `get_season_context` (already fetched — use these exact player_name and team_name strings; "
                "do NOT call `get_season_context` again):\n"
                f"{preseed_context_json}"
            )

        wave1_cfg = types.GenerateContentConfig(
            system_instruction=RESEARCHER_WAVE_1_SYSTEM_PROMPT,
            tools=tool_list,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            tool_config=types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(
                    mode="ANY",
                    allowed_function_names=wave1_allowed,
                )
            ),
            temperature=0.2,
        )

        clients = self._active_clients
        last_exc: Optional[Exception] = None
        for key_idx, client in enumerate(clients):
            chat = client.aio.chats.create(
                model=self._tool_model,
                config=wave1_cfg,
            )

            wave_dossier: List[Dict[str, Any]] = []
            pending_message: Any = research_brief
            key_failed = False

            for wave_idx in range(1, self._tool_rounds + 1):
                wave_cfg = (
                    wave1_cfg
                    if wave_idx == 1
                    else types.GenerateContentConfig(
                        system_instruction=RESEARCHER_WAVE_2_SYSTEM_PROMPT,
                        tools=tool_list,
                        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                        tool_config=types.ToolConfig(
                            function_calling_config=types.FunctionCallingConfig(
                                mode="ANY",
                                allowed_function_names=deep_allowed,
                            )
                        ),
                        temperature=0.3,
                    )
                )

                try:
                    msg_to_send = pending_message
                    resp = await self._send_with_retry(
                        lambda: chat.send_message(msg_to_send, config=wave_cfg),
                        model_name=self._tool_model,
                        stage_label=f"Stage1-Key{key_idx + 1}-Wave{wave_idx}",
                        timeout_sec=TOOL_WAVE_TIMEOUT_SEC,
                    )
                except Exception as exc:
                    last_exc = exc
                    if wave_idx > 1 and wave_dossier:
                        logger.warning(
                            "Stage 1 Wave %d on '%s' (key #%d) failed (%s); proceeding with %d already-gathered tool results.",
                            wave_idx,
                            self._tool_model,
                            key_idx + 1,
                            exc,
                            len(dossier) + len(wave_dossier),
                        )
                        break
                    if key_idx + 1 < len(clients) and _is_transient_or_quota_error(exc):
                        logger.warning(
                            "Stage 1 '%s' key #%d hit limit/error (%s); failing over to key #%d.",
                            self._tool_model,
                            key_idx + 1,
                            exc,
                            key_idx + 2,
                        )
                        key_failed = True
                        break
                    raise

                function_calls = list(getattr(resp, "function_calls", None) or [])
                if not function_calls:
                    logger.info(
                        "Stage 1 Wave %d on '%s' returned no function calls; ending research early.",
                        wave_idx,
                        self._tool_model,
                    )
                    break

                response_parts: List[types.Part] = []
                executed_this_wave = 0
                for fc in function_calls:
                    fn_name = str(getattr(fc, "name", "") or "")
                    raw_args = getattr(fc, "args", None) or {}
                    fn_args: Dict[str, Any] = dict(raw_args) if isinstance(raw_args, dict) else {}
                    fc_id: Optional[str] = getattr(fc, "id", None)
                    call_key = _canonical_call_key(fn_name, fn_args)

                    if fn_name not in tool_map:
                        tool_out: Dict[str, Any] = {"error": f"Unknown tool '{fn_name}'"}
                    elif call_key in cache:
                        tool_out = {
                            "cached_duplicate": True,
                            "note": "Identical tool call already executed earlier in this research session.",
                            "data": cache[call_key],
                        }
                    elif executed_this_wave >= self._max_tool_calls:
                        tool_out = {"skipped": "Per-wave tool execution cap reached."}
                    else:
                        executed_this_wave += 1
                        res = tool_map[fn_name](**fn_args)
                        tool_out = res if isinstance(res, dict) else {"result": res}
                        cache[call_key] = tool_out
                        if "error" not in tool_out:
                            wave_dossier.append({"tool": fn_name, "args": fn_args, "result": tool_out})
                        else:
                            logger.info(
                                "Stage 1 Wave %d tool '%s(%s)' returned error (excluded from writer dossier): %s",
                                wave_idx,
                                fn_name,
                                fn_args,
                                tool_out.get("error"),
                            )

                    part_kwargs: Dict[str, Any] = {"name": fn_name, "response": tool_out}
                    if fc_id:
                        part_kwargs["id"] = fc_id
                    response_parts.append(types.Part.from_function_response(**part_kwargs))

                pending_message = response_parts

            dossier.extend(wave_dossier)
            if not key_failed:
                break

        if len(dossier) <= preseed_count and len(tool_map) > preseed_count:
            if last_exc is not None:
                raise last_exc
            raise RuntimeError(
                f"Stage 1 on '{self._tool_model}' produced no valid tool outputs beyond pre-seeded context."
            )

        summary_labels = [
            f"{entry['tool']}({', '.join(f'{k}={v!r}' for k, v in entry['args'].items())})"
            for entry in dossier
        ]
        logger.info(
            "Stage 1 gathered %d verified tool payloads via '%s': %s",
            len(dossier),
            self._tool_model,
            summary_labels,
        )
        return dossier

    @staticmethod
    def _build_writer_prompt(user_prompt: str, dossier: Sequence[Dict[str, Any]]) -> str:
        dossier_json = json.dumps(list(dossier), ensure_ascii=False, separators=(",", ":"))
        return (
            f"{user_prompt}\n\n"
            "TOOL EXECUTION COMPLETE — All league analytics tool calls for this turn have ALREADY been executed. "
            "Do NOT attempt to call tools. Treat the `VERIFIED TOOL DATA` JSON array below as the authoritative "
            "tool responses for this turn. Cross-reference at least 2-3 intersecting data points (e.g. headline tally "
            "+ duo carry/passenger split, opponent split, counterfactual table drop, streak, or H2H scoreline) before writing:\n"
            f"<VERIFIED_TOOL_DATA>\n{dossier_json}\n</VERIFIED_TOOL_DATA>"
        )

    async def _call_writer_once(
        self,
        client: genai.Client,
        model_name: str,
        system_prompt: str,
        writer_prompt: str,
        temperature: float,
    ) -> str:
        """Stage 2: Single tool-free synthesis call on a writer model with safety-block recovery."""
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            temperature=temperature,
        )
        chat = client.aio.chats.create(
            model=model_name,
            config=config,
        )
        response = await asyncio.wait_for(
            chat.send_message(writer_prompt),
            timeout=LLM_CALL_TIMEOUT_SEC,
        )
        text, finish_reason = _extract_text_and_reason(response)

        if not text and finish_reason in SAFETY_FINISH_REASONS:
            logger.warning(
                "Writer model '%s' blocked output (%s); retrying with platform-safe banter framing.",
                model_name,
                finish_reason,
            )
            safe_cfg = types.GenerateContentConfig(
                system_instruction=system_prompt,
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                temperature=max(0.7, temperature - 0.15),
            )
            retry_resp = await asyncio.wait_for(
                chat.send_message(
                    "Rewrite the football banter using clever sarcasm and wordplay so it stays within safety filters, and return ONLY the JSON response.",
                    config=safe_cfg,
                ),
                timeout=60.0,
            )
            text, finish_reason = _extract_text_and_reason(retry_resp)

        if not text:
            raise RuntimeError(
                f"Gemini writer model '{model_name}' returned an empty response (finish_reason={finish_reason})."
            )
        return text

    async def _generate_from_dossier(
        self,
        system_prompt: str,
        user_prompt: str,
        dossier: Sequence[Dict[str, Any]],
        temperature: float,
    ) -> str:
        """Run Stage 2 across `[primary_model, *fallback_models]`, exhausting all API keys per model first."""
        writer_prompt = self._build_writer_prompt(user_prompt, dossier)
        models_to_try = self._writer_models
        clients = self._active_clients
        last_exc: Optional[Exception] = None

        for model_idx, model_name in enumerate(models_to_try):
            for key_idx, client in enumerate(clients):
                has_next_target = (key_idx + 1 < len(clients)) or (model_idx + 1 < len(models_to_try))
                next_label = (
                    f"{model_name} (key #{key_idx + 2})"
                    if key_idx + 1 < len(clients)
                    else f"{models_to_try[model_idx + 1]} (key #1)"
                )
                for attempt in range(1, 3):
                    try:
                        text = await self._call_writer_once(
                            client=client,
                            model_name=model_name,
                            system_prompt=system_prompt,
                            writer_prompt=writer_prompt,
                            temperature=temperature,
                        )
                        logger.info(
                            "Stage 2 synthesis succeeded using writer model '%s' (key #%d).",
                            model_name,
                            key_idx + 1,
                        )
                        return text
                    except Exception as exc:
                        last_exc = exc

                        if _is_daily_quota_error(exc):
                            if has_next_target:
                                logger.warning(
                                    "Daily RPD quota exhausted on writer '%s' (key #%d); failing over immediately to %s.",
                                    model_name,
                                    key_idx + 1,
                                    next_label,
                                )
                                break
                            raise

                        if not _is_transient_or_quota_error(exc):
                            if has_next_target:
                                logger.warning(
                                    "Writer model '%s' (key #%d) failed (%s); switching to %s.",
                                    model_name,
                                    key_idx + 1,
                                    exc,
                                    next_label,
                                )
                                break
                            raise

                        if attempt < 2:
                            backoff = 2.5 * attempt
                            logger.warning(
                                "Transient Gemini error on writer '%s' (key #%d) attempt %d/2 (%s); retrying in %.1fs...",
                                model_name,
                                key_idx + 1,
                                attempt,
                                type(exc).__name__,
                                backoff,
                            )
                            await asyncio.sleep(backoff)
                        elif has_next_target:
                            logger.warning(
                                "Writer model '%s' (key #%d) exhausted retries (%s); falling back to %s.",
                                model_name,
                                key_idx + 1,
                                type(exc).__name__,
                                next_label,
                            )

        assert last_exc is not None
        raise last_exc

    async def _call_model_with_afc(
        self,
        client: genai.Client,
        model_name: str,
        system_prompt: str,
        user_prompt: str,
        tools: Sequence[Callable[..., Any]],
        temperature: float,
    ) -> str:
        """Legacy single-model AFC path (used when `tool_model` is disabled or Stage 1 fails completely)."""
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            tools=list(tools),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                maximum_remote_calls=self._max_tool_calls,
            ),
            temperature=temperature,
        )
        chat = client.aio.chats.create(
            model=model_name,
            config=config,
        )
        response = await asyncio.wait_for(
            chat.send_message(user_prompt),
            timeout=LLM_CALL_TIMEOUT_SEC,
        )
        text, finish_reason = _extract_text_and_reason(response)

        if not text and finish_reason in SAFETY_FINISH_REASONS:
            logger.warning(
                "Model '%s' blocked output (%s); retrying with platform-safe banter framing.",
                model_name,
                finish_reason,
            )
            safe_cfg = types.GenerateContentConfig(
                system_instruction=system_prompt,
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                temperature=max(0.7, temperature - 0.15),
            )
            retry_resp = await asyncio.wait_for(
                chat.send_message(
                    "Rewrite the football banter using clever sarcasm and wordplay so it stays within safety filters, and return ONLY the JSON response.",
                    config=safe_cfg,
                ),
                timeout=60.0,
            )
            text, _ = _extract_text_and_reason(retry_resp)

        if not text:
            finalize_cfg = types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=temperature,
            )
            final_resp = await asyncio.wait_for(
                chat.send_message(
                    "You have enough data. Stop calling tools and return the final JSON response now.",
                    config=finalize_cfg,
                ),
                timeout=60.0,
            )
            text, _ = _extract_text_and_reason(final_resp)

        if not text:
            raise RuntimeError(
                f"Gemini model '{model_name}' returned an empty response (finish_reason={finish_reason})."
            )
        return text

    async def _generate_single_stage(
        self,
        system_prompt: str,
        user_prompt: str,
        tools: Sequence[Callable[..., Any]],
        temperature: float,
    ) -> str:
        models_to_try = self._writer_models
        clients = self._active_clients
        last_exc: Optional[Exception] = None
        for model_idx, model_name in enumerate(models_to_try):
            for key_idx, client in enumerate(clients):
                has_next_target = (key_idx + 1 < len(clients)) or (model_idx + 1 < len(models_to_try))
                next_label = (
                    f"{model_name} (key #{key_idx + 2})"
                    if key_idx + 1 < len(clients)
                    else f"{models_to_try[model_idx + 1]} (key #1)"
                )
                for attempt in range(1, 3):
                    try:
                        return await self._call_model_with_afc(
                            client=client,
                            model_name=model_name,
                            system_prompt=system_prompt,
                            user_prompt=user_prompt,
                            tools=tools,
                            temperature=temperature,
                        )
                    except Exception as exc:
                        last_exc = exc
                        if _is_daily_quota_error(exc) or not _is_transient_or_quota_error(exc):
                            if has_next_target:
                                logger.warning(
                                    "Model '%s' (key #%d) failed (%s); switching to %s.",
                                    model_name,
                                    key_idx + 1,
                                    exc,
                                    next_label,
                                )
                                break
                            raise
                        if attempt < 2:
                            backoff = 2.5 * attempt
                            logger.warning(
                                "Transient Gemini error on '%s' (key #%d) attempt %d/2 (%s); retrying in %.1fs...",
                                model_name,
                                key_idx + 1,
                                attempt,
                                type(exc).__name__,
                                backoff,
                            )
                            await asyncio.sleep(backoff)
                        elif has_next_target:
                            logger.warning(
                                "Model '%s' (key #%d) exhausted retries (%s); falling back to %s.",
                                model_name,
                                key_idx + 1,
                                type(exc).__name__,
                                next_label,
                            )
        assert last_exc is not None
        raise last_exc

    async def generate_with_tools(
        self,
        system_prompt: str,
        user_prompt: str,
        tools: Sequence[Callable[..., Any]],
        temperature: float = 0.9,
    ) -> str:
        """
        Two-stage Researcher -> Writer generation when `tool_model` is enabled and tools are provided:
        1. `tool_model` executes forced parallel tool waves to build a clean JSON dossier.
        2. `primary_model` (falling back across `fallback_models`) writes the final JSON in 1 tool-free call.
        """
        if not tools:
            return await self._generate_from_dossier(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                dossier=(),
                temperature=temperature,
            )

        if self._use_two_stage:
            try:
                dossier = await self._gather_tool_dossier(
                    user_prompt=user_prompt,
                    tools=tools,
                )
            except Exception as exc:
                logger.warning(
                    "Stage 1 researcher '%s' failed (%s); falling back to single-stage AFC.",
                    self._tool_model,
                    exc,
                )
                dossier = []

            # Require at least one real tool lookup beyond (or including, at MW0) season context
            if dossier:
                return await self._generate_from_dossier(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    dossier=dossier,
                    temperature=temperature,
                )
            logger.warning(
                "Stage 1 researcher '%s' produced an empty dossier; falling back to single-stage AFC.",
                self._tool_model,
            )

        return await self._generate_single_stage(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            tools=tools,
            temperature=temperature,
        )
