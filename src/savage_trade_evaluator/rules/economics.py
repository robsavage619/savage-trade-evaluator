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
From 2022-03-10 (R-2022-CBT-ALLOC; neither mechanic is in the 2007-11, 2012-16 or 2017-21 text)
two more steps apply to a traded contract, both in Art. XXIII(C)(2)(b)(i):
  * A, assignee: the AAV is recalculated as if the contract began the day after the assignment
    (Art. XXIII(E)(2): the first, partial year counts as the fraction of days left). Computed here
    from the cash salary by season; exact only when the contract has no signing bonus or deferral.
    ``aav_after_assignment_usd`` overrides it.
  * B, assignor: ``paid - allocated`` to date is a Net Undercharge when positive, spread over the
    remaining guaranteed years (the current year at the fraction of days left) and added to the
    assignor's payroll. When negative it is a Net Overcharge spread over the seasons spent with the
    assignor; the current season's share is deducted now, and earlier seasons' shares are reported
    in ``true_up`` because their tax credit needs those years' payrolls. Needs
    ``paid_by_assignor_usd`` and ``allocated_to_assignor_usd``; absent, the record is flagged
    ``net_over_undercharge_inputs_missing``.
For a deal between seasons, pass the first season the assignee pays as ``deal_season`` with
``fraction_remaining`` 1.0. Before 2022-03-10 neither step applies and no flag is raised.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from savage_trade_evaluator.rules.cbt import cbt_tax
from savage_trade_evaluator.rules.rights import project_rights
from savage_trade_evaluator.rules.timeline import RULE_VERSION, SNAPSHOT_ID

TRUE_UP_EFFECTIVE = "2022-03-10"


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
    guaranteed_through: int | None = None
    paid_by_assignor_usd: int | None = None
    allocated_to_assignor_usd: int | None = None
    seasons_with_assignor_before: int = 0


@dataclass(frozen=True)
class Move:
    """One player moving between clubs, with the annual cash the sender keeps paying by season."""

    contract: Contract
    from_club: int
    to_club: int
    retained_usd: dict[int, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Refuse a sender who keeps less than nothing or more than the season's salary."""
        for y, kept in self.retained_usd.items():
            owed = self.contract.salary_usd.get(y, 0)
            if not 0 <= kept <= owed:
                raise ValueError(f"{y}: the sender cannot keep ${kept:,} of ${owed:,} in salary")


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


def _remaining_weights(c: Contract, deal_season: int, f: float) -> dict[int, float]:
    """Days-share weight of each guaranteed season from the assignment on (deal season at ``f``)."""
    last = c.guaranteed_through
    return {
        y: (f if y == deal_season else 1.0)
        for y in sorted(c.salary_usd)
        if y >= deal_season and (last is None or y <= last)
    }


def recalculated_aav(c: Contract, deal_season: int, f: float) -> int | None:
    """AAV as if the contract began the day after the assignment (Art. XXIII(C)(2)(b)(i)(A))."""
    w = _remaining_weights(c, deal_season, f)
    if not w or sum(w.values()) == 0:
        return None
    return round(sum(c.salary_usd[y] * k for y, k in w.items()) / sum(w.values()))


def _true_up(c: Contract, deal_season: int, f: float) -> tuple[dict[int, float], dict]:
    """Assignor's net over/undercharge: payroll adjustment by season, plus a record of the step.

    Overcharge shares for seasons before the deal season are returned in the record, not applied.
    """
    if c.paid_by_assignor_usd is None or c.allocated_to_assignor_usd is None:
        return {}, {}
    net = c.paid_by_assignor_usd - c.allocated_to_assignor_usd
    if net > 0:
        w = _remaining_weights(c, deal_season, f)
        tot = sum(w.values())
        adj = {y: net * k / tot for y, k in w.items()} if tot else {}
        return adj, {"kind": "net_undercharge", "net_usd": net, "added_by_season_usd": adj}
    if net < 0:
        over = -net
        mine = 1.0 - f
        tot = mine + c.seasons_with_assignor_before
        if tot <= 0:
            return {}, {"kind": "net_overcharge_no_assignor_seasons", "net_usd": over}
        now = over * mine / tot
        return {deal_season: -now}, {
            "kind": "net_overcharge",
            "net_usd": over,
            "deducted_now_usd": now,
            "prior_seasons_share_usd": over - now,
            "prior_seasons_share_note": "tax credit needs those seasons' payrolls; not applied",
        }
    return {}, {"kind": "none", "net_usd": 0}


def _tax_delta(
    alt: Alternative, club: int, y: int, deal_season: int, f: float, as_of: str
) -> tuple[float, list[str], list[dict]]:
    """Change in this club's Actual Club Payroll for season ``y`` under Art. XXIII(C)(2)(b)."""
    g = f if y == deal_season else 1.0
    flags: list[str] = []
    steps: list[dict] = []
    acquired = paid = received = 0.0
    delta = 0.0
    modern = as_of >= TRUE_UP_EFFECTIVE
    for m in alt.moves:
        c = m.contract
        sal = c.salary_usd.get(y)
        if sal is None or club not in (m.from_club, m.to_club):
            continue
        multi_year = any(s > deal_season for s in c.salary_usd)
        ret = m.retained_usd.get(y, 0) * g
        if club == m.to_club:
            aav = c.aav_after_assignment_usd or c.aav_usd
            if modern and c.aav_after_assignment_usd is None:
                recalc = recalculated_aav(c, deal_season, f)
                if recalc is not None:
                    aav = recalc
                    if multi_year:
                        flags.append("aav_recalculated_from_cash_by_season")
                    if multi_year and c.guaranteed_through is None:
                        flags.append("all_listed_seasons_assumed_guaranteed")
            acquired += aav * g
            received += ret
        else:
            delta -= c.aav_usd * g
            paid += ret
            if modern:
                adj, step = _true_up(c, deal_season, f)
                if step:
                    delta += adj.get(y, 0.0)
                    if y == deal_season:
                        steps.append({"player_id": c.player_id, **step})
                    if step["kind"] == "net_overcharge_no_assignor_seasons":
                        flags.append("net_overcharge_no_assignor_seasons")
                elif multi_year or c.end_season > deal_season or c.seasons_with_assignor_before:
                    flags.append("net_over_undercharge_inputs_missing")
    for leg in alt.cash_legs:
        amt = leg.usd.get(y, 0)
        paid += amt if club == leg.from_club else 0
        received += amt if club == leg.to_club else 0
    return delta + acquired + paid - min(received, acquired), flags, steps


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
            raw_tax, flags, true_up = _tax_delta(
                alt, club, y, deal_season, fraction_remaining, as_of
            )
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
                    "true_up": true_up,
                    "flags": flags,
                    "missing_reason": missing,
                    "known_date": as_of,
                    "effective_date": as_of,
                    "snapshot_id": SNAPSHOT_ID,
                    "rule_version": RULE_VERSION,
                }
            )
    return out
