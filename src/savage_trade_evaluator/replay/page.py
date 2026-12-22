"""One-page markdown for the GM, rendered from a decision record (no new numbers computed here)."""

from __future__ import annotations

from typing import Any

from savage_trade_evaluator.replay.staff import RUNS_PER_WIN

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


def _span(lo: float, hi: float, nd: int = 1) -> str:
    if round(lo, nd) == round(hi, nd):
        return "the same in every workload scenario"
    return f"{lo:.{nd}f} to {hi:.{nd}f} across workloads"


def _band(rec: dict[str, Any]) -> str:
    """What the ceiling's p10/p50/p90 is: a price only when comparables validate it."""
    if rec["price"]["status"] != "unpriced":
        return "price"
    kind = "class-median" if rec["price"]["target_is_rental"] else "comparable-deal"
    return f"{kind} reference band, not a price"


def _later(x: float | None, y: float | None) -> str:
    return "unknown" if x is None or y is None else f"{x + y:.2f}"


def _room_words(v: float) -> str:
    if v < 0:
        return f"{v:+.3f} WAR: no room; the deal already costs {-v:.3f} WAR more than it returns"
    return f"{v:+.3f} WAR: a second prospect worth up to this still breaks even"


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
    moves = (
        ""
        if not bn_from
        else f"; {bn['name']} stays at {bn_from:.1f} innings"
        if round(bn_from, 1) == round(bn_to, 1)
        else f"; {bn['name']} goes from {bn_from:.1f} to {bn_to:.1f} innings"
    )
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
        f"by {rec['shrinkage_fit']['k_ip']:.0f} fitted pseudo-innings; see the data caveat at "
        "the top):",
        *_rotation_rows(st["regulars_by_pre_cutoff_starts"]),
        "",
        f"- **Bottleneck:** {bn['name']}, forecast {bn['ra9_forecast']:.2f} RA9 "
        f"({bn['weighted_prior_ip']:.0f} weighted prior innings{thin}), is the weakest forecast. "
        f"The slot has {al['scheduled_slot_innings']:.1f} scheduled innings "
        f"({al['starts_left_in_slot']:.1f} starts).{bn_note}",
        f"- **{name} takes** {sc['mid']['innings'][name]:.1f} of them in the mid scenario ("
        + _span(sc["low"]["innings"][name], sc["high"]["innings"][name])
        + f"){moves}{adds_nothing}. "
        f"Forecast {tgt_ra9:.2f} RA9.",
    ]
    nxt = st["next_starters_by_pre_cutoff_starts"]
    skipped = [
        f"{c['name']} ({c['roster_state'].replace('_', ' ')} since {c['roster_state_since']})"
        for c in nxt
        if c["roster_state"] != "available"
    ]
    if it:
        out.append(
            f"- **Internal replacement:** {it['name']} ({it['starts_before_cutoff']} starts, "
            f"forecast {it['ra9_forecast']:.2f}), the next pitcher by pre-cutoff starts with no "
            f"open injured-list stint. Skipped: {', '.join(skipped) or 'none'}."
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
        f"{bn['name']} has {bn['starts_before_cutoff']} starts before the cutoff (not in the "
        f"forecast; see the data caveat). The {mid_runs:.1f} runs saved (mid scenario, this "
        f"season) are driven by the forecast gap, {name} {tgt_ra9:.2f} against "
        f"{bn['name']} {bn['ra9_forecast']:.2f}.",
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
    if fu["per_season"] and ce.get("degenerate_zero_innings"):
        out.append(
            f"Later seasons: {fu['seasons_guaranteed']} guaranteed and {fu['seasons_controlled']} "
            "controlled but not guaranteed; their value is unknown, not zero, because the "
            "forecast gives him no innings against the league fallback."
        )
    elif fu["per_season"]:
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
        + ec["note"]
        + (
            f". **AAV {ec['aav_note']}.** At ${ec['aav_alt_usd']:,.0f} AAV the tax headroom "
            f"break-even would be ${ec['tax_headroom_break_even_at_alt_aav_usd']:,.0f}."
            if ec.get("aav_status") == "unresolved"
            else ""
        ),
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
    wins = ce["wins_now_exact"]
    cheap = ce["cheaper_hypothetical_wins_now_exact"]
    d10, d50, d90 = ce["market_p10_p50_p90"]
    floor = d10
    on_baseline = pr["target_is_rental"]
    rows = [
        ("band p10", d10),
        ("band p50", d50),
        ("band p90", d90),
        (
            "comparable p50 (sensitivity)" if on_baseline else "class baseline p50 (sensitivity)",
            pr["p50"] if on_baseline else pr["baseline"]["p50"],
        ),
        ("comparable p50, same agreement epoch (sensitivity)", pr["same_epoch_only"]["p50"]),
    ]
    rows = sorted((r for r in rows if r[1] is not None), key=lambda r: r[1])
    out = [
        f"| Reference point | {_band(rec)} (rights WAR) | Break-even weight vs stand pat | "
        f"vs cheaper starter at band p10 {_f(floor)} [hypothetical] |",
        "|---|---:|---:|---:|",
    ]
    for label, price in rows:
        pat = f"{price / wins:.2f}" if wins > 0 and price > 0 else "n/a"
        ok = floor is not None and wins > cheap and price >= floor
        vs = f"{(price - floor) / (wins - cheap):.2f}" if ok else "n/a"
        out.append(f"| {label} | {price:.2f} | {pat} | {vs} |")
    gap = (wins - cheap) * RUNS_PER_WIN
    if gap > 0:
        out.append(
            f"The vs-cheaper column rests on a {gap:.3f}-run gap between the target and the "
            "cheaper starter over the rest of the season, so small input changes move it a lot."
        )
    return out


def _what_would_price_it(rec: dict[str, Any]) -> list[str]:
    pr = rec["price"]
    dg = pr["unpriced_diagnosis"]
    if pr["status"] != "unpriced":
        return []
    legs = "; ".join(f"{lg['name'] or lg['player_id']}: {lg['reason']}" for lg in dg["target_legs"])
    bd = dg["board_seasons_in_snapshot"]
    return [
        "",
        f"**Why unpriced, and what would price it.** Same-class deadline starter deals before the "
        f"cutoff: {dg['class_deals_before_cutoff']}, of which {dg['class_deals_priced']} have a "
        f"price. A comparable price needs {dg['need_matched_of_10']} of the 10 nearest deals to "
        + (
            "be same-class: "
            + (
                "there are fewer priced same-class deals than that, so missing prices are the "
                "binding gap. "
                if dg["class_deals_priced"] < dg["need_matched_of_10"]
                else f"enough priced same-class deals exist in count, but only "
                f"{pr['n_matched_comparables']} of the 10 nearest by distance are same-class, so "
                "the matching rule binds. "
            )
        )
        + f"Of the {dg['class_deals_before_cutoff'] - dg['class_deals_priced']} unpriced, "
        f"{dg['class_unpriced_leg_has_no_grade']} surrendered a player with no MLB season "
        "before the deal year and no prospect grade, "
        f"{dg['class_unpriced_all_legs_graded_no_map']} surrendered only "
        f"graded prospects that no tier map could price at that deal's own cutoff, and "
        f"{dg['class_unpriced_no_player_surrendered']} surrendered no player (cash or a player "
        "to be named later, unknown). "
        + (
            f"Prospect-tier buckets available at the cutoff: {', '.join(dg['tier_map_buckets'])}. "
            if dg["tier_map_buckets"]
            else "No prospect-tier map exists at the cutoff. "
        )
        + (f"Prospect boards in the snapshot cover seasons {bd[0]} to {bd[1]}. " if bd else "")
        + f"This package: {legs}. Evidence that would price it: dated prospect grades "
        "(a board or ranking published before the cutoff) for the surrendered players and for "
        "the earlier deals' prospects, over enough earlier seasons that a three-season outcome "
        f"window is final by the cutoff. {dg['price_beyond_window'].capitalize()}.",
    ]


def _second_prospect_table(rec: dict[str, Any]) -> list[str]:
    tiers = rec["ceiling"].get("second_prospect_break_even_weight_by_tier")
    if not tiers:
        return []
    out = [
        "",
        "Second prospect [hypothetical], priced by grade. The added prospect is any prospect "
        "of that grade, not an identified player and not a real ask; the value is the expected "
        "WAR over the first season plus two for boarded prospects of that grade, built from "
        "boards whose window was final on January 1. Break-even weight solves w x (wins this "
        "season - alternative wins) = (band p50 + added WAR) - alternative price:",
        "| Added prospect grade | Added WAR | Break-even weight vs stand pat | "
        "vs cheaper starter [hypothetical] |",
        "|---|---:|---:|---:|",
    ]
    for b, t in tiers.items():
        vs = "n/a" if t["vs_cheaper"] is None else f"{t['vs_cheaper']:.2f}"
        pat = "n/a" if t["vs_stand_pat"] is None else f"{t['vs_stand_pat']:.2f}"
        out.append(f"| {b} | {t['added_war']:.2f} | {pat} | {vs} |")
    return out


def _section_price(rec: dict[str, Any]) -> list[str]:
    pr = rec["price"]
    dims = ", ".join(f"{k} {v:.2f}" for k, v in pr["target_dims"].items())
    b, cov = pr["baseline"], pr["coverage_before_cutoff"]
    status = "UNPRICED" if pr["status"] == "unpriced" else "priced by comparables"
    first = pr["comparables"][0] if pr["comparables"] else None
    lead = (
        f"**{pr['n_matched_comparables']} of {len(pr['comparables'])} comparables are "
        "same-class deadline starter deals.**"
        + (f" The closest is: {first['description']}" if first else "")
    )
    narrow = [
        f"{nm} {v:.2f} (n {n})"
        for nm, v, n in (
            ("comparables", cov["knn"], cov["knn_n"]),
            ("class median", cov["baseline"], cov["baseline_n"]),
        )
        if v is not None and v < 0.8
    ]
    out = [
        f"## 5. Price: **{status}** [inferred, C model {pr['model_version']}, "
        f"trained before {pr['training_cutoff']}]",
        lead,
        "",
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
        (
            "**The p10-p90 bands are too narrow:** they should hold 80% of outcomes and held "
            + ", ".join(narrow)
            + ". "
            if narrow
            else ""
        )
        + f"Coverage is scored on a different population from this deal's price: same-class "
        f"pitcher deals before the cutoff (n {cov['knn_n']} and {cov['baseline_n']}), while the "
        f"price would rest on {pr['n_matched_comparables']} matched comparables, so coverage "
        "does not validate a price for this deal. Full-sample reference: "
        f"{cov['full_sample_reference']}.",
        "",
        f"Comparable-deal sensitivity (not the price). Target dims: {dims} (control from B; the "
        "pool uses C's seasons-played proxy, so the scales differ; deadline_gap_days is "
        "measured from each season's dated deadline).",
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
    return out + _what_would_price_it(rec)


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
    later = _later(mid["wins_future_guaranteed"], mid["wins_future_controlled_not_guaranteed"])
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
    band = _band(rec)
    band_cap = band[0].upper() + band[1:]
    out = [
        "",
        "## 6. Alternatives side by side",
        "| Alternative | Status | Innings this season | Runs this season | Wins this season | "
        f"Wins in later controlled seasons | Control after | {band} (rights WAR) |",
        "|---|---|---:|---:|---:|---:|---|---|",
        "| Stand pat | actual option | 0 | 0 | 0 | 0 | 0 | 0 |",
        f"| Internal replacement | {internal_status} | 0 | 0 | 0 | 0 | 0 | 0 |",
        f"| {name}, the actual deal | actual; price {pr['status']} | {mid['innings_now']:.0f} | "
        f"{mid['runs_now']:.1f} | {mid['wins_now']:.2f} | {later} | {ctrl} | p10 {_f(d10)}, "
        f"p50 {_f(d50)}, p90 {_f(d90)} ({ce['price_basis']}) |",
        f"| Cheaper rental-type starter | hypothetical | "
        f"{cheap['innings']['hypothetical cheaper starter']:.0f} | {cheap['runs_saved']:.2f} | "
        f"{ce['cheaper_hypothetical_wins_now']:.2f} | 0 | 0 | band p10 {_f(d10)} |",
        f"| {name} plus a second prospect | hypothetical | same | same | same | same | same | "
        "band p50 plus the added prospect |",
        f"{band_cap}: section 5 found no validated price, so every figure built on this band "
        "below is a reference, not a valuation.",
        f"Reported package [actual, ledger]: {pkg}. Observed price in this unit: "
        f"{_f(obs['price_war'])} ({obs['missing_reason'] or 'resolved'}; legs: "
        f"{'; '.join(obs['package'])}). Not an input.",
    ]
    return out


def _section_ceiling(rec: dict[str, Any]) -> list[str]:
    ce = rec["ceiling"]
    band = _band(rec)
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
        f"surrendered WAR per win this season across the p10 to p90 of the {band} "
        f"({ce['price_basis']}). "
        if ws
        else "No break-even exists because the arm adds no wins this season. "
    )
    rooms = (
        "; ".join(
            f"weight {w}: {_room_words(room[w])} (bound by {bind[w].replace('_', ' ')})"
            for w in room
        )
        if room
        else "unknown (no price)"
    )
    later = _later(mid["wins_future_guaranteed"], mid["wins_future_controlled_not_guaranteed"])
    ceil_txt = (
        "a surrendered package ceiling that is unknown (the target gets 0 innings, so this is "
        "not evidence of a zero value)"
        if top is None
        else f"a surrendered package worth at most {top:.2f} rights WAR"
    )
    return [
        "",
        "## 7. Conditional ceiling and the fact that reverses it",
        f"**Ceiling at weight 1:** {mid['innings_now']:.0f} innings, {mid['runs_now']:.1f} runs, "
        f"{wins:.2f} wins this season ({_span(lo, hi, 2)}), so "
        f"{ceil_txt}. Later controlled seasons add "
        f"{later} wins against the league fallback; they are a separate right, not in the "
        "weight. Weight w means one win this season equals w surrendered WAR over three "
        "seasons, undiscounted, no playoff leverage (not modeled; no title odds).",
        "**The single fact that reverses the choice is ownership's exchange rate between a win "
        f"this season and surrendered future WAR.** {span}"
        f"Room for a second prospect [hypothetical], the smaller of the room against standing "
        f"pat and against the cheaper starter: {rooms}.",
        "What a break-even weight means: a price for three seasons of surrendered rights, "
        "divided by this season's wins only. A weight of 5 means the deal breaks even only if "
        "ownership values one win this season at 5 WAR of surrendered future value. Formula: "
        "vs stand pat = band value / wins this season; vs the cheaper starter = (band value - "
        "band p10) / (wins this season - cheaper-starter wins). Sensitivities, not a single "
        "answer:",
        *_break_even_table(rec),
        *_second_prospect_table(rec),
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
        "## 8. Retrospective outcome (subsequent production; never an input; not a verdict)",
        "Later bWAR says what happened, not whether the decision was right on the morning.",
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
    if assumed := (rec.get("validity") or {}).get("assumptions"):
        out.append(
            "> **CONDITIONAL: the record does not confirm this trade.** Every number below holds "
            f"only if: {'; '.join(assumed)}."
        )
    cu = rec["control_usability"]
    if cu["usable_as_control"] is False:
        out.append(
            "> **NOT USABLE AS A CONTROL; do not cite it as one.** "
            + "; ".join(cu["reasons"])
            + "."
        )
    season = rec["staff"]["season"]
    out += [
        "",
        f"> **Data caveat:** the snapshot holds no {season} in-season runs or innings for any "
        f"pitcher, so every forecast uses seasons before {season} only; {season} starts count "
        "toward roles, not rates.",
        "",
        LABELS,
        "",
    ]
    out += _section_staff(rec)
    out.append("")
    out += _section_rules(rec)
    out.append("")
    out += _section_price(rec)
    out += _section_alternatives(rec)
    out += _section_ceiling(rec)
    out += _section_retro(rec)
    return "\n".join(out) + "\n"
