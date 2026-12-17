"""Per-alternative economics for each club: cash, tax payroll, incremental tax, rights, obligations.

Output records follow INTERFACE ``econ``. Nothing unknown becomes zero: a missing baseline or an
unresolved tax treatment yields None plus ``missing_reason``.

Two treatments are not settled by any source I could read and are required inputs, not defaults:
  * ``tax_basis``: how a midseason trade moves tax payroll ("prorated" by days remaining,
    or "full_aav").
  * ``cbt_treatment``: how retained salary and cash in a trade count for tax payroll
    ("follows_player" = the receiving club carries the player's AAV share it pays;
    "sender_keeps_retained_share" = the sender keeps the retained fraction of AAV).
    Required whenever salary is retained or cash moves.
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


@dataclass(frozen=True)
class Move:
    """One player moving between clubs, with the cash the sender keeps paying by season."""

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


def economics(
    alt: Alternative,
    baselines: dict[int, ClubBaseline],
    *,
    event_id: str | None,
    deal_season: int,
    as_of: str,
    fraction_remaining: float,
    tax_basis: str,
    cbt_treatment: str | None,
) -> list[dict]:
    """One econ record per club and season for ``alt`` against standing pat.

    Args:
        alt: The alternative's players and cash legs.
        baselines: Standing-pat tax payroll, cash payroll and carried CBT status by club.
        event_id: Event key to stamp on the records.
        deal_season: Season of the trade.
        as_of: Decision date; only rules known then apply.
        fraction_remaining: Share of the deal season's salary still to be paid after the trade.
        tax_basis: ``"prorated"`` or ``"full_aav"`` for the deal season's tax payroll.
        cbt_treatment: ``"follows_player"``, ``"sender_keeps_retained_share"`` or None.
    """
    if tax_basis not in ("prorated", "full_aav"):
        raise ValueError("tax_basis must be 'prorated' or 'full_aav'")
    needs_treatment = any(m.retained_usd for m in alt.moves) or bool(alt.cash_legs)
    seasons = sorted(
        {y for m in alt.moves for y in m.contract.salary_usd if y >= deal_season}
        | {y for leg in alt.cash_legs for y in leg.usd if y >= deal_season}
    )
    out: list[dict] = []
    for club, base in baselines.items():
        prior_a = prior_b = base.prior_consecutive
        for y in seasons:
            f = fraction_remaining if y == deal_season else 1.0
            g = f if tax_basis == "prorated" and y == deal_season else 1.0
            cash = 0.0
            tax = 0.0
            for m in alt.moves:
                sal = m.contract.salary_usd.get(y)
                if sal is None or club not in (m.from_club, m.to_club):
                    continue
                ret = m.retained_usd.get(y, 0)
                sign = 1 if club == m.to_club else -1
                cash += sign * (sal - ret) * f
                share = (
                    (sal - ret) / sal
                    if cbt_treatment == "sender_keeps_retained_share" and sal
                    else 1.0
                )
                tax += sign * m.contract.aav_usd * g * share
            for leg in alt.cash_legs:
                amt = leg.usd.get(y, 0)
                cash += amt if club == leg.from_club else -amt if club == leg.to_club else 0
            cash_delta = round(cash)
            tax_delta: int | None = round(tax)
            missing = None
            flags = ["rate_schedule_unverified_primary", f"tax_basis_{tax_basis}"]
            if needs_treatment and cbt_treatment is None:
                tax_delta, missing = None, "cbt treatment of retained salary and cash unresolved"
            cash_base = base.cash_payroll_usd.get(y)
            tax_base = base.tax_payroll_usd.get(y)
            tax_total = incr = None
            reset = False
            draft = None
            status_after = None
            if (
                tax_delta is not None
                and tax_base is not None
                and prior_a is not None
                and prior_b is not None
            ):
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
            elif missing is None:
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
