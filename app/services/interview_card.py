"""Render a broadcast-style Piers Moron Post-Match Press Conference PNG card."""

import io
from pathlib import Path
from typing import Dict, List, Tuple

from PIL import Image, ImageDraw, ImageFont

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
FONTS_DIR = ASSETS_DIR / "fonts"
FONT_BOLD = FONTS_DIR / "Roboto-Bold.ttf"
FONT_REG = FONTS_DIR / "Roboto-Regular.ttf"
AVATAR_PATH = ASSETS_DIR / "piers_moron.png"

_ROLE_META: Dict[str, Tuple[str, Tuple[int, int, int, int]]] = {
    "winner": ("WINNER'S DESK", (16, 185, 129, 255)),
    "loser": ("LOSING CAMP", (225, 29, 72, 255)),
    "home_rep": ("HOME DESK", (59, 130, 246, 255)),
    "away_rep": ("AWAY DESK", (59, 130, 246, 255)),
    "standout_or_underperformer": ("SPOTLIGHT", (245, 158, 11, 255)),
}


def _load_font(path: Path, size: int) -> ImageFont.ImageFont:
    try:
        return ImageFont.truetype(str(path), size=size)
    except Exception:
        return ImageFont.load_default()


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> List[str]:
    words = text.split()
    lines: List[str] = []
    cur = ""
    for w in words:
        test = f"{cur} {w}".strip()
        if draw.textlength(test, font=font) <= max_width or not cur:
            cur = test
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _circular_avatar(path: Path, size: int, ring_color: Tuple[int, int, int, int]) -> Image.Image:
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(out)
    draw.ellipse((0, 0, size - 1, size - 1), fill=ring_color)
    inner = size - 6
    if path.exists():
        av = Image.open(path).convert("RGBA").resize((inner, inner), Image.Resampling.LANCZOS)
        mask = Image.new("L", (inner, inner), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, inner - 1, inner - 1), fill=255)
        out.paste(av, (3, 3), mask)
    else:
        draw.ellipse((3, 3, size - 4, size - 4), fill=(30, 41, 59, 255))
    return out


def render_interview_card_png(
    *,
    question_index: int,
    total_questions: int,
    matchweek: int,
    home_team_name: str,
    away_team_name: str,
    home_score: int,
    away_score: int,
    player_name: str,
    team_name: str,
    role_slot: str,
    match_goals: int,
    match_assists: int,
    match_points: int,
    question_text: str,
) -> bytes:
    """Render a 1080px-wide dark broadcast press-conference PNG card hosted by Piers Moron."""
    width = 1080
    pad_x = 52
    inner_w = width - 2 * pad_x

    bg = (11, 16, 27, 255)
    card_bg = (19, 28, 46, 255)
    banner_bg = (17, 24, 39, 255)
    border_col = (38, 49, 71, 255)
    crimson = (225, 29, 72, 255)
    white = (248, 250, 252, 255)
    muted = (148, 163, 184, 255)
    subtle = (100, 116, 139, 255)

    role_label, accent = _ROLE_META.get(role_slot, ("PRESS DESK", crimson))

    font_tag = _load_font(FONT_BOLD, 18)
    font_score = _load_font(FONT_BOLD, 28)
    font_host = _load_font(FONT_BOLD, 30)
    font_sub = _load_font(FONT_REG, 19)
    font_q = _load_font(FONT_BOLD, 31)
    font_target = _load_font(FONT_BOLD, 22)
    font_stats = _load_font(FONT_BOLD, 20)
    font_foot = _load_font(FONT_REG, 18)

    probe = Image.new("RGBA", (width, 200), bg)
    probe_draw = ImageDraw.Draw(probe)
    q_lines = _wrap_text(probe_draw, question_text.strip(), font_q, inner_w - 56)
    line_h = 44
    q_box_h = max(130, len(q_lines) * line_h + 52)

    height = 36 + 44 + 20 + 68 + 26 + 96 + 24 + q_box_h + 24 + 54 + 20 + 36
    canvas = Image.new("RGBA", (width, height), bg)
    draw = ImageDraw.Draw(canvas)

    # Top accent strip
    draw.rectangle((0, 0, width, 6), fill=crimson)

    # Row 1: LIVE PRESS CONFERENCE + MW pill + Q counter
    y = 32
    live_text = "LIVE PRESS CONFERENCE"
    live_w = int(draw.textlength(live_text, font=font_tag)) + 28
    draw.rounded_rectangle((pad_x, y, pad_x + live_w, y + 36), radius=8, fill=crimson)
    draw.text((pad_x + 14, y + 8), live_text, font=font_tag, fill=white)

    mw_text = f"MW{int(matchweek)}"
    mw_w = int(draw.textlength(mw_text, font=font_tag)) + 26
    mw_x = pad_x + live_w + 12
    draw.rounded_rectangle((mw_x, y, mw_x + mw_w, y + 36), radius=8, fill=(30, 41, 59, 255))
    draw.text((mw_x + 13, y + 8), mw_text, font=font_tag, fill=white)

    q_badge = f"Q{int(question_index)}/{int(total_questions)}"
    q_bw = int(draw.textlength(q_badge, font=font_tag)) + 28
    draw.rounded_rectangle((width - pad_x - q_bw, y, width - pad_x, y + 36), radius=8, fill=(30, 41, 59, 255))
    draw.text((width - pad_x - q_bw + 14, y + 8), q_badge, font=font_tag, fill=muted)

    # Row 2: Match scoreline banner
    y += 56
    draw.rounded_rectangle((pad_x, y, width - pad_x, y + 64), radius=12, fill=banner_bg, outline=border_col, width=1)
    score_str = f"{home_team_name}   {int(home_score)} - {int(away_score)}   {away_team_name}"
    sw = draw.textlength(score_str, font=font_score)
    draw.text(((width - sw) / 2, y + 17), score_str, font=font_score, fill=white)

    # Row 3: Piers Moron avatar + host title + role pill
    y += 90
    av = _circular_avatar(AVATAR_PATH, 96, accent)
    canvas.paste(av, (pad_x, y), av)

    hx = pad_x + 116
    draw.text((hx, y + 30), "Piers Moron", font=font_host, fill=white)

    role_w = int(draw.textlength(role_label, font=font_tag)) + 28
    rx = width - pad_x - role_w
    draw.rounded_rectangle((rx, y + 26, width - pad_x, y + 62), radius=10, fill=accent)
    draw.text((rx + 14, y + 34), role_label, font=font_tag, fill=bg)

    # Row 4: Question quote card
    y += 120
    draw.rounded_rectangle((pad_x, y, width - pad_x, y + q_box_h), radius=14, fill=card_bg, outline=border_col, width=1)
    draw.rounded_rectangle((pad_x, y, pad_x + 7, y + q_box_h), radius=4, fill=accent)

    qy = y + 26
    for line in q_lines:
        draw.text((pad_x + 30, qy), line, font=font_q, fill=white)
        qy += line_h

    # Row 5: Target player + match stat pill
    y += q_box_h + 24
    target_str = f"TO: {player_name} ({team_name})"
    draw.text((pad_x, y + 10), target_str, font=font_target, fill=white)

    stat_str = f"{int(match_goals)}G  •  {int(match_assists)}A  •  {int(match_points):,} PTS"
    stat_w = int(draw.textlength(stat_str, font=font_stats)) + 30
    sx = width - pad_x - stat_w
    draw.rounded_rectangle((sx, y, width - pad_x, y + 44), radius=10, fill=(24, 34, 54, 255), outline=border_col, width=1)
    draw.text((sx + 15, y + 11), stat_str, font=font_stats, fill=accent)

    # Row 6: Footer hint
    y += 62
    draw.text((pad_x, y), "Reply directly to this card with a voice note", font=font_foot, fill=subtle)

    buf = io.BytesIO()
    canvas.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()
