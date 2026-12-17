"""Replay arithmetic on synthetic inputs (no snapshot needed)."""

from __future__ import annotations

import pandas as pd
import pytest

from savage_trade_evaluator.replay import data as D  # noqa: N812
from savage_trade_evaluator.replay import run, staff
from savage_trade_evaluator.replay.cases import HAPP


def test_true_ip_reads_thirds() -> None:
    assert D.true_ip(145.1) == pytest.approx(145 + 1 / 3)
    assert D.true_ip(177.2) == pytest.approx(177 + 2 / 3)
    assert D.true_ip(60.0) == 60.0


def _hist() -> pd.DataFrame:
    rows = [(1, y, 50.0, 200.0, 32) for y in (2015, 2016, 2017)]
    return pd.DataFrame(rows, columns=["mlb_id", "year_id", "ra", "ip", "gs"])


def test_regression_shrinks_toward_league_and_no_history_is_league() -> None:
    h = _hist()  # 2.25 RA9 every season
    own, w = D.regressed_ra9(h, 1, 2018, k_ip=1000.0, lg_ra9=4.5)
    assert 2.25 < own < 4.5 and w == 1200.0
    none, w0 = D.regressed_ra9(h, 99, 2018, k_ip=1000.0, lg_ra9=4.5)
    assert none == pytest.approx(4.5) and w0 == 0.0
    huge, _ = D.regressed_ra9(h, 1, 2018, k_ip=1e-6, lg_ra9=4.5)
    assert huge == pytest.approx(2.25, abs=1e-3)


def test_allocation_identity_zero_and_better_arm() -> None:
    pytest.importorskip("padres_analytics.study.rotation")
    base = [("a", 4.5, 70.0)]
    same = staff.allocate_slot(70.0, base, ("b", 4.5, 70.0), 4.7)
    assert same["runs_saved"] == 0.0
    out = staff.allocate_slot(70.0, base, ("zero work", 3.0, 0.0), 4.7)
    assert out["runs_saved"] == 0.0 and out["innings"]["zero work"] == 0.0
    better = staff.allocate_slot(70.0, base, ("c", 4.0, 70.0), 4.7)
    assert better["runs_saved"] == pytest.approx(0.5 * 70 / 9, abs=0.01)
    assert sum(better["innings"].values()) + better["fallback_innings"] == pytest.approx(70.0)


def test_ceiling_break_even_weights() -> None:
    alloc = {
        "target_scenarios": {
            s: {"runs_saved": 5.0, "innings": {HAPP.player_name: 60.0}}
            for s in ("low", "mid", "high")
        },
        "cheaper_hypothetical": {"runs_saved": 1.0},
    }
    fut = {"per_season": []}
    price = {"p10": 0.2, "p50": 1.0, "p90": 2.0, "p50_without_closest": 1.1}
    c = run.ceiling_block(HAPP, alloc, fut, price)
    assert c["ceiling_surrendered_rights_war_h2_at_weight_1"] == 0.5
    assert c["break_even_weight_vs_stand_pat"] == 2.0
    assert c["break_even_weight_vs_cheaper"] == 2.0  # (1.0 - 0.2) / (0.5 - 0.1)
    assert c["second_prospect_max_added_war_by_weight"]["2"] == 0.0
