"""Rotation arithmetic for a replay: allocate the bottleneck slot's innings with and without a move.

Allocation and runs saved come from the Padres rotation allocator (``padres_analytics.study.
rotation``), imported lazily so the module loads without the Padres source on the path.
"""

from __future__ import annotations

from typing import Any

RUNS_PER_WIN = 10.0  # rule of thumb; an assumption, not fitted


def _rotation() -> Any:
    # The Padres engine is an optional cross-repo dependency, absent from this environment.
    from padres_analytics.study import rotation  # pyright: ignore[reportMissingImports]

    return rotation


def slot_innings(remaining_games: int, rotation_size: int, lg_ip_per_start: float) -> float:
    """Scheduled innings for one rotation slot over the rest of the season."""
    return remaining_games / rotation_size * lg_ip_per_start


def available_innings(starts_left: float, ip_per_start: float | None, share: float | None) -> float:
    """Innings a starter can give: starts left times the share he usually makes times IP/start."""
    if ip_per_start is None or share is None:
        raise ValueError("no workload history; the caller must decide and flag the fallback")
    return starts_left * share * ip_per_start


def allocate_slot(
    scheduled: float,
    base: list[tuple[str, float, float]],
    target: tuple[str, float, float] | None,
    fallback_ra9: float,
) -> dict[str, Any]:
    """Allocate ``scheduled`` innings across ``base`` arms plus an optional ``target``.

    Each arm is (name, ra9, available innings). Returns innings by arm, the fallback share, the
    runs allowed, and runs saved by the target (None when there is no target).
    """
    rot = _rotation()
    arms = [rot.Arm(n, r, a) for n, r, a in base]
    allocs = list(arms)
    if target is not None:
        allocs.append(rot.Arm(*target))
    given, rest = rot.allocate(scheduled, allocs, fallback_ra9)
    out: dict[str, Any] = {
        "innings": {a.name: round(g, 2) for a, g in zip(allocs, given, strict=True)},
        "fallback_innings": round(rest, 2),
        "runs_allowed": round(rot.runs_allowed(scheduled, allocs, fallback_ra9), 3),
        "runs_saved": None,
    }
    if target is not None:
        out["runs_saved"] = round(rot.runs_saved(scheduled, arms, allocs[-1], fallback_ra9), 3)
    return out
