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


FIT = {"k_ip": 1000.0, "prior_gap": 0.0, "prior_ip": 400.0}


def test_regression_shrinks_toward_league_and_no_history_sits_above_it() -> None:
    h = _hist()  # 2.25 RA9 every season
    own = D.regressed_ra9(h, 1, 2018, FIT, 4.5, 0.8)
    assert 2.25 < own.ra9 < 4.5 and own.ip == 1200.0
    huge = D.regressed_ra9(h, 1, 2018, {**FIT, "k_ip": 1e-6}, 4.5, 0.8)
    assert huge.ra9 == pytest.approx(2.25, abs=1e-3)
    none = D.regressed_ra9(h, 99, 2018, {**FIT, "prior_gap": 0.5}, 4.5, 0.8)
    assert none.ra9 == pytest.approx(4.9) and none.ip == 0.0 and none.per_gap == 0.5


def test_a_closed_line_from_the_deal_season_moves_the_rate() -> None:
    h = _hist()
    before = D.regressed_ra9(h, 1, 2018, FIT, 4.5, 0.8)
    after = D.regressed_ra9(h, 1, 2018, FIT, 4.5, 0.8, now=(60.0, 90.0))
    assert after.ip == before.ip + 3 * 90
    assert after.ra9 == pytest.approx(9 * (300 + 180 + 1000 * 0.5) / (1200 + 270 + 1000))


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


# --- replay fixes, run ti-20261216-1 agent 3 audit (AUDIT.md items 4, 7, 16, 18, 23, 24) ---

from savage_trade_evaluator.replay.cases import ANDRIESE, ARCHER, PEREZ  # noqa: E402


def _alloc(now_runs: float, cheap_runs: float, name: str) -> dict:
    return {
        "target_scenarios": {
            s: {"runs_saved": now_runs, "innings": {name: 60.0}} for s in ("low", "mid", "high")
        },
        "cheaper_hypothetical": {"runs_saved": cheap_runs},
    }


def test_break_even_uses_this_seasons_wins_and_reports_future_apart() -> None:
    fut = {
        "per_season": [{"scenario": s, "runs_saved": 4.0} for s in ("low", "mid", "high")],
        "seasons_guaranteed": 1,
        "seasons_controlled": 0,
    }
    price = {"p10": 0.1, "p50": 0.5, "p90": 0.7, "p50_without_closest": 0.5}
    c = run.ceiling_block(ARCHER, _alloc(1.0, 0.5, ARCHER.player_name), fut, price)
    assert c["by_workload"]["mid"]["wins_now"] == 0.1
    assert c["by_workload"]["mid"]["wins_future_guaranteed"] == 0.4
    assert c["break_even_weight_vs_stand_pat"] == 5.0  # 0.5 / 0.1, not 0.5 / 0.5


def test_concession_is_bounded_by_standing_pat_too() -> None:
    fut = {"per_season": [], "seasons_guaranteed": 0, "seasons_controlled": 0}
    price = {"p10": 0.25, "p50": 0.7, "p90": 1.6, "p50_without_closest": 0.7}
    c = run.ceiling_block(HAPP, _alloc(3.3, 0.6, HAPP.player_name), fut, price)
    room = c["second_prospect_max_added_war_by_weight"]["1"]
    assert room == pytest.approx(round(0.33 - 0.7, 3))  # stand pat binds, not the cheaper arm
    assert c["second_prospect_binding_alternative_by_weight"]["1"] == "stand_pat"


def test_unpriced_case_has_no_break_even() -> None:
    fut = {"per_season": [], "seasons_guaranteed": 0, "seasons_controlled": 0}
    c = run.ceiling_block(
        HAPP, _alloc(3.3, 0.6, HAPP.player_name), fut, {"p10": None, "p50": None, "p90": None}
    )
    assert "break_even_weight_vs_stand_pat" not in c
    assert c["status"] == "unpriced"


def test_consent_without_record_is_unknown_and_ten_and_five_is_derived() -> None:
    st = {"record_before_cutoff": {"played": 100}}
    r = run.rules_block(HAPP, st)
    assert r["transaction"]["status"] == "unknown"
    assert any("no_trade_clause" in x for x in r["transaction"]["reasons"])
    assert r["ten_and_five"]["status"] == "not_applicable"  # 9.05 years of service


def test_dated_deadline_blocks_the_day_after() -> None:
    assert PEREZ.deadline == "2024-07-30"
    late = run.transaction_verdict(PEREZ, as_of="2024-07-31", incoming=1, outgoing=1)
    assert late["status"] == "blocked"


def test_perez_prior_offer_leaves_seller_no_pick_and_control_ends_2024() -> None:
    r = run.rules_block(PEREZ, {"record_before_cutoff": {"played": 108}})
    assert r["qualifying_offer"]["seller_keeps"]["eligible"] is False
    assert r["rights_projection"]["control_through"] == 2024
    assert r["ten_and_five"]["status"] == "not_applicable"  # joined Pittsburgh in 2024


def test_arbitration_control_is_counted_not_zero() -> None:

    seasons = run.control_seasons(ANDRIESE, control_through=2021)
    assert seasons == {"guaranteed": 0, "controlled_not_guaranteed": 3}


def test_tax_headroom_break_even_is_the_added_tax_payroll() -> None:
    e = run.econ_block(HAPP, ("2018-03-29", "2018-09-30"), {641856: 545_000, 592273: 621_900})
    assert e["tax_headroom_break_even_usd"] == 3_844_003
    assert e["cbt_threshold_usd"] == 197_000_000


def test_zero_innings_control_is_degenerate_and_its_rights_are_unknown_not_zero() -> None:
    fut = {
        "per_season": [{"scenario": s, "runs_saved": 0.0} for s in ("low", "mid", "high")],
        "seasons_guaranteed": 0,
        "seasons_controlled": 3,
    }
    a = _alloc(0.0, 0.8, ANDRIESE.player_name)
    for s in a["target_scenarios"].values():
        s["innings"][ANDRIESE.player_name] = 0.0
    price = {"p10": 0.2, "p50": 1.0, "p90": 3.0}
    c = run.ceiling_block(ANDRIESE, a, fut, price)
    assert c["ceiling_surrendered_rights_war_h2_at_weight_1"] is None
    assert c["by_workload"]["mid"]["wins_future_controlled_not_guaranteed"] is None
    u = run.control_usability(ANDRIESE, ledger_status="complete", innings_mid=0.0)
    assert u["usable_as_control"] is False
    assert any("0 innings" in r for r in u["reasons"])


def test_partial_ledger_is_not_a_control_and_rentals_are_not_controls() -> None:
    u = run.control_usability(ARCHER, ledger_status="partial", innings_mid=64.0)
    assert u["usable_as_control"] is False
    assert any("partial" in r for r in u["reasons"])
    assert run.control_usability(HAPP, ledger_status="complete", innings_mid=69.0) == {
        "usable_as_control": None,
        "reasons": ["not a control case"],
    }


def test_unresolved_aav_reports_the_alternative_tax_headroom() -> None:
    sal = {607192: 558_000, 640457: 545_000}
    e = run.econ_block(ARCHER, ("2018-03-29", "2018-09-30"), sal)
    assert ARCHER.aav_alt_usd == 4_250_000
    gap = e["tax_headroom_break_even_at_alt_aav_usd"] - e["tax_headroom_break_even_usd"]
    assert gap == round((4_250_000 - ARCHER.aav_usd) * 61 / 186)
    assert e["aav_status"] == "unresolved"


def test_second_prospect_break_even_is_priced_by_grade_and_needs_a_tier_map() -> None:
    fut = {"per_season": [], "seasons_guaranteed": 0, "seasons_controlled": 0}
    price = {"p10": 0.2, "p50": 1.0, "p90": 2.0, "p50_without_closest": 1.0}
    tm = {"fv45": 0.4, "fv<=40": 0.2}
    c = run.ceiling_block(HAPP, _alloc(5.0, 1.0, HAPP.player_name), fut, price, tier_map=tm)
    t = c["second_prospect_break_even_weight_by_tier"]
    assert list(t) == ["fv<=40", "fv45"]
    assert t["fv45"]["vs_stand_pat"] == 2.8  # (1.0 + 0.4) / 0.5 wins
    assert t["fv45"]["vs_cheaper"] == 3.0  # (1.0 + 0.4 - 0.2) / (0.5 - 0.1)
    assert "second_prospect_break_even_weight_by_tier" not in run.ceiling_block(
        HAPP, _alloc(5.0, 1.0, HAPP.player_name), fut, price
    )
