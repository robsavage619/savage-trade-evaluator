"""Farm-club trades and old club codes reach the right club (A2-06, A2-11)."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from savage_trade_evaluator.modeling import features, ti_labels
from savage_trade_evaluator.storage import (
    affiliate_parent,
    db,
    outcome_views,
    schemas,
    teams,
    trade_views,
)

SDP, NYY, MIA, OAK = 135, 147, 146, 133
PORTLAND, PAWTUCKET, TABASCO = 400, 533, 9001


@pytest.fixture
def conn(tmp_path: Path) -> duckdb.DuckDBPyConnection:
    padres = tmp_path / "padres.db"
    with duckdb.connect(str(padres)) as src:
        src.execute(
            "CREATE TABLE milb_clubs AS SELECT * FROM (VALUES (2010, 400, 135, TRUE), "
            "(2010, 533, 147, TRUE), (2010, 9001, NULL, FALSE)) "
            "v(season, team_id, parent_org_id, affiliated)"
        )
    c = duckdb.connect()
    schemas.initialize(c)
    teams.initialize(c)
    trade_views.create_all(c)
    legs = [
        (1, 0, "2010-07-30", SDP, MIA, 11),
        (2, 0, "2010-07-30", PORTLAND, PAWTUCKET, 22),  # farm clubs on both ends
        (3, 0, "2010-07-31", SDP, NYY, 22),  # the same move again, filed for the parents
        (4, 0, "2010-08-01", SDP, TABASCO, 33),
        (5, 0, "2010-08-01", SDP, OAK, 0),  # cash
        (6, 0, "2010-08-20", SDP, OAK, 44),
    ]
    for tid, leg, day, frm, to, pid in legs:
        move(c, tid, leg, day, "TR", frm, to, pid)
    bwar = [(11, 2010, "FLA", 2.0), (11, 2012, "MIA", 1.0), (44, 2025, "ATH", 3.0)]
    c.executemany(
        "INSERT INTO bwar_batting (mlb_id, bref_id, name_common, year_id, team_id, war, stint_id, "
        "g, is_pitcher, source) VALUES (?, 'x', 'x', ?, ?, ?, 1, 50, FALSE, 'x')",
        bwar,
    )
    affiliate_parent.import_official(c, padres)
    outcome_views.create_all(c)
    return c


def move(
    c: duckdb.DuckDBPyConnection,
    tid: int,
    leg: int,
    day: str,
    code: str,
    frm: int | None,
    to: int | None,
    pid: int,
) -> None:
    c.execute(
        "INSERT INTO transactions (transaction_id, leg_index, date, type_code, from_team_id, "
        "to_team_id, player_id, season, source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 2010, 'mlb-stats-api')",
        [tid, leg, day, code, frm, to, pid],
    )


def test_each_move_is_one_trade_leg_between_organizations(conn: duckdb.DuckDBPyConnection) -> None:
    got = conn.execute(
        "SELECT trade_event_id, from_team_bref, to_team_bref, receiver_basis "
        "FROM trade_player_unified ORDER BY 1"
    ).fetchall()
    assert got == [
        (1, "SDP", "MIA", "mlb"),
        (3, "SDP", "NYY", "mlb"),
        (4, "SDP", None, "not an MLB organization"),
        (6, "SDP", "OAK", "mlb"),
    ]
    dropped = conn.execute(
        "SELECT trade_event_id, excluded FROM trade_player_legs WHERE excluded IS NOT NULL "
        "ORDER BY 1"
    ).fetchall()
    assert dropped == [(2, "second row for the same move"), (5, "cash or a player to be named")]


def test_a_farm_club_trade_reaches_the_parent_when_filed_once(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    conn.execute("DELETE FROM transactions WHERE transaction_id = 3")
    assert conn.execute(
        "SELECT to_team_bref, receiver_basis FROM trade_player_unified WHERE mlb_player_id = 22"
    ).fetchall() == [("NYY", "affiliate")]


def test_old_and_new_club_codes_are_one_franchise(conn: duckdb.DuckDBPyConnection) -> None:
    assert conn.execute(
        "SELECT mlb_id, year_id, team_id, team_code FROM bwar_player_seasons ORDER BY 1, 2"
    ).fetchall() == [
        (11, 2010, "MIA", "FLA"),
        (11, 2012, "MIA", "MIA"),
        (44, 2025, "OAK", "ATH"),
    ]


def test_a_release_from_the_farm_club_ends_the_parents_rights(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    move(conn, 9, 0, "2010-09-15", "REL", None, PAWTUCKET, 22)
    legs = ti_labels.build_legs(conn).set_index("mlb_player_id")
    assert str(legs.loc[22, "exit_date"])[:10] == "2010-09-15"


def test_without_the_official_list_an_unknown_parent_says_so(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    conn.execute("DELETE FROM affiliate_parents")
    conn.execute("DELETE FROM transactions WHERE transaction_id = 3")
    assert conn.execute(
        "SELECT to_team_bref, receiver_basis FROM trade_player_unified WHERE mlb_player_id = 22"
    ).fetchall() == [(None, "parent unknown")]


def test_a_club_keeps_its_features_through_a_change_of_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """bWAR prints the Marlins as FLA through 2011 and the Athletics as ATH from 2025."""
    monkeypatch.setattr(db, "DUCKDB_PATH", tmp_path / "f.db")
    with db.connect() as c:
        schemas.initialize(c)
        teams.initialize(c)
        trade_views.create_all(c)
        outcome_views.create_all(c)
        rows = [("FLA", 2010, 5.0), ("FLA", 2011, 7.0), ("MIA", 2012, 3.0)]
        rows += [("OAK", 2024, 4.0), ("ATH", 2025, 6.0), ("ATH", 2026, 8.0)]
        for table in ("bwar_batting", "bwar_pitching"):
            c.executemany(
                f"INSERT INTO {table} (bref_id, mlb_id, team_id, year_id, stint_id, war, source) "
                "VALUES ('a', 1, ?, ?, 1, ?, 't')",
                rows,
            )
    features.compute_all()
    with db.connect(read_only=True) as c:
        got = c.execute(
            "SELECT bref_code, season, org_dev_fit_hitting FROM team_season_features ORDER BY 1, 2"
        ).fetchall()
    assert [(b, s, None if w != w else w) for b, s, w in got] == [
        ("MIA", 2010, None), ("MIA", 2011, 5.0), ("MIA", 2012, 7.0),
        ("OAK", 2024, None), ("OAK", 2025, 4.0), ("OAK", 2026, 6.0),
    ]  # fmt: skip
