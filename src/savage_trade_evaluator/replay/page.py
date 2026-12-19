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


def _i(x: int | None) -> str:
    return "unknown" if x is None else str(x)


def _cash(r: dict[str, Any]) -> str:
    return f"{r['cash_delta_usd'] / 1e6:+.2f}M"


def _placeholder(it: dict[str, Any] | None) -> bool:
    return bool(it) and it["weighted_prior_ip"] == 0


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
        f"by {rec['shrinkage_fit']['k_ip']:.0f} fitted pseudo-innings; the snapshot holds no "
        f"{st['season']} in-season runs or innings):",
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
    skipped = [
        c["name"] + (" (activation date implausible)" if c.get("il_flag_unreliable") else "")
        for c in nxt
        if c["il_open_on_cutoff"]
    ]
    if it:
        out.append(
            f"- **Internal replacement:** {it['name']} ({it['starts_before_cutoff']} starts, "
            f"forecast {it['ra9_forecast']:.2f}), the next pitcher by pre-cutoff starts with no "
            f"open injured-list stint. Skipped for an open stint: {', '.join(skipped) or 'none'} "
            "(injured-list table is noisy, unverified)."
        )
        if _placeholder(it):
            close = abs(bn["ra9_forecast"] - lg_ra9) < 0.1
            near = ", also close to the league mean" if close else ""
            out.append(
                f"- **League-mean placeholder; no information:** {it['name']}'s "
                f"{it['ra9_forecast']:.2f} is the league mean standing in for no prior innings. "
                f"{bn['name']} ({bn['ra9_forecast']:.2f} on {bn['weighted_prior_ip']:.0f} prior "
                f"innings{near}) is the real stand-pat arm."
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
    if len({round(v, 2) for v in sens.values()}) == 1:
        rows_note = (
            "Equal rows mean the named arms cover every scheduled inning, so the fallback is "
            "never used."
        )
    else:
        rows_note = (
            "Rows differ because a worse fallback changes which arm covers the uncovered innings."
        )
    mid_runs = ce["by_workload"]["mid"]["runs_now"]
    out += [
        "",
        f"{st['season']} in-season starts ({bn['name']} has {bn['starts_before_cutoff']} before "
        f"the cutoff) are excluded from the forecast because the snapshot holds no {st['season']} "
        "in-season runs or "
        f"innings. The {mid_runs:.1f} runs saved (mid scenario, this season) are driven by the "
        f"forecast gap, {name} {tgt_ra9:.2f} against {bn['name']} {bn['ra9_forecast']:.2f}.",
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
        f"{rows_note} Bullpen spillover, defense and park are unknown, not estimated. "
        f"C's leg model gives {p_app} as the chance he appears at all.",
    ]
    alt = al["if_il_flag_on_first_candidate_is_wrong"]
    if alt:
        out.append(
            "If the open-stint flag on the first skipped pitcher is wrong, mid runs saved fall "
            f"to {alt['runs_saved']:.2f}."
        )
    fu = rec["future"]
    if fu["per_season"]:
        r = fu["per_season"][1]
        out.append(
            f"Later seasons, reported apart from this one: {fu['seasons_guaranteed']} guaranteed "
            f"and {fu['seasons_controlled']} controlled but not guaranteed (salary set later, "
            f"unknown); each full season is {r['innings']:.0f} innings and "
            f"{r['runs_saved']:.1f} runs saved against the league fallback, no aging."
        )
    if fu.get("option_seasons_terms_unknown"):
        yrs = ", ".join(str(y) for y in fu["option_seasons_terms_unknown"])
        out.append(f"Option seasons {yrs}: terms not in the snapshot, unknown, not zero.")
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
    tf = ru["ten_and_five"]
    qo_src = f" (source: {ru['prior_qo_source']})" if ru.get("prior_qo_source") else ""
    fu = rec["future"]
    opts = fu.get("option_seasons_terms_unknown") or []
    opt_txt = (
        f"option seasons {', '.join(str(y) for y in opts)} with unknown terms"
        if opts
        else "no option seasons recorded"
    )
    head = rec["economics"]["tax_headroom_break_even_usd"]
    tail = ec["tax_headroom_note"].split("; below it, ")[-1]
    return [
        f"## 3. Rights and control (rule version {ru['rule_version']}) [inferred from B]",
        f"First free-agent season {_i(p['fa_season'])}; control through {p['control_through']}: "
        f"{fu['seasons_guaranteed']} guaranteed season(s) after this one, "
        f"{fu['seasons_controlled']} controlled but not guaranteed, {opt_txt}. "
        f"Service-time arbitration label: {p['arb_status']} (a proxy; free-agent eligible "
        "players carry it too). "
        f"Seller qualifying-offer path: {seller_qo}{qo_src}. "
        f"Buyer path: {'; '.join(qb['reasons'])}.",
        "",
        f"Transaction verdict, actual shape: **{ru['transaction']['actual_shape']['status']}** "
        f"(deadline {ru['deadline']}). Reasons: "
        f"{'; '.join(ru['transaction']['actual_shape']['reasons'])}. 10-and-5: "
        f"{tf['status'].replace('_', ' ')} ({tf['reason']}). Not in the snapshot: "
        f"{', '.join(ru['transaction']['not_in_snapshot'])}.",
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
        f"**Tax headroom break-even: ${head:,.0f}** of room under the threshold on the "
        f"morning means no tax this season; less means {tail}. "
        + (f"Salary not known for: {', '.join(unknown_sal)}. " if unknown_sal else "")
        + ec["note"],
    ]


def _closest_note(pr: dict[str, Any]) -> str:
    top = pr["comparables"][:5]
    pit = sum(1 for c in top if (c.get("pitcher_share") or 0) >= 0.5)
    rent = sum(1 for c in top if c["is_rental"])
    return (
        f"Of the {len(top)} closest comparables, {pit} acquired mostly pitchers and {rent} were "
        "rentals, so the closest matches are mostly not rentals."
        if rent < len(top) / 2
        else f"Of the {len(top)} closest comparables, {pit} acquired mostly pitchers and "
        f"{rent} were rentals."
    )


def _scale_note(rec: dict[str, Any]) -> str:
    pr = rec["price"]
    ss = pr["scale_sensitivity"]
    c_note = (
        " An independent recompute by C (0.14 and 0.69) falls inside these ranges."
        if rec["case"] == "happ_2018_rental"
        else ""
    )
    return (
        "Both p10 and the leave-closest-out value are step functions of the neighbor weights "
        "(1 / (0.25 + distance)), and the distances depend on the pool's inter-quartile scale, "
        f"so they move between neighboring prices. Across {ss['n_variants']} scale variants "
        f"({ss['method']}), p10 runs {_f(ss['p10_min'])} to {_f(ss['p10_max'])} (headline "
        f"{pr['p10']:.2f}) and p50 without the closest runs "
        f"{_f(ss['p50_without_closest_min'])} to {_f(ss['p50_without_closest_max'])} (headline "
        f"{pr['p50_without_closest']:.2f}); treat both as unstable.{c_note} "
        "Starter status is a prior-season flag (10+ starts and starts in half his games); "
        "pitcher_share is one soft distance term, so the neighbors are generic deals unless the "
        "matched count above says otherwise."
        + (
            " C's check found the two rentals (Frieri, Cishek) are relievers and one comparable "
            "(Kinsler) acquired a hitter."
            if rec["case"] == "happ_2018_rental"
            else ""
        )
    )


def _break_even_table(rec: dict[str, Any]) -> list[str]:
    ce, pr = rec["ceiling"], rec["price"]
    wins = ce["by_workload"]["mid"]["wins_now"]
    cheap = ce["cheaper_hypothetical_wins_now"]
    d10, d50, d90 = ce["market_p10_p50_p90"]
    floor = d10
    on_baseline = pr["target_is_rental"]
    rows = [
        ("decision p10", d10),
        ("decision p50", d50),
        ("decision p90", d90),
        (
            "comparable p50 (sensitivity)" if on_baseline else "class baseline p50 (sensitivity)",
            pr["p50"] if on_baseline else pr["baseline"]["p50"],
        ),
        ("comparable p50, same agreement epoch (sensitivity)", pr["same_epoch_only"]["p50"]),
    ]
    rows = sorted((r for r in rows if r[1] is not None), key=lambda r: r[1])
    out = [
        "| Price scenario | Price (rights WAR) | Break-even weight vs stand pat | "
        f"vs cheaper starter priced at decision p10 {_f(floor)} [hypothetical] |",
        "|---|---:|---:|---:|",
    ]
    for label, price in rows:
        pat = f"{price / wins:.2f}" if wins > 0 and price > 0 else "n/a"
        ok = floor is not None and wins > cheap and price >= floor
        vs = f"{(price - floor) / (wins - cheap):.2f}" if ok else "n/a"
        out.append(f"| {label} | {price:.2f} | {pat} | {vs} |")
    return out


def _section_price(rec: dict[str, Any]) -> list[str]:
    pr = rec["price"]
    dims = ", ".join(f"{k} {v:.2f}" for k, v in pr["target_dims"].items())
    b, cov = pr["baseline"], pr["coverage_before_cutoff"]
    status = "UNPRICED" if pr["status"] == "unpriced" else "priced by comparables"
    out = [
        f"## 5. Price: **{status}** [inferred, C model {pr['model_version']}, "
        f"trained before {pr['training_cutoff']}]",
        f"Unit: {pr['unit']}. {pr['status_reason']}"
        + (
            ", so no comparable price is validated for this deal. "
            if pr["status"] == "unpriced"
            else ". "
        )
        + f"Class baseline: the {b['label']}, n {b['n']}: p10 {_f(b['p10'])}, p50 "
        f"{_f(b['p50'])}, p90 {_f(b['p90'])}; removing any one deal moves p50 between "
        f"{_f(b['loo_p50_min'])} and {_f(b['loo_p50_max'])}. "
        f"Break-evens below use {rec['ceiling']['price_basis']}: "
        + (
            "for rentals the comparable method never beat the plain rental median in the "
            "2014-2025 audit."
            if pr["target_is_rental"]
            else "for deals with control the comparable method beat the global median (C)."
        ),
        f"Interval coverage, nominal 0.80, scored only on same-class pitcher deals before the "
        f"cutoff: comparables {_f(cov['knn'])} (n {cov['knn_n']}), baseline "
        f"{_f(cov['baseline'])} (n {cov['baseline_n']}). Full-sample reference: "
        f"{cov['full_sample_reference']}.",
        "",
        f"Comparable-deal sensitivity (not the price). Target dims: {dims} (control from B; the "
        "pool uses C's seasons-played proxy, so the scales differ).",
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
        f"({pr['closest_effect']:+.2f}).** {_scale_note(rec)} Sensitivities for p50: same "
        "agreement epoch "
        f"{_f(pr['same_epoch_only']['p50'])}, C's seasons-played control proxy "
        f"{_f(pr['c_proxy_control']['p50'])}, same class of pitchers "
        f"{_f(pr['same_class_pitchers']['p50'])}. {_closest_note(pr)} Excluded: "
        f"{pr['excluded_incomplete_dimensions']} deals with missing dimensions, "
        f"{pr['exclusions']['price_unresolved']} unpriced. Prospect-tier prices do not exist "
        "before 2020, so prospect legs without MLB history are unpriced."
    )
    return out


def _section_alternatives(rec: dict[str, Any]) -> list[str]:
    al, ce, pr, led = rec["allocation"], rec["ceiling"], rec["price"], rec["ledger"]
    name = al["target_arm_mid"]["name"]
    mid = ce["by_workload"]["mid"]
    cheap = al["cheaper_hypothetical"]
    ctrl = (
        f"{ce['control_seasons_guaranteed_after_deal_season']} guaranteed + "
        f"{ce['control_seasons_not_guaranteed_after_deal_season']} controlled"
        + (" + options unknown" if ce["option_seasons_terms_unknown"] else "")
    )
    later = mid["wins_future_guaranteed"] + mid["wins_future_controlled_not_guaranteed"]
    obs = pr["actual_price_observed"]
    it = rec["staff"]["internal_replacement"]
    internal_status = (
        f"actual option; {it['name']} is a league-mean placeholder, no information"
        if _placeholder(it)
        else "actual option"
    )
    pkg = ", ".join(
        lg["name"] or lg["kind"]
        for lg in led["legs"]
        if lg["from_club"] == led["player_leg"]["to_club"]
    )
    d10, d50, d90 = ce["market_p10_p50_p90"]
    out = [
        "",
        "## 6. Alternatives side by side",
        "| Alternative | Status | Innings this season | Runs this season | Wins this season | "
        "Wins in later controlled seasons | Control after | Price (rights WAR) |",
        "|---|---|---:|---:|---:|---:|---|---|",
        "| Stand pat | actual option | 0 | 0 | 0 | 0 | 0 | 0 |",
        f"| Internal replacement | {internal_status} | 0 | 0 | 0 | 0 | 0 | 0 |",
        f"| {name}, the actual deal | actual; price {pr['status']} | {mid['innings_now']:.0f} | "
        f"{mid['runs_now']:.1f} | {mid['wins_now']:.2f} | {later:.2f} | {ctrl} | p10 {_f(d10)}, "
        f"p50 {_f(d50)}, p90 {_f(d90)} ({ce['price_basis']}; "
        f"{'not validated' if pr['status'] == 'unpriced' else 'validated by comparables'}) |",
        f"| Cheaper rental-type starter | hypothetical | "
        f"{cheap['innings']['hypothetical cheaper starter']:.0f} | {cheap['runs_saved']:.2f} | "
        f"{ce['cheaper_hypothetical_wins_now']:.2f} | 0 | 0 | at decision p10 {_f(d10)} |",
        f"| {name} plus a second prospect | hypothetical | same | same | same | same | same | "
        "decision p50 plus the added prospect |",
        f"Reported package [actual, ledger]: {pkg}. Observed price in this unit: "
        f"{_f(obs['price_war'])} ({obs['missing_reason'] or 'resolved'}; legs: "
        f"{'; '.join(obs['package'])}). Not an input.",
    ]
    return out


def _section_ceiling(rec: dict[str, Any]) -> list[str]:
    ce = rec["ceiling"]
    mid = ce["by_workload"]["mid"]
    top = ce["ceiling_surrendered_rights_war_h2_at_weight_1"]
    lo, hi = ce["by_workload"]["low"]["wins_now"], ce["by_workload"]["high"]["wins_now"]
    room = ce.get("second_prospect_max_added_war_by_weight", {})
    bind = ce.get("second_prospect_binding_alternative_by_weight", {})
    wins = mid["wins_now"]
    qs = ce["market_p10_p50_p90"]
    ws = [x / wins for x in qs if wins > 0 and x is not None and x > 0]
    span = (
        f"Against standing pat the break-even runs from {min(ws):.2f} to {max(ws):.2f} "
        f"surrendered WAR per win this season across the decision p10 to p90 "
        f"({ce['price_basis']}). "
        if ws
        else "No break-even exists because the arm adds no wins this season. "
    )
    rooms = (
        "; ".join(
            f"weight {w}: {room[w]:+.3f} WAR, bound by {bind[w].replace('_', ' ')}" for w in room
        )
        if room
        else "unknown (no price)"
    )
    later = mid["wins_future_guaranteed"] + mid["wins_future_controlled_not_guaranteed"]
    return [
        "",
        "## 7. Conditional ceiling and the fact that reverses it",
        f"**Ceiling at weight 1:** {mid['innings_now']:.0f} innings, {mid['runs_now']:.1f} runs, "
        f"{wins:.2f} wins this season ({lo:.2f} to {hi:.2f} across workloads), so a surrendered "
        f"package worth at most {top:.2f} rights WAR. Later controlled seasons add "
        f"{later:.2f} wins against the league fallback; they are a separate right, not in the "
        "weight. Weight w means one win this season equals w surrendered WAR over three "
        "seasons, undiscounted, no playoff leverage (not modeled; no title odds).",
        "**The single fact that reverses the choice is ownership's exchange rate between a win "
        f"this season and surrendered future WAR.** {span}"
        f"Room for a second prospect [hypothetical], the smaller of the room against standing "
        f"pat and against the cheaper starter: {rooms}.",
        "Formula: break-even weight vs stand pat = price / wins this season; vs the cheaper "
        "starter = (price - decision p10) / (wins this season - cheaper-starter wins). "
        "Sensitivities, not a single answer:",
        *_break_even_table(rec),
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
    if led["status"] == "partial":
        out.append("> Supplementary, partial event (unnamed PTBNL), not a sanctioned control.")
    elif (
        rec["role"] == "control"
        and rec["target_rate"]["ra9_forecast"] >= (rec["allocation"]["fallback_ra9"])
    ):
        out.append(
            "> Degenerate control (forecast equals fallback; shows nothing about calibration)."
        )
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
