"""Competitive balance tax on a revised payroll, resolved by decision date.

Incremental tax = tax on the whole revised payroll minus tax on the original payroll, with
consecutive-year status carried in. Constants are read from the primary agreement text
(Article XXIII of the 2012-16, 2017-21 and 2022-26 agreements); each regime points at its
timeline row. A schedule applies only when ``as_of`` is on or after the date clubs knew it, so
a later agreement can never enter an earlier decision.

Not encoded, so the result is unknown rather than a guess:
  * seasons before 2012. The 2007-11 agreement uses a rate ladder that steps down one level per
    year under the threshold (Art. XXIII(B)(3)), which a consecutive count cannot express.
  * the 2012 season needs the club's 2011 rate level mapped to a status: a 22.5% payer
    enters 2012 with ``prior_consecutive`` 1, a 30% payer 2, a 40% payer 3.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from savage_trade_evaluator.rules.timeline import by_id

M = 1_000_000

# Threshold in $M by season; source: Article XXIII(B)(2) of the governing agreement.
_THRESHOLDS: dict[int, int] = {
    2012: 178,
    2013: 178,
    2014: 189,
    2015: 189,
    2016: 189,
    2017: 195,
    2018: 197,
    2019: 206,
    2020: 208,
    2021: 210,
    2022: 230,
    2023: 233,
    2024: 237,
    2025: 241,
    2026: 244,
}


@dataclass(frozen=True)
class _Regime:
    rule_id: str
    base_bps: tuple[int, ...]  # rate by consecutive season (1, 2, 3, ...); the last entry repeats
    bands: tuple[tuple[int, int, int], ...]  # (over-threshold $M, surcharge bps, first-time bps)
    draft_from_season: int | None  # second-surcharge draft penalty starts here


_LADDER_2013 = (1750, 3000, 4000, 5000)
_SURCHARGE_2017 = ((20, 1200, 1200), (40, 4500, 4250))
_REGIMES = {
    "2012": _Regime("R-2012-CBT", (2000, 3000, 4000, 4250), (), None),
    "2013-16": _Regime("R-2012-CBT", _LADDER_2013, (), None),
    "2017-21": _Regime("R-2017-CBT", (2000, 3000, 5000), _SURCHARGE_2017, 2018),
    "2022-26": _Regime(
        "R-2022-CBT", (2000, 3000, 5000), (*_SURCHARGE_2017, (60, 6000, 6000)), 2022
    ),
}


def _regime(season: int) -> _Regime | None:
    if season == 2012:
        return _REGIMES["2012"]
    if 2013 <= season <= 2016:
        return _REGIMES["2013-16"]
    if 2017 <= season <= 2021:
        return _REGIMES["2017-21"]
    if 2022 <= season <= 2026:
        return _REGIMES["2022-26"]
    return None


def _raw_tax(over: int, reg: _Regime, n: int) -> float:
    base = reg.base_bps[min(n, len(reg.base_bps)) - 1]
    edges = [0, *[b[0] * M for b in reg.bands]]
    rates = [base, *[base + (b[2] if n == 1 else b[1]) for b in reg.bands]]
    total = 0.0
    for i, lo in enumerate(edges):
        hi = edges[i + 1] if i + 1 < len(edges) else None
        part = (min(over, hi) if hi is not None else over) - lo
        if part > 0:
            total += part * rates[i] / 10_000
    return total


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
        payroll_usd: Final Actual Club Payroll in dollars.
        season: Season (Contract Year) the payroll belongs to.
        as_of: ISO decision date; only rules known by then apply.
        prior_consecutive: Consecutive seasons over the threshold ending last season (0 = none).

    Returns:
        An outcome whose ``tax_usd`` is None, with ``missing_reason``, when no schedule is known.
    """
    reg = _regime(season)
    if reg is None or season not in _THRESHOLDS:
        return CbtOutcome(
            season,
            payroll_usd,
            None,
            None,
            None,
            None,
            None,
            None,
            (),
            f"no schedule encoded for season {season}",
        )
    known = by_id()[reg.rule_id]["known_date"]
    if as_of < known:
        return CbtOutcome(
            season,
            payroll_usd,
            None,
            None,
            None,
            None,
            None,
            reg.rule_id,
            (),
            f"{reg.rule_id} was not known until {known}; as_of {as_of}",
        )
    threshold = _THRESHOLDS[season] * M
    over = payroll_usd - threshold
    if over <= 0:
        return CbtOutcome(season, payroll_usd, threshold, 0, 0, None, None, reg.rule_id)
    n = prior_consecutive + 1
    tax = _raw_tax(over, reg, n)
    flags: list[str] = []
    if season == 2017:
        old = (
            _raw_tax(payroll_usd - 189 * M, _REGIMES["2013-16"], n)
            if payroll_usd > 189 * M
            else 0.0
        )
        if (tax + old) / 2 < tax:
            tax = (tax + old) / 2
            flags.append("phase_in_2017_applied")
    draft = None
    if reg.draft_from_season is not None and season >= reg.draft_from_season and over >= 40 * M:
        draft = "highest draft pick moves back ten places (second-highest if top six)"
    return CbtOutcome(
        season, payroll_usd, threshold, round(tax), n, min(n, 3), draft, reg.rule_id, tuple(flags)
    )


def incremental_cbt(
    original_usd: int, revised_usd: int, *, season: int, as_of: str, prior_consecutive: int
) -> CbtChange:
    """Incremental tax = tax(revised) - tax(original); status carried, resets flagged."""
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
