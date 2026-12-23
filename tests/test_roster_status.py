"""Dated roster status from synthetic feed lines and appearances."""

from __future__ import annotations

from datetime import date

import duckdb
import pandas as pd
import pytest

from savage_trade_evaluator.storage import trade_views
from savage_trade_evaluator.storage.schemas import DDL_STATEMENTS

CLUB, AFFILIATE = 147, 531


def _conn(
    lines: list[tuple[str, int, str]], games: list[tuple[int, str]] | None = None
) -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(":memory:")
    conn.execute(next(s for s in DDL_STATEMENTS if "EXISTS transactions" in s))
    for i, (day, pid, text) in enumerate(lines):
        code = "OPT" if "optioned" in text else "ASG" if "rehab assignment" in text else "SC"
        club = AFFILIATE if text.startswith("Affiliate") else CLUB
        conn.execute(
            "INSERT INTO transactions (transaction_id, leg_index, date, type_code, type_desc, "
            "description, to_team_id, player_id, player_name, season, source) "
            "VALUES (?, 0, ?, ?, ?, ?, ?, ?, 'P', ?, 't')",
            [i, day, code, "Status Change" if code == "SC" else code, text, club, pid, day[:4]],
        )
    if games is not None:
        conn.execute("CREATE TABLE retrosheet_game_appearances (game_id TEXT, pitcher_id TEXT)")
        conn.execute("CREATE TABLE chadwick_register (retro_id TEXT, mlb_player_id INTEGER)")
        conn.executemany(
            "INSERT INTO retrosheet_game_appearances VALUES (?, ?)",
            [(f"NYA{d.replace('-', '')}0", f"r{p}") for p, d in games],
        )
        conn.executemany(
            "INSERT INTO chadwick_register VALUES (?, ?)", [(f"r{p}", p) for p, _ in games]
        )
    trade_views.create_all(conn)
    return conn


ON = "Club placed LHP A on the 10-day disabled list. Knee."
OFF = "Club activated LHP A from the 10-day disabled list."
MISSED = [
    ("2017-06-15", 1, ON),  # his activation never reached the feed
    ("2018-04-07", 1, ON),
    ("2018-04-19", 1, OFF),
    ("2018-08-13", 1, ON),
    ("2018-08-24", 1, OFF),
]


def test_one_missing_activation_does_not_shift_later_stints() -> None:
    rows = _conn(MISSED).execute("SELECT placement_date, activation_date FROM il_stints ORDER BY 1")
    assert rows.fetchall() == [
        (date(2017, 6, 15), None),
        (date(2018, 4, 7), date(2018, 4, 19)),
        (date(2018, 8, 13), date(2018, 8, 24)),
    ]


def test_list_length_is_the_last_one_named_and_empty_when_none_is() -> None:
    lines = [
        ("2018-04-07", 1, ON),
        (
            "2018-04-07",
            2,
            "Club transferred B from the 10-day injured list to the 60-day injured list.",
        ),
        ("2018-04-07", 3, "Club placed C on the injured list."),
    ]
    rows = _conn(lines).execute("SELECT player_id, list_type_days FROM il_stints ORDER BY 1")
    assert rows.fetchall() == [(1, 10), (2, 60), (3, None)]


def _state(conn: duckdb.DuckDBPyConnection, as_of: str, pid: int = 1) -> str:
    from savage_trade_evaluator.storage.roster_status import roster_status

    return roster_status(conn, [pid], as_of)[pid].state


@pytest.mark.parametrize(
    ("lines", "as_of", "state"),
    [
        (MISSED, "2018-07-26", "available"),
        (MISSED, "2018-04-10", "injured"),
        (MISSED, "2018-08-13", "available"),  # announced that day: not known that morning
        (MISSED, "2018-08-24", "injured"),
        (MISSED, "2019-04-10", "available"),  # a season-ending stint ends with the season
        ([("2018-05-01", 1, ON), ("2018-05-20", 1, "A roster status changed by Club.")],
         "2018-06-01", "unknown"),
        ([("2018-05-01", 1, ON), ("2018-05-20", 1, "Affiliate activated LHP A.")],
         "2018-06-01", "injured"),
        ([("2018-05-01", 1, ON), ("2018-05-20", 1, "Club optioned LHP A to Affiliate.")],
         "2018-06-01", "available"),
        ([("2018-05-01", 1, "Club transferred LHP A from the 10-day disabled list to the 60-day "
                            "disabled list.")], "2018-08-01", "injured"),
        ([("2018-05-01", 1, "Club sent LHP A on a rehab assignment to Affiliate.")],
         "2018-05-04", "injured"),
        ([("2018-05-01", 1, "Club placed LHP A on the restricted list.")],
         "2018-07-01", "other_list"),
        ([("2018-05-01", 1, "Club placed LHP A on the paternity list.")],
         "2018-05-03", "other_list"),
        ([("2018-05-01", 1, "Club placed LHP A on the paternity list.")],
         "2018-05-20", "available"),
        # same day: the feed's own order decides
        ([("2018-05-01", 1, ON), ("2018-05-20", 1, OFF), ("2018-05-20", 1, ON)],
         "2018-05-21", "injured"),
    ],
)  # fmt: skip
def test_status_on_a_morning(lines: list, as_of: str, state: str) -> None:
    assert _state(_conn(lines), as_of) == state


def test_an_appearance_corrects_a_stint_only_from_the_next_morning() -> None:
    conn = _conn([("2018-05-01", 1, ON)], games=[(1, "2018-05-01"), (1, "2018-06-10")])
    assert _state(conn, "2018-05-05") == "injured"  # pitched, then placed the same day
    assert _state(conn, "2018-06-10") == "injured"  # the game had not been played yet
    assert _state(conn, "2018-06-11") == "available"


def test_status_frame_keeps_every_ask_once() -> None:
    from savage_trade_evaluator.storage.roster_status import status_frame

    asks = pd.DataFrame({"player_id": [1, 1, 9], "as_of": ["2018-04-10"] * 3})
    out = status_frame(_conn(MISSED), asks).set_index("player_id")["state"]
    assert out.to_dict() == {1: "injured", 9: "available"}
