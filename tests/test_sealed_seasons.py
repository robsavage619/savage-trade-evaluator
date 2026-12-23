"""Seasons inside sealed trade windows feed no factor and no calibration."""

from __future__ import annotations

from functools import partial

import pytest

from savage_trade_evaluator.modeling import counterfactuals
from savage_trade_evaluator.storage import db, schemas


def test_a_season_past_2021_moves_no_retention_factor(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(db, "connect", partial(db.connect, tmp_path / "t.db"))
    with db.connect() as conn:
        schemas.initialize(conn)
        rows = [(p, f"b{p}", y, "SDP", 1, 2.0, 150) for p in range(1, 9) for y in range(2012, 2025)]
        conn.executemany(
            "INSERT INTO bwar_batting (mlb_id, bref_id, year_id, team_id, stint_id, war, g, "
            "source) VALUES (?, ?, ?, ?, ?, ?, ?, 't')",
            rows,
        )
    before = counterfactuals.build_org_retention_factors()
    with db.connect() as conn:
        conn.execute("UPDATE bwar_batting SET war = 9 WHERE year_id >= 2022")
    after = counterfactuals.build_org_retention_factors()
    assert before["season"].max() == 2020
    assert after["retention_factor"].tolist() == pytest.approx(before["retention_factor"].tolist())
