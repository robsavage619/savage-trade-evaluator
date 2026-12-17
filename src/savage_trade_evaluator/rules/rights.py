"""Control rights: service time, arbitration, free-agent year, qualifying-offer paths.

Service constants are recalled, not read from a primary text (timeline row R-UNCH-6YR-FA and
R-UNCH-ARB3), so projections carry ``service_constants_recalled``. Unknown stays None.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from savage_trade_evaluator.rules.timeline import by_id

DAYS_PER_YEAR = 172
ARB_DAYS = 3 * DAYS_PER_YEAR
FA_DAYS = 6 * DAYS_PER_YEAR
SUPER_TWO_MIN_DAYS = 2 * DAYS_PER_YEAR
SERVICE_FLAG = "service_constants_recalled"


@dataclass(frozen=True)
class RightsProjection:
    """Service days at season end, arbitration standing, first FA season, control horizon."""

    service_days_end: int
    arb_status: str  # eligible | not_eligible | super_two_unknown
    fa_season: int
    control_through: int
    flags: tuple[str, ...] = (SERVICE_FLAG, "service_accrual_assumes_full_remaining_days")


def project_rights(
    *,
    service_days_now: int,
    days_remaining: int,
    season: int,
    contract_end_season: int,
    super_two_cutoff_days: int | None = None,
) -> RightsProjection:
    """Service days at season end, arbitration standing, first FA season and control horizon.

    ``fa_season`` is the first season the player is a free agent; control runs through the later of
    the contract end and the season before that. A player between two and three years with no
    cutoff supplied is ``super_two_unknown`` (the cutoff is set each year from the whole class).
    """
    end = service_days_now + days_remaining
    if end >= ARB_DAYS:
        arb = "eligible"
    elif end >= SUPER_TWO_MIN_DAYS:
        arb = (
            "super_two_unknown"
            if super_two_cutoff_days is None
            else ("eligible" if end >= super_two_cutoff_days else "not_eligible")
        )
    else:
        arb = "not_eligible"
    missing = max(0, FA_DAYS - end)
    fa = season + 1 + -(-missing // DAYS_PER_YEAR)
    return RightsProjection(end, arb, fa, max(contract_end_season, fa - 1))


@dataclass(frozen=True)
class QoStatus:
    """Qualifying-offer eligibility (None = unknown) with reasons; pick None if unverified."""

    eligible: bool | None
    reasons: tuple[str, ...]
    pick_compensation: str | None = None
    missing_reason: str | None = None
    flags: tuple[str, ...] = field(default=("qo_terms_recalled_unverified",))


def qo_status(
    *,
    as_of: str,
    holder: str,
    prior_qo: bool | None,
    free_agent_after_season: bool,
    acquired_midseason: bool,
) -> QoStatus:
    """Whether a club holds a qualifying-offer option on a player this offseason.

    ``holder`` is ``"seller"`` (kept him all season) or ``"buyer"`` (acquired him in season).
    Under the 2022-26 terms the midseason buyer has no option (run brief; row R-2022-QO). Pick
    compensation and the offer amount are unverified, so they stay None with a reason.
    """
    if as_of < by_id()["R-2012-QO"]["known_date"]:
        return QoStatus(False, ("no qualifying-offer system known at this date",))
    reasons: list[str] = []
    if not free_agent_after_season:
        reasons.append("player is not an impending free agent")
    if prior_qo is True:
        reasons.append("player already received a qualifying offer in his career")
    if holder == "buyer" and acquired_midseason:
        reasons.append("acquired during the season: no qualifying offer for the acquiring club")
    if reasons:
        return QoStatus(False, tuple(reasons), None, "not eligible")
    if prior_qo is None:
        return QoStatus(None, ("prior qualifying-offer history unknown",), None, "prior_qo unknown")
    return QoStatus(
        True, ("eligible",), None, "pick tier and offer amount unverified (primary text blocked)"
    )


def rental_paths(
    *, as_of: str, prior_qo: bool | None, free_agent_after_season: bool = True
) -> dict[str, dict]:
    """Seller keep-and-offer outcomes versus the midseason buyer's outcomes for one rental."""
    seller = qo_status(
        as_of=as_of,
        holder="seller",
        prior_qo=prior_qo,
        free_agent_after_season=free_agent_after_season,
        acquired_midseason=False,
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
