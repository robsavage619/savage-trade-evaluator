"""Hand-calculated checks for the dated rules, rights and economics (stream B).

Arithmetic is worked in the comments so a reader can recompute without the code.
"""

from __future__ import annotations

import pytest

from savage_trade_evaluator.rules import timeline
from savage_trade_evaluator.rules.cbt import cbt_tax, incremental_cbt
from savage_trade_evaluator.rules.economics import (
    Alternative,
    CashLeg,
    ClubBaseline,
    Contract,
    Move,
    economics,
)
from savage_trade_evaluator.rules.rights import project_rights, qo_pick_compensation, rental_paths
from savage_trade_evaluator.rules.transactions import Consent, check_transaction

M = 1_000_000
NOW = "2026-07-30"


# ---- competitive balance tax -------------------------------------------------


def test_first_year_payer_242_to_248():
    # 2026 threshold 244 (Art. XXIII(B)(2), verified; an earlier note said 242). 242: tax 0.
    # 248 is 4M over at 20%: 0.8M.
    c = incremental_cbt(242 * M, 248 * M, season=2026, as_of=NOW, prior_consecutive=0)
    assert (c.before.tax_usd, c.after.tax_usd, c.incremental_tax_usd) == (0, 800_000, 800_000)
    assert c.after.consecutive_status_after == 1
    assert c.flags == ()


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
    # first-time, 50M over: 4.0M + 20M at 32% = 6.4M + 10M at 20+42.5 = 62.5% = 6.25M -> 16.65M,
    # and a draft penalty because 50M is past the second surcharge line (+40M)
    o = cbt_tax(294 * M, season=2026, as_of=NOW, prior_consecutive=0)
    assert o.tax_usd == 16_650_000 and o.draft_consequence
    # third band, third-time payer, 70M over: 20M at 50% = 10.0M, 20M at 62% = 12.4M, 20M at
    # 95% = 19.0M, 10M at 110% = 11.0M -> 52.4M (cumulative chart in Art. XXIII(B)(4)(b))
    assert cbt_tax(314 * M, season=2026, as_of=NOW, prior_consecutive=2).tax_usd == 52_400_000


def test_draft_penalty_starts_at_the_second_surcharge_line():
    # Art. XXIII(B)(4)(c): "at or above" the second surcharge threshold, 244 + 40 = 284M.
    at = cbt_tax(284 * M, season=2026, as_of=NOW, prior_consecutive=0)
    assert at.draft_consequence and at.tax_usd == 10_400_000  # 4.0M + 20M at 32% = 6.4M
    assert (
        cbt_tax(284 * M - 1, season=2026, as_of=NOW, prior_consecutive=0).draft_consequence is None
    )
    # Not in 2017: the 2017-21 text starts the penalty in the 2018 Contract Year.
    assert (
        cbt_tax(240 * M, season=2017, as_of="2017-07-31", prior_consecutive=0).draft_consequence
        is None
    )
    assert cbt_tax(237 * M, season=2018, as_of="2018-07-31", prior_consecutive=0).draft_consequence


def test_2012_and_2013_rate_ladders_differ():
    # 188M is 10M over the 178M threshold in both years (Art. XXIII(B)(2)).
    # 2012: first 20% -> 2.0M; fourth 42.5% -> 4.25M.
    # 2013: first 17.5% -> 1.75M; fourth 50% -> 5.0M.
    t12 = cbt_tax(188 * M, season=2012, as_of="2012-07-31", prior_consecutive=0)
    t13 = cbt_tax(188 * M, season=2013, as_of="2013-07-31", prior_consecutive=0)
    assert (t12.tax_usd, t13.tax_usd) == (2_000_000, 1_750_000)
    assert (
        cbt_tax(188 * M, season=2012, as_of="2012-07-31", prior_consecutive=3).tax_usd == 4_250_000
    )
    assert (
        cbt_tax(188 * M, season=2013, as_of="2013-07-31", prior_consecutive=3).tax_usd == 5_000_000
    )
    assert not t13.flags


def test_2017_phase_in_takes_the_lesser_of_new_and_the_average():
    # Art. XXIII(B)(5). First-time payer. 210M: new = 15M at 20% = 3.0M; old (189M line, 17.5%) =
    # 21M x 17.5% = 3.675M; average 3.3375M is higher, so the new 3.0M stands.
    a = cbt_tax(210 * M, season=2017, as_of="2017-07-31", prior_consecutive=0)
    assert a.tax_usd == 3_000_000 and "phase_in_2017_applied" not in a.flags
    # 240M: new = 4.0M + 6.4M + 5M at 62.5% (3.125M) = 13.525M; old = 51M x 17.5% = 8.925M;
    # average 11.225M is lower, so it applies.
    b = cbt_tax(240 * M, season=2017, as_of="2017-07-31", prior_consecutive=0)
    assert b.tax_usd == 11_225_000 and "phase_in_2017_applied" in b.flags
    assert cbt_tax(240 * M, season=2018, as_of="2018-07-31", prior_consecutive=1).flags == ()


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


def test_2007_to_2011_is_unknown_not_a_guess():
    # The 2007-11 ladder steps down one level per year under the line, which a consecutive count
    # cannot express, so no schedule is encoded.
    o = incremental_cbt(170 * M, 180 * M, season=2009, as_of="2009-07-31", prior_consecutive=1)
    assert o.incremental_tax_usd is None and "no schedule" in (o.missing_reason or "")


# ---- timeline ----------------------------------------------------------------


def test_timeline_integrity():
    rows = timeline.rows()
    ids = [r["rule_id"] for r in rows]
    assert len(ids) == len(set(ids)) >= 55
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
        r["evidence_status"]
        in {"primary_verified", "secondary_fetched", "recalled_unverified", "absent"}
        for r in rows
    )
    for r in rows:
        verified = r["evidence_status"] == "primary_verified"
        assert (
            verified == ("primary_text_not_read" not in r["quality_flags"])
            or r["rule_id"] == "R-ABSENT-PRIMARY"
        )
        if verified:
            assert "Art." in r["source_loc"] or "preamble" in r["source_loc"]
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
    # Art. VI(E)(1): the class cutoff counts only for a player with 86+ days this season.
    cut = {"super_two_cutoff_days": 380, "days_this_season": 100}
    assert project_rights(**kw, **cut).arb_status == "eligible"
    assert project_rights(**kw, super_two_cutoff_days=420, days_this_season=100).arb_status == (
        "not_eligible"
    )
    assert project_rights(**kw, super_two_cutoff_days=380, days_this_season=85).arb_status == (
        "not_eligible"
    )
    assert project_rights(**kw, super_two_cutoff_days=380, days_this_season=86).arb_status == (
        "eligible"
    )
    assert project_rights(**kw, super_two_cutoff_days=380).arb_status == "super_two_unknown"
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
    # club status not supplied: the pick is unknown, with a reason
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


def test_once_per_career_limit_starts_with_the_2017_agreement():
    # 2013: no such clause in the 2012-16 text, so a prior offer does not bar a new one, and the
    # pick is the single untiered Special Draft Choice.
    q13 = rental_paths(as_of="2013-07-31", prior_qo=True)["seller_keeps"]["qo"]
    assert q13.eligible is True and "last first-round" in (q13.pick_compensation or "")
    assert rental_paths(as_of="2013-07-31", prior_qo=None)["seller_keeps"]["qo"].eligible is True
    # 2017 on: "never previously received" bars the repeat.
    assert rental_paths(as_of="2017-07-31", prior_qo=True)["seller_keeps"]["qo"].eligible is False


def test_qo_pick_tiers_by_former_club_status():
    kw = {"as_of": NOW}
    # Art. XX(B)(4)(b): default after Competitive Balance Round B.
    default = qo_pick_compensation(
        **kw, revenue_sharing_payee=False, cbt_payor=False, total_guarantee_usd=80 * M
    )
    assert default == ("special pick after Competitive Balance Round B", None)
    # revenue-sharing payee: after round one only at a $50M guarantee or more
    hi = qo_pick_compensation(
        **kw, revenue_sharing_payee=True, cbt_payor=False, total_guarantee_usd=50 * M
    )
    lo = qo_pick_compensation(
        **kw, revenue_sharing_payee=True, cbt_payor=False, total_guarantee_usd=50 * M - 1
    )
    assert hi[0] == "special pick after the first round"
    assert lo[0] == "special pick after Competitive Balance Round B"
    # a CBT payor drops to after round four, whatever its revenue-sharing status
    for rs in (True, False):
        pick = qo_pick_compensation(
            **kw, revenue_sharing_payee=rs, cbt_payor=True, total_guarantee_usd=80 * M
        )
        assert pick[0] == "special pick after the fourth round"
    # payee with no contract size yet: unknown with a reason, never a guess
    unk = qo_pick_compensation(
        **kw, revenue_sharing_payee=True, cbt_payor=False, total_guarantee_usd=None
    )
    assert unk[0] is None and unk[1]


# ---- economics ---------------------------------------------------------------


def _rental_deal(retained: int = 5 * M) -> Alternative:
    c = Contract(player_id=99, salary_usd={2026: 20 * M}, aav_usd=20 * M, end_season=2026)
    return Alternative(
        "rental",
        moves=(
            Move(c, from_club=10, to_club=20, retained_usd={2026: retained} if retained else {}),
        ),
    )


@pytest.mark.parametrize("kept", [-1, 20 * M + 1])
def test_a_sender_keeps_between_nothing_and_the_whole_salary(kept: int) -> None:
    with pytest.raises(ValueError, match="cannot keep"):
        _rental_deal(kept)
    assert _rental_deal(20 * M).moves[0].retained_usd == {2026: 20 * M}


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
    # Tax payroll, Art. XXIII(C)(2)(b): salary follows the player by days. Buyer takes AAV x 0.4 =
    # 8.0M, and the seller's retained cash (5M x 0.4 = 2.0M) is a payment that the buyer
    # subtracts: +8.0 - 2.0 = +6.0M -> 242+6 = 248, 0.8M tax, first year. Seller: -8.0M + 2.0M
    # paid = -6.0M -> 244, at the threshold, no tax; before it was 6M over at 50% (third year)
    # = 3.0M, so incremental -3.0M.
    r = _by_club(
        economics(
            _rental_deal(),
            _clubs(),
            event_id="e1",
            deal_season=2026,
            as_of=NOW,
            fraction_remaining=0.4,
        )
    )
    assert r[20]["cash_delta_usd"] == 6 * M and r[20]["cash_usd"] == 156 * M
    assert r[10]["cash_delta_usd"] == -6 * M and r[10]["cash_usd"] == 194 * M
    assert (r[20]["tax_payroll_usd"], r[20]["incremental_tax_usd"]) == (248 * M, 800_000)
    assert (r[10]["tax_payroll_usd"], r[10]["incremental_tax_usd"]) == (244 * M, -3_000_000)
    assert r[10]["cbt_consecutive_status_after"] == 0 and not r[10]["reset_prevented"]
    assert r[20]["rights_remaining"]["gained"][0]["control_through"] == 2026
    assert r[10]["rights_remaining"]["lost"][0]["player_id"] == 99
    assert r[20]["rule_version"] == "B-rules-v0" and r[20]["flags"] == []


def test_missing_baseline_is_unknown_not_zero():
    clubs = {20: ClubBaseline(20, {}, None, {})}
    r = economics(
        _rental_deal(0),
        clubs,
        event_id=None,
        deal_season=2026,
        as_of=NOW,
        fraction_remaining=0.4,
    )
    assert (
        r[0]["cash_usd"] is None
        and r[0]["incremental_tax_usd"] is None
        and r[0]["cash_delta_usd"] == 8 * M
    )


def test_cash_credit_to_the_receiver_is_capped_at_acquired_salary():
    # Art. XXIII(C)(2)(b): the payor adds cash to its payroll; the payee subtracts it, but not
    # below zero against the salaries it took on. A 20M player moves at the start (fraction 1.0).
    # Cash 12M: buyer +20 - 12 = +8M; seller -20 + 12 = -8M.
    # Cash 25M: buyer +20 - min(25, 20) = 0; seller -20 + 25 = +5M.
    deal = _rental_deal(0)

    def tax_deltas(cash: int) -> tuple[int, int]:
        alt = Alternative(
            "cash-capped", moves=deal.moves, cash_legs=(CashLeg(10, 20, {2026: cash}),)
        )
        r = _by_club(
            economics(
                alt, _clubs(), event_id=None, deal_season=2026, as_of=NOW, fraction_remaining=1.0
            )
        )
        return r[20]["tax_payroll_delta_usd"], r[10]["tax_payroll_delta_usd"]

    assert tax_deltas(12 * M) == (8 * M, -8 * M)
    assert tax_deltas(25 * M) == (0, 5 * M)


def test_cash_without_a_player_adds_to_the_payor_only():
    # No salary acquired, so the receiver's credit is capped at 0; the payor adds 3M:
    # club 10 250 -> 253 at 50% (third year): 6M over = 3.0M, 9M over = 4.5M, increment 1.5M.
    alt = Alternative("cash", cash_legs=(CashLeg(10, 20, {2026: 3 * M}),))
    r = _by_club(
        economics(alt, _clubs(), event_id=None, deal_season=2026, as_of=NOW, fraction_remaining=1.0)
    )
    assert (r[20]["cash_delta_usd"], r[10]["cash_delta_usd"]) == (-3 * M, 3 * M)
    assert r[20]["tax_payroll_delta_usd"] == 0
    assert (r[10]["tax_payroll_delta_usd"], r[10]["incremental_tax_usd"]) == (3 * M, 1_500_000)


def test_supplied_post_assignment_aav_overrides_the_recalculation():
    # Supplied post-assignment AAV 18M x 0.5 = +9.0M for the buyer; the assignor's true-up inputs
    # are absent on a 2026 deal, so the seller's record says so instead of staying silent.
    c = Contract(
        7,
        {2026: 20 * M, 2027: 20 * M},
        aav_usd=20 * M,
        end_season=2027,
        aav_after_assignment_usd=18 * M,
    )
    alt = Alternative("two-year", moves=(Move(c, from_club=10, to_club=20),))
    r = _by_club(
        e
        for e in economics(
            alt, _clubs(), event_id=None, deal_season=2026, as_of=NOW, fraction_remaining=0.5
        )
        if e["season"] == 2026
    )
    assert r[20]["tax_payroll_delta_usd"] == 9 * M
    assert "aav_recalculated_from_cash_by_season" not in r[20]["flags"]
    assert "net_over_undercharge_inputs_missing" in r[10]["flags"]


def _three_year(**kw):
    # Salaries 10, 20, 30 (AAV 20M at signing). Trade with half of 2026 left.
    return Contract(
        7, {2026: 10 * M, 2027: 20 * M, 2028: 30 * M}, aav_usd=20 * M, end_season=2028, **kw
    )


def _by_season(club, alt, as_of=NOW):
    recs = economics(
        alt, _clubs(), event_id=None, deal_season=2026, as_of=as_of, fraction_remaining=0.5
    )
    return {e["season"]: e for e in recs if e["club"] == club}


def test_assignee_aav_is_recalculated_from_the_day_after_the_assignment():
    # Art. XXIII(C)(2)(b)(i)(A) with E(2): (10 x 0.5 + 20 + 30) / (0.5 + 1 + 1) = 22.0M.
    # Buyer payroll: 22.0 x 0.5 = +11.0M in 2026, +22.0M in 2027 and 2028 (was 10.0M, 20.0M).
    alt = Alternative("new", moves=(Move(_three_year(), from_club=10, to_club=20),))
    b = _by_season(20, alt)
    assert [b[y]["tax_payroll_delta_usd"] for y in (2026, 2027, 2028)] == [
        11 * M,
        22 * M,
        22 * M,
    ]
    assert "aav_recalculated_from_cash_by_season" in b[2026]["flags"]
    assert "all_listed_seasons_assumed_guaranteed" in b[2026]["flags"]
    # A 2028 club option stays out when the guarantee ends in 2027: (5 + 20) / 1.5 = 16.67M.
    c = _three_year(guaranteed_through=2027)
    assert _by_season(20, Alternative("opt", moves=(Move(c, from_club=10, to_club=20),)))[2026][
        "tax_payroll_delta_usd"
    ] == pytest.approx(25 * M / 1.5 * 0.5, abs=1)


def test_assignor_net_undercharge_is_spread_over_the_remaining_guaranteed_years():
    # Assignor paid 58M, was allocated 50M: Net Undercharge 8M over weights 0.5, 1, 1 (sum 2.5):
    # 1.6M, 3.2M, 3.2M added on top of the AAV it sheds (20 x 0.5 = 10M, then 20M, 20M).
    c = _three_year(paid_by_assignor_usd=58 * M, allocated_to_assignor_usd=50 * M)
    s = _by_season(10, Alternative("under", moves=(Move(c, from_club=10, to_club=20),)))
    assert [s[y]["tax_payroll_delta_usd"] for y in (2026, 2027, 2028)] == [
        round(-8.4 * M),
        round(-16.8 * M),
        round(-16.8 * M),
    ]
    assert s[2026]["true_up"][0]["kind"] == "net_undercharge"
    assert "net_over_undercharge_inputs_missing" not in s[2026]["flags"]


def test_assignor_net_overcharge_deducts_the_current_season_share_and_reports_the_rest():
    # Paid 40M, allocated 50M: Net Overcharge 10M over 2 earlier seasons plus 0.5 of this one
    # (sum 2.5). This season's 2.0M comes off payroll now; 8.0M belongs to earlier seasons.
    c = _three_year(
        paid_by_assignor_usd=40 * M,
        allocated_to_assignor_usd=50 * M,
        seasons_with_assignor_before=2,
    )
    s = _by_season(10, Alternative("over", moves=(Move(c, from_club=10, to_club=20),)))
    assert s[2026]["tax_payroll_delta_usd"] == -12 * M  # -10M AAV shed, -2.0M deducted
    assert s[2027]["tax_payroll_delta_usd"] == -20 * M
    step = s[2026]["true_up"][0]
    assert (step["deducted_now_usd"], step["prior_seasons_share_usd"]) == (2 * M, 8 * M)


def test_neither_step_applies_before_the_2022_agreement_and_nothing_is_flagged():
    alt = Alternative("old", moves=(Move(_three_year(), from_club=10, to_club=20),))
    b, s = _by_season(20, alt, "2018-07-31"), _by_season(10, alt, "2018-07-31")
    assert b[2026]["tax_payroll_delta_usd"] == 10 * M  # AAV 20M x 0.5, no recalculation
    assert b[2026]["flags"] == [] or all("aav" not in f for f in b[2026]["flags"])
    assert not any("net_over" in f for f in s[2026]["flags"])


def _final_year(f: float, **kw):
    c = Contract(7, {2026: 30 * M}, aav_usd=20 * M, end_season=2026, **kw)
    alt = Alternative("final", moves=(Move(c, from_club=10, to_club=20),))
    recs = economics(
        alt, _clubs(), event_id=None, deal_season=2026, as_of=NOW, fraction_remaining=f
    )
    return next(e for e in recs if e["club"] == 10)


def test_true_up_applies_to_the_final_year_of_a_multi_year_contract():
    # Art. XXIII(C)(2)(b)(i)(B). Final year, 40% left. Net Undercharge 30 - 22 = 8M; the only
    # remaining guaranteed year is the current one (weight 0.4 of 0.4), so all 8M lands now:
    # -(20 x 0.4) + 8 = 0.
    under = _final_year(0.4, paid_by_assignor_usd=30 * M, allocated_to_assignor_usd=22 * M)
    assert under["tax_payroll_delta_usd"] == 0
    # Net Overcharge 30 - 20 = 10M over 2 earlier seasons + 0.6 of this one: 10 x 0.6 / 2.6 =
    # 2.3077M deducted now: -8 - 2.3077 = -10.3077M.
    over = _final_year(
        0.4,
        paid_by_assignor_usd=20 * M,
        allocated_to_assignor_usd=30 * M,
        seasons_with_assignor_before=2,
    )
    assert over["tax_payroll_delta_usd"] == pytest.approx(-10.3077 * M, abs=100)
    assert "net_over_undercharge_inputs_missing" not in over["flags"]


def test_final_year_without_true_up_inputs_is_flagged_only_when_known_multi_year():
    plain = _final_year(0.4)
    assert "net_over_undercharge_inputs_missing" not in plain["flags"]  # a one-year deal
    known = _final_year(0.4, seasons_with_assignor_before=2)
    assert "net_over_undercharge_inputs_missing" in known["flags"]


def test_overcharge_with_no_assignor_seasons_gets_its_own_flag():
    r = _final_year(1.0, paid_by_assignor_usd=20 * M, allocated_to_assignor_usd=30 * M)
    assert "net_overcharge_no_assignor_seasons" in r["flags"]
    assert "net_over_undercharge_inputs_missing" not in r["flags"]
