"""24/7 asyncio scheduler engine (zero open DB connections while sleeping)."""

import asyncio
from datetime import datetime, timedelta
import gc
import logging
import random
from typing import Dict, Optional

from commentary_bot.branches.base import BaseBranch
from commentary_bot.config import BranchScheduleConfig, IST, QuietHoursConfig, Settings
from commentary_bot.db.snapshot import load_season_snapshot
from commentary_bot.db.state_store import PostRecord, StateStore
from commentary_bot.delivery.telegram import TelegramSender
from commentary_bot.delivery.tweet_card import render_tweet_png
from commentary_bot.llm.client import GeminiClient

logger = logging.getLogger(__name__)


def _in_quiet_hours(hour: int, quiet: QuietHoursConfig) -> bool:
    start_h = quiet.start_hour_ist % 24
    end_h = quiet.end_hour_ist % 24
    if not quiet.enabled or start_h == end_h:
        return False
    if start_h < end_h:
        return start_h <= hour < end_h
    return hour >= start_h or hour < end_h


def _shift_out_of_quiet_hours(dt_ist: datetime, quiet: QuietHoursConfig) -> datetime:
    if not _in_quiet_hours(dt_ist.hour, quiet):
        return dt_ist

    target = dt_ist.replace(
        hour=quiet.end_hour_ist % 24,
        minute=random.randint(2, 45),
        second=0,
        microsecond=0,
    )
    if target <= dt_ist:
        target += timedelta(days=1)
    return target


def _compute_next_slot(
    now_ist: datetime,
    schedule: BranchScheduleConfig,
    quiet: QuietHoursConfig,
    initial_boot: bool = False,
) -> datetime:
    lo = max(1, min(schedule.posts_per_week_min, schedule.posts_per_week_max))
    hi = max(lo, schedule.posts_per_week_max)
    weekly_target = random.randint(lo, hi)
    avg_gap_hours = 168.0 / weekly_target
    jittered_hours = avg_gap_hours * random.uniform(0.55, 1.35)
    if initial_boot:
        delay_hours = max(0.25, min(jittered_hours, avg_gap_hours * 0.75))
    else:
        delay_hours = max(schedule.min_gap_hours, jittered_hours)

    candidate = now_ist + timedelta(hours=delay_hours)
    return _shift_out_of_quiet_hours(candidate, quiet)


class SchedulerEngine:
    """Runs enabled branches on independent randomized weekly schedules without crashing."""

    def __init__(
        self,
        settings: Settings,
        branches: Dict[str, BaseBranch],
        state_store: StateStore,
        llm_client: GeminiClient,
        telegram_sender: TelegramSender,
    ) -> None:
        self._settings = settings
        self._branches = branches
        self._state_store = state_store
        self._llm_client = llm_client
        self._telegram_sender = telegram_sender
        self._next_run: Dict[str, datetime] = {}
        self._failure_streaks: Dict[str, int] = {}
        self._last_any_post_at: Optional[datetime] = None

    def _init_schedules(self) -> None:
        now_ist = datetime.now(IST)
        boot_triggered = False
        for name, branch in self._branches.items():
            sched = self._settings.branch_schedules.get(name)
            if sched and sched.enabled:
                if self._settings.trigger_on_boot and not boot_triggered:
                    slot = now_ist
                    boot_triggered = True
                    logger.info(
                        "TRIGGER_ON_BOOT=true: running '%s' immediately at %s",
                        branch.name,
                        slot.isoformat(),
                    )
                else:
                    slot = _compute_next_slot(
                        now_ist, sched, self._settings.quiet_hours, initial_boot=True
                    )
                    logger.info("Scheduled initial '%s' run at %s", branch.name, slot.isoformat())
                self._next_run[name] = slot
                self._failure_streaks[name] = 0

    async def run_forever(self) -> None:
        """Sleep until each branch's next slot, execute, deliver, and reschedule safely."""
        self._init_schedules()
        if not self._next_run:
            raise RuntimeError("No branches are enabled in Settings.branch_schedules.")

        while True:
            try:
                branch_name, target_dt = min(self._next_run.items(), key=lambda kv: kv[1])
                now_ist = datetime.now(IST)

                if self._last_any_post_at is not None:
                    min_allowed = self._last_any_post_at + timedelta(
                        minutes=self._settings.global_min_gap_minutes
                    )
                    if target_dt < min_allowed:
                        target_dt = _shift_out_of_quiet_hours(
                            min_allowed, self._settings.quiet_hours
                        )
                        self._next_run[branch_name] = target_dt
                        continue

                delay_seconds = max(0.0, (target_dt - now_ist).total_seconds())
                if delay_seconds > 0:
                    logger.info(
                        "Sleeping %.1f mins until next '%s' post (%s).",
                        delay_seconds / 60.0,
                        branch_name,
                        target_dt.strftime("%Y-%m-%d %H:%M IST"),
                    )
                    await asyncio.sleep(delay_seconds)

                await self._execute_once(branch_name)
            except asyncio.CancelledError:
                logger.info("Scheduler loop cancelled cleanly; shutting down.")
                raise
            except Exception:
                logger.exception("Unexpected error in scheduler outer loop; recovering in 60s.")
                await asyncio.sleep(60.0)

    async def _execute_once(self, branch_name: str) -> None:
        branch = self._branches[branch_name]
        sched = self._settings.branch_schedules[branch_name]
        now_ist = datetime.now(IST)
        snapshot = None
        custom_next_slot: Optional[datetime] = None

        try:
            snapshot = await load_season_snapshot(
                self._settings.league_database_url,
                check_season_live=True,
            )
            if snapshot is None:
                logger.info(
                    "season_live is False; sleeping %.1f hrs before next check.",
                    self._settings.inactive_season_poll_hours,
                )
                custom_next_slot = _shift_out_of_quiet_hours(
                    now_ist + timedelta(hours=self._settings.inactive_season_poll_hours),
                    self._settings.quiet_hours,
                )
                return

            if not snapshot.teams:
                logger.warning("season_live is True but no teams exist yet; rechecking in 2 hrs.")
                custom_next_slot = _shift_out_of_quiet_hours(
                    now_ist + timedelta(hours=2.0),
                    self._settings.quiet_hours,
                )
                return

            result = await branch.generate(
                snapshot=snapshot,
                state_store=self._state_store,
                llm_client=self._llm_client,
            )
            if self._settings.tweet_card_image and branch_name == "hater_central":
                try:
                    png_bytes = await asyncio.to_thread(render_tweet_png, result.text, now_ist=now_ist)
                    msg_id = await self._telegram_sender.send_photo(png_bytes)
                except Exception as exc:
                    logger.warning(
                        "Tweet card PNG rendering/upload failed (%s); falling back to plain text.",
                        exc,
                    )
                    msg_id = await self._telegram_sender.send_message(result.text)
            else:
                msg_id = await self._telegram_sender.send_message(result.text)
            await self._state_store.record_post(
                PostRecord(
                    branch=branch.name,
                    focal_targets=result.focal_targets,
                    angle=result.angle,
                    message_text=result.text,
                    season_key=snapshot.season_key,
                    format_style=result.format_style,
                )
            )
            self._last_any_post_at = datetime.now(IST)
            self._failure_streaks[branch_name] = 0
            logger.info(
                "Posted '%s' message_id=%s (angle=%s, format=%s, targets=%s).",
                branch.name,
                msg_id,
                result.angle,
                result.format_style,
                result.focal_targets,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            streak = self._failure_streaks.get(branch_name, 0) + 1
            self._failure_streaks[branch_name] = streak
            retry_mins = min(sched.min_gap_hours * 60.0, 15.0 * (2 ** min(streak - 1, 4)))
            custom_next_slot = _shift_out_of_quiet_hours(
                datetime.now(IST) + timedelta(minutes=retry_mins),
                self._settings.quiet_hours,
            )
            logger.exception(
                "Branch '%s' failed (consecutive failures=%d); retrying in %.0f mins at %s.",
                branch_name,
                streak,
                retry_mins,
                custom_next_slot.strftime("%Y-%m-%d %H:%M IST"),
            )
        finally:
            snapshot = None
            gc.collect()
            if custom_next_slot is not None:
                self._next_run[branch_name] = custom_next_slot
            else:
                self._next_run[branch_name] = _compute_next_slot(
                    datetime.now(IST),
                    sched,
                    self._settings.quiet_hours,
                    initial_boot=False,
                )
