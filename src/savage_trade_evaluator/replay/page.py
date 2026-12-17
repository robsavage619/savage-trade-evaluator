"""One-page markdown for the GM, rendered from a decision record (no new numbers computed here)."""

from __future__ import annotations

from typing import Any

LABELS = (
    "Labels: **[actual]** reporting, **[inferred]** valuation from pre-cutoff data, "
    "**[hypothetical]** invented proposal."
)


def _f(x: float | None, nd: int = 2) -> str:
    return "unknown" if x is None else f"{x:.{nd}f}"


def _rotation_rows(rows: list[dict[str, Any]]) -> list[str]:
    out = [
        "| Starter | Starts before cutoff | Forecast RA9 | Prior IP behind forecast |",
        "|---|---:|---:|---:|",
    ]
    for r in rows:
        out.append(
            f"| {r['name']} | {r['starts_before_cutoff']} | {r['ra9_forecast']:.2f} | "
            f"{r['weighted_prior_ip']:.0f} |"
        )
    return out


def _cash(r: dict[str, Any]) -> str:
    return f"{r['cash_delta_usd'] / 1e6:+.2f}M"


def _section_staff(rec: dict[str, Any]) -> list[str]:
    st, al, ce = rec["staff"], rec["allocation"], rec["ceiling"]
    name = al["target_arm_mid"]["name"]
    bn, it = st["bottleneck"], st["internal_replacement"]
    sc = al["target_scenarios"]
    rec_w, rec_l = st["record_before_cutoff"]["w"], st["record_before_cutoff"]["l"]
    thin = "; thin history, so mostly the league mean" if bn["weighted_prior_ip"] < 150 else ""
    fb, tgt_ra9 = al["fallback_ra9"], rec["target_rate"]["ra9_forecast"]
    lg_ra9 = st["league_starter_ra9_prior_season"]
    bn_note = (
        f" His forecast is no better than the league fallback {fb:.2f}, so the allocator gives "
        "him zero innings in every alternative; the fallback arm is the real marginal pitcher."
        if bn["ra9_forecast"] >= fb
        else ""
    )
    bn_from = al["stand_pat"]["innings"].get(bn["name"], 0.0)
    bn_to = sc["mid"]["innings"].get(bn["name"], 0.0)
    moves = f"; {bn['name']} goes from {bn_from:.1f} to {bn_to:.1f} innings" if bn_from else ""
    adds_nothing = (
        f"; his forecast {tgt_ra9:.2f} is no better than the fallback, so he adds nothing"
        if tgt_ra9 >= fb
        else ""
    )
    out = [
        "## 1. Bottleneck, playing time, internal replacement [inferred]",
        f"Buyer record {rec_w}-{rec_l}, {st['games_remaining']} games left. The five pitchers "
        "with the most starts before the cutoff, with an RA9 forecast (3-2-1 weighted prior three "
        f"seasons, shrunk to the league starter mean of {lg_ra9:.2f} "
        f"by {rec['shrinkage_fit']['k_ip']:.0f} fitted pseudo-innings; the snapshot holds no 2018 "
        "in-season runs or innings):",
        *_rotation_rows(st["regulars_by_pre_cutoff_starts"]),
        "",
        f"- **Bottleneck:** {bn['name']}, forecast {bn['ra9_forecast']:.2f} RA9 "
        f"({bn['weighted_prior_ip']:.0f} weighted prior innings{thin}), is the weakest forecast. "
        f"The slot has {al['scheduled_slot_innings']:.1f} scheduled innings "
        f"({al['starts_left_in_slot']:.1f} starts).{bn_note}",
        f"- **{name} takes** {sc['low']['innings'][name]:.1f} to {sc['high']['innings'][name]:.1f} "
        f"of them (mid {sc['mid']['innings'][name]:.1f}){moves}{adds_nothing}. "
        f"Forecast {tgt_ra9:.2f} RA9.",
    ]
    nxt = st["next_starters_by_pre_cutoff_starts"]
    skipped = [c["name"] for c in nxt if c["il_open_on_cutoff"]]
    if it:
        out.append(
            f"- **Internal replacement:** {it['name']} ({it['starts_before_cutoff']} starts, "
            f"forecast {it['ra9_forecast']:.2f}), the next pitcher by pre-cutoff starts with no "
            f"open injured-list stint. Skipped for an open stint: {', '.join(skipped) or 'none'} "
            "(injured-list table is noisy, unverified)."
        )
    else:
        out.append(
            "- **Internal replacement:** none verifiable; uncovered innings go to the league "
            "fallback."
        )
    out += ["", "## 2. Allocator result, one slot, rest of season [inferred]"]
    out += [
        "| Workload scenario | Innings | Runs saved | Wins (10 runs/win) |",
        "|---|---:|---:|---:|",
    ]
    for s in ("low", "mid", "high"):
        w = ce["by_workload"][s]
        out.append(
            f"| {s} (share of starts he usually makes) | {w['innings_now']:.1f} | "
            f"{w['runs_now']:.2f} | {w['wins_now']:.2f} |"
        )
    sens = al["sensitivity_runs_saved_mid"]
    p_app = _f(rec["price"].get("forecast_p_appear"))
    out += [
        "",
        f"Fallback for uncovered innings is the league starter RA9 {fb:.2f}. That league-average "
        "fallback understates runs saved for the incoming pitcher versus a real "
        "replacement-level alternative, because replacement level is worse than league average "
        "and the allocator gives no innings to any arm no better than the fallback. "
        "Sensitivity (not the answer), mid scenario:",
        "| Fallback RA9 for uncovered innings | Runs saved |",
        "|---|---:|",
        f"| {fb:.2f} (headline) | {sens['fallback_plus_0.0']:.2f} |",
        f"| {fb + 0.5:.2f} (+0.5, sensitivity) | {sens['fallback_plus_0.5']:.2f} |",
        f"| {fb + 1.0:.2f} (+1.0, sensitivity) | {sens['fallback_plus_1.0']:.2f} |",
        "Equal rows mean the named arms cover every scheduled inning, so the fallback is never "
        "used. Bullpen spillover, defense and park are unknown, not estimated. "
        f"C's leg model gives {p_app} as the chance he appears at all.",
    ]
    alt = al["if_il_flag_on_first_candidate_is_wrong"]
    if alt:
        out.append(
            "If the open-stint flag on the first skipped pitcher is wrong, mid runs saved fall "
            f"to {alt['runs_saved']:.2f}."
        )
    fu = rec["future"]
    if fu["seasons"]:
        r = fu["per_season"][1]
        out.append(
            f"Future control: {fu['seasons']} guaranteed season(s) after this one, "
            f"{r['innings']:.0f} innings and {r['runs_saved']:.1f} runs saved against the league "
            "fallback, no aging; options beyond are unknown."
        )
    return out


def _section_rules(rec: dict[str, Any]) -> list[str]:
    ru, ec, led = rec["rules"], rec["economics"], rec["ledger"]
    p = ru["rights_projection"]
    qs, qb = ru["qualifying_offer"]["seller_keeps"], ru["qualifying_offer"]["buyer_acquires"]
    seller_qo = (
        "unknown, prior offer history absent"
        if qs["eligible"] is None
        else "; ".join(qs["reasons"])
    )
    season = int(led["deal_date"][:4])
    to_club, from_club = led["player_leg"]["to_club"], led["player_leg"]["from_club"]
    buyer = next(r for r in ec["actual_shape"] if r["club"] == to_club and r["season"] == season)
    seller = next(r for r in ec["actual_shape"] if r["club"] == from_club and r["season"] == season)
    unknown_sal = ec["players_without_known_salary"]
    return [
        f"## 3. Rights and control (rule version {ru['rule_version']}) [inferred from B]",
        f"Arbitration {p['arb_status']}; first free-agent season {p['fa_season']}; control "
        f"through {p['control_through']} (guaranteed seasons after this one: "
        f"{rec['ceiling']['control_seasons_guaranteed_after_deal_season']}; options unknown). "
        f"Seller qualifying-offer path: {seller_qo}. Buyer path: {'; '.join(qb['reasons'])}. "
        f"Transaction verdict, actual shape: {ru['transaction']['actual_shape']['status']}; "
        f"not in the snapshot: {', '.join(ru['transaction']['not_in_snapshot'])}.",
        "",
        "## 4. Cash and tax exposure by alternative [inferred; unknown where marked]",
        "| Alternative | Buyer cash vs standing pat, deal season | Seller cash | Incremental tax |",
        "|---|---:|---:|---:|",
        "| Stand pat, internal replacement | no change by construction | no change | no change |",
        f"| Actual shape, reported package | {_cash(buyer)} | {_cash(seller)} | unknown |",
        "| Cheaper starter [hypothetical] | unknown | unknown | unknown |",
        "| Actual shape plus second prospect [hypothetical] | actual plus an unknown salary | "
        "same | unknown |",
        f"Tax payroll baseline and carried tax status are unknown (threshold "
        f"{ec['cbt_threshold_usd'] / 1e6:.0f}M; only a 2026 end-of-season payroll scrape exists). "
        + (f"Salary not known for: {', '.join(unknown_sal)}. " if unknown_sal else "")
        + ec["note"],
    ]


def _section_price(rec: dict[str, Any]) -> list[str]:
    pr = rec["price"]
    dims = ", ".join(f"{k} {v:.2f}" for k, v in pr["target_dims"].items())
    out = [
        f"## 5. Comparable packages [inferred, C model {pr['model_version']}, "
        f"trained before {pr['training_cutoff']}]",
        f"Unit: {pr['unit']}. Target dims: {dims} (control from B).",
        "| Closest comparables (pre-cutoff) | Date | Distance | Price | Rental |",
        "|---|---|---:|---:|---|",
    ]
    for c in pr["comparables"][:5]:
        out.append(
            f"| {c['description'][:70]} | {c['date']} | {c['distance']:.2f} | "
            f"{c['price_war']:.2f} | {c['is_rental']} |"
        )
    older = sum(1 for c in pr["comparables"] if c["cross_agreement"])
    out.append(
        f"{pr['n_comparables']} comparables, median distance {pr['median_distance']:.2f}, "
        f"{pr['n_rentals_among_comparables']} rentals, {older} from an earlier agreement epoch. "
        f"Price p10/p50/p90 = {pr['p10']:.2f} / {pr['p50']:.2f} / {pr['p90']:.2f}. "
        f"**Dropping the closest deal moves p50 to {pr['p50_without_closest']:.2f} "
        f"({pr['closest_effect']:+.2f}).** Sensitivities for p50: same agreement epoch "
        f"{_f(pr['same_epoch_only']['p50'])}, C's seasons-played control proxy "
        f"{_f(pr['c_proxy_control']['p50'])}, same class of pitchers "
        f"{_f(pr['same_class_pitchers']['p50'])}. Excluded: "
        f"{pr['excluded_incomplete_dimensions']} deals with missing dimensions, "
        f"{pr['exclusions']['price_unresolved']} unpriced. Prospect-tier prices do not exist "
        "before 2020, so prospect legs without MLB history are unpriced."
    )
    return out


def _section_alternatives(rec: dict[str, Any]) -> list[str]:
    al, ce, pr, led = rec["allocation"], rec["ceiling"], rec["price"], rec["ledger"]
    name = al["target_arm_mid"]["name"]
    mid = ce["by_workload"]["mid"]
    runs = mid["runs_now"] + mid["runs_future_guaranteed"]
    cheap = al["cheaper_hypothetical"]
    yrs = ce["control_seasons_guaranteed_after_deal_season"]
    obs = pr["actual_price_observed"]
    pkg = ", ".join(
        lg["name"] or lg["kind"]
        for lg in led["legs"]
        if lg["from_club"] == led["player_leg"]["to_club"]
    )
    out = [
        "",
        "## 6. Alternatives side by side",
        "| Alternative | Status | Innings | Runs | Wins | Control after | Price (rights WAR) |",
        "|---|---|---:|---:|---:|---:|---|",
        "| Stand pat | actual option | 0 | 0 | 0 | 0 | 0 |",
        "| Internal replacement | actual option | 0 | 0 | 0 | 0 | 0 |",
        f"| {name} at the comparable median | inferred | {mid['innings_now']:.0f} | {runs:.1f} | "
        f"{mid['wins_total']:.2f} | {yrs} yr | p10 {pr['p10']:.2f}, p50 {pr['p50']:.2f}, "
        f"p90 {pr['p90']:.2f} |",
        f"| Cheaper rental-type starter | hypothetical | "
        f"{cheap['innings']['hypothetical cheaper starter']:.0f} | {cheap['runs_saved']:.2f} | "
        f"{ce['cheaper_hypothetical_wins_now']:.2f} | 0 | at p10 {pr['p10']:.2f} |",
        f"| {name} plus a second prospect | hypothetical | same | same | same | same | "
        "p50 plus the added prospect |",
        f"Reported package [actual, ledger]: {pkg}. Observed price in this unit: "
        f"{_f(obs['price_war'])} ({obs['missing_reason'] or 'resolved'}; legs: "
        f"{'; '.join(obs['package'])}). Not an input.",
    ]
    return out


def _section_ceiling(rec: dict[str, Any]) -> list[str]:
    ce, pr = rec["ceiling"], rec["price"]
    mid = ce["by_workload"]["mid"]
    runs = mid["runs_now"] + mid["runs_future_guaranteed"]
    top = ce["ceiling_surrendered_rights_war_h2_at_weight_1"]
    n_under = sum(1 for c in pr["comparables"] if c["price_war"] <= top)
    lo, hi = ce["by_workload"]["low"]["wins_total"], ce["by_workload"]["high"]["wins_total"]
    be, bc = ce.get("break_even_weight_vs_stand_pat"), ce.get("break_even_weight_vs_cheaper")
    room = ce.get("second_prospect_max_added_war_by_weight", {}).get("1", "unknown")
    vs_pat = (
        f"At the median price the deal beats standing pat only if a win now is worth at least "
        f"{be:.2f} surrendered WAR; "
        if be
        else "No break-even exists because the arm adds no runs; "
    )
    vs_cheap = f"it beats the cheaper starter at p10 only above {bc:.2f}. " if bc else ""
    return [
        "",
        "## 7. Conditional ceiling and the fact that reverses it",
        f"**Ceiling at weight 1:** {mid['innings_now']:.0f} innings, {runs:.1f} runs, "
        f"{mid['wins_total']:.2f} wins ({lo:.2f} to {hi:.2f} across workloads), "
        f"{ce['control_seasons_guaranteed_after_deal_season']} guaranteed control season(s) after "
        f"this one. In price units that is a surrendered package worth at most {top:.2f} rights "
        f"WAR; {n_under} of {pr['n_comparables']} comparables cost that little. Weight 1 means "
        "one win now equals one surrendered WAR over three seasons, undiscounted, no playoff "
        "leverage (not modeled; no title odds).",
        "**The single fact that reverses the choice is ownership's exchange rate between a win "
        f"this season and surrendered future WAR.** {vs_pat}{vs_cheap}At weight 1 a second "
        f"prospect has maximum added value {room} WAR [hypothetical].",
    ]


def _section_retro(rec: dict[str, Any]) -> list[str]:
    seen: set[tuple[Any, ...]] = set()
    parts = []
    for r in rec["retrospective"]["rows"]:
        k = (r["player_id"], r["season"], r["team"])
        if k in seen:
            continue
        seen.add(k)
        parts.append(f"{r['name']} {r['season']} {r['team']}: {r['g']} G, {_f(r['war'])} bWAR")
    return [
        "",
        "## 8. Retrospective outcome (subsequent production; never an input)",
        "; ".join(parts) + ".",
        "",
        f"Reproduce: `python scripts/ti_replay.py {rec['case']}` with the environment in that "
        "script's docstring.",
    ]


def render(rec: dict[str, Any]) -> str:
    """Render the GM page. Hypothetical items carry the word 'hypothetical'."""
    led = rec["ledger"]
    out = [
        f"# Trade decision page: {rec['label']}",
        f"Decision date: morning of {led['deal_date']}. Snapshot `{rec['snapshot_id']}`, "
        f"{rec['version']}, ledger status **{led['status']}**. No random draws, seed not used. "
        "Replay of a past deal: inputs are only what was knowable on the morning.",
    ]
    if rec["substitution"]:
        out.append(f"> Substitution note: {rec['substitution']}")
    out += ["", LABELS, ""]
    out += _section_staff(rec)
    out.append("")
    out += _section_rules(rec)
    out.append("")
    out += _section_price(rec)
    out += _section_alternatives(rec)
    out += _section_ceiling(rec)
    out += _section_retro(rec)
    return "\n".join(out) + "\n"
