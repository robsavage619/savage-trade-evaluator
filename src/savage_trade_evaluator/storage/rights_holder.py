"""Which MLB club held a player's rights just before a date, from the transaction feed.

The same type-code sets, state names and same-day rule as the Padres ``study/rights_holder``, read
from this store's ``transactions`` table. A club on either end of a leg may be an affiliate; it is
resolved to its parent for that season, and a club that cannot be resolved leaves the answer
unknown rather than naming the affiliate.

Rights move on the feed's ``date``. Its ``effective_date`` is often the player's next reporting
day: a July trade can carry the following March, and until then would leave him with the club that
sold him.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Literal, NamedTuple

import duckdb

from savage_trade_evaluator.storage.affiliate_parent import ParentMap, club_of, learn_parent_map

# Types that say who holds the player. Options, assignments, outrights, designations and loans
# move no rights, so they never name a second holder.
HELD = frozenset(
    ["TR", "CLW", "SFA", "SGN", "SE", "CU", "R5", "R5M", "PUR", "CP", "ACQ", "OBT", "RTN", "DR"]
)
RELEASED = frozenset({"REL", "DFA", "DEC"})  # DFA is "declared free agency", not designation
RETIRED = "RET"  # a club may keep a retired player's rights; the feed does not say

# Before this the feed holds trades and almost no signings or releases (2 to 4 a week league-wide,
# against about 170 after), so an older leg cannot say the player was still there later.
WHOLE_FROM = date(2009, 5, 1)

# "inferred" is not a record: see last_season_club. holders() never returns it.
State = Literal["held", "unsigned", "disputed", "unknown", "inferred"]
Basis = Literal["dated", "known"]


class Holder(NamedTuple):
    """A player's rights state and the leg that says so."""

    state: State
    team_id: int | None
    date: date | None
    evidence: str


PLACEHOLDER = Holder("unknown", None, None, "id 0 is cash or a player to be named, not a person")
NO_EVIDENCE = Holder("unknown", None, None, "no rights transaction before the date")


def holders(
    conn: duckdb.DuckDBPyConnection,
    player_ids: Iterable[int],
    as_of: date,
    *,
    basis: Basis = "dated",
    parent_map: ParentMap | None = None,
) -> dict[int, Holder]:
    """The rights holder of each player from legs dated strictly before ``as_of``.

    Strictly before, so a trade dated ``as_of`` never answers who held the player going into it.

    Args:
        conn: Trade Lab database connection.
        player_ids: MLB player ids to answer for.
        as_of: The day of the decision.
        basis: ``dated`` uses deal dates in the feed's present wording. ``known`` also needs
            the row to have been stored before ``as_of``; a reload restamps rows, so before the
            newest load it can only under-report.
        parent_map: From ``learn_parent_map``, to share one map across many calls.

    Returns:
        One ``Holder`` for every id asked about; ``NO_EVIDENCE`` where the feed says nothing and
        ``PLACEHOLDER`` for id 0, under which the feed files cash and players to be named later.

    Raises:
        ValueError: If ``basis`` is not one of the two.
    """
    if basis not in ("dated", "known"):
        raise ValueError(f"basis must be 'dated' or 'known', got {basis!r}")
    ids = sorted(set(player_ids))
    if not ids:
        return {}
    pmap = learn_parent_map(conn) if parent_map is None else parent_map
    clubs = {r[0] for r in conn.execute("SELECT mlb_team_id FROM teams").fetchall()}
    seen = "AND ingested_at < $as_of" if basis == "known" else ""
    rows = conn.execute(
        f"""
        SELECT player_id, date AS day, type_code,
            from_team_id, to_team_id, transaction_id
        FROM transactions
        WHERE player_id IN (SELECT unnest($ids)) AND type_code IN (SELECT unnest($codes))
            AND date < $as_of {seen}
        ORDER BY player_id, day, transaction_id, leg_index
        """,
        {"ids": ids, "codes": sorted(HELD | RELEASED | {RETIRED}), "as_of": as_of},
    ).fetchall()
    legs: dict[int, list[tuple[date, str, int | None, int | None, int]]] = {}
    for pid, *leg in rows:
        legs.setdefault(pid, []).append((leg[0], leg[1], leg[2], leg[3], leg[4]))

    def newest(mine: list[tuple[date, str, int | None, int | None, int]]) -> Holder:
        last = mine[-1][0]
        if last < WHOLE_FROM:
            why = f"transaction {mine[-1][4]} predates the feed's signings and releases"
            return Holder("unknown", None, last, why)
        same_day = [x for x in mine if x[0] == last]
        ends: list[tuple[State, int | None]] = []
        for _, code, _, to, _ in same_day:
            if code == RETIRED:
                ends.append(("unknown", None))
            elif code in RELEASED:
                ends.append(("unsigned", None))
            else:
                club = club_of(pmap, clubs, last.year, to)
                ends.append(("held" if club else "unknown", club))
        # Several moves on one day are a chain when each starts where the one before ended.
        chained = all(
            club_of(pmap, clubs, last.year, leg[2]) == end[1]
            for leg, end in zip(same_day[1:], ends[:-1], strict=True)
        )
        state, team = ends[-1]
        if len(set(ends)) > 1 and not chained:
            state, team = "disputed", None
        return Holder(state, team, last, f"transaction {mine[-1][4]}")

    out = {pid: newest(legs[pid]) if pid in legs else NO_EVIDENCE for pid in ids}
    return out | {pid: PLACEHOLDER for pid in ids if pid <= 0}


def last_season_club(
    conn: duckdb.DuckDBPyConnection,
    answers: dict[int, Holder],
    as_of: date,
) -> dict[int, Holder]:
    """For players the feed says nothing about, the club they last played for the season before.

    This is weaker than a record. Over 2010 to 2013, where such a player was still with any club it
    was this one 6,144 times in 6,156, but 842 more times he was already unsigned and the feed had
    no release. So it can say a named seller is the wrong club. It cannot say he was under contract.

    Args:
        conn: Trade Lab database connection.
        answers: What :func:`holders` returned for the same ``as_of``.
        as_of: The day of the decision.

    Returns:
        ``answers`` with some unknowns replaced by state ``inferred``. An unknown that rests on a
        feed row from after that season stays unknown, because the row is newer.
    """
    prior = as_of.year - 1
    ids = [
        pid
        for pid, a in answers.items()
        if a == NO_EVIDENCE or (a.state == "unknown" and a.date and a.date < WHOLE_FROM)
        if a.date is None or a.date.year <= prior
    ]
    rows = conn.execute(
        """
        SELECT s.mlb_id, coalesce(t.mlb_team_id, a.mlb_team_id)
        FROM bwar_player_seasons s
        LEFT JOIN teams t ON t.bref_code = s.team_id
        LEFT JOIN team_aliases a ON a.bref_code = s.team_id
        WHERE s.year_id = ? AND s.mlb_id IN (SELECT unnest(?::INTEGER[]))
        QUALIFY row_number() OVER (PARTITION BY s.mlb_id ORDER BY s.stint_id DESC) = 1
        """,
        [prior, ids],
    ).fetchall()
    why = f"last played for this club in {prior}; no feed row says he was still under contract"
    return answers | {
        pid: Holder("inferred", team, None, why) for pid, team in rows if team is not None
    }
