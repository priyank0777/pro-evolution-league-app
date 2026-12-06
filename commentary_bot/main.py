"""24/7 FadeHost entrypoint for the AI Commentary & Banter Bot."""

from pathlib import Path
import sys

# Ensure parent repo directory is on sys.path so FadeHost can start the bot
# either with Root Directory = `commentary_bot` (`python main.py`) or from repo root.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import asyncio  # noqa: E402
import logging  # noqa: E402
import signal  # noqa: E402

from commentary_bot.branches.hater_central import HaterCentralBranch  # noqa: E402
from commentary_bot.config import Settings  # noqa: E402
from commentary_bot.db.state_store import MemoryStateStore  # noqa: E402
from commentary_bot.delivery.telegram import TelegramSender  # noqa: E402
from commentary_bot.llm.client import GeminiClient  # noqa: E402
from commentary_bot.personas.loader import load_persona  # noqa: E402
from commentary_bot.scheduler.engine import SchedulerEngine  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
# Prevent httpx from logging full Telegram bot token URLs at INFO level
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


async def _async_main() -> None:
    settings = Settings.from_env()
    settings.validate_required(require_telegram=True)

    # Pre-flight check persona YAML on startup so bad YAML fails fast on deploy
    for branch_name, sched in settings.branch_schedules.items():
        if sched.enabled and branch_name == "hater_central":
            load_persona("hater_central")

    if settings.has_state_db:
        logger.warning(
            "STATE_DATABASE_URL is set, but Phase 1 uses MemoryStateStore (Option A)."
        )
    state_store = MemoryStateStore()

    llm_client = GeminiClient(
        api_key=settings.gemini_api_key,
        api_keys=settings.gemini_api_keys,
        primary_model=settings.gemini_primary_model,
        fallback_model=settings.gemini_fallback_model,
        max_tool_calls=settings.gemini_max_tool_calls,
        tool_model=settings.gemini_tool_model,
        fallback_models=settings.gemini_fallback_models,
        tool_rounds=settings.gemini_tool_rounds,
    )
    telegram_sender = TelegramSender(
        bot_token=settings.telegram_bot_token,
        chat_id=settings.telegram_chat_id,
    )
    branches = {
        "hater_central": HaterCentralBranch(),
    }

    engine = SchedulerEngine(
        settings=settings,
        branches=branches,
        state_store=state_store,
        llm_client=llm_client,
        telegram_sender=telegram_sender,
    )

    loop = asyncio.get_running_loop()
    main_task = asyncio.current_task()
    if sys.platform != "win32" and main_task is not None:
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, main_task.cancel)
            except NotImplementedError:
                pass

    logger.info("Starting commentary_bot scheduler (Phase 1: Hater Central).")
    try:
        await engine.run_forever()
    except asyncio.CancelledError:
        logger.info("Received shutdown signal; commentary_bot exiting cleanly.")


def main() -> None:
    if sys.platform == "win32" and hasattr(asyncio, "WindowsSelectorEventLoopPolicy"):
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(_async_main())
    except KeyboardInterrupt:
        logger.info("commentary_bot stopped via KeyboardInterrupt.")


if __name__ == "__main__":
    main()
