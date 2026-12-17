"""Assemble one dated decision record from the merged A, B, C and D code.

Only facts known on the cutoff morning enter the record. Subsequent production sits under
``retrospective`` and is read after every decision field is final.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from savage_trade_evaluator.modeling import ti_price
from savage_trade_evaluator.replay import data as D  # noqa: N812
from savage_trade_evaluator.replay import staff
from savage_trade_evaluator.replay.cases import Case
from savage_trade_evaluator.rules import economics as econ
from savage_trade_evaluator.rules import rights, timeline, transactions
from savage_trade_evaluator.storage import trade_ledger

if TYPE_CHECKING:
    import duckdb

REPLAY_VERSION = "ti-replay-0.1"
SEED = 0
FALLBACK_SHIFTS = (0.0, 0.5, 1.0)


def _j(o: Any) -> Any:
    if isinstance(o, dict):
        return {str(k): _j(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_j(v) for v in o]
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    if isinstance(o, float) and not np.isfinite(o):
        return None
    if isinstance(o, (pd.Timestamp, date)):
        return str(o)[:10]
    return o


def ledger_block(case: Case, ledger_dir: Path, snapshot_id: str) -> dict[str, Any]:
    """The A-ledger event for the case, replayed as of the day before and the day of the deal."""
    ev = next(
        e
        for e in map(json.loads, (ledger_dir / "ledger_events.jsonl").open())
        if e["event_id"] == case.event_id
    )
    legs = [
        lg
        for lg in map(json.loads, (ledger_dir / "ledger_legs.jsonl").open())
        if lg["event_id"] == case.event_id
    ]
    eve = date.fromisoformat(case.deal_date).toordinal() - 1
    prior = date.fromordinal(eve).isoformat()
    before = trade_ledger.replay_as_of(legs, prior)
    on_day = trade_ledger.replay_as_of(legs, case.deal_date)
    target = next(lg for lg in legs if lg["player_id"] == case.player_id)
    assert ev["snapshot_id"] == snapshot_id, "ledger and snapshot differ"
    return {
        "event_id": case.event_id,
        "status": ev["status"],
        "exclusion_reason": ev["exclusion_reason"],
        "raw_text": ev["raw_text"],
        "deal_date": ev["deal_date"],
        "known_date": ev["known_date"],
        "last_effective_date": ev["last_effective_date"],
        "quality_flags": ev["quality_flags"],
        "visible_before_deal_day": len(before),
        "visible_on_deal_day": len(on_day),
        "player_leg": {
            k: target[k] for k in ("leg_id", "player_id", "from_club", "to_club", "resolved")
        },
        "legs": [
            {
                "leg_id": lg["leg_id"],
                "kind": lg["asset_kind"],
                "player_id": lg["player_id"],
                "name": lg["player_name"],
                "from_club": lg["from_club"],
                "to_club": lg["to_club"],
                "resolved": lg["resolved"],
                "flags": lg["quality_flags"],
            }
            for lg in legs
        ],
        "club_ids_match_case": sorted(ev["clubs"])
        == sorted([case.buyer.mlb_id, case.seller.mlb_id]),
    }


def staff_block(
    conn: duckdb.DuckDBPyConnection, case: Case, hist: pd.DataFrame, fit: dict[str, Any]
) -> dict[str, Any]:
    """The buyer's pre-cutoff rotation, bottleneck slot, internal replacement and rate forecasts."""
    season = int(case.deal_date[:4])
    prior = season - 1
    lg_ra9 = D.league_starter_ra9(hist, prior)
    lg_ips = D.league_ip_per_start(hist, prior)
    k = fit["k_ip"]
    sched = D.schedule(conn, case.buyer.bref, season, case.deal_date)
    starts, dropped = D.buyer_starters(conn, case.buyer.bref, season, case.deal_date)
    starts = starts[starts["starts"] >= 1].reset_index(drop=True)
    il = D.on_il(conn, [int(x) for x in starts["mlb_id"]], case.deal_date)

    def row(r: pd.Series) -> dict[str, Any]:
        ra9, w_ip = D.regressed_ra9(hist, int(r["mlb_id"]), season, k, lg_ra9)
        wl = D.workload(hist, int(r["mlb_id"]), season)
        return {
            "player_id": int(r["mlb_id"]),
            "name": r["name"],
            "starts_before_cutoff": int(r["starts"]),
            "bf_as_starter": int(r["bf_as_starter"]),
            "ra9_forecast": round(ra9, 3),
            "weighted_prior_ip": round(w_ip, 1),
            "il_open_on_cutoff": int(r["mlb_id"]) in il,
            **{kk: (None if v is None else round(v, 3)) for kk, v in wl.items()},
        }

    rows = [row(r) for _, r in starts.iterrows()]
    regulars = rows[:5]
    bottleneck = max(regulars, key=lambda x: (x["ra9_forecast"], -x["starts_before_cutoff"]))
    candidates = rows[5:]
    internal = next((c for c in candidates if not c["il_open_on_cutoff"]), None)
    return {
        "season": season,
        "record_before_cutoff": {"w": sched.wins, "l": sched.losses, "played": sched.played},
        "games_remaining": sched.remaining,
        "first_day": sched.first_day,
        "last_day": sched.last_day,
        "league_starter_ra9_prior_season": round(lg_ra9, 3),
        "league_ip_per_start_prior_season": round(lg_ips, 3),
        "regulars_by_pre_cutoff_starts": regulars,
        "bottleneck": bottleneck,
        "next_starters_by_pre_cutoff_starts": candidates[:4],
        "internal_replacement": internal,
        "unverified_il_flag_note": "il_stints is positionally matched and noisy (worker C L10)",
        "dropped": dropped,
    }


def rate_block(
    hist: pd.DataFrame, fit: dict[str, Any], player_id: int, season: int
) -> dict[str, Any]:
    """Regressed RA9 and workload for the acquired pitcher, and how thin the history is."""
    lg = D.league_starter_ra9(hist, season - 1)
    ra9, w_ip = D.regressed_ra9(hist, player_id, season, fit["k_ip"], lg)
    cheap, n_pool = D.forecast_quantile(hist, season, fit["k_ip"], D.CHEAPER_QUANTILE)
    return {
        "hypothetical_cheaper_ra9": round(cheap, 3),
        "hypothetical_cheaper_pool_n": n_pool,
        "ra9_forecast": round(ra9, 3),
        "weighted_prior_ip": round(w_ip, 1),
        "workload": D.workload(hist, player_id, season),
        "league_ra9": round(lg, 3),
        "k_ip": fit["k_ip"],
    }


def _arm(
    p: dict[str, Any], starts_left: float, lg_ips: float, scenario: str
) -> tuple[str, float, float]:
    ips = p.get("ip_per_start") or lg_ips
    share = p.get(f"avail_{scenario}")
    share = 1.0 if share is None else share
    return (p["name"], p["ra9_forecast"], staff.available_innings(starts_left, ips, share))


def allocation_block(
    case: Case, st: dict[str, Any], tgt: dict[str, Any], fallback_ra9: float
) -> dict[str, Any]:
    """Allocator results: stand pat, internal replacement, the target, cheaper arm, sensitivity."""
    lg_ips = st["league_ip_per_start_prior_season"]
    starts_left = st["games_remaining"] / D.ROTATION
    sched_ip = staff.slot_innings(st["games_remaining"], D.ROTATION, lg_ips)
    bn = st["bottleneck"]
    bn_arm = _arm(bn, starts_left, lg_ips, "mid")
    internal = st["internal_replacement"]
    int_arm = _arm(internal, starts_left, lg_ips, "mid") if internal else None
    base = [bn_arm] + ([int_arm] if int_arm else [])

    def tgt_arm(scn: str) -> tuple[str, float, float]:
        wl = tgt["workload"]
        ips = wl["ip_per_start"] or lg_ips
        share = wl[f"avail_{scn}"]
        return (
            case.player_name,
            tgt["ra9_forecast"],
            staff.available_innings(starts_left, ips, 1.0 if share is None else share),
        )

    def at(fb: float, scn: str) -> dict[str, Any]:
        return staff.allocate_slot(sched_ip, base, tgt_arm(scn), fb)

    scenarios = {s: at(fallback_ra9, s) for s in ("low", "mid", "high")}
    cheaper = ("hypothetical cheaper starter", tgt["hypothetical_cheaper_ra9"], sched_ip)
    cheap = staff.allocate_slot(sched_ip, base, cheaper, fallback_ra9)
    stand = staff.allocate_slot(sched_ip, [bn_arm], None, fallback_ra9)
    internal_only = staff.allocate_slot(sched_ip, base, None, fallback_ra9)
    sens = {
        f"fallback_plus_{s}": at(fallback_ra9 + s, "mid")["runs_saved"] for s in FALLBACK_SHIFTS
    }
    no_il_internal = None
    cands = st["next_starters_by_pre_cutoff_starts"]
    if cands and cands[0]["il_open_on_cutoff"]:
        alt = _arm(cands[0], starts_left, lg_ips, "mid")
        no_il_internal = staff.allocate_slot(sched_ip, [bn_arm, alt], tgt_arm("mid"), fallback_ra9)
    return {
        "scheduled_slot_innings": round(sched_ip, 2),
        "starts_left_in_slot": round(starts_left, 2),
        "fallback_ra9": round(fallback_ra9, 3),
        "bottleneck_arm": {"name": bn_arm[0], "ra9": bn_arm[1], "available": round(bn_arm[2], 2)},
        "internal_arm": None
        if int_arm is None
        else {"name": int_arm[0], "ra9": int_arm[1], "available": round(int_arm[2], 2)},
        "stand_pat": stand,
        "internal_replacement": internal_only,
        "target_scenarios": scenarios,
        "cheaper_hypothetical": cheap,
        "sensitivity_runs_saved_mid": sens,
        "if_il_flag_on_first_candidate_is_wrong": no_il_internal,
        "target_arm_mid": {
            "name": tgt_arm("mid")[0],
            "ra9": tgt_arm("mid")[1],
            "available": round(tgt_arm("mid")[2], 2),
        },
    }


def future_block(
    case: Case, st: dict[str, Any], tgt: dict[str, Any], fallback_ra9: float
) -> dict[str, Any]:
    """Guaranteed seasons after the deal season, against the league fallback, no aging."""
    lg_ips = st["league_ip_per_start_prior_season"]
    n = case.guaranteed_control_seasons_after
    out: dict[str, Any] = {"seasons": n, "per_season": [], "flags": []}
    if n == 0:
        return out
    wl = tgt["workload"]
    full = staff.slot_innings(D.SEASON_GAMES, D.ROTATION, lg_ips)
    starts = D.SEASON_GAMES / D.ROTATION
    for scn in ("low", "mid", "high"):
        avail = staff.available_innings(
            starts, wl["ip_per_start"] or lg_ips, wl[f"avail_{scn}"] or 1.0
        )
        a = staff.allocate_slot(
            full, [], (case.player_name, tgt["ra9_forecast"], avail), fallback_ra9
        )
        out["per_season"].append(
            {
                "scenario": scn,
                "innings": a["innings"][case.player_name],
                "runs_saved": a["runs_saved"],
            }
        )
    out["flags"] = ["future staff unknown: measured against the league fallback", "no aging curve"]
    return out


def _summ(est: ti_price.Estimate) -> dict[str, Any]:
    return {
        "p10": est.p10,
        "p50": est.p50,
        "p90": est.p90,
        "n": est.n_comparables,
        "median_distance": est.median_distance,
        "p50_without_closest": est.p50_without_closest,
        "closest_effect": est.closest_effect,
        "missing_reason": est.missing_reason,
    }


def _scale_sensitivity(tb: pd.Series, pool: pd.DataFrame, est: Any) -> dict[str, Any]:
    """Range of p10 and leave-closest-out p50 when one distance dimension counts half or double.

    The ten neighbors' weights are 1 / (0.25 + distance), and distance divides each dimension by
    the pool's inter-quartile range. A different pool or scale reorders ranks 2 to 5 and moves
    the weighted 10th percentile and the leave-one-out median between neighboring prices.
    """
    dims = list(ti_price.DIST_DIMS)
    base = (pool[dims].quantile(0.75) - pool[dims].quantile(0.25)).replace(0, 1.0).fillna(1.0)
    p10s = [est.p10]
    wos = [est.p50_without_closest]
    for dim in dims:
        for mult in (0.5, 2.0):
            scale = base.copy()
            scale[dim] = scale[dim] * mult
            e = ti_price.comparable_estimate(tb, pool, k=10, scale=scale)
            p10s.append(e.p10)
            wos.append(e.p50_without_closest)
    p10v = [v for v in p10s if v is not None]
    wov = [v for v in wos if v is not None]
    return {
        "method": "each distance dimension scaled 0.5x and 2x in turn, plus the headline",
        "p10_min": min(p10v) if p10v else None,
        "p10_max": max(p10v) if p10v else None,
        "p50_without_closest_min": min(wov) if wov else None,
        "p50_without_closest_max": max(wov) if wov else None,
        "n_variants": len(p10s),
    }


def price_block(
    case: Case, ctx: dict[str, Any], snapshot_id: str, control_seasons: int
) -> dict[str, Any]:
    """Comparable-deal price from deals known before the cutoff (worker C code, cutoff Jan 1).

    The headline target carries B's control (contract and service rule, seasons including the
    current one); the sensitivity ``c_proxy`` keeps C's seasons-played proxy for the target.
    """
    deals: pd.DataFrame = ctx["deals"]
    t = deals[(deals["event_id"] == case.event_id) & (deals["receiver"] == case.buyer.bref)]
    if t.empty:
        return {"missing_reason": "target deal row not built", "snapshot_id": snapshot_id}
    t = t.iloc[0]
    when = pd.Timestamp(case.deal_date)
    pool = deals[(deals["date"] < when)]
    excluded_later = int((deals["date"] >= when).sum())
    # comparable_estimate averages distance over non-missing dimensions only, so a deal where the
    # club acquired no MLB-history player (3 of 5 dimensions missing) matches on date and count
    # alone and wins at distance 0. Require every dimension before a deal can be a comparable.
    complete = pool[list(ti_price.DIST_DIMS)].notna().all(axis=1)
    excluded_incomplete = int((~complete).sum())
    pool = pool[complete]
    tb = t.copy()
    tb["control_left_max"] = float(control_seasons)
    est = ti_price.comparable_estimate(tb, pool, k=10)
    same = ti_price.comparable_estimate(tb, pool, k=10, same_epoch_only=True)
    proxy = ti_price.comparable_estimate(t, pool, k=10)
    cls = pool[
        (pool["is_rental"] == bool(tb["control_left_max"] <= 1)) & (pool["pitcher_share"] >= 0.5)
    ]
    subset = ti_price.comparable_estimate(tb, cls, k=min(10, max(len(cls), 1)))
    scale_sens = _scale_sensitivity(tb, pool, est)
    names = ctx["desc"]
    comps = []
    for c in est.comparables:
        m = pool[
            (pool["event_id"] == c["event_id"]) & np.isclose(pool["price_war"], c["price_war"])
        ]
        r = m.iloc[0] if len(m) else None
        comps.append(
            {
                **c,
                "buyer": None if r is None else r["receiver"],
                "description": names.get(c["event_id"]),
                "acq_war": None if r is None else r["acq_war"],
                "control_left_max": None if r is None else r["control_left_max"],
                "is_rental": None if r is None else bool(r["is_rental"]),
                "pitcher_share": None if r is None else float(r["pitcher_share"]),
                "has_ptbnl": None if r is None else bool(r["has_ptbnl"]),
            }
        )
    return {
        "unit": "expected rights-period WAR (first season + 2) of players the buyer surrendered",
        "model_version": ctx["model_version"],
        "training_cutoff": ctx["training_cutoff"],
        "target_dims": {k: _j(tb[k]) for k in ti_price.DIST_DIMS},
        "target_dims_c_proxy": {k: _j(t[k]) for k in ti_price.DIST_DIMS},
        "target_is_rental_c_proxy": bool(t["is_rental"]),
        "p10": est.p10,
        "p50": est.p50,
        "p90": est.p90,
        "n_comparables": est.n_comparables,
        "median_distance": est.median_distance,
        "p50_without_closest": est.p50_without_closest,
        "closest_effect": est.closest_effect,
        "comparables": comps,
        "exclusions": est.exclusions,
        "excluded_not_known_by_cutoff_in_pool": excluded_later,
        "excluded_incomplete_dimensions": excluded_incomplete,
        "n_rentals_among_comparables": int(sum(bool(c["is_rental"]) for c in comps)),
        "scale_sensitivity": scale_sens,
        "same_epoch_only": _summ(same),
        "c_proxy_control": _summ(proxy),
        "same_class_pitchers": {**_summ(subset), "pool_n": len(cls)},
        "missing_reason": est.missing_reason,
        "actual_price_observed": {
            "status": "actual reporting; not an input",
            "price_war": _j(t["price_war"]),
            "missing_reason": t["price_missing_reason"],
            "flags": list(t["flags"]),
            "package": list(ctx["surrendered_text"]),
        },
        "forecast_scenarios_c": ctx.get("scenarios"),
        "forecast_p_appear": ctx.get("p_appear"),
    }


def rules_block(case: Case, st: dict[str, Any]) -> dict[str, Any]:
    """B rights, qualifying-offer paths and transaction verdicts, as known on the cutoff."""
    played = st["record_before_cutoff"]["played"]
    done = round(172 * played / D.SEASON_GAMES)
    s0 = case.service_days_season_start
    proj = None
    if s0 is not None:
        p = rights.project_rights(
            service_days_now=s0 + done,
            days_remaining=172 - done,
            season=int(case.deal_date[:4]),
            contract_end_season=case.end_season,
        )
        proj = {**asdict(p), "flags": list(p.flags)}
    paths = rights.rental_paths(
        as_of=case.deal_date,
        prior_qo=None,
        free_agent_after_season=case.free_agent_after_season,
    )
    qp = {
        k: {
            "eligible": v["qo"].eligible,
            "reasons": list(v["qo"].reasons),
            "missing_reason": v["qo"].missing_reason,
            "outcomes": v["outcomes"],
        }
        for k, v in paths.items()
    }
    n_out = len(case.surrendered_names) + len(case.unresolved_assets)

    def verdict(inc: int, out: int) -> dict[str, Any]:
        v = transactions.check_transaction(
            as_of=case.deal_date,
            involves_40man_player=True,
            deadline=f"{case.deal_date[:4]}-07-31",
            incoming_40man=inc,
            outgoing_40man=out,
        )
        return {"status": v.status, "reasons": list(v.reasons)}

    return {
        "rule_version": timeline.RULE_VERSION,
        "rights_projection": proj,
        "qualifying_offer": qp,
        "prior_qo_known": False,
        "transaction": {
            "actual_shape": verdict(1, n_out),
            "cheaper_hypothetical": verdict(1, 1),
            "second_prospect_hypothetical": verdict(1, n_out + 1),
            "not_in_snapshot": [
                "no-trade clause status",
                "10-and-5 status from service with the club (not derived)",
                "40-man spots of the buyer",
            ],
        },
    }


def econ_block(case: Case, st: dict[str, Any], sal: Mapping[int, int | None]) -> dict[str, Any]:
    """Cash and tax by alternative for both clubs. Unknown inputs stay unknown."""
    season = int(case.deal_date[:4])
    last = date.fromisoformat(st["last_day"])
    first = date.fromisoformat(st["first_day"])
    deal = date.fromisoformat(case.deal_date)
    frac = (last - deal).days / ((last - first).days + 1)
    target = econ.Contract(case.player_id, dict(case.salary_usd), case.aav_usd, case.end_season)
    moves = [econ.Move(target, case.seller.mlb_id, case.buyer.mlb_id)]
    unknown = []
    for pid, nm in zip(case.surrendered_ids, case.surrendered_names, strict=True):
        s = sal.get(pid)
        if s is None:
            unknown.append(nm)
            continue
        moves.append(
            econ.Move(
                econ.Contract(pid, {season: s}, s, season), case.buyer.mlb_id, case.seller.mlb_id
            )
        )
    base = {
        c.mlb_id: econ.ClubBaseline(c.mlb_id, {season: None}, None, {season: None})
        for c in (case.buyer, case.seller)
    }
    out = econ.economics(
        econ.Alternative("actual_shape", tuple(moves)),
        base,
        event_id=str(case.event_id),
        deal_season=season,
        as_of=case.deal_date,
        fraction_remaining=frac,
    )
    recs = [
        {
            "club": r["club"],
            "season": r["season"],
            "cash_delta_usd": r["cash_delta_usd"],
            "tax_payroll_delta_usd": r["tax_payroll_delta_usd"],
            "incremental_tax_usd": r["incremental_tax_usd"],
            "missing_reason": r["missing_reason"],
            "flags": r["flags"],
            "obligations": r["obligations"],
        }
        for r in out
    ]
    return {
        "fraction_of_season_remaining": round(frac, 4),
        "actual_shape": recs,
        "players_without_known_salary": unknown + list(case.unresolved_assets),
        "stand_pat": "no change by construction; absolute payroll unknown",
        "cheaper_hypothetical": "unknown: hypothetical player has no contract",
        "second_prospect_hypothetical": (
            "actual-shape cash plus the added prospect's salary, which is unknown"
        ),
        "baseline_tax_payroll": (
            "unknown: only an end-of-season 2026 payroll scrape exists, not a cutoff-day payroll"
        ),
        "carried_cbt_status": "unknown",
        "cbt_threshold_usd": 197_000_000,
        "note": (
            "cash_delta excludes any player listed in players_without_known_salary, and "
            "surrendered players' salaries after the deal season are unknown, so seasons after "
            f"{season} overstate the buyer's cash and understate the seller's"
        ),
    }


def retrospective(conn: duckdb.DuckDBPyConnection, case: Case) -> list[dict[str, Any]]:
    """Subsequent production for every traded player. Outcome only; no decision field reads it."""
    ids = [case.player_id, *case.surrendered_ids]
    q = ",".join(str(i) for i in ids)
    y0 = int(case.deal_date[:4])
    df = conn.execute(
        f"""SELECT mlb_id, name_common, year_id, team_id, role, g, war FROM bwar_player_seasons
            WHERE mlb_id IN ({q}) AND year_id BETWEEN {y0} AND {y0 + 2}
            ORDER BY mlb_id, year_id, stint_id"""
    ).df()
    pit = conn.execute(
        f"""SELECT mlb_id, year_id, team_id, gs, ra FROM bwar_pitching
            WHERE mlb_id IN ({q}) AND year_id BETWEEN {y0} AND {y0 + 2}"""
    ).df()
    out = []
    df = df.sort_values("g", ascending=False).drop_duplicates(["mlb_id", "year_id", "team_id"])
    df = df.sort_values(["mlb_id", "year_id"])
    for _, r in df.iterrows():
        m = pit[
            (pit["mlb_id"] == r["mlb_id"])
            & (pit["year_id"] == r["year_id"])
            & (pit["team_id"] == r["team_id"])
        ]
        out.append(
            {
                "player_id": int(r["mlb_id"]),
                "name": r["name_common"],
                "season": int(r["year_id"]),
                "team": r["team_id"],
                "g": int(r["g"]),
                "war": None if pd.isna(r["war"]) else round(float(r["war"]), 2),
                "gs": None if m.empty else int(m["gs"].iloc[0]),
                "ra": None if m.empty else int(m["ra"].iloc[0]),
            }
        )
    return out


def ceiling_block(
    case: Case, alloc: dict[str, Any], fut: dict[str, Any], price: dict[str, Any]
) -> dict[str, Any]:
    """Conditional ceiling in innings, runs, wins, control years and comparable-price units."""
    sc = alloc["target_scenarios"]
    unit = {}
    for s in ("low", "mid", "high"):
        now = sc[s]["runs_saved"]
        later = next((x["runs_saved"] for x in fut["per_season"] if x["scenario"] == s), 0.0)
        unit[s] = {
            "innings_now": sc[s]["innings"][case.player_name],
            "runs_now": now,
            "wins_now": round(now / staff.RUNS_PER_WIN, 3),
            "runs_future_guaranteed": later,
            "wins_total": round((now + later) / staff.RUNS_PER_WIN, 3),
        }
    mid = unit["mid"]["wins_total"]
    p = price.get("p50")
    cheap = alloc["cheaper_hypothetical"]["runs_saved"] / staff.RUNS_PER_WIN
    out: dict[str, Any] = {
        "by_workload": unit,
        "control_seasons_guaranteed_after_deal_season": case.guaranteed_control_seasons_after,
        "ceiling_surrendered_rights_war_h2_at_weight_1": mid,
        "market_p10_p50_p90": [price.get("p10"), price.get("p50"), price.get("p90")],
        "market_p50_without_closest": price.get("p50_without_closest"),
        "weight_note": (
            "weight 1 prices one win now as one WAR of surrendered rights over three seasons, "
            "undiscounted, no playoff leverage; ownership must supply the real exchange rate"
        ),
        "status": "hypothetical" if p is None else "inferred",
    }
    out["cheaper_hypothetical_wins_now"] = round(cheap, 3)
    p10 = price.get("p10")
    if p is not None and mid > 0:
        out["break_even_weight_vs_stand_pat"] = round(p / mid, 2)
        out["clears_ceiling_at_p50_weight_1"] = bool(p <= mid)
    if p is not None and p10 is not None:
        if mid > cheap:
            out["break_even_weight_vs_cheaper"] = round((p - p10) / (mid - cheap), 2)
        out["second_prospect_max_added_war_by_weight"] = {
            str(w): round(w * (mid - cheap) - (p - p10), 3) for w in (1, 2, 3, 4)
        }
    return out
