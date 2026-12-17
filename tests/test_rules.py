"""Hand-calculated checks for the dated rules, rights and economics (stream B).

Arithmetic is worked in the comments so a reader can recompute without the code.
"""

from __future__ import annotations

from savage_trade_evaluator.rules import timeline
from savage_trade_evaluator.rules.cbt import UNVERIFIED, cbt_tax, incremental_cbt
from savage_trade_evaluator.rules.economics import (
    Alternative,
    CashLeg,
    ClubBaseline,
    Contract,
    Move,
    economics,
)
from savage_trade_evaluator.rules.rights import project_rights, rental_paths
from savage_trade_evaluator.rules.transactions import Consent, check_transaction

M = 1_000_000
NOW = "2026-07-30"


# ---- competitive balance tax -------------------------------------------------


def test_first_year_payer_242_to_248():
    # 2026 threshold 244. 242 is under: tax 0. 248 is 4M over at 20%: 0.8M.
    c = incremental_cbt(242 * M, 248 * M, season=2026, as_of=NOW, prior_consecutive=0)
    assert (c.before.tax_usd, c.after.tax_usd, c.incremental_tax_usd) == (0, 800_000, 800_000)
    assert c.after.consecutive_status_after == 1
    assert UNVERIFIED in c.flags


def test_third_consecutive_payer_246_to_252():
    # Prior two seasons over, so this is the third: 50%. 246 is 2M over: 1.0M. 252 is 8M
    # over: 4.0M. Increment 3.0M.
    c = incremental_cbt(246 * M, 252 * M, season=2026, as_of=NOW, prior_consecutive=2)
    assert (c.before.tax_usd, c.after.tax_usd, c.incremental_tax_usd) == (
        1_000_000,
        4_000_000,
        3_000_000,
    )
    assert c.after.consecutive_status_after == 3


def test_deal_that_prevents_a_reset():
    # 2025 threshold 241, two prior payer years. Original 240 resets (status 0, tax 0);
    # revised 243 is 2M over at 50% = 1.0M.
    c = incremental_cbt(240 * M, 243 * M, season=2025, as_of="2025-07-30", prior_consecutive=2)
    assert c.reset_prevented and c.incremental_tax_usd == 1_000_000
    assert (c.before.consecutive_status_after, c.after.consecutive_status_after) == (0, 3)
    # Next year (2026, threshold 244) at 250 = 6M over: status 3 means a 4th year, rate 50%:
    # 3.0M; reset status means first-time 20%: 1.2M.
    assert (
        cbt_tax(250 * M, season=2026, as_of="2025-07-30", prior_consecutive=3).tax_usd == 3_000_000
    )
    assert (
        cbt_tax(250 * M, season=2026, as_of="2025-07-30", prior_consecutive=0).tax_usd == 1_200_000
    )


def test_no_reset_prevention_when_never_a_payer():
    c = incremental_cbt(240 * M, 243 * M, season=2025, as_of="2025-07-30", prior_consecutive=0)
    assert (
        not c.reset_prevented and c.incremental_tax_usd == 400_000
    )  # 2M over 241 at first-time 20%


def test_surcharge_bands_by_hand():
    # 2026, first-time, 30M over: 20M at 20% = 4.0M, 10M at 20+12 = 32% = 3.2M -> 7.2M
    assert cbt_tax(274 * M, season=2026, as_of=NOW, prior_consecutive=0).tax_usd == 7_200_000
    # third consecutive, 30M over: 20M at 50% = 10.0M, 10M at 62% = 6.2M -> 16.2M
    assert cbt_tax(274 * M, season=2026, as_of=NOW, prior_consecutive=2).tax_usd == 16_200_000
    # first-time, 50M over: 4.0M + 20M at 32% = 6.4M + 10M at 20+42.5 = 62.5% = 6.25M ->
    # 16.65M, draft penalty, composition flagged
    o = cbt_tax(294 * M, season=2026, as_of=NOW, prior_consecutive=0)
    assert (
        o.tax_usd == 16_650_000
        and o.draft_consequence
        and "surcharge_band_composition_unverified" in o.flags
    )


def test_payroll_at_threshold_is_not_a_payer():
    o = cbt_tax(244 * M, season=2026, as_of=NOW, prior_consecutive=2)
    assert (o.tax_usd, o.consecutive_status_after) == (0, 0)


def test_later_rule_never_enters_earlier_decision():
    before_ratification = cbt_tax(248 * M, season=2022, as_of="2021-07-30", prior_consecutive=0)
    assert before_ratification.tax_usd is None and "not known until 2022-03-10" in (
        before_ratification.missing_reason or ""
    )
    assert cbt_tax(248 * M, season=2026, as_of="2019-07-31", prior_consecutive=0).tax_usd is None
    after = cbt_tax(248 * M, season=2022, as_of="2022-08-01", prior_consecutive=0)
    assert after.tax_usd == 3_600_000  # 18M over the 230M threshold at 20%


def test_no_schedule_means_unknown_not_zero():
    o = incremental_cbt(300 * M, 310 * M, season=2027, as_of=NOW, prior_consecutive=0)
    assert o.incremental_tax_usd is None and "no schedule" in (o.missing_reason or "")


def test_recalled_threshold_is_flagged():
    assert (
        "threshold_recalled_not_in_fetched_text"
        in cbt_tax(200 * M, season=2013, as_of="2013-07-31", prior_consecutive=0).flags
    )


# ---- timeline ----------------------------------------------------------------


def test_timeline_integrity():
    rows = timeline.rows()
    ids = [r["rule_id"] for r in rows]
    assert len(ids) == len(set(ids)) >= 45
    need = {
        "rule_id",
        "agreement",
        "provision",
        "effective_date",
        "known_date",
        "source_url",
        "source_loc",
        "affected_group",
        "mechanism",
        "direction",
        "confidence",
        "signing_date",
        "effective_season",
        "first_affected_deadline",
        "transition_rule",
        "category",
        "snapshot_id",
        "rule_version",
        "quality_flags",
        "missing_reason",
    }
    assert all(need <= set(r) for r in rows)
    assert all(
        r["evidence_status"] in {"secondary_fetched", "recalled_unverified", "absent"} for r in rows
    )
    cats = {r["category"] for r in rows}
    assert {
        "cba_provision",
        "league_rule",
        "arbitration_decision",
        "temporary_arrangement",
        "simultaneous_shock",
        "unchanged",
    } <= cats
    assert any(not r["testable"] for r in rows) and any(
        r["evidence_status"] == "absent" for r in rows
    )
    assert all(r["known_date"] is not None or r["missing_reason"] for r in rows)


def test_every_cbt_regime_has_a_source_row():
    for rid in (
        "R-2007-CBT",
        "R-2012-CBT",
        "R-2017-CBT",
        "R-2022-CBT",
        "R-2012-QO",
        "R-2021-LOCKOUT",
        "R-2026-LOCKOUT",
    ):
        assert rid in timeline.by_id()


def test_known_by_excludes_future_rules():
    ids = {r["rule_id"] for r in timeline.known_by("2021-07-30")}
    assert "R-2017-CBT" in ids and "R-2022-CBT" not in ids and "R-2021-LOCKOUT" not in ids


# ---- transactions ------------------------------------------------------------


def test_missing_consent_is_unknown_not_feasible():
    v = check_transaction(
        as_of="2026-07-30",
        involves_40man_player=True,
        deadline="2026-08-03",
        consents=(Consent(1, "10_and_5", None),),
    )
    assert v.status == "unknown"


def test_consent_granted_denied_and_priority():
    kw = {"as_of": "2026-07-30", "involves_40man_player": True, "deadline": "2026-08-03"}
    assert (
        check_transaction(**kw, consents=(Consent(1, "no_trade_clause", "granted"),)).status
        == "feasible"
    )
    assert (
        check_transaction(**kw, consents=(Consent(1, "no_trade_clause", "denied"),)).status
        == "blocked"
    )
    assert (
        check_transaction(
            **kw, consents=(Consent(1, "10_and_5", None), Consent(2, "10_and_5", "denied"))
        ).status
        == "blocked"
    )


def test_freeze_blocks_inside_window_only():
    kw = {"involves_40man_player": True, "deadline": "2099-01-01"}
    assert check_transaction(as_of="2022-01-15", **kw).status == "blocked"
    assert check_transaction(as_of="2021-11-30", **kw).status == "feasible"
    assert check_transaction(as_of="2022-03-11", **kw).status == "feasible"
    assert (
        check_transaction(
            as_of="2022-01-15", involves_40man_player=False, deadline="2099-01-01"
        ).status
        == "feasible"
    )


def test_unconfirmed_2026_lockout_is_unknown_and_never_reaches_back():
    assert (
        check_transaction(
            as_of="2026-12-16", involves_40man_player=True, deadline="2027-08-01"
        ).status
        == "unknown"
    )
    assert (
        check_transaction(
            as_of="2026-11-30", involves_40man_player=True, deadline="2027-08-01"
        ).status
        == "feasible"
    )


def test_deadline_and_roster_capacity():
    assert (
        check_transaction(
            as_of="2026-08-04", involves_40man_player=True, deadline="2026-08-03"
        ).status
        == "blocked"
    )
    assert (
        check_transaction(as_of="2026-07-30", involves_40man_player=True, deadline=None).status
        == "unknown"
    )
    v = check_transaction(
        as_of="2026-07-30",
        involves_40man_player=True,
        deadline="2026-08-03",
        incoming_40man=2,
        outgoing_40man=1,
        open_40man_spots=0,
    )
    assert v.status == "conditional"
    assert (
        check_transaction(
            as_of="2026-07-30",
            involves_40man_player=True,
            deadline="2026-08-03",
            incoming_40man=1,
            open_40man_spots=1,
        ).status
        == "feasible"
    )


# ---- rights and qualifying offer ---------------------------------------------


def test_service_projection_by_hand():
    # 5y100d = 5*172+100 = 960 days, 60 left -> 1020, 12 short of 1032 (6y). First FA season
    # 2026+1+ceil(12/172)=2028; control through 2027.
    p = project_rights(
        service_days_now=960, days_remaining=60, season=2026, contract_end_season=2026
    )
    assert (p.service_days_end, p.fa_season, p.control_through, p.arb_status) == (
        1020,
        2028,
        2027,
        "eligible",
    )
    q = project_rights(
        service_days_now=1000, days_remaining=60, season=2026, contract_end_season=2026
    )
    assert (q.fa_season, q.control_through) == (2027, 2026)  # 1060 >= 1032: rental


def test_super_two_stays_uncertain_without_a_cutoff():
    kw = {
        "service_days_now": 340,
        "days_remaining": 60,
        "season": 2026,
        "contract_end_season": 2028,
    }  # ends at 400, between 344 and 516
    assert project_rights(**kw).arb_status == "super_two_unknown"
    assert project_rights(**kw, super_two_cutoff_days=380).arb_status == "eligible"
    assert project_rights(**kw, super_two_cutoff_days=420).arb_status == "not_eligible"
    assert (
        project_rights(
            service_days_now=300, days_remaining=0, season=2026, contract_end_season=2026
        ).arb_status
        == "not_eligible"
    )


def test_rental_with_and_without_prior_qualifying_offer():
    fresh = rental_paths(as_of=NOW, prior_qo=False)
    assert fresh["seller_keeps"]["qo"].eligible is True
    assert fresh["buyer_acquires"]["qo"].eligible is False
    assert any("during the season" in r for r in fresh["buyer_acquires"]["qo"].reasons)
    assert (
        fresh["seller_keeps"]["qo"].pick_compensation is None
        and fresh["seller_keeps"]["qo"].missing_reason
    )
    prior = rental_paths(as_of=NOW, prior_qo=True)
    assert (
        prior["seller_keeps"]["qo"].eligible is False
        and "depart_without_pick" in prior["seller_keeps"]["outcomes"]
    )
    assert rental_paths(as_of=NOW, prior_qo=None)["seller_keeps"]["qo"].eligible is None
    assert rental_paths(as_of="2011-07-31", prior_qo=False)["seller_keeps"]["qo"].eligible is False


# ---- economics ---------------------------------------------------------------


def _rental_deal(retained: int = 5 * M) -> Alternative:
    c = Contract(player_id=99, salary_usd={2026: 20 * M}, aav_usd=20 * M, end_season=2026)
    return Alternative(
        "rental",
        moves=(
            Move(c, from_club=10, to_club=20, retained_usd={2026: retained} if retained else {}),
        ),
    )


def _clubs() -> dict[int, ClubBaseline]:
    return {
        20: ClubBaseline(20, {2026: 242 * M}, 0, {2026: 150 * M}),
        10: ClubBaseline(10, {2026: 250 * M}, 2, {2026: 200 * M}),
    }


def _by_club(recs):
    return {r["club"]: r for r in recs}


def test_economics_both_clubs_by_hand():
    # 40% of the season left, 5M of 20M retained. Buyer pays (20-5)*0.4 = 6.0M; seller saves
    # the same 6.0M.
    # Tax payroll prorated, seller keeps its retained 25% share of AAV: buyer +20*0.4*0.75 =
    # 6.0M -> 242+6 = 248, 0.8M tax, first year.
    # Seller 250 - 6 = 244: at the threshold, no tax; before it was 6M over at 50% (third
    # year) = 3.0M, so incremental -3.0M.
    r = _by_club(
        economics(
            _rental_deal(),
            _clubs(),
            event_id="e1",
            deal_season=2026,
            as_of=NOW,
            fraction_remaining=0.4,
            tax_basis="prorated",
            cbt_treatment="sender_keeps_retained_share",
        )
    )
    assert r[20]["cash_delta_usd"] == 6 * M and r[20]["cash_usd"] == 156 * M
    assert r[10]["cash_delta_usd"] == -6 * M and r[10]["cash_usd"] == 194 * M
    assert (r[20]["tax_payroll_usd"], r[20]["incremental_tax_usd"]) == (248 * M, 800_000)
    assert (r[10]["tax_payroll_usd"], r[10]["incremental_tax_usd"]) == (244 * M, -3_000_000)
    assert r[10]["cbt_consecutive_status_after"] == 0 and not r[10]["reset_prevented"]
    assert r[20]["rights_remaining"]["gained"][0]["control_through"] == 2026
    assert r[10]["rights_remaining"]["lost"][0]["player_id"] == 99
    assert (
        r[20]["rule_version"] == "B-rules-v0"
        and "rate_schedule_unverified_primary" in r[20]["flags"]
    )


def test_full_aav_basis_changes_the_tax():
    # Full AAV share 0.75*20 = 15M: buyer 257M, 13M over at 20% = 2.6M.
    r = _by_club(
        economics(
            _rental_deal(),
            _clubs(),
            event_id=None,
            deal_season=2026,
            as_of=NOW,
            fraction_remaining=0.4,
            tax_basis="full_aav",
            cbt_treatment="sender_keeps_retained_share",
        )
    )
    assert r[20]["incremental_tax_usd"] == 2_600_000


def test_unresolved_cbt_treatment_is_unknown_not_zero():
    r = _by_club(
        economics(
            _rental_deal(),
            _clubs(),
            event_id=None,
            deal_season=2026,
            as_of=NOW,
            fraction_remaining=0.4,
            tax_basis="prorated",
            cbt_treatment=None,
        )
    )
    assert r[20]["tax_payroll_usd"] is None and r[20]["incremental_tax_usd"] is None
    assert "unresolved" in r[20]["missing_reason"] and r[20]["cash_delta_usd"] == 6 * M


def test_missing_baseline_is_unknown_not_zero():
    clubs = {20: ClubBaseline(20, {}, None, {})}
    r = economics(
        _rental_deal(0),
        clubs,
        event_id=None,
        deal_season=2026,
        as_of=NOW,
        fraction_remaining=0.4,
        tax_basis="prorated",
        cbt_treatment=None,
    )
    assert (
        r[0]["cash_usd"] is None
        and r[0]["incremental_tax_usd"] is None
        and r[0]["cash_delta_usd"] == 8 * M
    )


def test_cash_leg_moves_outlay_only():
    # The payer's outlay rises by the cash; the receiver's falls by it. Tax payroll does not move.
    alt = Alternative("cash", cash_legs=(CashLeg(10, 20, {2026: 3 * M}),))
    r = _by_club(
        economics(
            alt,
            _clubs(),
            event_id=None,
            deal_season=2026,
            as_of=NOW,
            fraction_remaining=1.0,
            tax_basis="prorated",
            cbt_treatment="follows_player",
        )
    )
    assert (r[20]["cash_delta_usd"], r[10]["cash_delta_usd"]) == (-3 * M, 3 * M)
    assert r[20]["tax_payroll_delta_usd"] == 0
