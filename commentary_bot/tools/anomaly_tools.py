"""Pre-ranked anomaly and storyline scanner over SeasonSnapshot."""

from typing import Any, Dict, List, Optional

from commentary_bot.db.snapshot import SeasonSnapshot
from commentary_bot.tools.split_tools import query_splits_and_chemistry
from commentary_bot.tools.timeline_tools import query_player_timeline


def scan_anomalies(
    snapshot: SeasonSnapshot,
    matchweek: Optional[int] = None,
    category: str = "all",
) -> Dict[str, Any]:
    """
    Scan SeasonSnapshot for ranked roastable/notable storylines:
    - duo_carries (one player doing all the heavy lifting)
    - goal_droughts ('007 watch' multi-match blanks)
    - upsets (lower-ranked team beating a higher-ranked team)
    - blowouts (3+ goal margin wins)
    - table_collapses (teams that dropped from an earlier peak rank)
    - winless_skids (teams without a win in 2+ consecutive official matches)
    - draw_merchants (teams drawing >= 50% of played matches — 'haramball')
    - statpadders (players farming >=65% of goals against the bottom team)
    - deadline_dodgers (pending or disputed matches in active MW)
    """
    anomalies: List[Dict[str, Any]] = []
    target_mw = matchweek if matchweek is not None else snapshot.current_matchweek

    # 1. Duo carries
    if category in ("all", "duo_carries"):
        for t in snapshot.teams:
            chem = query_splits_and_chemistry(snapshot, "team", t.id, "duo_chemistry")
            p1, p2 = chem.get("player1"), chem.get("player2")
            if p1 and p2 and (p1["matches_played"] + p2["matches_played"]) >= 2:
                diff = abs(p1["points_share_pct"] - p2["points_share_pct"])
                if diff >= 20.0:
                    carrier, passenger = (p1, p2) if p1["total_points"] >= p2["total_points"] else (p2, p1)
                    anomalies.append(
                        {
                            "type": "duo_carry",
                            "severity": round(diff, 1),
                            "target_id": f"player:{passenger['name']}",
                            "summary": (
                                f"{carrier['name']} has {carrier['points_share_pct']}% of {t.name}'s points "
                                f"({carrier['total_points']} pts, {carrier['goals']}G {carrier['assists']}A) vs "
                                f"{passenger['name']} ({passenger['total_points']} pts, {passenger['goals']}G {passenger['assists']}A)"
                            ),
                        }
                    )

    # 2. 007 Goal / G+A Droughts
    if category in ("all", "goal_droughts"):
        streaks = query_player_timeline(snapshot, view="streaks").get("players", [])
        for row in streaks:
            if row["current_goal_drought_matches"] >= 2:
                anomalies.append(
                    {
                        "type": "goal_drought",
                        "severity": row["current_goal_drought_matches"] * 15,
                        "target_id": f"player:{row['name']}",
                        "summary": (
                            f"{row['name']} ({row['team_name']}) has 0 goals in their last "
                            f"{row['current_goal_drought_matches']} accepted matches "
                            f"({row['current_ga_drought_matches']} without G+A)."
                        ),
                    }
                )

    # 3. Blowouts & Upsets (checked independently so category filters stay exact)
    if category in ("all", "upsets", "blowouts"):
        latest_table = snapshot.latest_standings
        pos_map = {r["team_id"]: r["position"] for r in latest_table}
        for m in snapshot.accepted_matches:
            if m.home_score is None or m.away_score is None:
                continue
            ht = snapshot.teams_by_id.get(m.home_team_id)
            at = snapshot.teams_by_id.get(m.away_team_id)
            if not ht or not at:
                continue
            margin = abs(m.home_score - m.away_score)
            if category in ("all", "blowouts") and margin >= 3:
                winner = ht.name if m.home_score > m.away_score else at.name
                loser = at.name if m.home_score > m.away_score else ht.name
                anomalies.append(
                    {
                        "type": "blowout",
                        "severity": margin * 12,
                        "target_id": f"team:{loser}",
                        "summary": f"MW{m.matchweek}: {winner} hammered {loser} ({m.home_score}-{m.away_score}).",
                    }
                )
            if category in ("all", "upsets"):
                hp, ap = pos_map.get(ht.id, 99), pos_map.get(at.id, 99)
                if m.home_score > m.away_score and hp > ap + 1:
                    anomalies.append(
                        {
                            "type": "upset",
                            "severity": (hp - ap) * 15,
                            "target_id": f"team:{at.name}",
                            "summary": f"MW{m.matchweek} upset: #{hp} {ht.name} beat #{ap} {at.name} ({m.home_score}-{m.away_score}).",
                        }
                    )
                elif m.away_score > m.home_score and ap > hp + 1:
                    anomalies.append(
                        {
                            "type": "upset",
                            "severity": (ap - hp) * 15,
                            "target_id": f"team:{ht.name}",
                            "summary": f"MW{m.matchweek} upset: #{ap} {at.name} beat #{hp} {ht.name} ({m.home_score}-{m.away_score}).",
                        }
                    )

    # 4. Table collapses from peak rank
    if category in ("all", "table_collapses") and snapshot.max_official_mw >= 2:
        peak_pos: Dict[int, int] = {}
        for mw in range(1, snapshot.max_official_mw + 1):
            for r in snapshot.standings_timeline.get(mw, []):
                tid = r["team_id"]
                peak_pos[tid] = min(peak_pos.get(tid, 99), r["position"])
        for r in snapshot.latest_standings:
            tid = r["team_id"]
            drop = r["position"] - peak_pos.get(tid, r["position"])
            if drop >= 2:
                anomalies.append(
                    {
                        "type": "table_collapse",
                        "severity": drop * 18,
                        "target_id": f"team:{r['team_name']}",
                        "summary": f"{r['team_name']} peaked at #{peak_pos[tid]} earlier this season but sits #{r['position']} now.",
                    }
                )

    # 5. Winless skids
    if category in ("all", "winless_skids"):
        for t in snapshot.teams:
            form = snapshot.team_recent_form(t.id)
            if form["winless_streak"] >= 2:
                anomalies.append(
                    {
                        "type": "winless_skid",
                        "severity": form["winless_streak"] * 16,
                        "target_id": f"team:{t.name}",
                        "summary": (
                            f"{t.name} is winless in {form['winless_streak']} straight "
                            f"official matches (recent form: {form['recent_form']})."
                        ),
                    }
                )

    # 5b. Draw merchants ("haramball")
    if category in ("all", "draw_merchants"):
        for r in snapshot.latest_standings:
            if r["played"] >= 3 and r["drawn"] >= 2 and (r["drawn"] / r["played"]) >= 0.5:
                anomalies.append(
                    {
                        "type": "draw_merchant",
                        "severity": r["drawn"] * 15,
                        "target_id": f"team:{r['team_name']}",
                        "summary": (
                            f"{r['team_name']} (#{r['position']}, {r['points']} pts) have drawn "
                            f"{r['drawn']} of their {r['played']} matches (W{r['won']}-D{r['drawn']}-L{r['lost']})."
                        ),
                    }
                )

    # 6. Statpadders (farming >= 65% of goals vs bottom-ranked team)
    if category in ("all", "statpadders") and snapshot.latest_standings:
        bottom_row = snapshot.latest_standings[-1]
        bottom_tid = bottom_row["team_id"]
        bottom_name = bottom_row["team_name"]
        for p in snapshot.players:
            if snapshot.player_to_team_id.get(p.id) == bottom_tid:
                continue
            total_goals = sum(s.goals for s in snapshot.stats_by_user.get(p.id, []))
            if total_goals < 3:
                continue
            split = query_splits_and_chemistry(snapshot, "player", p.id, "by_opponent")
            vs_bottom = next(
                (r for r in split.get("splits", []) if r["opponent_name"] == bottom_name),
                None,
            )
            if vs_bottom and (vs_bottom["goals"] / total_goals) >= 0.65:
                pct = round((vs_bottom["goals"] / total_goals) * 100, 1)
                anomalies.append(
                    {
                        "type": "statpadder",
                        "severity": round(pct * 0.45, 1),
                        "target_id": f"player:{p.name}",
                        "summary": (
                            f"{p.name} scored {vs_bottom['goals']} of their {total_goals} goals "
                            f"({pct}%) against bottom-placed {bottom_name}."
                        ),
                    }
                )

    # 7. Deadline dodgers (pending/disputed in active MW)
    if category in ("all", "deadline_dodgers"):
        for m in snapshot.matches:
            if m.matchweek == target_mw and m.status in ("pending", "disputed"):
                ht = snapshot.teams_by_id.get(m.home_team_id)
                at = snapshot.teams_by_id.get(m.away_team_id)
                h_name = ht.name if ht else "Unknown"
                a_name = at.name if at else "Unknown"
                anomalies.append(
                    {
                        "type": "deadline_dodger",
                        "severity": 25 if m.status == "disputed" else 15,
                        "target_id": f"match:{h_name}_vs_{a_name}_mw{m.matchweek}",
                        "summary": f"MW{m.matchweek} {h_name} vs {a_name} is still '{m.status}'.",
                    }
                )

    anomalies.sort(key=lambda x: -x["severity"])
    return {
        "current_matchweek": snapshot.current_matchweek,
        "max_official_mw": snapshot.max_official_mw,
        "anomaly_count": len(anomalies),
        "anomalies": anomalies[:12],
    }
