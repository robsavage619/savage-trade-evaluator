"""Calibrated Marcel: missing seasons count as zero, and age bends the projection."""

from __future__ import annotations

import pytest

from savage_trade_evaluator.modeling.marcel import calibrated_projection


def test_missing_seasons_count_as_zero() -> None:
    assert calibrated_projection(3.0, None, None, 28) == pytest.approx(
        calibrated_projection(3.0, 0.0, 0.0, 28)
    )


def test_regresses_toward_the_mean() -> None:
    star = calibrated_projection(6.0, 6.0, 6.0, 28)
    assert 3.0 < star < 6.0


def test_young_players_get_a_bump_and_old_ones_a_cut() -> None:
    prime = calibrated_projection(2.0, 2.0, 2.0, 28)
    assert calibrated_projection(2.0, 2.0, 2.0, 23) > prime
    assert calibrated_projection(2.0, 2.0, 2.0, 36) < prime
