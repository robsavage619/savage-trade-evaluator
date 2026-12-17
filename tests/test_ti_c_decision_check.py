"""Independent recomputation of the brief's hand-worked decision (section 3)."""

from __future__ import annotations

import pytest

WEIGHTS = (1.0, 0.9, 0.81)
ACTIONS = {
    "stand_pat": (0.0, 0.0, 0.0),
    "cheaper": (0.45, -0.05, -0.05),
    "preferred_A": (0.90, -0.20, -0.25),
    "preferred_AB": (0.90, -0.35, -0.45),
}


def weighted_total(deltas: tuple[float, ...], weights: tuple[float, ...] = WEIGHTS) -> float:
    """Weighted sum of championship-probability point changes by year."""
    return sum(w * d for w, d in zip(weights, deltas, strict=True))


def breakeven_current_weight(better: tuple[float, ...], base: tuple[float, ...]) -> float:
    """Current-year weight at which ``better`` ties ``base``, holding later weights fixed."""
    later = sum(w * (b - a) for w, b, a in zip(WEIGHTS[1:], better[1:], base[1:], strict=True))
    gain_now = better[0] - base[0]
    return -later / gain_now


def test_weighted_totals() -> None:
    got = {k: weighted_total(v) for k, v in ACTIONS.items()}
    assert got["cheaper"] == pytest.approx(0.3645)
    assert got["preferred_A"] == pytest.approx(0.5175)
    assert got["preferred_AB"] == pytest.approx(0.2205)
    assert got["stand_pat"] == 0.0


def test_room_and_cost_of_b() -> None:
    t = {k: weighted_total(v) for k, v in ACTIONS.items()}
    assert t["preferred_A"] - t["cheaper"] == pytest.approx(0.153)
    assert t["preferred_A"] - t["preferred_AB"] == pytest.approx(0.297)
    assert t["preferred_AB"] > t["stand_pat"]  # beats doing nothing, loses to the cheaper deal
    assert t["preferred_AB"] < t["cheaper"]


def test_current_year_weight_breakeven() -> None:
    w = breakeven_current_weight(ACTIONS["preferred_AB"], ACTIONS["cheaper"])
    assert w == pytest.approx((0.30 * 0.9 + 0.40 * 0.81) / 0.45)
    assert w == pytest.approx(1.32)
