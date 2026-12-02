import asyncio
import html
import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from bot.config import BotSettings
from bot.db import BotDatabase
from bot.formatters import format_h2h_card, format_mvp_card
from bot.handlers.commands import (
    build_h2h_team_keyboard,
    build_unclaimed_link_keyboard,
    is_authorized_group,
)

logger = logging.getLogger(__name__)


async def handle_callback_query(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    cfg: BotSettings = context.bot_data["cfg"]
    query = update.callback_query
    if query is None or query.from_user is None or not is_authorized_group(update, cfg):
        if query is not None:
            await query.answer()
        return

    data = query.data or ""
    db: BotDatabase = context.bot_data["db"]
    caller = query.from_user

    # 1. Tabbed MVP Switcher & Pagination: mvp:<tab>:<page>
    if data.startswith("mvp:"):
        parts = data.split(":")
        if len(parts) == 3 and parts[1] == "noop":
            await query.answer()
            return
        if len(parts) != 3:
            await query.answer()
            return
        tab = parts[1]
        page = int(parts[2])
        rows, settings = await asyncio.gather(db.get_leaderboard(), db.get_settings())
        text, kb = format_mvp_card(rows, settings, tab=tab, page=page)
        await query.answer()
        try:
            await query.edit_message_text(
                text=text, parse_mode=ParseMode.HTML, reply_markup=kb
            )
        except BadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise
        return

    # 2. 1-Tap Account Link Pagination: linkp:<caller_id>:<page>
    if data.startswith("linkp:"):
        parts = data.split(":")
        if len(parts) != 3:
            await query.answer()
            return
        owner_id = int(parts[1])
        page = int(parts[2])
        if caller.id != owner_id:
            await query.answer("Run /link to link your own account!", show_alert=False)
            return
        players, links_by_app = await asyncio.gather(
            db.get_leaderboard(), db.get_all_links_by_app_id()
        )
        unclaimed = [p for p in players if int(p["user_id"]) not in links_by_app]
        kb = build_unclaimed_link_keyboard(owner_id, unclaimed, page=page)
        await query.answer()
        await query.edit_message_reply_markup(reply_markup=kb)
        return

    # 3. 1-Tap Account Link Selection: link:<caller_id>:<app_user_id>
    if data.startswith("link:"):
        if data == "link:noop":
            await query.answer()
            return
        parts = data.split(":")
        if len(parts) != 3:
            await query.answer()
            return
        owner_id = int(parts[1])
        app_uid = int(parts[2])
        if caller.id != owner_id:
            await query.answer("Run /link to link your own account!", show_alert=False)
            return

        existing_self = await db.get_link_by_tg(caller.id)
        if existing_self is not None:
            await query.answer("You are already linked!", show_alert=True)
            return

        existing_claim = await db.get_link_by_app_user(app_uid)
        if existing_claim is not None:
            await query.answer("That player was just claimed by someone else!", show_alert=True)
            return

        players = await db.get_leaderboard()
        player = next((p for p in players if int(p["user_id"]) == app_uid), None)
        if player is None:
            await query.answer("Player not found.", show_alert=True)
            return

        await db.create_link(
            telegram_user_id=caller.id,
            app_user_id=app_uid,
            telegram_username=caller.username,
            efootball_username=str(player["efootball_username"]),
        )
        await query.answer("Account linked!")
        await query.edit_message_text(
            text=(
                f"✅ Linked <a href=\"tg://user?id={caller.id}\">{html.escape(caller.first_name)}</a> "
                f"→ <b>{html.escape(str(player['name']))}</b> (<code>@{html.escape(str(player['efootball_username']))}</code>)!"
            ),
            parse_mode=ParseMode.HTML,
        )
        return

    # 4. 2-Tap Head-to-Head Selection: h2h:<caller_id>:1:<t1> or h2h:<caller_id>:2:<t1>:<t2>
    if data.startswith("h2h:"):
        parts = data.split(":")
        if len(parts) < 4:
            await query.answer()
            return
        owner_id = int(parts[1])
        step = int(parts[2])
        if caller.id != owner_id:
            await query.answer("Run /h2h to check another matchup!", show_alert=False)
            return

        teams = await db.get_teams()
        team_map = {int(t["id"]): t for t in teams}

        if step == 1 and len(parts) == 4:
            t1_id = int(parts[3])
            t1 = team_map.get(t1_id)
            if not t1:
                await query.answer("Team not found.", show_alert=True)
                return
            kb = build_h2h_team_keyboard(owner_id, teams, step=2, team1_id=t1_id)
            await query.answer()
            await query.edit_message_text(
                text=(
                    f"⚔️ <b>Head-to-Head</b>\n"
                    f"Team 1: <b>{html.escape(str(t1['name']))}</b>\n\n"
                    f"Select <b>Team 2</b>:"
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
            return

        if step == 2 and len(parts) == 5:
            t1_id = int(parts[3])
            t2_id = int(parts[4])
            t1 = team_map.get(t1_id)
            t2 = team_map.get(t2_id)
            if not t1 or not t2:
                await query.answer("Team not found.", show_alert=True)
                return
            accepted = await db.get_matches(status="accepted")
            await query.answer()
            await query.edit_message_text(
                text=format_h2h_card(t1, t2, accepted),
                parse_mode=ParseMode.HTML,
            )
            return

    await query.answer()
