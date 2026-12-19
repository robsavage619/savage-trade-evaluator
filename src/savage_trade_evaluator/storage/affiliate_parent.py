"""Affiliate-to-parent club map for the pre-2012 trade feed.

Through 2011 the feed records minor-league companion legs under the affiliate's own team id, and the
snapshot has no parent column. The map here is learned from existing tables: the 40-man club of
players who have a minor-league line for an affiliate that season. The official MLB teams endpoint
(``parentOrgId``) is the test oracle, not a runtime input.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from typing import Any

import duckdb

ParentMap = dict[tuple[int, int], int]
Leg = tuple[Any, ...]  # date, from, to, player_id, name

MIN_PLAYERS = 3
MIN_SHARE = 0.75

_VOTES_SQL = """
    SELECT m.season, m.team_id, r.team_id, COUNT(DISTINCT m.mlb_player_id)
    FROM milb_player_seasons m
    JOIN team_rosters r ON r.player_id = m.mlb_player_id AND r.season = m.season
         AND r.roster_type = '40Man'
    WHERE m.team_id NOT IN (SELECT mlb_team_id FROM teams)
    GROUP BY 1, 2, 3
"""


def learn_parent_map(
    conn: duckdb.DuckDBPyConnection, min_players: int = MIN_PLAYERS, min_share: float = MIN_SHARE
) -> ParentMap:
    """(season, affiliate id) to parent club id, only where the vote is large and lopsided."""
    votes: dict[tuple[int, int], Counter[int]] = defaultdict(Counter)
    for season, aff, parent, n in conn.execute(_VOTES_SQL).fetchall():
        votes[(season, aff)][parent] += n
    out: ParentMap = {}
    for key, cnt in votes.items():
        parent, top = cnt.most_common(1)[0]
        total = sum(cnt.values())
        if total >= min_players and top / total >= min_share:
            out[key] = parent
    return out


def club_of(
    pmap: ParentMap,
    mlb: AbstractSet[int],
    season: int,
    team_id: int | None,
    *,
    fallback: bool = True,
) -> int | None:
    """The MLB club behind ``team_id``: itself, its mapped parent, or agreeing adjacent seasons."""
    if team_id is None:
        return None
    if team_id in mlb:
        return team_id
    if (season, team_id) in pmap:
        return pmap[(season, team_id)]
    if not fallback:
        return None
    near = {pmap[(season + d, team_id)] for d in (-1, 1) if (season + d, team_id) in pmap}
    return near.pop() if len(near) == 1 else None


def deal_mapped(
    legs: Sequence[Leg], season: int, pmap: ParentMap, mlb: AbstractSet[int], *, repair: bool = True
) -> bool:
    """True when every leg resolves to MLB clubs on both ends and at least two clubs are involved.

    With ``repair`` an unresolved end of a companion leg in a two-club deal is filled from its other
    end (the two orgs must be the deal's two clubs).
    """
    deal_clubs = {t for leg in legs for t in (leg[1], leg[2]) if t in mlb}
    clubs: set[int] = set()
    for _, f, t, *_ in legs:
        pf = club_of(pmap, mlb, season, f, fallback=repair) if repair else (f if f in mlb else None)
        pt = club_of(pmap, mlb, season, t, fallback=repair) if repair else (t if t in mlb else None)
        if repair and len(deal_clubs) == 2 and f is not None and t is not None:
            if pf in deal_clubs and pt is None:
                pt = next(iter(deal_clubs - {pf}))
            elif pt in deal_clubs and pf is None:
                pf = next(iter(deal_clubs - {pt}))
        if pf is None or pt is None:
            return False
        clubs.update((pf, pt))
    return len(clubs) >= 2


def mapped_deals_by_year(
    conn: duckdb.DuckDBPyConnection, pmap: ParentMap, years: range
) -> dict[int, dict[str, int]]:
    """Per year: raw ids, dedup deals, deals mapped from raw MLB ids, deals mapped after repair."""
    mlb = {r[0] for r in conn.execute("SELECT mlb_team_id FROM teams").fetchall()}
    rows = conn.execute(
        """SELECT transaction_id, date, from_team_id, to_team_id, player_id, player_name
           FROM transactions WHERE type_code = 'TR' ORDER BY transaction_id, leg_index"""
    ).fetchall()
    events: dict[int, list[Leg]] = defaultdict(list)
    for tid, d, f, t, pid, pn in rows:
        events[tid].append((d, f, t, pid, pn))
    out = {
        y: {"raw_ids": 0, "dedup_deals": 0, "mapped_raw": 0, "mapped_repaired": 0} for y in years
    }
    seen: set[Any] = set()
    for legs in events.values():
        d0 = min(leg[0] for leg in legs)
        if d0.year not in out:
            continue
        o = out[d0.year]
        o["raw_ids"] += 1
        sig = (
            d0,
            tuple(sorted((leg[1] or 0, leg[2] or 0, leg[3] or 0, leg[4] or "") for leg in legs)),
        )
        if sig in seen:
            continue
        seen.add(sig)
        o["dedup_deals"] += 1
        o["mapped_raw"] += deal_mapped(legs, d0.year, pmap, mlb, repair=False)
        o["mapped_repaired"] += deal_mapped(legs, d0.year, pmap, mlb)
    return out
