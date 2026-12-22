"""Dated roster status (injured, other list, available, unknown) rebuilt from the event stream.

Each player-season is a sequence of dated events, and the newest event before a cutoff sets the
status. Nothing is paired by position, so one missing activation cannot shift every later stint.

What an event says:

* a placement on, or transfer between, injured lists, or a rehab assignment: ``injured``
* a placement on a restricted, bereavement, paternity or military list: ``other_list``
* an activation or reinstatement, an option, a recall, a contract selection, or an MLB
  pitching appearance after the placement day: ``available``
* an MLB club's "roster status changed" line: ``unknown``. The feed drops the text of some
  placements and some activations to this wording, so it can mean either.

An affiliate's unnamed "activated X." does not end a list the MLB club put him on. Status resets
each season and injured lists empty after the World Series. A player with no event is available:
no evidence puts him on a list. Every row carries its own date, so a status as of a morning reads
only events dated before it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, cast

import pandas as pd

if TYPE_CHECKING:
    import duckdb

LEAVE_MAX_DAYS = 7  # paternity (3) and bereavement (7) lists end by rule
WINTER_RESET = "11-15"  # injured lists do not exist from five days after the World Series

_APPEARANCES = """
    UNION ALL
    SELECT r.mlb_player_id, CAST(strptime(substr(a.game_id, 4, 8), '%Y%m%d') AS DATE), -1,
           'available', NULL, NULL, TRUE, FALSE, 'pitched in a game', 'appearance'
    FROM retrosheet_game_appearances a
    JOIN chadwick_register r ON r.retro_id = a.pitcher_id
    WHERE r.mlb_player_id {only}
"""


def _events_cte(*, appearances: bool, asked: str | None = None) -> str:
    """CTEs ending in ``roster_events``: one row per status-setting event, with the next one.

    ``asked`` names a relation whose ``player_id`` values limit the scan.
    """
    only = f"IN (SELECT player_id FROM {asked})" if asked else "IS NOT NULL"
    return f"""
    lines AS (
        SELECT player_id, date, transaction_id, type_code,
               lower(coalesce(description, '')) AS d,
               coalesce(from_team_id BETWEEN 108 AND 158, FALSE)
                 OR coalesce(to_team_id BETWEEN 108 AND 158, FALSE) AS big
        FROM transactions
        WHERE player_id {only} AND date IS NOT NULL
          AND type_code IN ('SC', 'ASG', 'OPT', 'CU', 'SE')
    ), typed AS (
        SELECT *,
            regexp_matches(d, '(injured|disabled) list') AS il,
            regexp_extract(d, '(restricted|bereavement|paternity|military leave) list', 1) AS other
        FROM lines
        WHERE type_code <> 'ASG' OR d LIKE '%rehab assignment%'
    ), raw_events AS (
        SELECT player_id, date, transaction_id AS seq,
            CASE
                WHEN type_code IN ('OPT', 'CU', 'SE') THEN 'available'
                WHEN d LIKE '%rehab assignment%' THEN 'injured'
                WHEN regexp_matches(d, 'activated|reinstated')
                     AND (il OR other <> '' OR d NOT LIKE '% list%') THEN 'available'
                WHEN il AND regexp_matches(d, 'placed|transferred') THEN 'injured'
                WHEN other <> '' AND d LIKE '%placed%' THEN 'other_list'
                WHEN big AND d LIKE '%roster status changed%' THEN 'unknown'
            END AS state,
            CASE WHEN il OR d LIKE '%rehab assignment%' THEN 'injured'
                 WHEN other <> '' THEN other END AS list_kind,
            TRY_CAST(regexp_extract(d, '(\\d+)[- ]day[a-z ]*(?:injured|disabled) list'
                                       '(?!.*(?:injured|disabled) list)', 1) AS INTEGER) AS days,
            big, NOT il AND other = '' AND type_code = 'SC'
                 AND regexp_matches(d, 'activated|reinstated') AS unnamed,
            d AS evidence, 'transaction' AS source
        FROM typed
        {_APPEARANCES.format(only=only) if appearances else ""}
    ), leveled AS (
        SELECT *, last_value(CASE WHEN state = 'injured' THEN big END IGNORE NULLS)
                      OVER w AS big_list
        FROM raw_events WHERE state IS NOT NULL
        WINDOW w AS (PARTITION BY player_id, year(date) ORDER BY date, seq)
    ), kept AS (
        SELECT * FROM leveled WHERE NOT (unnamed AND NOT big AND coalesce(big_list, FALSE))
    ), roster_events AS (
        SELECT player_id, date, seq, state, list_kind, days, evidence, source,
            lead(date) OVER w AS next_date,
            CASE WHEN list_kind IN ('paternity', 'bereavement') AND state = 'other_list'
                 THEN CAST(date + INTERVAL {LEAVE_MAX_DAYS + 1} DAY AS DATE)
                 WHEN date < make_date(CAST(year(date) AS INTEGER), 11, 15)
                 THEN make_date(CAST(year(date) AS INTEGER), 11, 15)
                 ELSE make_date(CAST(year(date) AS INTEGER) + 1, 1, 1) END AS lapses
        FROM kept
        WINDOW w AS (PARTITION BY player_id, year(date) ORDER BY date, seq)
    )"""


def _has_appearances(conn: duckdb.DuckDBPyConnection) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) FROM information_schema.tables "
        "WHERE table_name IN ('retrosheet_game_appearances', 'chadwick_register')"
    ).fetchone()
    return bool(row and row[0] == 2)


@dataclass(frozen=True)
class RosterStatus:
    """One player's list status on a morning.

    Attributes:
        state: ``injured``, ``other_list``, ``available`` or ``unknown``.
        list_kind: The list, when he is on one.
        since: Date of the event that set the state (None when there is no event).
        evidence: The event's text.
    """

    state: str
    list_kind: str | None = None
    since: date | None = None
    evidence: str | None = None


def status_frame(conn: duckdb.DuckDBPyConnection, asks: pd.DataFrame) -> pd.DataFrame:
    """Status for many (player_id, as_of) rows, as of the morning: events dated before ``as_of``.

    Args:
        conn: Open DuckDB connection.
        asks: Columns ``player_id`` and ``as_of``.

    Returns:
        One row per distinct ask with ``state``, ``list_kind``, ``since`` and ``evidence``.
    """
    ask = asks[["player_id", "as_of"]].drop_duplicates()
    ask = ask.assign(as_of=pd.to_datetime(ask["as_of"]))
    conn.register("roster_asks_in", ask)
    try:
        return conn.execute(
            f"""WITH {_events_cte(appearances=_has_appearances(conn), asked="roster_asks_in")}
            SELECT q.player_id, q.as_of, coalesce(e.state, 'available') AS state,
                   CASE WHEN e.state IN ('injured', 'other_list') THEN e.list_kind END AS list_kind,
                   e.date AS since, e.evidence
            FROM roster_asks_in q
            LEFT JOIN roster_events e ON e.player_id = q.player_id
              AND year(e.date) = year(q.as_of) AND e.date < q.as_of
              AND (e.next_date IS NULL OR e.next_date >= q.as_of) AND e.lapses > q.as_of
            QUALIFY row_number() OVER (
                PARTITION BY q.player_id, q.as_of ORDER BY e.date DESC, e.seq DESC) = 1"""
        ).df()
    finally:
        conn.unregister("roster_asks_in")


def roster_status(
    conn: duckdb.DuckDBPyConnection, player_ids: list[int], as_of: str | date
) -> dict[int, RosterStatus]:
    """Status of each player on the morning of ``as_of``; every id asked for is returned."""
    if not player_ids:
        return {}
    df = status_frame(conn, pd.DataFrame({"player_id": player_ids, "as_of": str(as_of)}))
    return {
        int(r["player_id"]): RosterStatus(
            state=str(r["state"]),
            list_kind=None if pd.isna(r["list_kind"]) else str(r["list_kind"]),
            since=None
            if pd.isna(r["since"])
            else cast(pd.Timestamp, pd.Timestamp(r["since"])).date(),
            evidence=None if pd.isna(r["evidence"]) else str(r["evidence"]),
        )
        for r in df.to_dict("records")
    }


def il_stints_sql(conn: duckdb.DuckDBPyConnection) -> str:
    """The ``il_stints`` view: a stint runs from a placement to the first event that ends it."""
    return f"""
    CREATE OR REPLACE VIEW il_stints AS
    WITH {_events_cte(appearances=_has_appearances(conn))}, runs AS (
        SELECT *, lag(state) OVER w AS prev,
            min(CASE WHEN state <> 'injured' THEN date END) OVER (
                PARTITION BY player_id, year(date) ORDER BY date, seq
                ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING) AS ended
        FROM roster_events
        WINDOW w AS (PARTITION BY player_id, year(date) ORDER BY date, seq)
    )
    SELECT r.player_id, n.player_name, CAST(year(r.date) AS INTEGER) AS season,
           r.date AS placement_date, r.ended AS activation_date, r.days AS list_type_days,
           datediff('day', r.date, r.ended) AS days_on_il
    FROM runs r
    LEFT JOIN (SELECT player_id, any_value(player_name) AS player_name FROM transactions
               GROUP BY 1) n USING (player_id)
    WHERE r.state = 'injured' AND coalesce(r.prev, '') <> 'injured'
    """
