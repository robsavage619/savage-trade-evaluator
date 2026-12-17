"""Per-alternative economics for each club: cash, tax payroll, incremental tax, rights, obligations.

Output records follow INTERFACE ``econ``. Nothing unknown becomes zero: a missing baseline or an
unresolved tax treatment yields None plus ``missing_reason``.

Tax payroll follows Article XXIII(C)(2)(b) of the 2022-26 agreement (same shape in 2017-21):
  * salary is allocated to the assignor through the day of the assignment and to the assignee from
    the next day, so the deal season moves by the share of days remaining (``fraction_remaining``);
  * cash that defrays salary is added to the payor's payroll and subtracted from the payee's, and
    the payee's credit cannot exceed the acquired salaries counted in its payroll;
  * cash not tied to salary is added to the payor's payroll (a deal after the Trade Deadline
    lands in the next Contract Year, so the caller keys it to that season) and gets the same
    capped credit.
Not modeled, and flagged on the record: the assignor's net overcharge/undercharge true-up and
the assignee's AAV recalculation for multi-year contracts (pass ``aav_after_assignment_usd``).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from savage_trade_evaluator.rules.cbt import cbt_tax
from savage_trade_evaluator.rules.rights import project_rights
from savage_trade_evaluator.rules.timeline import RULE_VERSION, SNAPSHOT_ID


@dataclass(frozen=True)
class Contract:
    """A player's cash by season, tax value (AAV), end season and unpriced obligations."""

    player_id: int
    salary_usd: dict[int, int]
    aav_usd: int
    end_season: int
    obligations: tuple[str, ...] = ()
    service_days_now: int | None = None
    days_remaining: int | None = None
    aav_after_assignment_usd: int | None = None


@dataclass(frozen=True)
class Move:
    """One player moving between clubs, with the annual cash the sender keeps paying by season."""

    contract: Contract
    from_club: int
    to_club: int
    retained_usd: dict[int, int] = field(default_factory=dict)


@dataclass(frozen=True)
class CashLeg:
    """Cash from one club to another by season."""

    from_club: int
    to_club: int
    usd: dict[int, int]


@dataclass(frozen=True)
class Alternative:
    """A complete deal: players moved and cash legs. Stand pat is an empty alternative."""

    alternative_id: str
    moves: tuple[Move, ...] = ()
    cash_legs: tuple[CashLeg, ...] = ()


@dataclass(frozen=True)
class ClubBaseline:
    """Standing-pat payrolls and the consecutive CBT years entering the first season."""

    club: int
    tax_payroll_usd: dict[int, int | None]
    prior_consecutive: int | None
    cash_payroll_usd: dict[int, int | None] = field(default_factory=dict)


def _rights(alt: Alternative, club: int, season: int) -> dict:
    def one(m: Move) -> dict:
        c = m.contract
        if c.service_days_now is not None and c.days_remaining is not None:
            p = project_rights(
                service_days_now=c.service_days_now,
                days_remaining=c.days_remaining,
                season=season,
                contract_end_season=c.end_season,
            )
            return {
                "player_id": c.player_id,
                "control_through": p.control_through,
                "fa_season": p.fa_season,
                "arb_status": p.arb_status,
                "flags": list(p.flags),
            }
        return {
            "player_id": c.player_id,
            "control_through": c.end_season,
            "fa_season": None,
            "arb_status": None,
            "flags": ["control_beyond_contract_unknown"],
        }

    return {
        "gained": [one(m) for m in alt.moves if m.to_club == club],
        "lost": [one(m) for m in alt.moves if m.from_club == club],
    }


def _tax_delta(
    alt: Alternative, club: int, y: int, deal_season: int, f: float
) -> tuple[float, list[str]]:
    """Change in this club's Actual Club Payroll for season ``y`` under Art. XXIII(C)(2)(b)."""
    g = f if y == deal_season else 1.0
    flags: list[str] = []
    acquired = paid = received = 0.0
    delta = 0.0
    for m in alt.moves:
        sal = m.contract.salary_usd.get(y)
        if sal is None or club not in (m.from_club, m.to_club):
            continue
        multi_year = any(s > deal_season for s in m.contract.salary_usd)
        if multi_year:
            flags.append("net_over_undercharge_not_modeled")
        ret = m.retained_usd.get(y, 0) * g
        if club == m.to_club:
            aav = m.contract.aav_after_assignment_usd or m.contract.aav_usd
            if multi_year and m.contract.aav_after_assignment_usd is None:
                flags.append("assignee_aav_recalculation_not_modeled")
            acquired += aav * g
            received += ret
        else:
            delta -= m.contract.aav_usd * g
            paid += ret
    for leg in alt.cash_legs:
        amt = leg.usd.get(y, 0)
        paid += amt if club == leg.from_club else 0
        received += amt if club == leg.to_club else 0
    return delta + acquired + paid - min(received, acquired), flags


def economics(
    alt: Alternative,
    baselines: dict[int, ClubBaseline],
    *,
    event_id: str | None,
    deal_season: int,
    as_of: str,
    fraction_remaining: float,
) -> list[dict]:
    """One econ record per club and season for ``alt`` against standing pat.

    Args:
        alt: The alternative's players and cash legs.
        baselines: Standing-pat tax payroll, cash payroll and carried CBT status by club.
        event_id: Event key to stamp on the records.
        deal_season: Season of the trade.
        as_of: Decision date; only rules known then apply.
        fraction_remaining: Share of the deal season's days (and salary) left after the trade.
    """
    seasons = sorted(
        {y for m in alt.moves for y in m.contract.salary_usd if y >= deal_season}
        | {y for leg in alt.cash_legs for y in leg.usd if y >= deal_season}
    )
    out: list[dict] = []
    for club, base in baselines.items():
        prior_a = prior_b = base.prior_consecutive
        for y in seasons:
            f = fraction_remaining if y == deal_season else 1.0
            cash = 0.0
            for m in alt.moves:
                sal = m.contract.salary_usd.get(y)
                if sal is None or club not in (m.from_club, m.to_club):
                    continue
                sign = 1 if club == m.to_club else -1
                cash += sign * (sal - m.retained_usd.get(y, 0)) * f
            for leg in alt.cash_legs:
                amt = leg.usd.get(y, 0)
                cash += amt if club == leg.from_club else -amt if club == leg.to_club else 0
            cash_delta = round(cash)
            raw_tax, flags = _tax_delta(alt, club, y, deal_season, fraction_remaining)
            tax_delta = round(raw_tax)
            flags = list(dict.fromkeys(flags))
            missing = None
            cash_base = base.cash_payroll_usd.get(y)
            tax_base = base.tax_payroll_usd.get(y)
            tax_total = incr = None
            reset = False
            draft = None
            status_after = None
            if tax_base is not None and prior_a is not None and prior_b is not None:
                a = cbt_tax(tax_base, season=y, as_of=as_of, prior_consecutive=prior_a)
                b = cbt_tax(tax_base + tax_delta, season=y, as_of=as_of, prior_consecutive=prior_b)
                tax_total = tax_base + tax_delta
                if a.tax_usd is None or b.tax_usd is None:
                    missing = a.missing_reason or b.missing_reason
                else:
                    incr = b.tax_usd - a.tax_usd
                    reset = (
                        prior_b > 0
                        and a.consecutive_status_after == 0
                        and (b.consecutive_status_after or 0) > 0
                    )
                    draft, status_after = b.draft_consequence, b.consecutive_status_after
                    prior_a, prior_b = a.consecutive_status_after, b.consecutive_status_after
                flags += [x for x in b.flags if x not in flags]
            else:
                missing = "baseline tax payroll or carried CBT status not supplied"
            out.append(
                {
                    "event_id": event_id,
                    "alternative_id": alt.alternative_id,
                    "club": club,
                    "season": y,
                    "cash_usd": None if cash_base is None else cash_base + cash_delta,
                    "cash_delta_usd": cash_delta,
                    "tax_payroll_usd": tax_total,
                    "tax_payroll_delta_usd": tax_delta,
                    "incremental_tax_usd": incr,
                    "cbt_consecutive_status_after": status_after,
                    "reset_prevented": reset,
                    "draft_consequence": draft,
                    "rights_remaining": _rights(alt, club, deal_season),
                    "obligations": sorted(
                        {o for m in alt.moves if m.to_club == club for o in m.contract.obligations}
                    ),
                    "flags": flags,
                    "missing_reason": missing,
                    "known_date": as_of,
                    "effective_date": as_of,
                    "snapshot_id": SNAPSHOT_ID,
                    "rule_version": RULE_VERSION,
                }
            )
    return out
