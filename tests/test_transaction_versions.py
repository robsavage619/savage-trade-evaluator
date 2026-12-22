"""A feed row that changes later must not change what an earlier replay shows (A5-13)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import duckdb
import pytest

from savage_trade_evaluator.ingest import transactions as tx
from savage_trade_evaluator.storage import schemas
from savage_trade_evaluator.storage import trade_ledger as tl

SD, HOU = {"id": 135, "name": "San Diego Padres"}, {"id": 117, "name": "Houston Astros"}
Leg = tuple[int, str, dict[str, Any], dict[str, Any]]
ONE: Leg = (11, "Pitcher One", SD, HOU)
TWO: Leg = (22, "Prospect Two", HOU, SD)
THREE: Leg = (33, "Prospect Three", HOU, SD)


def feed(*legs: Leg) -> list[dict[str, Any]]:
    """One season's reply: the trade under test and 30 other moves that never change."""
    names = [n for _, n, frm, _ in legs if frm is HOU]
    desc = (
        f"San Diego Padres traded P Pitcher One to Houston Astros for OF {' and OF '.join(names)}."
    )
    trade = [
        {"id": 1, "date": "2018-07-27", "effectiveDate": "2018-07-27", "typeCode": "TR",
         "description": desc, "person": {"id": p, "fullName": n}, "fromTeam": f, "toTeam": t}
        for p, n, f, t in legs
    ]  # fmt: skip
    rest = [
        {"id": 100 + i, "date": "2018-05-01", "typeCode": "SC", "person": {"id": 500 + i}}
        for i in range(30)
    ]
    return trade + rest


@pytest.fixture
def conn() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect()
    for stmt in schemas.DDL_STATEMENTS:
        if "transaction" in stmt.split("(")[0]:
            c.execute(stmt)
    return c


def load(c: duckdb.DuckDBPyConnection, day: str, *legs: Leg) -> tuple[int, int, int]:
    done = tx.upsert(c, tx._normalize_all(feed(*legs), 2018), seen_at=datetime.fromisoformat(day))
    return done["added"], done["corrected"], done["withdrawn"]


def names(c: duckdb.DuckDBPyConnection, day: str) -> list[str]:
    legs = tl.build_ledger(tl.load_raw(c), "s", history=tl.load_history(c))
    return sorted(lg["player_name"] for lg in tl.visible_legs(legs, day))


def digest(c: duckdb.DuckDBPyConnection, day: str) -> str:
    legs = tl.build_ledger(tl.load_raw(c), "s", history=tl.load_history(c))
    return tl.replay_digest(tl.replay_as_of(legs, day))


BEFORE, AFTER = ["Pitcher One", "Prospect Two"], ["Pitcher One", "Prospect Three"]


def test_every_kind_of_change_in_one_sequence(conn: duckdb.DuckDBPyConnection) -> None:
    steps = [
        ("2018-08-01", (ONE, TWO), (32, 0, 0), BEFORE),
        ("2018-09-01", (TWO, ONE), (0, 0, 0), BEFORE),  # the same legs in another order
        ("2019-03-01", (ONE, THREE), (0, 2, 0), AFTER),  # corrected
        ("2019-04-01", (ONE, TWO), (0, 2, 0), BEFORE),  # reverted
        ("2019-05-01", (), (0, 0, 2), []),  # withdrawn
        ("2019-06-01", (ONE, TWO), (2, 0, 0), BEFORE),  # back again
        ("2019-07-01", (ONE, TWO, THREE), (1, 2, 0), sorted({*BEFORE, *AFTER})),  # a late leg
    ]
    seen: dict[str, tuple[str, list[str]]] = {}
    for day, legs, wrote, now in steps:
        assert load(conn, day, *legs) == wrote, day
        assert load(conn, day, *legs) == (0, 0, 0), f"{day} replayed"
        assert names(conn, day) == now, day
        for old, (was, listed) in seen.items():
            assert (digest(conn, old), names(conn, old)) == (was, listed), f"{old} moved on {day}"
        seen[day] = digest(conn, day), now
    assert names(conn, "2018-07-31") == BEFORE  # first loaded in August, dated by the feed


def test_a_short_reply_withdraws_nothing(conn: duckdb.DuckDBPyConnection) -> None:
    load(conn, "2018-08-01", ONE, TWO)
    with pytest.raises(RuntimeError, match="kept"):
        rows = tx._normalize_all(feed(ONE, TWO)[:20], 2018)
        tx.upsert(conn, rows)
    assert conn.execute("SELECT count(*) FROM transactions").fetchone() == (32,)
    assert tx.upsert(conn, []) == {"added": 0, "corrected": 0, "withdrawn": 0}


def test_a_leg_in_the_next_season_is_not_withdrawn(conn: duckdb.DuckDBPyConnection) -> None:
    load(conn, "2018-08-01", ONE, TWO)
    later = tx._normalize_all([{**feed(THREE)[0], "date": "2019-01-05"}], 2019)
    assert tx.upsert(conn, later)["added"] == 1
    assert load(conn, "2019-02-01", ONE, TWO) == (0, 0, 0)
    got = conn.execute(
        "SELECT player_id, leg_index FROM transactions WHERE transaction_id = 1 ORDER BY 2"
    ).fetchall()
    assert got == [(11, 0), (22, 1), (33, 2)]
