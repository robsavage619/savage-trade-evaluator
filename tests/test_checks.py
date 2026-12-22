"""The id check has to see the traded players the views leave out."""

from __future__ import annotations

import duckdb

from savage_trade_evaluator import checks


def test_the_id_check_counts_players_without_an_id() -> None:
    conn = duckdb.connect()
    conn.execute(
        "CREATE TABLE transactions AS SELECT * FROM (VALUES ('TR', 'A', 1), ('TR', 'B', NULL), "
        "('TR', NULL, NULL), ('ASG', 'C', NULL)) t(type_code, player_name, player_id)"
    )
    sql = next(e.sql for e in checks.EXPECTATIONS if e.name == "trade_player_mlb_id_coverage")
    assert conn.execute(sql).fetchone() == (0.5,)
