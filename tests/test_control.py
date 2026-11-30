"""Service time: years.days parsing and the game-weighted fallback."""

from __future__ import annotations

import duckdb
import pytest

from savage_trade_evaluator.modeling.control import service_time


def test_years_days_and_fallback() -> None:
    c = duckdb.connect()
    c.execute(
        "CREATE TABLE spotrac_player_contracts AS SELECT * FROM (VALUES "
        "(1, 2024, 3.127), (1, 2024, 3.127), (2, 2024, NULL)"
        ") t(mlb_player_id, season, service_time)"
    )
    # Player 2: a full hitter season (140 G) and a 35-game cup of coffee before 2024.
    c.execute(
        "CREATE VIEW bwar_player_seasons AS SELECT * FROM (VALUES "
        "('B', 2, 2022, 140), ('B', 2, 2023, 35)) t(role, mlb_id, year_id, g)"
    )
    got = {r["mlb_player_id"]: r for r in service_time(c).to_dict("records")}
    assert got[1]["service_years"] == pytest.approx(3 + 127 / 172)
    assert not got[1]["estimated"]
    assert got[1]["control_years_left"] == pytest.approx(6 - (3 + 127 / 172))
    assert got[2]["estimated"]
    assert got[2]["service_years"] == pytest.approx(1.5)
