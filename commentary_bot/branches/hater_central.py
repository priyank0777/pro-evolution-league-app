"""Phase 1: Hater Central tweet-style roast & agenda branch."""

import json
import logging
import random
import re
from typing import Any, Dict, List, Optional, Tuple

from commentary_bot.branches.base import BaseBranch, BranchResult
from commentary_bot.db.snapshot import SeasonSnapshot
from commentary_bot.db.state_store import StateStore
from commentary_bot.llm.client import GeminiClient
from commentary_bot.llm.prompts import build_system_prompt, build_user_prompt
from commentary_bot.personas.loader import load_persona
from commentary_bot.tools.anomaly_tools import scan_anomalies
from commentary_bot.tools.registry import build_gemini_tools

logger = logging.getLogger(__name__)

FORMAT_STYLES: Tuple[str, ...] = (
    "narrative_roast",
    "vertical_stat_card",
    "ironic_praise",
)

HATER_CENTRAL_EXTRA_RULES: Tuple[str, ...] = (
    "Every post MUST explicitly name the target player or team somewhere inside \"text\" — never write an anonymous stat-drop without naming who is being roasted.",
)

HATER_CENTRAL_OUTPUT_FORMAT = """Return ONLY valid JSON with these exact keys in this exact order (no markdown fences).
Use "scratchpad" BEFORE writing "text" to: (1) state the exact real target name, (2) stack their most humiliating stats/contradictions, (3) brainstorm 3 puns built directly from that real name's syllables/words/numbers and pick the funniest one, and (4) pick the most disrespectful closer:
{
  "scratchpad": "<real target = X -> 3 anchored puns -> chosen nickname, format & closer>",
  "subject_in_text": "<exact player/team name or banter nickname written inside text>",
  "text": "<your final Telegram message text>",
  "focal_targets": ["<e.g. player:Alex or team:Wolves>"],
  "angle": "<short label of the angle used, e.g. duo_carry>",
  "format_style": "<narrative_roast | vertical_stat_card | ironic_praise>"
}"""


def _extract_json_block(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        cleaned = cleaned.strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


def _parse_llm_json(raw: str, default_format: str) -> BranchResult:
    candidate = _extract_json_block(raw)
    try:
        data: Dict[str, Any] = json.loads(candidate)
        text = str(data.get("text") or "").strip()
        targets_raw = data.get("focal_targets") or []
        targets = tuple(str(t) for t in targets_raw if t)
        angle = str(data.get("angle") or "general").strip()
        fmt = str(data.get("format_style") or default_format).strip()
        scratchpad = str(data.get("scratchpad") or "").strip()
        if text:
            return BranchResult(
                text=text,
                focal_targets=targets,
                angle=angle,
                format_style=fmt,
                scratchpad=scratchpad,
            )
    except (json.JSONDecodeError, TypeError, ValueError):
        # Try regex extraction of "text" before giving up, and never leak raw JSON/scratchpad
        match = re.search(r'"text"\s*:\s*"((?:\\.|[^"\\])+)"', candidate)
        if match:
            unescaped = bytes(match.group(1), "utf-8").decode("unicode_escape")
            return BranchResult(
                text=unescaped.strip(),
                focal_targets=(),
                angle="general",
                format_style=default_format,
            )
        if "{" in raw and "scratchpad" in raw:
            raise RuntimeError("Gemini returned malformed JSON containing scratchpad; aborting post.")
        logger.warning("HaterCentral output was plain text rather than JSON; framing raw text.")

    return BranchResult(
        text=_extract_json_block(raw),
        focal_targets=(),
        angle="general",
        format_style=default_format,
    )


def _ensure_tweet_frame(text: str, handle_header: str = "Hater Central (@HaterCentral_)") -> str:
    """Guarantee the tweet header, blank-line spacing, and engagement footer."""
    lines = [ln.rstrip() for ln in text.strip().splitlines() if ln.strip()]
    if not lines:
        raise RuntimeError("Generated Hater Central post text is empty.")

    if "@HaterCentral_" not in lines[0]:
        lines.insert(0, handle_header)

    if "💬" not in lines[-1] or "❤️" not in lines[-1]:
        replies = random.randint(18, 75)
        retweets = random.randint(replies * 2, replies * 3)
        likes = random.randint(retweets * 5, retweets * 9)
        lines.append(f"💬 {replies} 🔁 {retweets} ❤️ {likes}")

    header = lines[0]
    footer = lines[-1]
    body = "\n".join(lines[1:-1])
    return f"{header}\n\n{body}\n\n{footer}" if body else f"{header}\n\n{footer}"


class HaterCentralBranch(BaseBranch):
    """Generates Hater Central X-style roasts with Python Director + Format Rotation."""

    name = "hater_central"

    async def generate(
        self,
        snapshot: SeasonSnapshot,
        state_store: StateStore,
        llm_client: GeminiClient,
        forced_format: Optional[str] = None,
    ) -> BranchResult:
        persona = load_persona(self.name)
        excluded_targets, excluded_angles = await state_store.get_recent_exclusions(
            branch=self.name,
            n_targets=persona.cooldown.avoid_last_n_targets,
            n_angles=persona.cooldown.avoid_last_n_angles,
        )

        if forced_format and forced_format in FORMAT_STYLES:
            preferred_format = forced_format
        else:
            last_format = await state_store.get_last_format(self.name)
            available_formats = [f for f in FORMAT_STYLES if f != last_format] or list(FORMAT_STYLES)
            preferred_format = random.choice(available_formats)

        # Python Director: pre-scan anomalies in RAM and sample 3 fresh leads from top pool
        all_anomalies = scan_anomalies(snapshot).get("anomalies", [])
        fresh_leads: List[Dict[str, Any]] = [
            a
            for a in all_anomalies
            if a.get("target_id") not in excluded_targets
            and a.get("type") not in excluded_angles
        ]
        pool = (fresh_leads or all_anomalies)[:6]
        candidate_leads = random.sample(pool, k=min(3, len(pool))) if pool else []

        system_prompt = build_system_prompt(
            persona,
            extra_rules=HATER_CENTRAL_EXTRA_RULES,
            output_format=HATER_CENTRAL_OUTPUT_FORMAT,
        )
        user_prompt = build_user_prompt(
            persona=persona,
            current_matchweek=snapshot.current_matchweek,
            max_official_mw=snapshot.max_official_mw,
            excluded_targets=excluded_targets,
            excluded_angles=excluded_angles,
            candidate_leads=candidate_leads,
            preferred_format=preferred_format,
        )

        tools = build_gemini_tools(snapshot)
        raw_output = await llm_client.generate_with_tools(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            tools=tools,
            temperature=1.0,
        )

        parsed = _parse_llm_json(raw_output, default_format=preferred_format)
        framed_text = _ensure_tweet_frame(parsed.text)
        return BranchResult(
            text=framed_text,
            focal_targets=parsed.focal_targets,
            angle=parsed.angle,
            format_style=parsed.format_style,
            scratchpad=parsed.scratchpad,
        )
