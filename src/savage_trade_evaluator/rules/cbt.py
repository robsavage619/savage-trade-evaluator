"""Competitive balance tax on a revised payroll, resolved by decision date.

Incremental tax = tax on the whole revised payroll minus tax on the original payroll, with
consecutive-year status carried in. Every constant points at a row in ``timeline`` and carries
its evidence basis. No primary schedule was readable, so every result carries
``rate_schedule_unverified_primary``; callers must not hide that flag.

A schedule applies only when ``as_of`` is on or after the date clubs knew it, so a later
agreement can never enter an earlier decision.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from savage_trade_evaluator.rules.timeline import by_id

M = 1_000_000
UNVERIFIED = "rate_schedule_unverified_primary"

# (threshold in $M, evidence basis). "secondary" = read on the luxury tax page; "recalled" = not
# in fetched text.
_THRESHOLDS: dict[int, tuple[float, str]] = {
    2007: (148, "secondary"),
    2008: (155, "secondary"),
    2009: (162, "secondary"),
    2010: (170, "secondary"),
    2011: (178, "secondary"),
    2012: (178, "recalled"),
    2013: (178, "recalled"),
    2014: (189, "secondary"),
    2015: (189, "recalled"),
    2016: (189, "recalled"),
    2017: (195, "secondary"),
    2018: (197, "secondary"),
    2019: (206, "secondary"),
    2020: (208, "secondary"),
    2021: (210, "secondary"),
    2022: (230, "secondary"),
    2023: (233, "secondary"),
    2024: (237, "secondary"),
    2025: (241, "secondary"),
    2026: (244, "secondary"),
}


@dataclass(frozen=True)
class _Regime:
    rule_id: str
    base_bps: tuple[int, ...]  # rate by consecutive season (1, 2, 3, ...); the last entry repeats
    bands: tuple[
        tuple[int, int, int], ...
    ]  # (over-threshold $M, surcharge bps, first-time surcharge bps)
    draft_over_m: int | None


_REGIMES = {
    "R-2007-CBT": _Regime("R-2007-CBT", (2250, 3000, 4000), (), None),
    "R-2012-CBT": _Regime("R-2012-CBT", (1750, 3000, 4000, 5000), (), None),
    "R-2017-CBT": _Regime(
        "R-2017-CBT", (2000, 3000, 5000), ((20, 1200, 1200), (40, 4500, 4250)), None
    ),
    "R-2022-CBT": _Regime(
        "R-2022-CBT", (2000, 3000, 5000), ((20, 1200, 1200), (40, 4500, 4250), (60, 6000, 6000)), 40
    ),
}


def _regime_id(season: int) -> str | None:
    if 2007 <= season <= 2011:
        return "R-2007-CBT"
    if 2012 <= season <= 2016:
        return "R-2012-CBT"
    if 2017 <= season <= 2021:
        return "R-2017-CBT"
    if 2022 <= season <= 2026:
        return "R-2022-CBT"
    return None


@dataclass(frozen=True)
class CbtOutcome:
    """Tax and carried status for one season; ``tax_usd`` is None when no schedule is known."""

    season: int
    payroll_usd: int
    threshold_usd: int | None
    tax_usd: int | None
    consecutive_status_after: int | None
    rate_tier: int | None
    draft_consequence: str | None
    rule_id: str | None
    flags: tuple[str, ...] = ()
    missing_reason: str | None = None


@dataclass(frozen=True)
class CbtChange:
    """Before and after outcomes for a payroll change, with the incremental tax."""

    before: CbtOutcome
    after: CbtOutcome
    incremental_tax_usd: int | None
    reset_prevented: bool
    flags: tuple[str, ...] = field(default=())
    missing_reason: str | None = None


def cbt_tax(payroll_usd: int, *, season: int, as_of: str, prior_consecutive: int) -> CbtOutcome:
    """Tax and carried status for one season's tax payroll as known on ``as_of``.

    Args:
        payroll_usd: Final tax payroll in dollars.
        season: Season the payroll belongs to.
        as_of: ISO decision date; only rules known by then apply.
        prior_consecutive: Consecutive seasons over the threshold ending last season (0 = none).

    Returns:
        An outcome whose ``tax_usd`` is None, with ``missing_reason``, when no schedule is known.
    """
    rid = _regime_id(season)
    if rid is None or season not in _THRESHOLDS:
        return CbtOutcome(
            season,
            payroll_usd,
            None,
            None,
            None,
            None,
            None,
            None,
            (UNVERIFIED,),
            f"no schedule encoded for season {season}",
        )
    known = by_id()[rid]["known_date"]
    if as_of < known:
        return CbtOutcome(
            season,
            payroll_usd,
            None,
            None,
            None,
            None,
            None,
            rid,
            (UNVERIFIED,),
            f"{rid} was not known until {known}; as_of {as_of}",
        )
    reg = _REGIMES[rid]
    t_m, basis = _THRESHOLDS[season]
    threshold = int(t_m * M)
    flags = [UNVERIFIED] + (
        ["threshold_recalled_not_in_fetched_text"] if basis == "recalled" else []
    )
    over = payroll_usd - threshold
    if over <= 0:
        return CbtOutcome(season, payroll_usd, threshold, 0, 0, None, None, rid, tuple(flags))
    n = prior_consecutive + 1
    base = reg.base_bps[min(n, len(reg.base_bps)) - 1]
    edges = [0, *[b[0] * M for b in reg.bands]]
    rates = [base, *[base + (b[2] if n == 1 else b[1]) for b in reg.bands]]
    tax = 0.0
    for i, lo in enumerate(edges):
        hi = edges[i + 1] if i + 1 < len(edges) else None
        part = min(over, hi) - lo if hi is not None else over - lo
        if part > 0:
            tax += part * rates[i] / 10_000
    if len(edges) > 2 and over > edges[2]:
        flags.append("surcharge_band_composition_unverified")
    if n == 1 and len(reg.bands) == 3 and over > edges[3]:
        flags.append("third_tier_first_time_rate_unverified")
    draft = None
    if reg.draft_over_m is not None and over > reg.draft_over_m * M:
        draft = "first_round_pick_moves_back_10_places (secondary, unverified)"
    return CbtOutcome(
        season, payroll_usd, threshold, round(tax), n, min(n, 3), draft, rid, tuple(flags)
    )


def incremental_cbt(
    original_usd: int, revised_usd: int, *, season: int, as_of: str, prior_consecutive: int
) -> CbtChange:
    """Incremental tax = tax(revised) - tax(original); status carried, reset prevention flagged."""
    a = cbt_tax(original_usd, season=season, as_of=as_of, prior_consecutive=prior_consecutive)
    b = cbt_tax(revised_usd, season=season, as_of=as_of, prior_consecutive=prior_consecutive)
    flags = tuple(dict.fromkeys(a.flags + b.flags))
    if a.tax_usd is None or b.tax_usd is None:
        return CbtChange(a, b, None, False, flags, a.missing_reason or b.missing_reason)
    prevented = (
        prior_consecutive > 0
        and a.consecutive_status_after == 0
        and (b.consecutive_status_after or 0) > 0
    )
    return CbtChange(a, b, b.tax_usd - a.tax_usd, prevented, flags)
