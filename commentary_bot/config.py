"""Environment configuration, IST timezone, branch schedules, and quiet hours."""

from dataclasses import dataclass
from datetime import timedelta, timezone, tzinfo
import os
from pathlib import Path
from typing import Dict, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

_BOT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _BOT_DIR.parent
load_dotenv(_BOT_DIR / ".env")
load_dotenv(_REPO_ROOT / ".env")


def _load_ist() -> tzinfo:
    try:
        return ZoneInfo("Asia/Kolkata")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=5, minutes=30))


def _clean_env(name: str, default: str = "") -> str:
    """Read env var and strip whitespace plus accidental surrounding quotes from PaaS UIs."""
    raw = os.getenv(name)
    val = (default if raw is None else raw).strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        val = val[1:-1].strip()
    return val


def _parse_model_list(raw: str) -> Tuple[str, ...]:
    """Parse a comma-separated list of model IDs, preserving order and stripping duplicates."""
    seen = []
    for item in raw.split(","):
        cleaned = item.strip().strip("'\"")
        if cleaned and cleaned.lower() not in ("none", "off") and cleaned not in seen:
            seen.append(cleaned)
    return tuple(seen)


def _parse_api_keys(*raw_values: str) -> Tuple[str, ...]:
    """Collect unique non-empty API keys from comma-separated strings or multiple env vars."""
    seen = []
    for raw in raw_values:
        for item in (raw or "").split(","):
            cleaned = item.strip().strip("'\"")
            if cleaned and "replace-with" not in cleaned and cleaned not in seen:
                seen.append(cleaned)
    return tuple(seen)


def _normalize_postgres_url(url: str) -> str:
    """Normalize SQLAlchemy / Heroku Postgres schemes so raw libpq/psycopg connects cleanly."""
    if not url:
        return ""
    for prefix in ("postgresql+psycopg://", "postgresql+psycopg2://", "postgresql+asyncpg://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql://" + url[len(prefix) :]
    return url


IST: tzinfo = _load_ist()


@dataclass(frozen=True)
class BranchScheduleConfig:
    """Independent weekly posting frequency and spacing for a single branch."""

    enabled: bool
    posts_per_week_min: int
    posts_per_week_max: int
    min_gap_hours: float


@dataclass(frozen=True)
class QuietHoursConfig:
    """IST time window during which the bot will not post (e.g. 00:00 -> 08:00)."""

    enabled: bool
    start_hour_ist: int  # 0-23 inclusive
    end_hour_ist: int    # 0-23 exclusive (wraps past midnight if start > end)


@dataclass(frozen=True)
class Settings:
    """Runtime settings for the standalone commentary & banter bot."""

    telegram_bot_token: str
    telegram_chat_id: int
    league_database_url: str
    state_database_url: str
    gemini_api_key: str
    gemini_api_keys: Tuple[str, ...]
    gemini_primary_model: str
    gemini_tool_model: str
    gemini_fallback_model: str
    gemini_fallback_models: Tuple[str, ...]
    gemini_tool_rounds: int
    gemini_max_tool_calls: int
    tweet_card_image: bool
    trigger_on_boot: bool
    quiet_hours: QuietHoursConfig
    global_min_gap_minutes: int
    inactive_season_poll_hours: float
    branch_schedules: Dict[str, BranchScheduleConfig]

    @classmethod
    def from_env(cls) -> "Settings":
        chat_raw = _clean_env("TELEGRAM_CHAT_ID", "0")
        try:
            parsed_chat_id = int(chat_raw) if chat_raw else 0
        except ValueError:
            parsed_chat_id = 0

        # TODO(user): Adjust quiet hours once you decide your preferred IST sleep window.
        quiet_hours = QuietHoursConfig(
            enabled=True,
            start_hour_ist=2,  # 02:00 AM IST
            end_hour_ist=8,    # 08:00 AM IST
        )

        # TODO(user): Tune weekly frequencies & min gaps per branch as you enable each phase.
        branch_schedules: Dict[str, BranchScheduleConfig] = {
            "hater_central": BranchScheduleConfig(
                enabled=True,
                posts_per_week_min=7,
                posts_per_week_max=12,
                min_gap_hours=6.0,
            ),
            "commentary": BranchScheduleConfig(
                enabled=False,  # Phase 2
                posts_per_week_min=2,
                posts_per_week_max=4,
                min_gap_hours=24.0,
            ),
            "pundits": BranchScheduleConfig(
                enabled=False,  # Phase 3
                posts_per_week_min=1,
                posts_per_week_max=3,
                min_gap_hours=36.0,
            ),
            "fans": BranchScheduleConfig(
                enabled=False,  # Phase 4
                posts_per_week_min=4,
                posts_per_week_max=7,
                min_gap_hours=12.0,
            ),
        }

        raw_tool_model = _clean_env("GEMINI_TOOL_MODEL", "gemini-3.5-flash-lite")
        tool_model = "" if raw_tool_model.lower() in ("none", "off") else raw_tool_model

        fallback_raw = _clean_env(
            "GEMINI_FALLBACK_MODEL",
            "gemini-3.8-flash,gemini-3.6-flash,gemini-3.5-flash-lite",
        )
        fallback_models = _parse_model_list(fallback_raw)

        rounds_raw = _clean_env("GEMINI_TOOL_ROUNDS", "2")
        try:
            tool_rounds = max(1, min(5, int(rounds_raw)))
        except ValueError:
            tool_rounds = 2

        tweet_card_raw = _clean_env("TWEET_CARD_IMAGE", "true").lower()
        tweet_card_image = tweet_card_raw not in ("0", "false", "no", "off")

        trigger_boot_raw = _clean_env("TRIGGER_ON_BOOT", "false").lower()
        trigger_on_boot = trigger_boot_raw in ("1", "true", "yes", "on")

        api_keys = _parse_api_keys(
            _clean_env("GEMINI_API_KEY"),
            _clean_env("GEMINI_API_KEY_2"),
            _clean_env("GEMINI_FALLBACK_API_KEY"),
        )

        return cls(
            telegram_bot_token=_clean_env("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=parsed_chat_id,
            league_database_url=_normalize_postgres_url(_clean_env("LEAGUE_DATABASE_URL")),
            state_database_url=_normalize_postgres_url(_clean_env("STATE_DATABASE_URL")),
            gemini_api_key=api_keys[0] if api_keys else "",
            gemini_api_keys=api_keys,
            gemini_primary_model=_clean_env("GEMINI_PRIMARY_MODEL", "gemini-4-hydrogen"),
            gemini_tool_model=tool_model,
            gemini_fallback_model=fallback_models[0] if fallback_models else "",
            gemini_fallback_models=fallback_models,
            gemini_tool_rounds=tool_rounds,
            gemini_max_tool_calls=5,
            tweet_card_image=tweet_card_image,
            trigger_on_boot=trigger_on_boot,
            quiet_hours=quiet_hours,
            # TODO(user): Minimum spacing between any two branches posting back-to-back.
            global_min_gap_minutes=60,
            # TODO(user): How often (hours) to check if `season_live` turned true while off-season.
            inactive_season_poll_hours=12.0,
            branch_schedules=branch_schedules,
        )

    @property
    def has_state_db(self) -> bool:
        """True when Option B (Bot State NeonDB) is configured."""
        return bool(self.state_database_url)

    def validate_required(self, require_telegram: bool = True) -> None:
        """Validate required credentials (allow skipping Telegram for --dry-run)."""
        missing = []
        if not self.league_database_url:
            missing.append("LEAGUE_DATABASE_URL")
        if not self.gemini_api_keys:
            missing.append("GEMINI_API_KEY")
        if require_telegram:
            if not self.telegram_bot_token:
                missing.append("TELEGRAM_BOT_TOKEN")
            if not self.telegram_chat_id:
                missing.append("TELEGRAM_CHAT_ID")
        if missing:
            raise RuntimeError(
                f"Missing required environment variables: {', '.join(missing)}"
            )
