"""Which MLB club owned a minor-league club in a season.

The trade feed files many legs under the affiliate's own team id and never names its parent. Two
sources answer that. The official list (``parentOrgId`` from the MLB teams endpoint) is copied from
the Padres store by :func:`import_official`; for a season it covers it is the whole answer, so a
team missing from it belonged to no MLB club. Other seasons are learned from this store: the 40-man
club of players with a minor-league line for the affiliate. The learned map finds about a third of
affiliates and was right for all 300 it named in 2010 to 2013.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import Any

import duckdb

logger = logging.getLogger(__name__)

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
    """(season, affiliate id) to parent club id: the official list, else a lopsided vote."""
    official = _official(conn)
    listed = {season for season, _ in official}
    votes: dict[tuple[int, int], Counter[int]] = defaultdict(Counter)
    for season, aff, parent, n in conn.execute(_VOTES_SQL).fetchall():
        votes[(season, aff)][parent] += n
    out: ParentMap = {}
    for key, cnt in votes.items():
        parent, top = cnt.most_common(1)[0]
        total = sum(cnt.values())
        if total >= min_players and top / total >= min_share:
            out[key] = parent
    return {k: v for k, v in out.items() if k[0] not in listed} | official


def _official(conn: duckdb.DuckDBPyConnection) -> ParentMap:
    if not conn.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'affiliate_parents'"
    ).fetchone():
        return {}
    rows = conn.execute(
        "SELECT season, team_id, parent_id FROM affiliate_parents WHERE basis = 'official'"
    ).fetchall()
    return {(season, team): parent for season, team, parent in rows}


def import_official(conn: duckdb.DuckDBPyConnection, padres_db: Path) -> int:
    """Copy the official affiliate list from a Padres store's ``milb_clubs``, then :func:`store`.

    Args:
        conn: Writable Trade Lab connection.
        padres_db: Padres DuckDB file, attached read-only.

    Returns:
        Affiliate-seasons copied.
    """
    with duckdb.connect(str(padres_db), read_only=True) as src:
        rows = src.execute(
            "SELECT season, team_id, parent_org_id, 'official' FROM milb_clubs "
            "WHERE affiliated AND parent_org_id IS NOT NULL"
        ).fetchall()
    if not rows:
        raise ValueError(f"{padres_db} holds no affiliated clubs")
    conn.execute("DELETE FROM affiliate_parents")
    conn.executemany("INSERT INTO affiliate_parents VALUES (?, ?, ?, ?)", rows)
    store(conn)
    return len(rows)


def store(conn: duckdb.DuckDBPyConnection) -> None:
    """Refresh ``affiliate_parents`` for the seasons the official list does not cover."""
    official = _official(conn)
    listed = {season for season, _ in official}
    pmap = learn_parent_map(conn)
    mlb = {r[0] for r in conn.execute("SELECT mlb_team_id FROM teams").fetchall()}
    seen = conn.execute(
        "SELECT DISTINCT season, unnest([from_team_id, to_team_id]) FROM transactions"
    ).fetchall()
    rows = []
    for season, team in seen:
        if team is None or team in mlb or season in listed:
            continue
        parent = club_of(pmap, mlb, season, team)
        if parent is not None:
            basis = "40-man vote" if (season, team) in pmap else "adjacent season"
            rows.append((season, team, parent, basis))
    conn.execute("DELETE FROM affiliate_parents WHERE basis <> 'official'")
    if rows:
        conn.executemany("INSERT INTO affiliate_parents VALUES (?, ?, ?, ?)", rows)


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


if __name__ == "__main__":
    import sys

    from savage_trade_evaluator.storage import db

    logging.basicConfig(level=logging.INFO)
    if len(sys.argv) != 2:
        raise SystemExit(
            "usage: python -m savage_trade_evaluator.storage.affiliate_parent PADRES.db"
        )
    with db.connect() as trade_conn:
        logger.info("%d affiliate-seasons copied", import_official(trade_conn, Path(sys.argv[1])))
