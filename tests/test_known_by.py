"""A process figure joined to a move must have existed on the day of the move."""

from __future__ import annotations

from datetime import date

import duckdb
import pandas as pd
import pytest

from savage_trade_evaluator.analysis import known_by as kb
from savage_trade_evaluator.storage.schemas import DDL_STATEMENTS

FG = "fangraphs_batting_leaders"
CHASE = {2010: 30.0, 2011: 33.0, 2012: 25.0, 2013: 41.0}
MIDSEASON, WINTER = date(2012, 7, 30), date(2012, 12, 10)


@pytest.fixture
def conn() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect(":memory:")
    for ddl in DDL_STATEMENTS:
        c.execute(ddl)
    for season, chase in CHASE.items():
        c.execute(
            f"INSERT INTO {FG} (season, fg_playerid, mlbam_id, pa, o_swing_pct) "
            "VALUES (?, '1', 1, 500, ?)",
            [season, chase],
        )
    return c


def _asks(*days: date, pid: int = 1) -> pd.DataFrame:
    return pd.DataFrame({"pid": pid, "day": list(days)})


def test_midseason_trade_gets_last_season_and_winter_trade_gets_this_one(conn) -> None:
    got = kb.season_change(conn, FG, "o_swing_pct", _asks(MIDSEASON, WINTER))
    assert got.season.tolist() == [2011, 2012]
    assert got.change.tolist() == [3.0, -8.0]


def test_same_season_full_year_figure_is_refused_in_july() -> None:
    with pytest.raises(kb.NotYetKnownError, match="2012 full-season figure"):
        kb.require_known(2012, MIDSEASON)
    kb.require_known(2012, WINTER)
    with pytest.raises(kb.NotYetKnownError):
        kb.require_known(2012, date(2012, 10, 31))


@pytest.mark.parametrize(("day", "first_unknown"), [(MIDSEASON, 2012), (WINTER, 2013)])
def test_rewriting_every_later_season_changes_nothing(conn, day, first_unknown) -> None:
    before = kb.season_change(conn, FG, "o_swing_pct", _asks(day))
    conn.execute(f"UPDATE {FG} SET o_swing_pct = 99, pa = 1 WHERE season >= ?", [first_unknown])
    pd.testing.assert_frame_equal(before, kb.season_change(conn, FG, "o_swing_pct", _asks(day)))
    conn.execute(f"UPDATE {FG} SET o_swing_pct = 1 WHERE season = ?", [first_unknown - 1])
    assert not before.equals(kb.season_change(conn, FG, "o_swing_pct", _asks(day)))


def test_days_with_no_measurement_or_no_permission_are_refused(conn) -> None:
    with pytest.raises(kb.NotYetKnownError, match="starts in 2010"):
        kb.season_change(conn, FG, "o_swing_pct", _asks(date(2010, 7, 30)))
    with pytest.raises(kb.NotYetKnownError, match="closed"):
        kb.season_change(conn, FG, "o_swing_pct", _asks(date(2013, 12, 1)))
    with pytest.raises(KeyError):
        kb.season_change(conn, "statcast_batter_percentile_ranks", "chase_percent", _asks(WINTER))


def test_unmeasured_is_blank_not_zero(conn) -> None:
    unknown = kb.season_change(conn, FG, "o_swing_pct", _asks(WINTER, pid=2)).iloc[0]
    first = kb.season_change(conn, FG, "o_swing_pct", _asks(date(2010, 12, 1))).iloc[0]
    assert pd.isna(unknown.change)
    assert first.value == 30.0
    assert pd.isna(first.change)


def test_daily_sums_stop_the_day_before() -> None:
    games = pd.DataFrame({
        "pid": 1, "so": [1, 1, 1, 1, 1],
        "date": ["2011-09-01", "2012-05-01", "2012-07-29", "2012-07-30", "2012-08-02"],
    })  # fmt: skip
    got = kb.to_date(games, _asks(MIDSEASON))
    assert got[["so", "so_recent"]].iloc[0].tolist() == [2, 1]
    games.loc[games.date >= "2012-07-30", "so"] = 500
    pd.testing.assert_frame_equal(got, kb.to_date(games, _asks(MIDSEASON)))
    nobody = kb.to_date(games, _asks(MIDSEASON, pid=9)).iloc[0]
    assert nobody.so == 0
