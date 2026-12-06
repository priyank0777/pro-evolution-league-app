"""Async google-genai wrapper with retries, timeouts, safety-block recovery, and fallback."""

import asyncio
import logging
from typing import Any, Callable, Optional, Sequence, Tuple

from google import genai
from google.genai import types

logger = logging.getLogger(__name__)

LLM_CALL_TIMEOUT_SEC = 120.0
SAFETY_FINISH_REASONS = {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "RECITATION"}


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


class GeminiClient:
    """Async Gemini client with tool calling, timeouts, safety recovery, and fallback."""

    def __init__(
        self,
        api_key: str,
        primary_model: str = "gemini-3.5-flash",
        fallback_model: str = "gemini-3.5-flash-lite",
        max_tool_calls: int = 5,
    ) -> None:
        self._client = genai.Client(api_key=api_key)
        self._primary_model = primary_model
        self._fallback_model = fallback_model
        self._max_tool_calls = max_tool_calls

    async def _call_model_once(
        self,
        model_name: str,
        system_prompt: str,
        user_prompt: str,
        tools: Sequence[Callable[..., Any]],
        temperature: float,
    ) -> str:
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            tools=list(tools),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                maximum_remote_calls=self._max_tool_calls,
            ),
            temperature=temperature,
        )
        chat = self._client.aio.chats.create(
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
            # AFC hit maximum_remote_calls while model requested another tool call;
            # force one final text-only turn using the already-gathered tool results.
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

    async def generate_with_tools(
        self,
        system_prompt: str,
        user_prompt: str,
        tools: Sequence[Callable[..., Any]],
        temperature: float = 0.9,
    ) -> str:
        """
        Try `primary_model` (up to 2 attempts on transient errors), then fall back to
        `fallback_model` (up to 2 attempts) before raising.
        """
        models_to_try = [self._primary_model]
        if self._fallback_model and self._fallback_model != self._primary_model:
            models_to_try.append(self._fallback_model)

        last_exc: Optional[Exception] = None
        for model_idx, model_name in enumerate(models_to_try):
            for attempt in range(1, 3):
                try:
                    return await self._call_model_once(
                        model_name=model_name,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        tools=tools,
                        temperature=temperature,
                    )
                except Exception as exc:
                    last_exc = exc
                    if not _is_transient_or_quota_error(exc):
                        # Non-transient error (e.g. 404 retired model): skip straight to fallback model if available
                        if model_idx + 1 < len(models_to_try):
                            logger.warning(
                                "Model '%s' failed (%s); switching to fallback '%s'.",
                                model_name,
                                exc,
                                models_to_try[model_idx + 1],
                            )
                            break
                        raise

                    if attempt < 2:
                        backoff = 2.5 * attempt
                        logger.warning(
                            "Transient Gemini error on '%s' attempt %d/2 (%s); retrying in %.1fs...",
                            model_name,
                            attempt,
                            type(exc).__name__,
                            backoff,
                        )
                        await asyncio.sleep(backoff)
                    elif model_idx + 1 < len(models_to_try):
                        logger.warning(
                            "Model '%s' exhausted retries (%s); falling back to '%s'.",
                            model_name,
                            type(exc).__name__,
                            models_to_try[model_idx + 1],
                        )

        assert last_exc is not None
        raise last_exc
