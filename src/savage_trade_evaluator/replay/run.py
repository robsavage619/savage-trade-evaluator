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
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import pandas as pd

from savage_trade_evaluator.modeling import ti_price
from savage_trade_evaluator.replay import data as D  # noqa: N812
from savage_trade_evaluator.replay import staff
from savage_trade_evaluator.replay.cases import Case
from savage_trade_evaluator.rules import cbt, rights, timeline, trade_validity, transactions
from savage_trade_evaluator.rules import economics as econ
from savage_trade_evaluator.storage import roster_status, trade_ledger

if TYPE_CHECKING:
    import duckdb

REPLAY_VERSION = "ti-replay-0.2"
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


def validity_block(conn: duckdb.DuckDBPyConnection, case: Case) -> dict[str, Any]:
    """The shared trade check on both directions of the deal, before anything is valued.

    Raises:
        InvalidTradeError: If the record contradicts either direction.
    """
    when = date.fromisoformat(case.deal_date)
    buyer, seller = case.buyer.bref, case.seller.bref
    sides = [(buyer, seller, [case.player_id]), (seller, buyer, list(case.surrendered_ids))]
    checks = [
        trade_validity.check_trade(conn, receiver=r, sender=s, player_ids=ids, when=when)
        for r, s, ids in sides
        if ids
    ]
    if refused := tuple(x for c in checks for x in c.refusals):
        raise trade_validity.InvalidTradeError(refused)
    return {
        "status": "unverified" if any(c.assumptions for c in checks) else "valid",
        "assumptions": [x for c in checks for x in c.assumptions],
        "control": {p: asdict(e) for c in checks for p, e in c.control.items()},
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
    lists = roster_status.roster_status(conn, [int(x) for x in starts["mlb_id"]], case.deal_date)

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
            "roster_state": lists[int(r["mlb_id"])].state,
            "roster_state_since": _j(lists[int(r["mlb_id"])].since),
            **{kk: (None if v is None else round(v, 3)) for kk, v in wl.items()},
        }

    rows = [row(r) for _, r in starts.iterrows()]
    regulars = rows[:5]
    bottleneck = max(regulars, key=lambda x: (x["ra9_forecast"], -x["starts_before_cutoff"]))
    candidates = rows[5:]
    internal = next((c for c in candidates if c["roster_state"] == "available"), None)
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
    if cands and cands[0]["roster_state"] != "available":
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


def control_seasons(case: Case, control_through: int) -> dict[str, int]:
    """Seasons of control after the deal season, by kind.

    Guaranteed seasons are under contract; controlled-not-guaranteed are arbitration or reserve
    years whose salary is set later. Club options are not counted.
    """
    total = max(0, control_through - int(case.deal_date[:4]))
    g = min(case.guaranteed_control_seasons_after, total)
    return {"guaranteed": g, "controlled_not_guaranteed": total - g}


def future_block(
    case: Case, st: dict[str, Any], tgt: dict[str, Any], fallback_ra9: float, control_through: int
) -> dict[str, Any]:
    """One full future season against the league fallback (no aging), and its control seasons.

    Reported apart from this season, never summed into it.
    """
    lg_ips = st["league_ip_per_start_prior_season"]
    cs = control_seasons(case, control_through)
    out: dict[str, Any] = {
        "seasons_guaranteed": cs["guaranteed"],
        "seasons_controlled": cs["controlled_not_guaranteed"],
        "option_seasons_terms_unknown": list(case.option_seasons),
        "per_season": [],
        "flags": [],
    }
    if cs["guaranteed"] + cs["controlled_not_guaranteed"] == 0:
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
    out["flags"] = [
        "future staff unknown: measured against the league fallback",
        "no aging curve",
        "salary in controlled-not-guaranteed seasons is set later and unknown",
    ]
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


MIN_MATCHED_COMPARABLES = 5  # of the 10 neighbors, same class deadline starter deals
MIN_BASELINE_N = 10
DEADLINE_MONTHS = (7, 8)


def class_baseline(pool: pd.DataFrame, *, is_rental: bool) -> dict[str, Any]:
    """Plain median and 10th/90th percentiles of priced pitcher deals in the target's class.

    The stronger baseline for rentals (agent 3 audit: comparable kNN never beat it out of time).
    ``loo_p50_min``/``max`` are the medians after removing each deal in turn.
    """
    m = (
        pool["price_war"].notna()
        & (pool["is_rental"].astype(bool) == is_rental)
        & (pool["pitcher_share"] >= 0.5)
    )
    v = pool.loc[m, "price_war"].to_numpy(dtype=float)
    out: dict[str, Any] = {
        "label": ("rental" if is_rental else "control") + "-pitcher median of earlier deals",
        "n": len(v),
    }
    if len(v) == 0:
        return {
            **out,
            "p10": None,
            "p50": None,
            "p90": None,
            "loo_p50_min": None,
            "loo_p50_max": None,
        }
    loo = [float(np.median(np.delete(v, i))) for i in range(len(v))] if len(v) > 1 else []
    return {
        **out,
        "p10": float(np.quantile(v, 0.1)),
        "p50": float(np.median(v)),
        "p90": float(np.quantile(v, 0.9)),
        "loo_p50_min": min(loo) if loo else None,
        "loo_p50_max": max(loo) if loo else None,
    }


def _matched(c: dict[str, Any], is_rental: bool) -> bool:
    return (
        c.get("is_rental") is is_rental
        and bool(c.get("acq_starter"))
        and (c.get("pitcher_share") or 0) >= 0.5
        and int(str(c["date"])[5:7]) in DEADLINE_MONTHS
    )


def coverage_before_cutoff(
    deals: pd.DataFrame, when: pd.Timestamp, *, is_rental: bool
) -> dict[str, Any]:
    """Out-of-time p10-p90 coverage of kNN and the class baseline (nominal 0.80).

    Scored on same-class pitcher deals dated before the cutoff, each priced only from deals
    dated before it.
    """
    dims = list(ti_price.DIST_DIMS)
    priced = deals[deals["price_war"].notna() & (deals["date"] < when)]
    tg = cast(
        pd.DataFrame,
        priced[
            (priced["is_rental"].astype(bool) == is_rental)
            & (priced["pitcher_share"] >= 0.5)
            & (priced["season"] >= 2014)
        ],
    )
    hit: dict[str, list[bool]] = {"knn": [], "baseline": []}
    for _, t in tg.iterrows():
        past = cast(
            pd.DataFrame,
            deals[(deals["date"] < t["date"]) & (deals["event_id"] != t["event_id"])],
        )
        y = float(cast(float, t["price_war"]))
        comp = cast(pd.DataFrame, past[past[dims].notna().all(axis=1)])
        e = ti_price.comparable_estimate(t, comp, k=10)
        if e.p10 is not None and e.p90 is not None:
            hit["knn"].append(e.p10 <= y <= e.p90)
        b = class_baseline(past, is_rental=is_rental)
        if b["n"] >= MIN_BASELINE_N:
            hit["baseline"].append(b["p10"] <= y <= b["p90"])
    return {
        "nominal": 0.8,
        "knn": None if not hit["knn"] else round(float(np.mean(hit["knn"])), 3),
        "knn_n": len(hit["knn"]),
        "baseline": None if not hit["baseline"] else round(float(np.mean(hit["baseline"])), 3),
        "baseline_n": len(hit["baseline"]),
        "full_sample_reference": (
            "rental targets 2014-2025 (later than most cutoffs; context, not an input): kNN 0.67, "
            "rental median 0.78, rental-pitcher median 0.77 (agent 3 price_audit.json)"
        ),
    }


def _leg_reason(
    leg: dict[str, Any], tier_map: dict[str, float], boards: list[int] | None, year: int
) -> str:
    """Why one surrendered leg has no value, or how it was valued."""
    if leg["value"] is not None:
        return f"valued {leg['value']:.2f} WAR via {leg['value_src']}"
    if leg["has_mlb_history"]:
        return "has MLB history but the leg model gave no value"
    seasons = f"no MLB season before {year}"
    if leg["fv"] is None:
        span = "" if not boards else f" (boards in the snapshot: {boards[0]} to {boards[1]})"
        return f"{seasons} and no grade on the {leg['board_season']} board{span}"
    if not tier_map:
        return (
            f"{seasons}; graded FV {leg['fv']:.0f} on the {leg['board_season']} board, but "
            "no prospect-tier map exists at the cutoff (a map needs boards whose three-season "
            "outcome window was final on January 1)"
        )
    return f"{seasons}; graded FV {leg['fv']:.0f} but the tier map has no matching bucket"


def unpriced_diagnosis(
    case: Case,
    ctx: dict[str, Any],
    when: pd.Timestamp,
    *,
    target_rental: bool,
) -> dict[str, Any]:
    """Why a case is unpriced and what evidence would price it.

    Counts same-class deadline starter deals known before the cutoff (the population a
    comparable price must lean on), splits the unpriced ones by whether every unresolved leg
    carried a prospect grade, and lists the target package's own legs.
    """
    deals: pd.DataFrame = ctx["deals"]
    tier_map: dict[str, float] = ctx.get("tier_map") or {}
    boards = ctx.get("board_seasons")
    pre = cast(pd.DataFrame, deals[deals["date"] < when])
    complete = pre[list(ti_price.DIST_DIMS)].notna().all(axis=1)
    is_class = (
        complete
        & (pre["is_rental"].astype(bool) == target_rental)
        & (pre["pitcher_share"] >= 0.5)
        & pre["acq_starter"].astype(bool)
        & pre["date"].dt.month.isin(DEADLINE_MONTHS)
    )
    cls = cast(pd.DataFrame, pre[is_class])
    unp = cast(pd.DataFrame, cls[cls["price_war"].isna()])
    reason = unp["price_missing_reason"].fillna("").astype(str)
    unresolved = reason.str.startswith("surrendered_legs_unresolved")
    ungraded = unresolved & (unp["n_unres_ungraded"] > 0)
    graded_only = unresolved & (unp["n_unres_ungraded"] == 0) & (unp["n_unres_graded"] > 0)
    legs = [
        {
            "player_id": g["player_id"],
            "name": g["name"],
            "reason": _leg_reason(g, tier_map, boards, when.year),
        }
        for g in ctx.get("surrendered_legs", [])
    ]
    return {
        "class_deals_before_cutoff": len(cls),
        "class_deals_priced": int(np.count_nonzero(cls["price_war"].notna())),
        "class_unpriced_leg_has_no_grade": int(ungraded.sum()),
        "class_unpriced_all_legs_graded_no_map": int(graded_only.sum()),
        "class_unpriced_no_player_surrendered": int(
            reason.str.startswith("no_player_surrendered").sum()
        ),
        "need_matched_of_10": MIN_MATCHED_COMPARABLES,
        "tier_map_buckets": sorted(tier_map),
        "board_seasons_in_snapshot": boards,
        "target_legs": legs,
        "price_beyond_window": (
            "the h=2 unit stops two seasons after the deal; rights after that are unpriced, "
            "so a young prospect reads as nearly free"
        ),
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
                "acq_starter": None if r is None else bool(r.get("acq_starter", False)),
            }
        )
    target_rental = bool(tb["control_left_max"] <= 1)
    n_matched = sum(_matched(c, target_rental) for c in comps)
    priced_pre = cast(pd.DataFrame, deals[(deals["date"] < when)])
    baseline = class_baseline(priced_pre, is_rental=target_rental)
    status = "priced" if n_matched >= MIN_MATCHED_COMPARABLES else "unpriced"
    return {
        "status": status,
        "status_reason": (
            f"{n_matched} of {len(comps)} comparables are same-class deadline starter deals "
            f"(need {MIN_MATCHED_COMPARABLES})"
        ),
        "target_is_rental": target_rental,
        "n_matched_comparables": n_matched,
        "unpriced_diagnosis": unpriced_diagnosis(
            case, ctx, cast(pd.Timestamp, when), target_rental=target_rental
        ),
        "baseline": baseline,
        "coverage_before_cutoff": coverage_before_cutoff(
            deals, cast(pd.Timestamp, when), is_rental=target_rental
        ),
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


def ten_and_five(case: Case, days_into_season: int) -> dict[str, str]:
    """Whether 10-and-5 consent applies.

    Not applicable with under 10 years of service on the cutoff or under 5 years with the
    seller; otherwise unknown, because the snapshot has no record.
    """
    s0 = case.service_days_season_start
    if s0 is not None and s0 + days_into_season < 10 * rights.DAYS_PER_YEAR:
        yrs = (s0 + days_into_season) / rights.DAYS_PER_YEAR
        return {"status": "not_applicable", "reason": f"{yrs:.2f} service years on the cutoff"}
    if case.joined_seller is not None:
        yrs = (date.fromisoformat(case.deal_date) - date.fromisoformat(case.joined_seller)).days
        if yrs < 5 * 365:
            return {
                "status": "not_applicable",
                "reason": f"with the seller since {case.joined_seller}, under 5 years",
            }
    return {"status": "unknown", "reason": "service with the club not derivable from the snapshot"}


def transaction_verdict(
    case: Case, *, as_of: str, incoming: int, outgoing: int, ten_five: str = "unknown"
) -> dict[str, Any]:
    """B's transaction check with the case's dated deadline and every consent it needs."""
    consents = [transactions.Consent(case.player_id, "no_trade_clause", case.no_trade_record)]
    if ten_five == "unknown":
        consents.append(transactions.Consent(case.player_id, "10_and_5", None))
    v = transactions.check_transaction(
        as_of=as_of,
        involves_40man_player=True,
        deadline=case.deadline or None,
        consents=tuple(consents),
        incoming_40man=incoming,
        outgoing_40man=outgoing,
    )
    return {"status": v.status, "reasons": list(v.reasons)}


def control_usability(case: Case, *, ledger_status: str, innings_mid: float) -> dict[str, Any]:
    """Whether a control case can be cited as a calibration control, and why not."""
    if case.role != "control":
        return {"usable_as_control": None, "reasons": ["not a control case"]}
    reasons = []
    if ledger_status != "complete":
        reasons.append(f"ledger status {ledger_status}: the package is not fully identified")
    if innings_mid == 0:
        reasons.append(
            "degenerate: the allocator gives the target 0 innings, so the ceiling and later "
            "rights are unknown, not zero"
        )
    return {"usable_as_control": not reasons, "reasons": reasons}


def decision_price(price: dict[str, Any]) -> dict[str, Any]:
    """The price the ceiling uses.

    Rentals use the class baseline (comparables never beat it out of time); other deals use the
    comparable estimate (it beat the global median on long-control deals, C/results.json). Either
    way the record's ``status`` says whether it is validated.
    """
    if price.get("target_is_rental"):
        b = price.get("baseline") or {}
        return {
            "basis": b.get("label"),
            "p10": b.get("p10"),
            "p50": b.get("p50"),
            "p90": b.get("p90"),
            "p50_without_closest": None,
        }
    return {
        "basis": "comparable deals (k = 10)",
        "p10": price.get("p10"),
        "p50": price.get("p50"),
        "p90": price.get("p90"),
        "p50_without_closest": price.get("p50_without_closest"),
    }


def rules_block(case: Case, st: dict[str, Any]) -> dict[str, Any]:
    """B rights, qualifying-offer paths and transaction verdicts, as known on the cutoff."""
    season = int(case.deal_date[:4])
    played = st["record_before_cutoff"]["played"]
    done = round(172 * played / D.SEASON_GAMES)
    s0 = case.service_days_season_start
    if s0 is not None:
        p = rights.project_rights(
            service_days_now=s0 + done,
            days_remaining=172 - done,
            season=season,
            contract_end_season=case.end_season,
        )
        proj: dict[str, Any] = {**asdict(p), "flags": list(p.flags)}
    else:
        proj = {
            "service_days_end": None,
            "arb_status": "unknown",
            "fa_season": case.end_season + 1 if case.free_agent_after_season else None,
            "control_through": case.end_season,
            "flags": ["service_days_unknown: control from the contract term"],
        }
    paths = rights.rental_paths(
        as_of=case.deal_date,
        prior_qo=case.prior_qo,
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
    tf = ten_and_five(case, done)

    def verdict(out_n: int) -> dict[str, Any]:
        return transaction_verdict(
            case, as_of=case.deal_date, incoming=1, outgoing=out_n, ten_five=tf["status"]
        )

    return {
        "rule_version": timeline.RULE_VERSION,
        "rights_projection": proj,
        "qualifying_offer": qp,
        "prior_qo_known": case.prior_qo is not None,
        "prior_qo_source": case.prior_qo_source,
        "ten_and_five": tf,
        "deadline": case.deadline,
        "transaction": {
            "actual_shape": verdict(n_out),
            "cheaper_hypothetical": verdict(1),
            "second_prospect_hypothetical": verdict(n_out + 1),
            "not_in_snapshot": [
                "no-trade clause status",
                "40-man spots of the buyer",
                "restricted-list status of the buyer's starters",
            ],
        },
    }


def econ_block(
    case: Case, calendar: tuple[str, str], sal: Mapping[int, int | None]
) -> dict[str, Any]:
    """Cash and tax by alternative for both clubs. Unknown inputs stay unknown.

    ``calendar`` is the league pay season (first, last day). ``tax_headroom_break_even_usd`` is
    the buyer's added tax payroll this season: with at least that much room under the threshold
    the deal adds no tax; with less it adds tax on the overage at a rate set by the club's
    carried status (unknown) and can prevent a reset.
    """
    season = int(case.deal_date[:4])
    first, last = (date.fromisoformat(x) for x in calendar)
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
    buyer_now = next(r for r in recs if r["club"] == case.buyer.mlb_id and r["season"] == season)
    threshold = cbt.cbt_tax(0, season=season, as_of=case.deal_date, prior_consecutive=0)
    alt = (
        None
        if case.aav_alt_usd is None
        else buyer_now["tax_payroll_delta_usd"] + round((case.aav_alt_usd - case.aav_usd) * frac)
    )
    return {
        "pay_calendar": list(calendar),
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
        "cbt_threshold_usd": threshold.threshold_usd,
        "tax_headroom_break_even_usd": buyer_now["tax_payroll_delta_usd"],
        "aav_status": "unresolved" if case.aav_note else "resolved",
        "aav_note": case.aav_note,
        "aav_alt_usd": case.aav_alt_usd,
        "tax_headroom_break_even_at_alt_aav_usd": alt,
        "tax_headroom_note": (
            "room under the threshold at which the deal adds no tax this season; below it, tax "
            "on the overage at the carried rate (unknown) and a possible lost reset next season"
            + (
                "; excludes surrendered players with unknown salary, so it is an upper bound"
                if unknown
                else ""
            )
        ),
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
    case: Case,
    alloc: dict[str, Any],
    fut: dict[str, Any],
    price: dict[str, Any],
    tier_map: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Conditional ceiling: this season's innings, runs and wins; later seasons apart.

    Break-even weights divide price by this season's wins only. The room for a second prospect
    at weight w is the minimum, over standing pat and the hypothetical cheaper starter (priced at
    p10), of w x (target wins - alternative wins) - (target price - alternative price).
    ``price`` carries the decision quantiles p10/p50/p90 (None when unpriced). ``tier_map``
    (expected WAR by prospect grade bucket, when one exists at the cutoff) prices the added
    prospect of the second-prospect hypothetical: the break-even weight then solves
    w x (target wins - alternative wins) = (target price + v) - alternative price.
    """
    sc = alloc["target_scenarios"]
    n_g = fut.get("seasons_guaranteed", 0)
    n_c = fut.get("seasons_controlled", 0)
    unit = {}
    for s in ("low", "mid", "high"):
        now = sc[s]["runs_saved"]
        per = next((x["runs_saved"] for x in fut["per_season"] if x["scenario"] == s), 0.0)
        unit[s] = {
            "innings_now": sc[s]["innings"][case.player_name],
            "runs_now": now,
            "wins_now": round(now / staff.RUNS_PER_WIN, 3),
            "runs_future_guaranteed": round(per * n_g, 3),
            "wins_future_guaranteed": round(per * n_g / staff.RUNS_PER_WIN, 3),
            "runs_future_controlled_not_guaranteed": round(per * n_c, 3),
            "wins_future_controlled_not_guaranteed": round(per * n_c / staff.RUNS_PER_WIN, 3),
        }
    # exact, not the 3-decimal wins_now: a small wins gap divided into a price skews otherwise
    mid = sc["mid"]["runs_saved"] / staff.RUNS_PER_WIN
    degenerate = unit["mid"]["innings_now"] == 0
    if degenerate:
        for u in unit.values():
            for k in [k for k in u if "future" in k]:
                u[k] = None
    p, p10 = price.get("p50"), price.get("p10")
    cheap = alloc["cheaper_hypothetical"]["runs_saved"] / staff.RUNS_PER_WIN
    out: dict[str, Any] = {
        "by_workload": unit,
        "control_seasons_guaranteed_after_deal_season": n_g,
        "control_seasons_not_guaranteed_after_deal_season": n_c,
        "option_seasons_terms_unknown": fut.get("option_seasons_terms_unknown", []),
        "ceiling_surrendered_rights_war_h2_at_weight_1": None if degenerate else round(mid, 3),
        "degenerate_zero_innings": degenerate,
        "price_basis": price.get("basis"),
        "market_p10_p50_p90": [p10, p, price.get("p90")],
        "market_p50_without_closest": price.get("p50_without_closest"),
        "weight_note": (
            "weight w prices one win this season as w WAR of surrendered rights over three "
            "seasons, undiscounted, no playoff leverage; ownership must supply the real rate. "
            "Later seasons' wins are reported apart and are not in the weight"
        ),
        "status": "unpriced" if p is None else "conditional",
        "cheaper_hypothetical_wins_now": round(cheap, 3),
        "wins_now_exact": mid,
        "cheaper_hypothetical_wins_now_exact": cheap,
    }
    if p is not None and mid > 0:
        out["break_even_weight_vs_stand_pat"] = round(p / mid, 2)
        out["clears_ceiling_at_p50_weight_1"] = bool(p <= mid)
    if p is not None and p10 is not None:
        if mid > cheap:
            out["break_even_weight_vs_cheaper"] = round((p - p10) / (mid - cheap), 2)
        alts = {"stand_pat": (0.0, 0.0), "cheaper_hypothetical": (cheap, p10)}
        room, bind = {}, {}
        for w in (1, 2, 3, 4):
            vals = {k: w * (mid - wb) - (p - pb) for k, (wb, pb) in alts.items()}
            k = min(vals, key=lambda x: vals[x])
            room[str(w)], bind[str(w)] = round(vals[k], 3), k
        out["second_prospect_max_added_war_by_weight"] = room
        out["second_prospect_binding_alternative_by_weight"] = bind
        if tier_map:
            out["second_prospect_break_even_weight_by_tier"] = {
                b: {
                    "added_war": round(v, 3),
                    "vs_stand_pat": round((p + v) / mid, 2) if mid > 0 else None,
                    "vs_cheaper": round((p + v - p10) / (mid - cheap), 2) if mid > cheap else None,
                }
                for b, v in sorted(tier_map.items(), key=lambda kv: kv[1])
            }
    return out
