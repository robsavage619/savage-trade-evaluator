"""Assemble one dated decision record from the merged A, B, C and D code.

Only facts known on the cutoff morning enter the record. Subsequent production sits under
``retrospective`` and is read after every decision field is final.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import pandas as pd

from savage_trade_evaluator.replay import data as D  # noqa: N812
from savage_trade_evaluator.replay import staff
from savage_trade_evaluator.replay.cases import Case
from savage_trade_evaluator.rules import cbt, rights, timeline, trade_validity, transactions
from savage_trade_evaluator.rules import economics as econ
from savage_trade_evaluator.storage import roster_status, trade_ledger

if TYPE_CHECKING:
    import duckdb

REPLAY_VERSION = "ti-replay-0.3"
SEED = 0
GAP_SHARES = (0.0, 0.5, 1.0, 1.5)  # replacement gap, as a share of the estimate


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
    """The ledger's record of the deal as it read on the day, and how much was known the day before.

    A leg can hold several versions, one per wording the feed gave. Later wordings are not used.
    """
    every = [
        lg
        for lg in map(json.loads, (ledger_dir / "ledger_legs.jsonl").open())
        if lg["event_id"] == case.event_id
    ]
    eve = date.fromisoformat(case.deal_date).toordinal() - 1
    before = trade_ledger.replay_as_of(every, date.fromordinal(eve).isoformat())
    on_day = trade_ledger.replay_as_of(every, case.deal_date)
    assert on_day, f"deal {case.event_id} is not on record by {case.deal_date}"
    ev = on_day[0]
    legs = trade_ledger.visible_legs(every, case.deal_date)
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


def staff_block(conn: duckdb.DuckDBPyConnection, case: Case, inp: D.Season) -> dict[str, Any]:
    """The buyer's rotation on the cutoff morning, its open or weakest slot and the next arm.

    The rotation is the five available pitchers taking turns now, most starts first; depth arms
    fill in behind them. A pitcher on any list is not in it. With fewer than five, a slot is
    vacant and standing pat means a freely available arm.
    """
    sched = D.schedule(conn, case.buyer.bref, inp.season, case.deal_date)
    held, unsure = D.buyer_starters(conn, inp.starts, case.buyer.mlb_id, inp.season, case.deal_date)
    lists = roster_status.roster_status(conn, [int(x) for x in held["mlb_id"]], case.deal_date)
    rows = [
        {
            **inp.arm(int(r["mlb_id"]), r["name"]),
            "starts_before_cutoff": int(r["starts"]),
            "in_rotation": bool(inp.taken.loc[int(r["mlb_id"]), "in_rotation"]),
            "roster_state": lists[int(r["mlb_id"])].state,
            "roster_state_since": _j(lists[int(r["mlb_id"])].since),
        }
        for r in held.to_dict("records")
    ]
    fit_to_pitch = [x for x in rows if x["roster_state"] == "available"]
    ordered = sorted(fit_to_pitch, key=lambda x: not x["in_rotation"])
    regulars, depth = ordered[: D.ROTATION], ordered[D.ROTATION :]
    vacant = len(regulars) < D.ROTATION
    bottleneck = None
    if not vacant:
        bottleneck = max(regulars, key=lambda x: (x["ra9_forecast"], -x["starts_before_cutoff"]))
    return {
        "season": inp.season,
        "record_before_cutoff": {"w": sched.wins, "l": sched.losses, "played": sched.played},
        "games_remaining": sched.remaining,
        "first_day": sched.first_day,
        "last_day": sched.last_day,
        "league_starter_ra9_prior_season": round(inp.lg_ra9, 4),
        "replacement_gap_ra9": round(inp.gap, 4),
        "league_ip_per_start_prior_season": round(inp.ip_per_start, 4),
        "regulars": regulars,
        "slot_vacant": vacant,
        "bottleneck": bottleneck,
        "internal_replacement": depth[0] if depth else None,
        "depth": depth[:3],
        "not_available": [x for x in rows if x["roster_state"] != "available"],
        "holder_not_on_record": unsure,
    }


def rate_block(inp: D.Season, case: Case) -> dict[str, Any]:
    """Rate and workload of the acquired pitcher, and the rate of a hypothetical cheaper one."""
    cheap, n_pool = D.forecast_quantile(inp.hist, inp.season, inp.fit, inp.gap, D.CHEAPER_QUANTILE)
    return {
        **inp.arm(case.player_id, case.player_name),
        "starts_before_cutoff": int(cast(Any, inp.taken["starts"].get(case.player_id, 0))),
        "hypothetical_cheaper_ra9": round(cheap, 4),
        "hypothetical_cheaper_pool_n": n_pool,
        "league_ra9": round(inp.lg_ra9, 4),
    }


def _arm(
    p: dict[str, Any],
    starts_left: float,
    lg_ips: float,
    scenario: str = "mid",
    *,
    weight: float = D.IN_SEASON_WEIGHT,
    gap_change: float = 0.0,
) -> tuple[str, float, float]:
    ra9 = p["ra9_by_season_weight"][weight] + p["ra9_per_gap"] * gap_change
    ips = p["ip_per_start"] or lg_ips
    return (p["name"], ra9, staff.available_innings(starts_left, ips, p[f"avail_{scenario}"]))


def allocation_block(st: dict[str, Any], tgt: dict[str, Any]) -> dict[str, Any]:
    """Runs saved in one slot by the target, by a cheaper arm, and under each assumption.

    Every arm is charged against one floor: the replacement-level starter that surrendered value
    is also counted above. The hypothetical cheaper arm gets the target's innings, so only the
    difference in rate separates them.
    """
    lg_ips, gap = st["league_ip_per_start_prior_season"], st["replacement_gap_ra9"]
    floor = st["league_starter_ra9_prior_season"] + gap
    starts_left = st["games_remaining"] / D.ROTATION
    sched_ip = staff.slot_innings(st["games_remaining"], D.ROTATION, lg_ips)
    own = [x for x in (st["bottleneck"], st["internal_replacement"]) if x]

    def slot(
        who: str | None,
        scenario: str = "mid",
        *,
        weight: float = D.IN_SEASON_WEIGHT,
        gap_share: float = 1.0,
        arms: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        move = (gap_share - 1.0) * gap
        base = [
            _arm(x, starts_left, lg_ips, weight=weight, gap_change=move)
            for x in (own if arms is None else arms)
        ]
        t = _arm(tgt, starts_left, lg_ips, scenario, weight=weight, gap_change=move)
        add = None
        if who == "target":
            add = t
        elif who == "cheaper":
            add = ("hypothetical cheaper starter", tgt["hypothetical_cheaper_ra9"], t[2])
        return staff.allocate_slot(sched_ip, base, add, floor + move)

    scenarios = {s: slot("target", s) for s in ("low", "mid", "high")}
    grid = [
        {
            "season_weight": w,
            "gap_share": g,
            "target": slot("target", weight=w, gap_share=g)["runs_saved"],
            "cheaper": slot("cheaper", weight=w, gap_share=g)["runs_saved"],
        }
        for w in D.SEASON_WEIGHTS
        for g in GAP_SHARES
    ]
    return {
        "scheduled_slot_innings": round(sched_ip, 2),
        "starts_left_in_slot": round(starts_left, 2),
        "replacement_ra9": round(floor, 4),
        "own_arms": [
            dict(zip(("name", "ra9", "available"), _arm(x, starts_left, lg_ips), strict=True))
            for x in own
        ],
        "stand_pat": slot(None),
        "target_scenarios": scenarios,
        "cheaper_hypothetical": slot("cheaper"),
        "ra9_change_reversing_order_vs_cheaper": round(
            tgt["hypothetical_cheaper_ra9"] - tgt["ra9_forecast"], 4
        ),
        "runs_saved_by_replacement_gap": {
            g: slot("target", gap_share=g)["runs_saved"] for g in GAP_SHARES
        },
        "runs_saved_by_season_weight": {
            w: slot("target", weight=w)["runs_saved"] for w in D.SEASON_WEIGHTS
        },
        "if_available_after_all": {
            x["name"]: slot("target", arms=[*own, x])["runs_saved"] for x in st["not_available"][:2]
        },
        "ranking_grid": grid,
        "ranking": {
            "grid_points": len(grid),
            "target_beats_standing_pat": sum(x["target"] > 0 for x in grid),
            "target_beats_cheaper": sum(x["target"] > x["cheaper"] for x in grid),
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
    case: Case, st: dict[str, Any], tgt: dict[str, Any], control_through: int
) -> dict[str, Any]:
    """One full later season against a replacement starter (no aging), and its control seasons.

    Reported apart from this season, never summed into it.
    """
    lg_ips = st["league_ip_per_start_prior_season"]
    floor = st["league_starter_ra9_prior_season"] + st["replacement_gap_ra9"]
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
    full = staff.slot_innings(D.SEASON_GAMES, D.ROTATION, lg_ips)
    for scn in ("low", "mid", "high"):
        a = staff.allocate_slot(
            full, [], _arm(tgt, D.SEASON_GAMES / D.ROTATION, lg_ips, scn), floor
        )
        out["per_season"].append(
            {
                "scenario": scn,
                "innings": a["innings"][case.player_name],
                "runs_saved": a["runs_saved"],
            }
        )
    out["flags"] = [
        "future staff unknown: measured against a replacement starter",
        "no aging curve",
        "salary in controlled-not-guaranteed seasons is set later and unknown",
    ]
    return out


MIN_CLASS_DEALS = 10
DEADLINE_MONTHS = (7, 8)
NO_BAND: dict[str, Any] = dict.fromkeys(("p10", "p50", "p90", "p50_low", "p50_high"))


def class_deals(deals: pd.DataFrame, when: pd.Timestamp, *, is_rental: bool) -> pd.DataFrame:
    """Earlier deadline deals that acquired a starter with the same kind of control."""
    return cast(
        pd.DataFrame,
        deals[
            (deals["date"] < when)
            & (deals["is_rental"].astype(bool) == is_rental)
            & (deals["pitcher_share"] >= 0.5)
            & deals["acq_starter"].astype(bool)
            & deals["date"].dt.month.isin(DEADLINE_MONTHS)
        ],
    )


def _ends(prices: pd.Series, floor: pd.Series | None) -> tuple[np.ndarray, np.ndarray]:
    """The least and the most each deal can have cost."""
    v = prices.to_numpy(dtype=float)
    part = np.zeros(len(v), bool) if floor is None else floor.to_numpy(dtype=bool)
    gone = np.isnan(v)
    low = min(0.0, float(v[~gone].min())) if not gone.all() else 0.0
    return np.where(gone, low, v), np.where(gone | part, np.inf, v)


def _bounded(x: float) -> float | None:
    return x if np.isfinite(x) else None


def class_band(prices: pd.Series, floor: pd.Series | None = None) -> dict[str, Any]:
    """What a class of deals says about price when some of its prices are missing.

    A deal whose package could not be valued still happened, so its price is anywhere from nothing
    upward. ``p10`` counts the missing ones as nothing and ``p90`` as unbounded; a bound that lands
    on a missing price is None. Losing a price can therefore only widen the band.

    Args:
        prices: One entry per deal in the class, NaN where the package is not valued.
        floor: True where the price leaves out part of the package, so it is only a minimum.

    Returns:
        ``n``, ``n_priced``, ``p10``, ``p50``, ``p90`` and the range of the median. ``p50`` is the
        median of the priced deals, given only when the median and ``p90`` are both bounded.
    """
    least, most = _ends(prices, floor)
    seen = most[np.isfinite(most)]
    out: dict[str, Any] = {"n": len(most), "n_priced": len(seen), **NO_BAND}
    if len(most) < MIN_CLASS_DEALS or len(seen) == 0:
        return out
    out |= {
        "p10": float(np.quantile(least, 0.1, method="lower")),
        "p90": _bounded(float(np.quantile(most, 0.9, method="higher"))),
        "p50_low": float(np.quantile(least, 0.5, method="lower")),
        "p50_high": _bounded(float(np.quantile(most, 0.5, method="higher"))),
    }
    if out["p90"] is not None and out["p50_high"] is not None:
        out["p50"] = float(np.median(seen))
    return out


def membership_range(
    prices: pd.Series, floor: pd.Series, maybe: pd.Series, maybe_floor: pd.Series
) -> dict[str, Any]:
    """How far p10, the median and p90 move over every choice of which ``maybe`` deals belong.

    Kept apart from :func:`class_band`: a missing price is a gap in one class, while a deal whose
    class is not on record leaves open which class this is.
    """
    (least, most), (add_least, add_most) = _ends(prices, floor), _ends(maybe, maybe_floor)
    small, large = np.sort(add_least), np.sort(add_most)[::-1]
    sizes = [m for m in range(len(maybe) + 1) if m + len(prices) >= MIN_CLASS_DEALS]
    if not sizes:
        return dict(NO_BAND)

    def low(q: float) -> float:
        cases = [np.concatenate([least, small[:m]]) for m in sizes]
        return min(float(np.quantile(c, q, method="lower")) for c in cases)

    def high(q: float) -> float | None:
        cases = [np.concatenate([most, large[:m]]) for m in sizes]
        return _bounded(max(float(np.quantile(c, q, method="higher")) for c in cases))

    return NO_BAND | {"p10": low(0.1), "p50_low": low(0.5), "p50_high": high(0.5), "p90": high(0.9)}


def _in_part(deals: pd.DataFrame) -> pd.Series:
    """Deals that also moved a draft pick or a player to be named, which no price here covers."""
    return cast(pd.Series, deals["has_ptbnl"] | deals["mentions_pick"]).astype(bool)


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


def price_block(
    case: Case, ctx: dict[str, Any], snapshot_id: str, control_seasons: int
) -> dict[str, Any]:
    """What earlier deals of the same class say this package should cost, or why they cannot.

    Class membership uses control on record (``trade_validity.control_end``) for both the target
    and the earlier deals.
    """
    deals: pd.DataFrame = ctx["deals"]
    tier_map: dict[str, float] = ctx.get("tier_map") or {}
    boards = ctx.get("board_seasons")
    when = cast(pd.Timestamp, pd.Timestamp(case.deal_date))
    rental = control_seasons <= 1
    pre = cast(pd.DataFrame, deals[deals["event_id"] != case.event_id])
    cls = class_deals(pre, when, is_rental=rental)
    part, prices = _in_part(cls), cast(pd.Series, cls["price_war"])
    band = class_band(prices, part)
    maybe: pd.DataFrame = ctx.get("maybe", deals.iloc[:0])
    unp = cast(pd.DataFrame, cls[cls["price_war"].isna()])
    why = unp["price_missing_reason"].fillna("").astype(str)
    unresolved = why.str.startswith("surrendered_legs_unresolved")
    ungraded = unresolved & (unp["n_unres_ungraded"] > 0)
    graded = unresolved & (unp["n_unres_ungraded"] == 0) & (unp["n_unres_graded"] > 0)
    names = ctx["desc"]
    seen = cast(pd.DataFrame, cls[cls["price_war"].notna()]).sort_values("date", ascending=False)
    kind = ("rental" if rental else "controlled") + " starters traded in July or August"
    may = membership_range(prices, part, cast(pd.Series, maybe["price_war"]), _in_part(maybe))
    own = band["p50"] is not None
    priced = own and may["p50_high"] is not None and may["p90"] is not None
    n, k = band["n"], band["n_priced"]
    if priced:
        reason = f"{k} of {n} earlier deals for {kind} have a price"
    elif n < MIN_CLASS_DEALS:
        reason = f"only {n} earlier deals for {kind} (need {MIN_CLASS_DEALS})"
    elif own:
        reason = f"{len(maybe)} more deals may be for {kind}, and with them no upper price"
    else:
        reason = (
            f"only {k} of {n} earlier deals for {kind} have a price, and the {n - k} without one "
            "could sit anywhere above zero, so no upper price can be read off this class"
        )
    t = deals[(deals["event_id"] == case.event_id) & (deals["receiver"] == case.buyer.bref)]
    obs = None if t.empty else t.iloc[0]
    return {
        "status": "priced" if priced else "unpriced",
        "status_reason": reason,
        "class": kind,
        "target_is_rental": rental,
        "band": band,
        "class_unpriced_leg_has_no_grade": int(ungraded.sum()),
        "class_unpriced_all_legs_graded_no_map": int(graded.sum()),
        "class_unpriced_no_player_surrendered": int(
            why.str.startswith("no_player_surrendered").sum()
        ),
        "class_priced_in_part": int((part & prices.notna()).sum()),
        "deals_left_out_control_not_on_record": len(maybe),
        "band_if_they_may_belong": may,
        "priced_examples": [
            {
                "date": str(r["date"].date()),
                "description": names.get(int(r["event_id"])),
                "price_war": round(float(r["price_war"]), 3),
            }
            for r in seen.head(5).to_dict("records")
        ],
        "tier_map_buckets": sorted(tier_map),
        "board_seasons_in_store": boards,
        "target_legs": [
            {
                "player_id": g["player_id"],
                "name": g["name"],
                "reason": _leg_reason(g, tier_map, boards, when.year),
            }
            for g in ctx.get("surrendered_legs", [])
        ],
        "unit": "expected rights-period WAR (first season + 2) of players the buyer surrendered",
        "beyond_window": (
            "the unit stops two seasons after the deal; rights after that are unpriced, so a "
            "young prospect reads as nearly free"
        ),
        "model_version": ctx["model_version"],
        "training_cutoff": ctx["training_cutoff"],
        "snapshot_id": snapshot_id,
        "actual_price_observed": {
            "status": "actual reporting; not an input",
            "price_war": None if obs is None else _j(obs["price_war"]),
            "missing_reason": "deal row not built" if obs is None else obs["price_missing_reason"],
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


def on_40man(conn: duckdb.DuckDBPyConnection, case: Case) -> list[int]:
    """Surrendered players with a dated 40-man record this season before the deal."""
    when = date.fromisoformat(case.deal_date)
    return [p for p in case.surrendered_ids if trade_validity.on_40man_this_season(conn, p, when)]


def store_gaps(conn: duckdb.DuckDBPyConnection, case: Case) -> list[dict[str, Any]]:
    """What the page says the store does not hold, each with the count that shows it."""
    ids = list(case.surrendered_ids)
    season = int(case.deal_date[:4])
    asks: list[tuple[str, str, list[Any]]] = [
        (
            "a no-trade clause on record for him",
            "SELECT COUNT(*) FROM transactions WHERE player_id = ? "
            "AND description ILIKE '%no-trade%'",
            [case.player_id],
        ),
        (
            "a dated count of the buyer's 40-man roster",
            "SELECT COUNT(*) FROM information_schema.columns WHERE table_name = 'team_rosters' "
            "AND column_name IN ('date', 'as_of', 'roster_date')",
            [],
        ),
        (
            "a payroll dated before the deal (only season-end totals)",
            "SELECT COUNT(*) FROM information_schema.columns "
            "WHERE table_name = 'spotrac_team_payroll' AND column_name IN ('date', 'as_of')",
            [],
        ),
        (
            "contract terms or options for him",
            "SELECT (SELECT COUNT(*) FROM spotrac_contract_terms WHERE mlb_player_id = $1) + "
            "(SELECT COUNT(*) FROM bref_contract_players WHERE mlb_player_id = $1)",
            [case.player_id],
        ),
        (
            "a prospect grade for any player he cost",
            "SELECT COUNT(*) FROM fangraphs_board WHERE mlbam_id IN (SELECT unnest(?::BIGINT[])) "
            "AND season <= ?",
            [ids, season],
        ),
    ]
    out = []
    for what, sql, args in asks:
        row = conn.execute(sql, args).fetchone()
        out.append({"what": what, "rows": int(row[0]) if row else 0})
    return out


def season_end_payroll(conn: duckdb.DuckDBPyConnection, case: Case) -> int | None:
    """The buyer's season-end cash payroll. Known only after the deal, and not a tax payroll."""
    row = conn.execute(
        "SELECT total_payroll FROM spotrac_team_payroll WHERE team_bref = ? AND season = ?",
        [case.buyer.bref, int(case.deal_date[:4])],
    ).fetchone()
    return int(row[0]) if row and row[0] else None


def rules_block(case: Case, st: dict[str, Any], on_40: Sequence[int] = ()) -> dict[str, Any]:
    """Rights, qualifying-offer paths and transaction verdicts, as known on the cutoff.

    ``on_40`` lists the surrendered players on a 40-man roster; only they open a spot.
    """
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
    tf = ten_and_five(case, done)

    verdict = transaction_verdict(
        case, as_of=case.deal_date, incoming=1, outgoing=len(on_40), ten_five=tf["status"]
    )

    return {
        "rule_version": timeline.RULE_VERSION,
        "rights_projection": proj,
        "qualifying_offer": qp,
        "prior_qo_known": case.prior_qo is not None,
        "prior_qo_source": case.prior_qo_source,
        "ten_and_five": tf,
        "deadline": case.deadline,
        "transaction": verdict,
        "outgoing_on_40man": list(on_40),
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
    kept = {y: v for y, v in case.retained_usd.items() if y in case.salary_usd}
    moves = [econ.Move(target, case.seller.mlb_id, case.buyer.mlb_id, kept)]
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
        c.mlb_id: econ.ClubBaseline(
            c.mlb_id,
            {season: case.tax_payroll_usd.get(c.mlb_id)},
            case.cbt_seasons_over.get(c.mlb_id),
            {season: None},
        )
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
            "tax_payroll_usd": r["tax_payroll_usd"],
            "incremental_tax_usd": r["incremental_tax_usd"],
            "reset_prevented": r["reset_prevented"],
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
        "stand_pat": "no change by construction",
        "cheaper_hypothetical": "unknown: hypothetical player has no contract",
        "second_prospect_hypothetical": (
            "actual-shape cash plus the added prospect's salary, which is unknown"
        ),
        "tax_payroll_supplied": case.buyer.mlb_id in case.tax_payroll_usd
        and case.buyer.mlb_id in case.cbt_seasons_over,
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
        f"""SELECT mlb_id, any_value(name_common) AS name_common, year_id, team_id,
                   MAX(g) AS g, SUM(war) AS war
            FROM bwar_player_seasons
            WHERE mlb_id IN ({q}) AND year_id BETWEEN {y0} AND {y0 + 2}
            GROUP BY mlb_id, year_id, team_id ORDER BY mlb_id, year_id, MIN(stint_id)"""
    ).df()
    pit = conn.execute(
        f"""SELECT mlb_id, year_id, team_id, gs, ra FROM bwar_pitching
            WHERE mlb_id IN ({q}) AND year_id BETWEEN {y0} AND {y0 + 2}"""
    ).df()
    out = []
    for r in df.to_dict("records"):
        m = cast(
            pd.DataFrame,
            pit[
                (pit["mlb_id"] == r["mlb_id"])
                & (pit["year_id"] == r["year_id"])
                & (pit["team_id"] == r["team_id"])
            ],
        )
        out.append(
            {
                "player_id": int(r["mlb_id"]),
                "name": r["name_common"],
                "season": int(r["year_id"]),
                "team": r["team_id"],
                "g": int(r["g"]),
                "war": None if pd.isna(r["war"]) else round(float(r["war"]), 2),
                "gs": None if m.empty else int(cast(pd.Series, m["gs"]).iloc[0]),
                "ra": None if m.empty else int(cast(pd.Series, m["ra"]).iloc[0]),
            }
        )
    return out


def ceiling_block(
    case: Case,
    alloc: dict[str, Any],
    fut: dict[str, Any],
    price: dict[str, Any],
    *,
    verdict: dict[str, Any] | None = None,
    tier_map: dict[str, float] | None = None,
) -> dict[str, Any]:
    """What the deal is worth this season, and the most to give for it at a stated exchange rate.

    The value side needs no market price. Break-evens and the room for a second prospect compare
    it with the class band in ``price``, so they exist only when the class has one.

    Args:
        case: The deal.
        alloc: ``allocation_block`` output.
        fut: ``future_block`` output.
        price: ``p10``, ``p50`` and ``p90`` (None when the class cannot price the deal).
        verdict: Transaction verdict; a blocked deal has no ceiling.
        tier_map: Expected WAR by prospect grade, to price an added prospect.
    """
    if verdict and verdict["status"] == "blocked":
        return {
            "status": "blocked",
            "reasons": [x for x in verdict["reasons"] if x.startswith("blocked")],
            "ceiling_surrendered_rights_war_h2_at_weight_1": None,
        }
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
        "market_p10_p50_p90": [p10, p, price.get("p90")],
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


Range = tuple[float, float]


def switch_point(
    terms: Mapping[str, Range | None], others: Mapping[str, Range | None]
) -> dict[str, Any]:
    """What everything unknown must add up to for the trade to beat its best alternative.

    Args:
        terms: Each thing the buyer gains (positive) or gives up (negative), as (low, high) in one
            unit, or None when nobody knows it. An unknown term is named, never counted as zero.
        others: The same for each other use of the spot. No trade, worth zero, is always one. An
            unknown one can only count against the trade, so it is kept apart from the terms.

    Returns:
        ``status`` (``trade``, ``no_trade`` or ``open``), ``margin`` of the known terms over the
        best known alternative, ``unknown_must_add`` (the switch point: with more than its high
        end the trade wins, with less than its low end it loses) and ``moved_by``, the known
        ranges that widen it, widest first. With an unknown alternative, the trade also loses if
        that is worth more than ``unknown_rival_wins_above`` plus the unknown terms.

    Raises:
        ValueError: If a range runs from high to low.
    """
    for name, v in [*terms.items(), *others.items()]:
        if v is not None and not v[0] <= v[1]:
            raise ValueError(f"{name}: the range {v} must run from low to high")
    known = {k: v for k, v in terms.items() if v is not None}
    rivals = {"no_trade": (0.0, 0.0), **{k: v for k, v in others.items() if v is not None}}
    unknown = [k for k, v in terms.items() if v is None]
    unknown_rivals = [k for k, v in others.items() if v is None]
    worth = [sum(v[i] for v in known.values()) for i in (0, 1)]
    low = worth[0] - max(v[1] for v in rivals.values())
    high = worth[1] - max(v[0] for v in rivals.values())
    status = "open"
    if not unknown and not unknown_rivals and low > 0:
        status = "trade"
    elif not unknown and high < 0:
        status = "no_trade"
    widths = {k: v[1] - v[0] for k, v in {**known, **rivals}.items() if v[1] > v[0]}
    return {
        "status": status,
        "margin": [low, high],
        "unknown_must_add": [-high, -low],
        "unknown": unknown,
        "unknown_rivals": unknown_rivals,
        "unknown_rival_wins_above": worth if unknown_rivals else None,
        "best_alternative": max(rivals, key=lambda k: rivals[k][1]),
        "moved_by": dict(sorted(widths.items(), key=lambda kv: -kv[1])),
    }


def case_switch_point(
    case: Case, alloc: dict[str, Any], fut: dict[str, Any], verdict: dict[str, Any]
) -> dict[str, Any]:
    """:func:`switch_point` for a replayed deal, in wins this season, with its unknowns."""
    if verdict["status"] == "blocked":
        return {"status": "blocked", "reasons": list(verdict["reasons"])}
    now = [x["runs_saved"] / staff.RUNS_PER_WIN for x in alloc["target_scenarios"].values()]
    cheap = alloc["cheaper_hypothetical"]["runs_saved"] / staff.RUNS_PER_WIN
    terms: dict[str, Range | None] = {
        "wins this season": (min(now), max(now)),
        "players given up": None,
        "salary and tax, less what the seller keeps": None,
        "playoff odds": None,
    }
    if fut.get("seasons_guaranteed") or fut.get("seasons_controlled") or case.option_seasons:
        terms["later seasons and options, at the club's own rate"] = None
    # The cheaper starter costs something nobody has priced, so he is worth at most his wins.
    out = switch_point(terms, {"cheaper starter": (min(0.0, cheap), max(0.0, cheap))})
    out["not_in_the_number"] = [
        "what the seller was offered elsewhere",
        "which prospects the buyer would not move",
        *(["his consent"] if case.no_trade_record is None else []),
    ]
    return out
