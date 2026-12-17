"""Control rights: service time, arbitration, free-agent year, qualifying-offer paths.

Constants are read from the primary text: 172 days per service year (Art. XXI(A)(1)), arbitration
at three years and the Super Two test of 86 days plus the top 22% of the two-to-three-year class
(Art. VI(E)(1), 22% since the 2012-16 agreement, 17% before), free agency at six years
(Art. XX(B)(1)), qualifying offer terms (Art. XX(B)(3)-(4)). The Super Two cutoff itself is set
each year from the whole class, so it stays an input.
"""

from __future__ import annotations

from dataclasses import dataclass

from savage_trade_evaluator.rules.timeline import by_id

DAYS_PER_YEAR = 172
ARB_DAYS = 3 * DAYS_PER_YEAR
FA_DAYS = 6 * DAYS_PER_YEAR
SUPER_TWO_MIN_DAYS = 2 * DAYS_PER_YEAR
SUPER_TWO_MIN_SEASON_DAYS = 86
ONCE_ONLY_QO_KNOWN = "2016-11-30"  # 2017-21 agreement; the 2012-16 text has no once-only limit
TIERED_PICK_KNOWN = "2016-11-30"


@dataclass(frozen=True)
class RightsProjection:
    """Service days at season end, arbitration standing, first FA season, control horizon."""

    service_days_end: int
    arb_status: str  # eligible | not_eligible | super_two_unknown
    fa_season: int
    control_through: int
    flags: tuple[str, ...] = ("service_accrual_assumes_full_remaining_days",)


def project_rights(
    *,
    service_days_now: int,
    days_remaining: int,
    season: int,
    contract_end_season: int,
    super_two_cutoff_days: int | None = None,
    days_this_season: int | None = None,
) -> RightsProjection:
    """Service days at season end, arbitration standing, first FA season and control horizon.

    ``fa_season`` is the first season the player is a free agent; control runs through the later of
    the contract end and the season before that. A player between two and three years is
    ``super_two_unknown`` unless the class cutoff and his days in this season are both supplied;
    fewer than 86 days this season rules him out regardless of the cutoff.
    """
    end = service_days_now + days_remaining
    if end >= ARB_DAYS:
        arb = "eligible"
    elif end >= SUPER_TWO_MIN_DAYS:
        if days_this_season is not None and days_this_season < SUPER_TWO_MIN_SEASON_DAYS:
            arb = "not_eligible"
        elif super_two_cutoff_days is None or days_this_season is None:
            arb = "super_two_unknown"
        else:
            arb = "eligible" if end >= super_two_cutoff_days else "not_eligible"
    else:
        arb = "not_eligible"
    missing = max(0, FA_DAYS - end)
    fa = season + 1 + -(-missing // DAYS_PER_YEAR)
    return RightsProjection(end, arb, fa, max(contract_end_season, fa - 1))


@dataclass(frozen=True)
class QoStatus:
    """Qualifying-offer eligibility (None = unknown) with reasons and the former club's pick."""

    eligible: bool | None
    reasons: tuple[str, ...]
    pick_compensation: str | None = None
    missing_reason: str | None = None


def qo_pick_compensation(
    *,
    as_of: str,
    revenue_sharing_payee: bool | None,
    cbt_payor: bool | None,
    total_guarantee_usd: int | None,
) -> tuple[str | None, str | None]:
    """Former club's Special Draft Choice and the reason it is None. Art. XX(B)(4)(b).

    Before the 2017-21 agreement was known the pick was a single slot after the last first-round
    selection for every club. After it: after Competitive Balance Round B by default; after the
    first round for a revenue-sharing payee when the player signs for $50M or more; after the
    fourth round for a CBT payor, whatever its revenue-sharing status.
    """
    if as_of < by_id()["R-2012-QO"]["known_date"]:
        return None, "no qualifying-offer system known at this date"
    if as_of < TIERED_PICK_KNOWN:
        return "special pick after the last first-round selection", None
    if cbt_payor is True:
        return "special pick after the fourth round", None
    if cbt_payor is None or revenue_sharing_payee is None:
        return None, "former club's CBT or revenue-sharing status not supplied"
    if revenue_sharing_payee:
        if total_guarantee_usd is None:
            return None, "signing contract's total guarantee not known"
        if total_guarantee_usd >= 50_000_000:
            return "special pick after the first round", None
    return "special pick after Competitive Balance Round B", None


def qo_status(
    *,
    as_of: str,
    holder: str,
    prior_qo: bool | None,
    free_agent_after_season: bool,
    acquired_midseason: bool,
    revenue_sharing_payee: bool | None = None,
    cbt_payor: bool | None = None,
    total_guarantee_usd: int | None = None,
) -> QoStatus:
    """Whether a club holds a qualifying-offer option on a player this offseason.

    ``holder`` is ``"seller"`` (kept him all season) or ``"buyer"`` (acquired him in season).
    Art. XX(B)(3): only a club that held the player under reserve continuously since Opening Day
    may tender, so the midseason buyer has no option. The once-per-career limit appears from the
    2017-21 agreement on. The offer amount (Attachment 45) is not encoded.
    """
    if as_of < by_id()["R-2012-QO"]["known_date"]:
        return QoStatus(False, ("no qualifying-offer system known at this date",))
    reasons: list[str] = []
    if not free_agent_after_season:
        reasons.append("player is not an impending free agent")
    if prior_qo is True and as_of >= ONCE_ONLY_QO_KNOWN:
        reasons.append("player already received a qualifying offer in his career")
    if holder == "buyer" and acquired_midseason:
        reasons.append("acquired during the season: not held continuously since Opening Day")
    if reasons:
        return QoStatus(False, tuple(reasons), None, "not eligible")
    if prior_qo is None and as_of >= ONCE_ONLY_QO_KNOWN:
        return QoStatus(None, ("prior qualifying-offer history unknown",), None, "prior_qo unknown")
    pick, why = qo_pick_compensation(
        as_of=as_of,
        revenue_sharing_payee=revenue_sharing_payee,
        cbt_payor=cbt_payor,
        total_guarantee_usd=total_guarantee_usd,
    )
    return QoStatus(True, ("eligible",), pick, why)


def rental_paths(
    *,
    as_of: str,
    prior_qo: bool | None,
    free_agent_after_season: bool = True,
    revenue_sharing_payee: bool | None = None,
    cbt_payor: bool | None = None,
    total_guarantee_usd: int | None = None,
) -> dict[str, dict]:
    """Seller keep-and-offer outcomes versus the midseason buyer's outcomes for one rental."""
    seller = qo_status(
        as_of=as_of,
        holder="seller",
        prior_qo=prior_qo,
        free_agent_after_season=free_agent_after_season,
        acquired_midseason=False,
        revenue_sharing_payee=revenue_sharing_payee,
        cbt_payor=cbt_payor,
        total_guarantee_usd=total_guarantee_usd,
    )
    buyer = qo_status(
        as_of=as_of,
        holder="buyer",
        prior_qo=prior_qo,
        free_agent_after_season=free_agent_after_season,
        acquired_midseason=True,
    )
    outcomes = (
        ["accept_offer", "reject_and_depart_with_pick", "reject_and_re_sign"]
        if seller.eligible
        else (
            ["unknown_until_prior_qo_known"]
            if seller.eligible is None
            else ["depart_without_pick", "re_sign"]
        )
    )
    return {
        "seller_keeps": {"qo": seller, "outcomes": outcomes},
        "buyer_acquires": {"qo": buyer, "outcomes": ["depart_without_pick", "re_sign"]},
    }
