"""Comparable-deal pricing (run ti-20261216-1, worker C).

A deal's *price* is what the buyer surrendered, measured on the trade date: the
expected rights-period WAR of the players it sent (``ti_forecast``), plus, for dated
prospect grades, an empirical tier value. Realized WAR of the same players is kept apart
as ``outcome_obs``. Dimensions stay separate in ``package_dims`` until a conversion has
been validated; ``price_war`` exists only when every surrendered leg is resolved.

Comparable selection is by nearest dimensions among deals dated strictly before the
target. Every comparable, its distance and every exclusion is returned.
"""

# pyright: reportAttributeAccessIssue=false, reportCallIssue=false, reportArgumentType=false

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

import numpy as np
import pandas as pd

# Provisional rule epochs (worker B owns the real timeline). Used only to flag
# cross-agreement comparisons: CBA years by the first season played under each.
EPOCHS = ((2012, 2016, "2012-16"), (2017, 2021, "2017-21"), (2022, 2026, "2022-26"))
DIST_DIMS = ("acq_war", "control_left_max", "pitcher_share", "deadline_gap_days", "n_acq")
MIN_PRICE_COMPARABLES = 5
MIN_CLASS_DEALS = 15  # each side of the agreement line, each class; resampling fewer misleads


def epoch_of(season: int) -> str:
    """Provisional agreement epoch for a season (``pre-2012`` before the table starts)."""
    for lo, hi, name in EPOCHS:
        if lo <= season <= hi:
            return name
    return "pre-2012" if season < 2012 else "post-2026"


# Non-waiver trade deadline by season: the July-September day with the most trades in the
# snapshot's transactions table (type TR), which matches the announced deadlines (2016 Aug 1,
# 2020 Aug 31, 2021 Jul 30, 2022 Aug 2, 2023 Aug 1, 2024 Jul 30).
TRADE_DEADLINES = {
    2010: "2010-07-31",
    2011: "2011-07-31",
    2012: "2012-07-31",
    2013: "2013-07-31",
    2014: "2014-07-31",
    2015: "2015-07-31",
    2016: "2016-08-01",
    2017: "2017-07-31",
    2018: "2018-07-31",
    2019: "2019-07-31",
    2020: "2020-08-31",
    2021: "2021-07-30",
    2022: "2022-08-02",
    2023: "2023-08-01",
    2024: "2024-07-30",
    2025: "2025-07-31",
}


def deadline_for(season: int) -> tuple[pd.Timestamp, bool]:
    """The season's trade deadline and whether it is the July 31 fallback (no dated entry)."""
    d = TRADE_DEADLINES.get(season)
    when = pd.Timestamp(f"{season}-07-31" if d is None else d)
    return cast(pd.Timestamp, when), d is None


def deadline_gap_days(date: pd.Timestamp, deadline: pd.Timestamp) -> int:
    """Days from the season's trade deadline (negative before, positive after)."""
    return int((date - deadline).days)


def tier_bucket(fv: float) -> str:
    """Prospect grade bucket used by the tier map."""
    if fv <= 40:
        return "fv<=40"
    if fv <= 45:
        return "fv45"
    if fv <= 50:
        return "fv50"
    return "fv55+"


def tier_map(board_war: pd.DataFrame, min_n: int = 30) -> dict[str, float]:
    """Expected window WAR (any club) by prospect grade bucket.

    Args:
        board_war: One row per (board season, player) with ``fv`` and ``war`` (the
            realized window WAR, 0 when the player never appeared). Only boards whose
            window was final at the decision date may be passed.
        min_n: Smallest bucket size; thinner buckets borrow from the next one up.

    Returns:
        Mapping bucket -> mean WAR. Empty when there is no data.
    """
    if board_war.empty:
        return {}
    d = board_war.assign(b=board_war["fv"].map(tier_bucket))
    means: dict[str, float] = {}
    members: list[str] = []
    pooled: list[float] = []
    for b in ("fv55+", "fv50", "fv45", "fv<=40"):  # thin top buckets pool downward
        members.append(b)
        pooled += d.loc[d["b"] == b, "war"].tolist()
        if len(pooled) >= min_n:
            means.update({m: float(np.mean(pooled)) for m in members})
            members, pooled = [], []
    return means


@dataclass
class Estimate:
    """A comparable-based price estimate with every input that produced it."""

    p10: float | None
    p50: float | None
    p90: float | None
    n_comparables: int
    comparables: list[dict[str, object]] = field(default_factory=list)
    exclusions: dict[str, int] = field(default_factory=dict)
    p50_without_closest: float | None = None
    closest_effect: float | None = None
    median_distance: float | None = None
    missing_reason: str | None = None
    agreement: dict[str, object] | None = None


def agreement_check(
    target: pd.Series, earlier: pd.DataFrame, reps: int = 1000, seed: int = 2026
) -> dict[str, object] | None:
    """Price change across the agreement line for the target's class and for the other class.

    A rule written for rentals should move rentals only. When deals the rule does not touch
    moved as much, the prices changed for another reason (the market, or how value is
    measured), so the same comparison is made for both classes and between them.

    Args:
        target: The deal being priced.
        earlier: Priced deals dated before it.
        reps: Resamples of deals behind each interval.
        seed: Generator seed.

    Returns:
        Percent change, 95% interval and counts for each class, the difference between the
        two, and a reading of them; None when either class is thin on either side of the line.
    """
    d = earlier.dropna(subset=[*DIST_DIMS, "price_war"])
    rental = (d["control_left_max"] <= 1).to_numpy()
    now = (d["season"].map(epoch_of) == epoch_of(int(target["season"]))).to_numpy()
    own = rental == bool(target["control_left_max"] <= 1)
    cells = [own & ~now, own & now, ~own & ~now, ~own & now]
    if min(int(c.sum()) for c in cells) < MIN_CLASS_DEALS:
        return None
    price = d["price_war"].to_numpy(dtype=float)
    # What the deal looks like (forecast, control, role, date, players) is held fixed.
    dims = np.column_stack([np.ones(len(d)), d[list(DIST_DIMS)].to_numpy(dtype=float)])
    rng = np.random.default_rng(seed)
    groups = [np.flatnonzero(c) for c in cells]
    draws = np.empty((reps + 1, 2))
    for i in range(reps + 1):
        pick = groups if i == 0 else [rng.choice(g, len(g)) for g in groups]
        for side in (0, 1):
            before, after = pick[2 * side], pick[2 * side + 1]
            rows = np.concatenate([before, after])
            x = np.column_stack([dims[rows], np.arange(len(rows)) >= len(before)])
            shift = np.linalg.lstsq(x, price[rows], rcond=None)[0][-1]
            draws[i, side] = 100 * shift / price[before].mean()
    gaps = np.column_stack([draws, draws[:, 0] - draws[:, 1]])
    lo, hi = np.nanpercentile(gaps[1:], [2.5, 97.5], axis=0)
    own_moved, other_moved, apart = ((lo > 0) | (hi < 0)).tolist()
    if own_moved and apart:
        reading = "this class moved more than deals the rule does not touch"
    elif own_moved and other_moved:
        reading = "both classes moved, so this is not evidence of a rule for one of them"
    else:
        reading = "cannot tell"
    names = ("this_class_pct", "other_class_pct", "difference_pct")
    return {
        **{
            n: {"value": round(float(gaps[0, j]), 1), "lo": round(float(lo[j]), 1),
                "hi": round(float(hi[j]), 1)}
            for j, n in enumerate(names)
        },
        "class": "rentals" if bool(target["control_left_max"] <= 1) else "controlled",
        "n_this_class": [len(groups[0]), len(groups[1])],
        "n_other_class": [len(groups[2]), len(groups[3])],
        "reading": reading,
    }  # fmt: skip


def _wq(values: np.ndarray, weights: np.ndarray, q: float) -> float:
    o = np.argsort(values, kind="stable")
    cum = np.cumsum(weights[o]) / weights.sum()
    return float(values[o][min(int(np.searchsorted(cum, q - 1e-12)), len(values) - 1)])


def comparable_estimate(
    target: pd.Series,
    pool: pd.DataFrame,
    k: int = 10,
    scale: pd.Series | None = None,
    same_epoch_only: bool = False,
    check_agreement: bool = False,
) -> Estimate:
    """Price quantiles from the ``k`` nearest earlier, fully priced deals.

    Args:
        target: Deal dimensions (needs ``event_id``, ``date``, ``season`` and DIST_DIMS).
        pool: Candidate deals with the same columns plus ``price_war``.
        k: Neighbors kept.
        scale: Per-dimension scale; defaults to the pool's inter-quartile range.
        same_epoch_only: Drop deals from other provisional agreement epochs.
        check_agreement: Also run :func:`agreement_check` on the priced earlier deals.

    Returns:
        An :class:`Estimate`. ``p50_without_closest`` and ``closest_effect`` show what
        removing the single closest deal does to the median.
    """
    excl: dict[str, int] = {}
    cand = pool[pool["event_id"] != target["event_id"]]
    keep = cand["date"] < target["date"]
    excl["not_known_by_cutoff"] = int((~keep).sum())
    cand = cand[keep]
    priced = cand["price_war"].notna()
    excl["price_unresolved"] = int((~priced).sum())
    cand = cand[priced]
    agreement = agreement_check(target, cand) if check_agreement else None
    if same_epoch_only:
        same = cand["season"].map(epoch_of) == epoch_of(int(target["season"]))
        excl["other_agreement_epoch"] = int((~same).sum())
        cand = cand[same]
    if len(cand) < MIN_PRICE_COMPARABLES:
        return Estimate(
            None,
            None,
            None,
            len(cand),
            exclusions=excl,
            missing_reason=f"fewer_than_{MIN_PRICE_COMPARABLES}_comparables",
            agreement=agreement,
        )
    if scale is None:
        scale = pool[list(DIST_DIMS)].quantile(0.75) - pool[list(DIST_DIMS)].quantile(0.25)
    scale = scale.replace(0, 1.0).fillna(1.0)
    diffs = (cand[list(DIST_DIMS)] - target[list(DIST_DIMS)].astype(float)).abs() / scale
    dist = diffs.mean(axis=1, skipna=True)
    order = dist.sort_values(kind="stable").index[:k]
    near = cand.loc[order]
    d = dist.loc[order].to_numpy()
    w = 1.0 / (0.25 + d)
    vals = near["price_war"].to_numpy(dtype=float)
    p50 = _wq(vals, w, 0.5)
    wo = near.iloc[1:]
    p50_wo = _wq(wo["price_war"].to_numpy(dtype=float), w[1:], 0.5) if len(wo) >= 3 else None
    comps = [
        {
            "event_id": int(r["event_id"]),
            "date": str(r["date"].date()),
            "distance": float(dd),
            "price_war": float(r["price_war"]),
            "epoch": epoch_of(int(r["season"])),
            "cross_agreement": epoch_of(int(r["season"])) != epoch_of(int(target["season"])),
        }
        for (_, r), dd in zip(near.iterrows(), d, strict=True)
    ]
    return Estimate(
        p10=_wq(vals, w, 0.1),
        p50=p50,
        p90=_wq(vals, w, 0.9),
        n_comparables=len(near),
        comparables=comps,
        exclusions=excl,
        p50_without_closest=p50_wo,
        closest_effect=None if p50_wo is None else p50_wo - p50,
        median_distance=float(np.median(d)),
        agreement=agreement,
    )
