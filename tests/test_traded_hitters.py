"""Traded hitters are compared from the trade date, on what was known then."""

from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
import pytest

from savage_trade_evaluator.analysis import traded_hitters as th
from savage_trade_evaluator.storage.schemas import DDL_STATEMENTS

FULL = th.columns_through("+ batting and fielding apart")


def _store(effect: float, hitters: int = 4000) -> duckdb.DuckDBPyConnection:
    """Hitters followed 2008 to 2013; clubs trade the ones who just had a bad 2011."""
    rng = np.random.default_rng(7)
    talent, years = rng.normal(1.5, 1.0, hitters), np.arange(2008, 2014)
    rate = talent[:, None] + rng.normal(0, 1.0, (hitters, len(years)))
    traded = rng.random(hitters) < 1 / (1 + np.exp(1.5 + 1.2 * rate[:, 3]))
    rate[traded, 4] += effect
    pid = np.arange(hitters) + 1
    rows = pd.DataFrame({
        "mlb_id": np.repeat(pid, len(years)), "year_id": np.tile(years, hitters),
        "pa": 450, "war": rate.ravel(), "runs_above_avg_off": 8 * rate.ravel(),
        "runs_above_avg_def": 0.0, "lg_id": "NL", "team_id": "SDP", "stint_id": 1,
        "bref_id": np.repeat(pid, len(years)).astype(str), "source": "t",
    })  # fmt: skip
    people = pd.DataFrame({
        "mlb_player_id": pid, "full_name": "x", "source": "t",
        "birth_date": pd.to_datetime([f"{y}-07-01" for y in rng.integers(1978, 1990, hitters)]),
        "primary_position_type": rng.choice(["Infielder", "Outfielder"], hitters),
    })  # fmt: skip
    moves = pd.DataFrame({
        "transaction_id": pid[traded], "leg_index": 0, "date": pd.Timestamp("2011-12-10"),
        "type_code": "TR", "player_id": pid[traded], "season": 2011, "source": "t",
    })  # fmt: skip
    conn = duckdb.connect(":memory:")
    for ddl in DDL_STATEMENTS:
        conn.execute(ddl)
    for table, frame in (("bwar_batting", rows), ("mlb_people", people), ("transactions", moves)):
        conn.register("_frame", frame)
        conn.execute(f"INSERT INTO {table} BY NAME SELECT * FROM _frame")
        conn.unregister("_frame")
    return conn


def _winter(conn: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    p = th.panel(conn, first=2011)
    return p.loc[~p.in_season & (p.y == 2011)]


@pytest.mark.parametrize("effect", [0.0, -0.6])
def test_gap_is_the_planted_effect_when_clubs_trade_hitters_after_a_bad_year(effect: float) -> None:
    d = _winter(_store(effect))
    got = th.estimate(d, FULL, "rate_p1", "pa_p1", draws=60)
    assert got["lo"] <= effect <= got["hi"]
    assert abs(got["gap"] - effect) < 0.15
    before = d[d.traded].rate1.mean() - d[~d.traded].rate1.mean()
    assert before < -0.5  # the visible drop a T-1 comparison would blame on the trade


def test_weighting_balances_what_was_known() -> None:
    table = th.balance(_winter(_store(0.0)), FULL)
    assert table.before.abs().max() > 1.0
    assert table.after.abs().max() < 0.1 * table.before.abs().max()


def test_no_season_after_the_limit_is_read() -> None:
    conn = _store(0.0, 400)
    before = th.panel(conn, first=2011)
    conn.execute(
        "INSERT INTO bwar_batting (bref_id, mlb_id, year_id, team_id, stint_id, pa, war, source) "
        "SELECT bref_id, mlb_id, 2014, team_id, 1, 600, 9.0, 't' FROM bwar_batting "
        "WHERE year_id = 2013"
    )
    pd.testing.assert_frame_equal(before, th.panel(conn, first=2011))
    assert before.pa_p2.notna().sum() < len(before)  # a season past the limit is unknown, not 0


def test_a_failed_placebo_keeps_the_gap_from_being_called_an_effect() -> None:
    d = _winter(_store(-0.6))  # a real planted effect, and clubs that sell after a bad year
    check = th.placebo(d, draws=60)
    assert check["hi"] < -th.SMALL
    said = th.reading(th.estimate(d, FULL, "rate_p1", "pa_p1", draws=60), check)
    assert "cannot be put down to the trade" in said
    clean = {"gap": 0.01, "lo": -0.05, "hi": 0.06}
    assert "cannot be put down" not in th.reading({"gap": -0.6, "lo": -0.7, "hi": -0.5}, clean)


def test_a_renamed_club_is_not_a_change_of_club() -> None:
    conn = _store(0.0, 400)
    conn.execute("UPDATE bwar_batting SET team_id = 'FLA' WHERE year_id <= 2011")
    conn.execute("UPDATE bwar_batting SET team_id = 'MIA' WHERE year_id > 2011")
    d = _winter(conn)
    assert (d.last_club == d.first_club_p1).all()


def test_a_blank_covariate_is_refused() -> None:
    d = _winter(_store(0.0, 400))
    d.loc[d.index[0], "rate1"] = np.nan
    with pytest.raises(ValueError, match="blank covariate"):
        th.estimate(d, FULL, "rate_p1", "pa_p1", draws=1)
