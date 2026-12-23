"""One-page markdown for the GM, rendered from a decision record (no new numbers computed here)."""

from __future__ import annotations

from typing import Any

LABELS = (
    "Labels: **[actual]** reporting, **[inferred]** valuation from pre-cutoff data, "
    "**[hypothetical]** invented proposal."
)


def _f(x: float | None, nd: int = 2) -> str:
    return "unknown" if x is None else f"{x:.{nd}f}"


def _later(x: float | None, y: float | None) -> str:
    return "unknown" if x is None or y is None else f"{x + y:.2f}"


def _i(x: int | None) -> str:
    return "unknown" if x is None else str(x)


def _usd(x: int | None) -> str:
    return "unknown" if x is None else f"${x:,.0f}"


def _cash(r: dict[str, Any]) -> str:
    return f"{r['cash_delta_usd'] / 1e6:+.2f}M"


def _line(p: dict[str, Any], season: int) -> str:
    s = p["season_line"]
    if s is None:
        return f"no closed {season} line"
    return f"{s['ra']:.0f} runs in {s['ip']:.0f} innings"


def _section_staff(rec: dict[str, Any]) -> list[str]:
    st, al, tgt = rec["staff"], rec["allocation"], rec["target_rate"]
    season, name = st["season"], tgt["name"]
    bn, it = st["bottleneck"], st["internal_replacement"]
    w = st["record_before_cutoff"]
    fit = rec["rate_fit"]
    out = [
        "## 1. The rotation that morning and the slot [inferred]",
        f"Buyer record {w['w']}-{w['l']}, {st['games_remaining']} games left. Available pitchers "
        "the buyer held, those taking turns first:",
        f"| Starter | Starts so far | Share of turns expected | Innings a start | {season} line | "
        "Forecast RA9 |",
        "|---|---:|---:|---:|---|---:|",
    ]
    for p in [*st["regulars"], tgt]:
        out.append(
            f"| {p['name']}{' (target)' if p is tgt else ''} | {p['starts_before_cutoff']} "
            f"| {p['avail_mid']:.0%} | {_f(p['ip_per_start'])} | {_line(p, season)} | "
            f"{p['ra9_forecast']:.2f} |"
        )
    out += [
        "",
        f"Forecast RA9 weighs the last three seasons 3-2-1 and a closed {season} club line like "
        f"the latest full season, with {fit['k_ip']:.0f} innings of prior. The prior is the league "
        f"starter mean, {st['league_starter_ra9_prior_season']:.2f}, plus {fit['prior_gap']:.0%} "
        "of the replacement gap for a pitcher with no history. A line is closed for a "
        "player in this deal, or for a pitcher who had already pitched for his next club, so "
        f"most of the staff has none and their {season} runs are not in these rates.",
        "",
    ]
    if st["slot_vacant"]:
        out.append("- **Slot:** vacant; fewer than five available starters.")
    else:
        out.append(
            f"- **Slot:** {bn['name']}, the weakest forecast of the five at "
            f"{bn['ra9_forecast']:.2f} RA9."
        )
    out.append(
        f"- **Next arm:** {it['name']}, {it['ra9_forecast']:.2f} RA9."
        if it
        else "- **Next arm:** nobody else on the staff had started and was available."
    )
    if st["not_available"]:
        who = ", ".join(
            f"{p['name']} ({p['roster_state'].replace('_', ' ')} since {p['roster_state_since']})"
            for p in st["not_available"]
        )
        out.append(f"- **Not available:** {who}.")
    if st["holder_not_on_record"]:
        out.append(
            "- **Left out:** no transaction says the buyer held "
            f"{', '.join(st['holder_not_on_record'])}."
        )
    pat = al["stand_pat"]
    out += [
        "",
        "## 2. Runs saved in that slot, rest of season [inferred]",
        f"The slot has {al['scheduled_slot_innings']:.1f} innings left. Innings no named arm "
        f"covers go to a replacement starter at {al['replacement_ra9']:.2f} RA9 "
        f"({st['replacement_gap_ra9']:.2f} above the league starter mean). The players "
        "surrendered are counted in wins above the same level.",
        "| Alternative | Innings by arm | Replacement innings | Runs saved | Wins |",
        "|---|---|---:|---:|---:|",
    ]

    def row(label: str, a: dict[str, Any]) -> str:
        arms = ", ".join(f"{k} {v:.1f}" for k, v in a["innings"].items()) or "none"
        rs = a["runs_saved"]
        return (
            f"| {label} | {arms} | {a['fallback_innings']:.1f} | {_f(rs or 0.0)} | "
            f"{_f((rs or 0.0) / 10)} |"
        )

    sc = al["target_scenarios"]
    out += [
        row("Stand pat", pat),
        row(f"{name}, few turns", sc["low"]),
        row(f"{name}, expected turns", sc["mid"]),
        row(f"{name}, most turns", sc["high"]),
        row("Cheaper starter, same innings [hypothetical]", al["cheaper_hypothetical"]),
        "",
        "What moves it (expected turns):",
        "| Assumption | Runs saved |",
        "|---|---:|",
    ]
    gap = st["replacement_gap_ra9"]
    out += [
        f"| Replacement is {float(g) * gap:.2f} RA9 worse than league average"
        f"{' (used)' if float(g) == 1 else ''} | {v:.2f} |"
        for g, v in al["runs_saved_by_replacement_gap"].items()
    ]
    out += [
        f"| {season} innings count {float(k):g} times{' (used)' if float(k) == 3 else ''} | "
        f"{v:.2f} |"
        for k, v in al["runs_saved_by_season_weight"].items()
    ]
    out += [f"| {k} pitches after all | {v:.2f} |" for k, v in al["if_available_after_all"].items()]
    flip, rk = al["ra9_change_reversing_order_vs_cheaper"], al["ranking"]
    out += [
        "",
        f"**Order against the cheaper starter:** {name} is {'better' if flip > 0 else 'worse'} by "
        f"{abs(flip):.3f} RA9. A change that size in either forecast reverses the order. Across "
        f"{rk['grid_points']} combinations of replacement gap and {season} weight he beats "
        f"standing pat in {rk['target_beats_standing_pat']} and the cheaper starter in "
        f"{rk['target_beats_cheaper']}.",
        "Bullpen spillover, defense and park are unknown, not estimated.",
    ]
    fu = rec["future"]
    if fu["per_season"]:
        r = fu["per_season"][1]
        out.append(
            f"Later seasons, reported apart: {fu['seasons_guaranteed']} guaranteed and "
            f"{fu['seasons_controlled']} controlled but not guaranteed; each full season is "
            f"{r['innings']:.0f} innings and {r['runs_saved']:.1f} runs saved against a "
            "replacement starter, no aging."
        )
    if fu["option_seasons_terms_unknown"]:
        yrs = ", ".join(str(y) for y in fu["option_seasons_terms_unknown"])
        out.append(f"Option seasons {yrs}: terms unknown, not zero.")
    return out


def _section_rules(rec: dict[str, Any]) -> list[str]:
    ru, ec, led, fu = rec["rules"], rec["economics"], rec["ledger"], rec["future"]
    p, tx = ru["rights_projection"], ru["transaction"]
    qs, qb = ru["qualifying_offer"]["seller_keeps"], ru["qualifying_offer"]["buyer_acquires"]
    seller_qo = (
        "unknown, prior offer history absent"
        if qs["eligible"] is None
        else "; ".join(qs["reasons"])
    )
    src = f" (source: {ru['prior_qo_source']})" if ru.get("prior_qo_source") else ""
    season = int(led["deal_date"][:4])
    leg = led["player_leg"]
    now = {r["club"]: r for r in ec["actual_shape"] if r["season"] == season}
    buyer, seller = now[leg["to_club"]], now[leg["from_club"]]
    absent = [g["what"] for g in rec["store_gaps"] if g["rows"] == 0]
    unknown_sal = ec["players_without_known_salary"]
    tax = buyer["incremental_tax_usd"]
    tf = ru["ten_and_five"]
    out = [
        f"## 3. Rights and control (rule version {ru['rule_version']}) [inferred]",
        f"First free-agent season {_i(p['fa_season'])}; control through {p['control_through']}: "
        f"{fu['seasons_guaranteed']} guaranteed season(s) after this one, "
        f"{fu['seasons_controlled']} controlled but not guaranteed. "
        f"Seller qualifying-offer path: {seller_qo}{src}. Buyer path: {'; '.join(qb['reasons'])}.",
        "",
        f"Transaction verdict: **{tx['status']}** (deadline {ru['deadline']}). "
        f"{'; '.join(tx['reasons'])}. {len(ru['outgoing_on_40man'])} outgoing player(s) had a "
        f"40-man record that season. 10-and-5: {tf['status'].replace('_', ' ')} ({tf['reason']}).",
        f"Searched for and not in the store: {'; '.join(absent) or 'nothing'}.",
        "",
        "## 4. Cash and tax [inferred; unknown where marked]",
        "| Club | Cash this season | Tax payroll change | Added tax |",
        "|---|---:|---:|---:|",
        f"| Buyer | {_cash(buyer)} | {_usd(buyer['tax_payroll_delta_usd'])} | {_usd(tax)} |",
        f"| Seller | {_cash(seller)} | {_usd(seller['tax_payroll_delta_usd'])} | "
        f"{_usd(seller['incremental_tax_usd'])} |",
    ]
    if tax is None:
        out.append(
            "Added tax needs the buyer's tax payroll and its seasons over the threshold in a row; "
            f"neither is known (threshold {_usd(ec['cbt_threshold_usd'])}). With at least "
            f"{_usd(ec['tax_headroom_break_even_usd'])} of room under it the deal adds no tax this "
            "season."
        )
    else:
        out.append(
            f"The buyer's tax payroll ends at {_usd(buyer['tax_payroll_usd'])} against a "
            f"{_usd(ec['cbt_threshold_usd'])} threshold. "
            + (
                "Without the deal it would have reset its tax rate; with the deal it does not."
                if buyer["reset_prevented"]
                else "The deal does not cost it a rate reset."
            )
        )
    if (pay := rec["season_end_cash_payroll_usd"]) is not None:
        out.append(
            f"Season-end cash payroll was {_usd(pay)}. It was known only after the deal and is not "
            "a tax payroll, so it is not an input."
        )
    if unknown_sal:
        out.append(f"Salary not known for: {', '.join(unknown_sal)}. {ec['note']}.")
    if ec.get("aav_status") == "unresolved":
        out.append(
            f"**AAV {ec['aav_note']}.** At {_usd(ec['aav_alt_usd'])} AAV the room needed would be "
            f"{_usd(ec['tax_headroom_break_even_at_alt_aav_usd'])}."
        )
    return out


def _section_price(rec: dict[str, Any]) -> list[str]:
    pr = rec["price"]
    b, obs, may = pr["band"], pr["actual_price_observed"], pr["band_if_they_may_belong"]
    out = [
        f"## 5. Market price: **{pr['status'].upper()}** [inferred]",
        f"Unit: {pr['unit']}. {pr['status_reason'][0].upper()}{pr['status_reason'][1:]}.",
    ]
    if pr["status"] == "priced":
        out.append(
            f"p10 {_f(b['p10'])}, p50 {_f(b['p50'])}, p90 {_f(b['p90'])}; the missing prices put "
            f"the median between {_f(b['p50_low'])} and {_f(b['p50_high'])}."
        )
    else:
        out += [
            "**A maximum price is not estimable for this class of deal.** Of the deals without a "
            f"price, {pr['class_unpriced_leg_has_no_grade']} sent a player with no MLB season and "
            f"no prospect grade, {pr['class_unpriced_all_legs_graded_no_map']} sent only graded "
            "prospects from years with no finished grade-to-value map, and "
            f"{pr['class_unpriced_no_player_surrendered']} sent no named player. What would fix "
            "it: dated prospect grades from before each deal, for seasons whose three-year outcome "
            "was final by this cutoff.",
        ]
    out.append(
        f"{pr['deals_left_out_control_not_on_record']} more deadline starter deals are left out "
        "because the acquired player's control is not on record. Any of them may belong here. Over "
        f"every way of placing them the median runs from {_f(may['p50_low'])} to "
        f"{_f(may['p50_high'])}. {pr['class_priced_in_part']} priced deals in the class also moved "
        "a draft pick or a player to be named, so their price counts only as a minimum."
    )
    if pr["priced_examples"]:
        out += [
            "",
            "Latest priced deals in the class (what was paid when the package could be valued):",
            "| Date | Deal | Price |",
            "|---|---|---:|",
            *(
                f"| {e['date']} | {(e['description'] or 'unknown')[:90]} | {e['price_war']:.2f} |"
                for e in pr["priced_examples"]
            ),
        ]
    legs = "; ".join(f"{lg['name'] or lg['player_id']}: {lg['reason']}" for lg in pr["target_legs"])
    out += [
        "",
        f"This package: {legs or 'no named player'}. Observed price: {_f(obs['price_war'])}"
        f"{' (' + obs['missing_reason'] + ')' if obs['missing_reason'] else ''}; not an input. "
        f"{pr['beyond_window'][0].upper()}{pr['beyond_window'][1:]}.",
    ]
    return out


def _section_ceiling(rec: dict[str, Any]) -> list[str]:
    ce = rec["ceiling"]
    head = ["", "## 6. What the deal is worth, and what decides it"]
    if ce["status"] == "blocked":
        return [
            *head,
            f"**No ceiling: the deal could not be made.** {'; '.join(ce['reasons'])}.",
        ]
    mid = ce["by_workload"]["mid"]
    lo, hi = ce["by_workload"]["low"]["wins_now"], ce["by_workload"]["high"]["wins_now"]
    top = ce["ceiling_surrendered_rights_war_h2_at_weight_1"]
    later = _later(mid["wins_future_guaranteed"], mid["wins_future_controlled_not_guaranteed"])
    out = [
        *head,
        f"**{mid['innings_now']:.0f} innings, {mid['runs_now']:.1f} runs, {mid['wins_now']:.2f} "
        f"wins this season** ({lo:.2f} to {hi:.2f} across workloads). "
        + (
            "He adds no innings, so his later seasons are unknown, not zero."
            if top is None
            else f"If one win now is worth one win of surrendered rights, the package can be worth "
            f"at most {top:.2f} WAR; at weight w, w times that."
        ),
        f"Later controlled seasons add {later} wins against a replacement starter. They are a "
        "separate right and are not in the weight.",
        "**What decides it is ownership's exchange rate between a win this season and future wins "
        "given up.** Playoff odds are not modeled, so the rate has to come from outside.",
    ]
    if ce["status"] == "unpriced":
        out.append(
            "No break-even rate or room for a second prospect is given, because the class has no "
            "market price to set them against."
        )
        return out
    p10, p50, p90 = ce["market_p10_p50_p90"]
    if "break_even_weight_vs_stand_pat" in ce:
        wins = ce["wins_now_exact"]
        out.append(
            f"At the class price the break-even weight against standing pat is "
            f"{ce['break_even_weight_vs_stand_pat']:.2f} ({p10 / wins:.2f} at p10, "
            f"{p90 / wins:.2f} at p90; median price {p50:.2f})."
        )
    if "break_even_weight_vs_cheaper" in ce:
        out.append(
            "Against the cheaper starter [hypothetical] at p10 it is "
            f"{ce['break_even_weight_vs_cheaper']:.2f}."
        )
    room = ce["second_prospect_max_added_war_by_weight"]
    bind = ce["second_prospect_binding_alternative_by_weight"]
    out.append(
        "Room for a second prospect [hypothetical]: "
        + "; ".join(
            f"weight {w}: {'none' if v < 0 else f'{v:.2f} WAR'} (bound by "
            f"{bind[w].replace('_', ' ')})"
            for w, v in room.items()
        )
        + "."
    )
    return out


def _section_switch(rec: dict[str, Any]) -> list[str]:
    sw = rec["switch_point"]
    if sw["status"] == "blocked":
        return []
    lo, hi = sw["unknown_must_add"]
    moved = ", ".join(f"{k} ({v:.2f})" for k, v in sw["moved_by"].items()) or "nothing"
    return [
        f"**Where it flips.** The trade beats the best known alternative "
        f"({sw['best_alternative'].replace('_', ' ')}) once the unknowns add up to more than "
        f"{hi:+.2f} wins, and loses below {lo:+.2f}. Between those the record cannot say.",
        f"Unknown, and not counted as zero: {'; '.join(sw['unknown'])}. Outside the number: "
        f"{'; '.join(sw['not_in_the_number'])}. The width comes from {moved}.",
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
        "## 7. Retrospective outcome (subsequent production; never an input; not a verdict)",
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
    if assumed := (rec.get("validity") or {}).get("assumptions"):
        out.append(
            "> **CONDITIONAL: the record does not confirm this trade.** Every number below holds "
            f"only if: {'; '.join(assumed)}."
        )
    if rec["substitution"]:
        out.append(f"> Substitution note: {rec['substitution']}")
    cu = rec["control_usability"]
    if cu["usable_as_control"] is False:
        out.append(
            "> **NOT USABLE AS A CONTROL; do not cite it as one.** "
            + "; ".join(cu["reasons"])
            + "."
        )
    out += ["", LABELS, ""]
    for section in (_section_staff, _section_rules, _section_price):
        out += [*section(rec), ""]
    out += _section_ceiling(rec)
    out += _section_switch(rec)
    out += _section_retro(rec)
    return "\n".join(out) + "\n"
