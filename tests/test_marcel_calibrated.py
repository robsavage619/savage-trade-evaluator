"""Calibrated Marcel: missing seasons count as zero, and age bends the projection."""

from __future__ import annotations

import pytest

from savage_trade_evaluator.modeling import marcel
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


def test_constants_are_frozen_while_q001_awaits_its_sealed_look() -> None:
    # q001 is filed against the bench built on these numbers, and its spec does not
    # record them. Changing them changes that test. Add a new projection version
    # instead; edit this only after q001's 2026 look is recorded.
    assert marcel.CALIBRATED_LAGS == (0.4121, 0.2114, 0.1068)
    assert (marcel.CALIBRATED_UNDER_27, marcel.CALIBRATED_OVER_30) == (0.1140, -0.0326)
    assert marcel.CALIBRATED_INTERCEPT == 0.1627
