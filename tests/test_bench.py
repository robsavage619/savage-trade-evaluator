"""Org-change benches: how a move is defined, on a hand-built miniature database."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable

import duckdb
import pandas as pd
import pytest

from savage_trade_evaluator.modeling.bench import build_midseason_bench, build_offseason_bench

SDP, NYY, ELP = 135, 147, 4904  # ELP: an SDP affiliate (El Paso)


@pytest.fixture
def conn() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect()
    c.execute(
        "CREATE TABLE teams (mlb_team_id INT, mlb_abbrev VARCHAR, bref_code VARCHAR, name VARCHAR)"
    )
    c.execute(
        "INSERT INTO teams VALUES (135, 'SD', 'SDP', 'San Diego Padres'), "
        "(147, 'NYY', 'NYY', 'New York Yankees')"
    )
    c.execute(
        "CREATE TABLE chadwick_register AS SELECT * FROM (VALUES (1, 1995), (2, 1995), "
        "(3, 1995), (4, 1995), (5, 1995), (6, 1995), (7, 1995)) t(mlb_player_id, birth_year)"
    )
    # Everyone played for SDP in 2023; only player 2 and the stayer play in 2024.
    c.execute(
        "CREATE VIEW bwar_player_seasons AS SELECT * FROM (VALUES "
        "('B', 1, 2023, 'SDP', 1, 2.0), ('B', 2, 2023, 'SDP', 1, 1.0), "
        "('P', 3, 2023, 'SDP', 1, 0.5), ('B', 4, 2023, 'SDP', 1, 0.3), "
        "('B', 5, 2023, 'SDP', 1, 1.5), ('B', 2, 2024, 'NYY', 1, 0.7), "
        "('B', 5, 2024, 'SDP', 1, 1.2), "
        # Player 6: started 2023 with SDP, traded to NYY at the deadline.
        "('B', 6, 2023, 'SDP', 1, 1.0), ('B', 6, 2023, 'NYY', 2, 0.4), "
        "('B', 6, 2024, 'NYY', 1, 0.9), "
        # Player 7: a 2023 trade side, so his 2024 is sealed.
        "('B', 7, 2023, 'SDP', 1, 2.5), ('B', 7, 2024, 'SDP', 1, 2.0)"
        ") t(role, mlb_id, year_id, team_id, stint_id, war)"
    )
    c.execute(
        "CREATE TABLE transactions (transaction_id INT, leg_index INT, date DATE, "
        "type_code VARCHAR, from_team_id INT, to_team_id INT, player_id INT, description VARCHAR)"
    )
    rows = [
        # Player 1: minor-league deal with an NYY affiliate, never plays in 2024.
        (1, 0, dt.date(2023, 12, 5), "SFA", None, 9001, 1, "Scranton signed free agent 1."),
        # The option that ties affiliate 9001 to NYY for 2024.
        (2, 0, dt.date(2024, 5, 1), "OPT", NYY, 9001, 99, "NYY optioned 99."),
        (3, 0, dt.date(2023, 5, 1), "OPT", NYY, 9001, 99, "NYY optioned 99."),
        # Player 2: traded to NYY.
        (4, 0, dt.date(2024, 1, 10), "TR", SDP, NYY, 2, "San Diego Padres traded 2."),
        # Player 3: released, signs nowhere.
        (5, 0, dt.date(2023, 11, 1), "REL", SDP, None, 3, "San Diego Padres released 3."),
        # Player 4: winter-league trade only, which is not an org change.
        (6, 0, dt.date(2023, 12, 1), "TR", 700, 701, 4, "Tigres de Aragua traded 4."),
        # Player 5: re-signs with SDP (through its affiliate), still a stayer.
        (7, 0, dt.date(2023, 11, 20), "SFA", None, ELP, 5, "El Paso signed free agent 5."),
        (8, 0, dt.date(2023, 6, 1), "OPT", SDP, ELP, 98, "SDP optioned 98."),
        # Player 6: deadline trade.
        (9, 0, dt.date(2023, 7, 31), "TR", SDP, NYY, 6, "San Diego Padres traded 6."),
    ]
    c.executemany("INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    # Only player 7 is a trade side here, so players 2 and 6 still test move rules.
    c.execute(
        "CREATE VIEW trade_player_unified AS SELECT * FROM (VALUES (7, 2023)) "
        "t(mlb_player_id, trade_season)"
    )
    return c


def _status(
    conn: duckdb.DuckDBPyConnection, build: Callable[..., pd.DataFrame] = build_offseason_bench
) -> dict[int, tuple[str, object, float]]:
    df = build(conn, first=2024, last=2024)
    return {
        int(r["mlb_id"]): (r["status"], r["new_club"], float(r["war"]))
        for r in df.to_dict("records")
    }


def test_move_definitions(conn: duckdb.DuckDBPyConnection) -> None:
    got = _status(conn)
    assert got[1] == ("mover", "NYY", 0.0)  # affiliate deal resolved, 0 WAR kept
    assert got[2] == ("mover", "NYY", 0.7)
    assert got[3][0] == "left"
    assert got[4][0] == "stayer"  # winter-league trade ignored
    assert got[5][0] == "stayer"  # re-signed through own affiliate
    assert got[6][0] == "stayer"  # ended 2023 with NYY and stayed there


def test_midseason_window_measures_from_the_opening_club(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    got = _status(conn, build_midseason_bench)
    assert got[6] == ("mover", "NYY", 0.9)
    assert got[2][0] == "stayer"  # his January trade is outside the mid-season window


def test_sealed_seasons_are_refused(conn: duckdb.DuckDBPyConnection) -> None:
    with pytest.raises(ValueError, match="sealed"):
        build_offseason_bench(conn, first=2024, last=2026)


def test_players_in_sealed_trade_cohorts_are_left_out(conn: duckdb.DuckDBPyConnection) -> None:
    assert 7 not in _status(conn)
    assert 7 not in _status(conn, build_midseason_bench)
