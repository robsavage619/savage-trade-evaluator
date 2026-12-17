"""Whether a trade is permitted on a date: blocked, unknown, conditional or feasible, with reasons.

Priority is blocked > unknown > conditional > feasible. A required consent with no record is
unknown, never feasible and never blocked. A later freeze can never block an earlier date.
"""

from __future__ import annotations

from dataclasses import dataclass

# (rule_id, start, end or None, evidence). end None means the end is not known.
_FREEZES = (
    ("R-2021-LOCKOUT", "2021-12-02", "2022-03-10", "secondary"),
    ("R-2026-LOCKOUT", "2026-12-02", None, "unconfirmed"),
)
_ORDER = ("blocked", "unknown", "conditional", "feasible")


@dataclass(frozen=True)
class Consent:
    """A consent the deal needs; ``record`` None means no evidence either way."""

    player_id: int
    kind: str  # "10_and_5" or "no_trade_clause"
    record: str | None  # "granted", "denied" or None when there is no evidence


@dataclass(frozen=True)
class Verdict:
    """blocked, unknown, conditional or feasible, with every reason found."""

    status: str
    reasons: tuple[str, ...]
    flags: tuple[str, ...] = ()


def check_transaction(
    *,
    as_of: str,
    involves_40man_player: bool,
    deadline: str | None,
    consents: tuple[Consent, ...] = (),
    incoming_40man: int = 0,
    outgoing_40man: int = 0,
    open_40man_spots: int | None = None,
) -> Verdict:
    """Classify a trade on ``as_of``.

    Args:
        as_of: ISO date of the proposed execution.
        involves_40man_player: Whether any moved player is on a 40-man roster (freeze covers).
        deadline: ISO deadline date for the season, or None when the caller does not know it.
        consents: Each player consent the deal needs, with its record.
        incoming_40man: 40-man players the club receives.
        outgoing_40man: 40-man players the club sends.
        open_40man_spots: Open spots on the receiving club's 40-man roster, or None if unknown.
    """
    found: list[tuple[str, str]] = []
    flags: list[str] = []
    for rid, start, end, ev in _FREEZES:
        if as_of >= start and (end is None or as_of <= end) and involves_40man_player:
            if end is not None:
                found.append(
                    ("blocked", f"{rid}: transactions of 40-man players frozen {start} to {end}")
                )
                flags.append("freeze_scope_recalled")
            else:
                found.append(
                    (
                        "unknown",
                        f"{rid}: lockout from {start} is {ev}; freeze scope and end unknown",
                    )
                )
                flags.append("lockout_unconfirmed")
    if deadline is None:
        found.append(("unknown", "trade deadline for the season not supplied"))
    elif as_of > deadline and involves_40man_player:
        found.append(("blocked", f"after the {deadline} deadline"))
    for c in consents:
        if c.record == "granted":
            continue
        if c.record == "denied":
            found.append(("blocked", f"player {c.player_id} denied {c.kind} consent"))
        else:
            found.append(
                ("unknown", f"player {c.player_id} needs {c.kind} consent and no record exists")
            )
    net = incoming_40man - outgoing_40man
    if net > 0:
        if open_40man_spots is None:
            found.append(("unknown", "receiving 40-man capacity not supplied"))
        elif open_40man_spots < net:
            found.append(
                (
                    "conditional",
                    f"needs {net - open_40man_spots} more 40-man spot(s): "
                    "a drop or designation first",
                )
            )
    status = next((s for s in _ORDER if any(f[0] == s for f in found)), "feasible")
    reasons = tuple(f"{s}: {r}" for s, r in found) or (
        "no blocking, unknown or conditional item found",
    )
    return Verdict(status, reasons, tuple(dict.fromkeys(flags)))
