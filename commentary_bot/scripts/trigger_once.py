"""CLI helper to trigger posts on demand locally (--dry-run or --send)."""

from pathlib import Path
import sys

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import argparse  # noqa: E402
import asyncio  # noqa: E402
import logging  # noqa: E402
from typing import Optional  # noqa: E402

from commentary_bot.branches.hater_central import FORMAT_STYLES, HaterCentralBranch  # noqa: E402
from commentary_bot.config import Settings  # noqa: E402
from commentary_bot.db.snapshot import load_season_snapshot  # noqa: E402
from commentary_bot.db.state_store import MemoryStateStore, PostRecord  # noqa: E402
from commentary_bot.delivery.telegram import TelegramSender  # noqa: E402
from commentary_bot.llm.client import GeminiClient  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


async def _run(
    branch_name: str,
    send: bool,
    ignore_season_live: bool,
    count: int,
    forced_format: Optional[str],
    show_scratchpad: bool,
) -> None:
    settings = Settings.from_env()
    settings.validate_required(require_telegram=send)

    branches = {
        "hater_central": HaterCentralBranch(),
    }
    if branch_name not in branches:
        raise ValueError(
            f"Unknown or unimplemented branch '{branch_name}'. Available: {list(branches)}"
        )

    snapshot = await load_season_snapshot(
        settings.league_database_url,
        check_season_live=not ignore_season_live,
    )
    if snapshot is None:
        print("season_live is False (pass --ignore-season-live to test anyway).")
        return

    llm_client = GeminiClient(
        api_key=settings.gemini_api_key,
        primary_model=settings.gemini_primary_model,
        fallback_model=settings.gemini_fallback_model,
        max_tool_calls=settings.gemini_max_tool_calls,
        tool_model=settings.gemini_tool_model,
        fallback_models=settings.gemini_fallback_models,
        tool_rounds=settings.gemini_tool_rounds,
    )
    state_store = MemoryStateStore()
    branch = branches[branch_name]

    for idx in range(1, max(1, count) + 1):
        result = await branch.generate(
            snapshot=snapshot,
            state_store=state_store,
            llm_client=llm_client,
            forced_format=forced_format,
        )
        await state_store.record_post(
            PostRecord(
                branch=branch.name,
                focal_targets=result.focal_targets,
                angle=result.angle,
                message_text=result.text,
                season_key=snapshot.season_key,
                format_style=result.format_style,
            )
        )

        print(f"\n{'=' * 55} [Post {idx}/{max(1, count)}]")
        if show_scratchpad and result.scratchpad:
            print(f"[scratchpad]: {result.scratchpad}\n" + "-" * 55)
        print(result.text)
        print("=" * 55)
        print(
            f"meta -> angle={result.angle} | format={result.format_style} | targets={result.focal_targets}"
        )

        if send:
            sender = TelegramSender(settings.telegram_bot_token, settings.telegram_chat_id)
            msg_id = await sender.send_message(result.text)
            print(f"Sent to Telegram! message_id={msg_id}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Manually trigger commentary_bot posts on demand.")
    parser.add_argument("branch", nargs="?", default="hater_central", help="Branch name (default: hater_central)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Print post to terminal without sending to Telegram (default)")
    mode.add_argument("--send", action="store_true", help="Send generated post to configured TELEGRAM_CHAT_ID")
    parser.add_argument("--ignore-season-live", action="store_true", help="Run even if season_live is False")
    parser.add_argument("--count", type=int, default=1, help="Generate N consecutive posts to test cooldowns & format rotation")
    parser.add_argument("--format", choices=FORMAT_STYLES, default=None, help="Force a specific tweet format")
    parser.add_argument("--show-scratchpad", action="store_true", help="Print Gemini's internal pun scratchpad")
    args = parser.parse_args()

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    asyncio.run(
        _run(
            branch_name=args.branch,
            send=bool(args.send),
            ignore_season_live=bool(args.ignore_season_live),
            count=args.count,
            forced_format=args.format,
            show_scratchpad=bool(args.show_scratchpad),
        )
    )


if __name__ == "__main__":
    main()
