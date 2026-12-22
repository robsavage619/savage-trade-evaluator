"""Point-in-time contract-control classes for traded players (E, X, U).

Classes use only facts dated before the deal:

* E: a documented free-agent signing (``date_signed`` before the deal, stated length) whose
  last season is the deal season. An extension or option after the signing is invisible, so E
  is evidence, not proof.
* X: at most ``X_MAX_PRIOR`` earlier MLB seasons with a game. Service accrues at most 1.000 a
  season, so
  the player cannot reach six years by the end of the deal season. A season spent entirely on the
  injured list has no game and would be undercounted.
* U: neither, or signings on the latest date before the deal disagree on the last season
  (:func:`conflicting`), so no length is taken.

Eventual free agency never defines a class. ``declared_fa_after`` exists only for diagnostics
and is not called by the classifier.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any

import duckdb

X_MAX_PRIOR = 4
Signings = dict[int, list[tuple[date, int]]]


def last_season(date_signed: date, years: int) -> int:
    """Final season of a free-agent contract; a September-or-later signing starts next season."""
    first = date_signed.year + 1 if date_signed.month >= 9 else date_signed.year
    return first + years - 1


def _last_ends(player_id: int, deal_date: date, signings: Signings) -> set[int]:
    """Last contract seasons given by the signings on the latest date before the deal."""
    before = [s for s in signings.get(player_id, ()) if s[0] < deal_date]
    newest = max((day for day, _ in before), default=None)
    return {last for day, last in before if day == newest}


def conflicting(player_id: int, deal_date: date, signings: Signings) -> bool:
    """The latest signings before the deal share a date and disagree on the last season."""
    return len(_last_ends(player_id, deal_date, signings)) > 1


def classify(
    player_id: int,
    deal_date: date,
    seasons: dict[int, set[int]],
    signings: Signings,
    x_max_prior: int = X_MAX_PRIOR,
) -> str:
    """E, X or U for one traded player on ``deal_date``."""
    prior = sum(1 for y in seasons.get(player_id, ()) if y < deal_date.year)
    if prior <= x_max_prior:
        return "X"
    return "E" if _last_ends(player_id, deal_date, signings) == {deal_date.year} else "U"


def load_seasons(conn: duckdb.DuckDBPyConnection) -> dict[int, set[int]]:
    """MLB seasons with at least one game, per MLBAM id."""
    out: dict[int, set[int]] = defaultdict(set)
    for pid, y in conn.execute(
        "SELECT mlb_id, year_id FROM bwar_batting WHERE g > 0 "
        "UNION SELECT mlb_id, year_id FROM bwar_pitching WHERE g > 0"
    ).fetchall():
        out[pid].add(y)
    return out


def load_signings(conn: duckdb.DuckDBPyConnection) -> Signings:
    """Dated major-league free-agent signings with a known length."""
    out: Signings = defaultdict(list)
    for pid, ds, n, notes in conn.execute(
        """SELECT mlb_player_id, date_signed, contract_years, notes FROM mlb_free_agents
           WHERE kind = 'free_agency' AND NOT is_minor_league AND date_signed IS NOT NULL"""
    ).fetchall():
        if n is None and notes and notes.lower().startswith("qualifying offer accepted"):
            n = 1
        if n:
            out[pid].append((ds, last_season(ds, n)))
    return out


def declared_fa_after(conn: duckdb.DuckDBPyConnection, player_id: int, deal_date: date) -> bool:
    """DIAGNOSTIC ONLY: the player declared free agency after the deal in the same season."""
    row = conn.execute(
        """SELECT COUNT(*) FROM mlb_free_agents WHERE kind = 'free_agency' AND NOT is_minor_league
           AND mlb_player_id = ? AND season = ? AND date_declared >= ?""",
        [player_id, deal_date.year, deal_date],
    ).fetchone()
    return bool(row and row[0])


def cohort_by_year(
    conn: duckdb.DuckDBPyConnection, years: range, months: tuple[int, ...] = (7,)
) -> dict[int, dict[str, Any]]:
    """Per-year denominators and E/X/U counts for deduplicated MLB-to-MLB legs in ``months``.

    ``conflicts`` counts legs whose player has disagreeing contract records, whatever his class.
    """
    mlb = {r[0] for r in conn.execute("SELECT mlb_team_id FROM teams").fetchall()}
    seasons, signings = load_seasons(conn), load_signings(conn)
    events: dict[int, list[tuple[Any, ...]]] = defaultdict(list)
    for tid, d, f, t, pid, pn in conn.execute(
        """SELECT transaction_id, date, from_team_id, to_team_id, player_id, player_name
           FROM transactions WHERE type_code = 'TR'"""
    ).fetchall():
        events[tid].append((d, f, t, pid, pn))
    out = {
        y: {
            "raw_ids": 0,
            "dedup_deals": 0,
            "window_deals": 0,
            "window_mlb_deals": 0,
            "legs": 0,
            "E": 0,
            "X": 0,
            "U": 0,
            "conflicts": 0,
        }
        for y in years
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
        if d0.month not in months:
            continue
        o["window_deals"] += 1
        pairs = [leg for leg in legs if leg[1] in mlb and leg[2] in mlb]
        o["window_mlb_deals"] += bool(pairs)
        for d, _f, _t, pid, _pn in pairs:
            if (pid or 0) > 0:
                o["legs"] += 1
                o[classify(pid, d, seasons, signings)] += 1
                o["conflicts"] += conflicting(pid, d, signings)
    return out
