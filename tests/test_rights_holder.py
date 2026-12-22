"""Who held a player going into a deal, from legs in effect before it."""

from __future__ import annotations

from datetime import date

import duckdb
import pytest

from savage_trade_evaluator.storage.rights_holder import (
    NO_EVIDENCE,
    PLACEHOLDER,
    holders,
    last_season_club,
)

SDP, NYY, SEA, EL_PASO = 135, 147, 136, 4904
DEAL = date(2013, 7, 30)


@pytest.fixture
def conn() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect()
    c.execute(
        "CREATE TABLE transactions (transaction_id BIGINT, leg_index INTEGER, date DATE, "
        "effective_date DATE, type_code VARCHAR, from_team_id INTEGER, to_team_id INTEGER, "
        "player_id INTEGER, ingested_at TIMESTAMP DEFAULT '2026-05-16')"
    )
    c.execute("CREATE TABLE teams AS SELECT unnest([135, 147, 136]) AS mlb_team_id")
    return c


def move(
    c: duckdb.DuckDBPyConnection,
    tx: int,
    day: str,
    code: str,
    frm: int | None,
    to: int | None,
    effective: str | None = None,
) -> None:
    c.execute(
        "INSERT INTO transactions (transaction_id, leg_index, date, effective_date, type_code, "
        "from_team_id, to_team_id, player_id) VALUES (?, 0, ?, ?, ?, ?, ?, 1)",
        [tx, day, effective, code, frm, to],
    )


def who(c: duckdb.DuckDBPyConnection, day: date = DEAL, **kw: str) -> tuple[str, int | None]:
    got = holders(c, [1], day, parent_map={(2013, EL_PASO): SDP}, **kw)[1]  # type: ignore[arg-type]
    return got.state, got.team_id


def test_the_deal_itself_is_not_evidence_of_who_held_him(conn: duckdb.DuckDBPyConnection) -> None:
    move(conn, 1, "2012-01-05", "SFA", None, SDP)
    move(conn, 2, "2013-07-30", "TR", SDP, NYY)
    assert who(conn) == ("held", SDP)
    assert who(conn, date(2013, 7, 31)) == ("held", NYY)


def test_a_traded_player_has_left_before_his_reporting_day(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    move(conn, 1, "2012-01-05", "SFA", None, SDP)
    move(conn, 2, "2013-07-20", "TR", SDP, NYY, effective="2014-03-19")
    assert who(conn, date(2013, 7, 20)) == ("held", SDP)
    assert who(conn) == ("held", NYY)
    assert who(conn, date(2013, 11, 20)) == ("held", NYY)


def test_a_late_recall_does_not_undo_a_later_trade(conn: duckdb.DuckDBPyConnection) -> None:
    move(conn, 1, "2013-06-21", "CU", None, SDP, effective="2013-07-28")
    move(conn, 2, "2013-07-20", "TR", SDP, NYY)
    assert who(conn) == ("held", NYY)


def test_last_season_club_fills_only_what_the_feed_cannot_say(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    conn.execute("CREATE TABLE team_aliases AS SELECT 'FLA' AS bref_code, 146 AS mlb_team_id")
    conn.execute("ALTER TABLE teams ADD COLUMN bref_code VARCHAR")
    conn.execute(
        "UPDATE teams SET bref_code = CASE mlb_team_id WHEN 135 THEN 'SDP' WHEN 147 THEN 'NYY' END"
    )
    conn.execute(
        "CREATE TABLE bwar_player_seasons AS SELECT * FROM (VALUES (1, 2012, 1, 'NYY'), "
        "(2, 2012, 1, 'NYY'), (2, 2012, 2, 'FLA'), (3, 2011, 1, 'SDP')) "
        "v(mlb_id, year_id, stint_id, team_id)"
    )
    move(conn, 1, "2012-01-05", "SFA", None, SDP)
    feed = holders(conn, [1, 2, 3], DEAL, parent_map={})
    got = last_season_club(conn, feed, DEAL)
    assert got[1] == feed[1] and got[1].state == "held"
    assert (got[2].state, got[2].team_id) == ("inferred", 146)
    assert got[3] == NO_EVIDENCE
    conn.execute("UPDATE transactions SET date = '2009-02-01'")  # newer than the 2008 season
    conn.execute("UPDATE bwar_player_seasons SET year_id = 2008")
    early = date(2009, 4, 1)
    feed = holders(conn, [1], early, parent_map={})
    assert last_season_club(conn, feed, early)[1].state == "unknown"


def test_a_trade_from_before_signings_were_recorded_proves_nothing(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    move(conn, 1, "1998-02-06", "TR", SEA, NYY)
    assert who(conn) == ("unknown", None)
    move(conn, 2, "2012-01-05", "SFA", None, SDP)
    assert who(conn) == ("held", SDP)


def test_affiliates_resolve_to_the_parent_or_to_unknown(conn: duckdb.DuckDBPyConnection) -> None:
    move(conn, 1, "2013-01-05", "SFA", None, EL_PASO)
    assert who(conn) == ("held", SDP)
    move(conn, 2, "2013-02-05", "SFA", None, 99999)
    assert who(conn) == ("unknown", None)


def test_moves_without_rights_change_nothing_and_exits_do(conn: duckdb.DuckDBPyConnection) -> None:
    move(conn, 1, "2012-01-05", "SFA", None, SDP)
    move(conn, 2, "2013-06-01", "OPT", SDP, NYY)
    assert who(conn) == ("held", SDP)
    move(conn, 3, "2013-07-01", "REL", SDP, None)
    assert who(conn) == ("unsigned", None)
    move(conn, 4, "2013-07-02", "RET", None, None)
    assert who(conn) == ("unknown", None)


def test_same_day_moves_are_a_chain_or_a_dispute(conn: duckdb.DuckDBPyConnection) -> None:
    move(conn, 1, "2013-07-01", "TR", NYY, SDP)
    move(conn, 2, "2013-07-01", "TR", SDP, SEA)
    assert who(conn) == ("held", SEA)
    move(conn, 3, "2013-07-05", "CLW", SEA, NYY)
    move(conn, 4, "2013-07-05", "CLW", SEA, SDP)
    assert who(conn) == ("disputed", None)


def test_silence_is_unknown_and_known_basis_needs_storage(conn: duckdb.DuckDBPyConnection) -> None:
    assert holders(conn, [1, 2], DEAL, parent_map={}) == {1: NO_EVIDENCE, 2: NO_EVIDENCE}
    move(conn, 1, "2012-01-05", "SFA", None, SDP)
    assert who(conn, basis="known") == ("unknown", None)
    assert who(conn, date(2026, 12, 1), basis="known") == ("held", SDP)
    with pytest.raises(ValueError):
        who(conn, basis="guess")


def test_cash_is_not_a_much_traded_player(conn: duckdb.DuckDBPyConnection) -> None:
    move(conn, 1, "2012-01-05", "TR", NYY, SDP)
    conn.execute("UPDATE transactions SET player_id = 0")
    assert holders(conn, [0], DEAL, parent_map={}) == {0: PLACEHOLDER}
