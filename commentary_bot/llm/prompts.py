"""Shared generic prompt builders enforcing strict DB tool stat grounding across all branches."""

from typing import Any, Dict, Sequence

from commentary_bot.personas.models import Persona

DEFAULT_JSON_OUTPUT_FORMAT = """Return ONLY valid JSON with these exact keys (no markdown fences):
{
  "text": "<your final Telegram message text>",
  "focal_targets": ["<e.g. player:Alex or team:Wolves>"],
  "angle": "<short label of the main topic or angle used>",
  "format_style": "<style label used>"
}"""


def build_system_prompt(
    persona: Persona,
    extra_rules: Sequence[str] = (),
    output_format: str = DEFAULT_JSON_OUTPUT_FORMAT,
) -> str:
    """
    Build a branch-agnostic system instruction combining shared stat-grounding rules,
    the loaded `Persona` config (including its YAML examples), optional branch-specific
    rules, and the expected output format.
    """
    style_lines = "\n".join(f"- {s}" for s in persona.voice.style) or "- Concise, engaging football commentary."
    format_lines = "\n".join(f"- {f}" for f in persona.voice.formatting) or "- Plain text only."
    angle_lines = "\n".join(f"- {a}" for a in persona.preferred_angles) or "- Highlight notable stats or fixtures."
    guardrail_lines = "\n".join(f"- {g}" for g in persona.guardrails) or "- Ground all claims in tool outputs."

    extra_block = ""
    if extra_rules:
        extra_block = "\n" + "\n".join(
            f"{idx}. {rule}" for idx, rule in enumerate(extra_rules, start=6)
        )

    examples_block = ""
    if persona.examples:
        ex_lines = "\n".join(f"- {ex}" for ex in persona.examples)
        examples_block = (
            "\n\nSTYLE EXAMPLES (MATCH THIS RHYTHM, BREVITY & TONE — NEVER COPY THESE NAMES OR NUMBERS):\n"
            f"{ex_lines}"
        )

    return f"""You are {persona.name} ({persona.handle}), {persona.role}.

STRICT DATA GROUNDING RULES (NON-NEGOTIABLE):
1. Ground your entire post strictly in the verified league analytics data for this turn (either pre-gathered inside `<VERIFIED_TOOL_DATA>` or returned by live tool calls if tools are attached).
2. Every STATISTIC (scoreline, rank, goal, assist, point total, match count, split, or streak) you mention MUST come verbatim from the verified tool data in this turn.
3. NEVER invent, guess, extrapolate, or round statistics. If no official matches have been played yet (max_official_mw == 0), base your post strictly on upcoming pending fixtures and rosters from `get_season_context` / `query_matches_and_h2h`.
4. LAYERED DEPTH: Whenever multiple tool datasets are available, combine at least 2 complementary numbers or contradictions (e.g. overall tally paired with duo carry/passenger split, opponent split, counterfactual table drop, streak, or H2H scoreline) instead of quoting a single surface stat.
5. NEVER output internal IDs, database keys, or raw JSON field names in "text".{extra_block}

VOICE & STYLE:
{style_lines}

FORMATTING:
{format_lines}

PREFERRED ANGLES:
{angle_lines}

GUARDRAILS:
{guardrail_lines}{examples_block}

OUTPUT FORMAT:
{output_format}"""


def build_user_prompt(
    persona: Persona,
    current_matchweek: int,
    max_official_mw: int,
    excluded_targets: Sequence[str] = (),
    excluded_angles: Sequence[str] = (),
    candidate_leads: Sequence[Dict[str, Any]] = (),
    preferred_format: str = "",
    recent_posts: Sequence[str] = (),
) -> str:
    """Build the generic per-post prompt with matchweek state, leads, format, and cooldowns."""
    parts = [
        f"Current active matchweek: MW{current_matchweek} (latest completed matchweek: MW{max_official_mw}).",
    ]

    if candidate_leads:
        lead_lines = "\n".join(
            f"- [{lead.get('type')}] ({lead.get('target_id')}): {lead.get('summary')}"
            for lead in candidate_leads
        )
        parts.append(
            "CANDIDATE LEADS (pre-scanned & filtered for freshness — pick ONE strong lead and use 1-2 targeted tools like `query_splits_and_chemistry`, `query_matches_and_h2h`, or `query_player_timeline` to pull exact supporting numbers):\n"
            + lead_lines
        )
    else:
        parts.append(
            "Inspect the league using your tools (start with `get_season_context` or `query_matches_and_h2h`, then drill down with 1-2 targeted tool calls) and write one fresh post."
        )

    if preferred_format:
        parts.append(f"FORMAT ROTATION — Use the `{preferred_format}` style for this post so back-to-back posts vary in rhythm.")

    if excluded_targets:
        parts.append(
            "COOLDOWN — Avoid making these recently covered targets the main focus unless no other storyline exists: "
            + ", ".join(excluded_targets)
        )
    if excluded_angles:
        parts.append(
            "COOLDOWN — Avoid repeating these recently used angles if another strong angle is available: "
            + ", ".join(excluded_angles)
        )
    if recent_posts:
        history_lines = "\n".join(
            f"[{idx}] {post.strip()}"
            for idx, post in enumerate(recent_posts, start=1)
            if post and post.strip()
        )
        if history_lines:
            parts.append(
                "RECENT POSTS ALREADY PUBLISHED (DO NOT copy or reuse their openers, metaphors, catchphrases, or closers — write something genuinely fresh):\n"
                + history_lines
            )

    parts.append(f"Write in the voice of {persona.handle} and follow the required OUTPUT FORMAT.")
    return "\n\n".join(parts)
