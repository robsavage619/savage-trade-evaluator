"""Outcomes of sealed trades are refused before the store is opened."""

from __future__ import annotations

import inspect

import pytest

from savage_trade_evaluator.modeling.v2 import outcomes


@pytest.mark.parametrize("name", ["build_outcomes", "build_outcomes_fg", "build_captured_war"])
def test_sealed_trades_are_refused_before_any_read(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    def opened(*_: object, **__: object) -> None:
        raise AssertionError("the store was opened")

    monkeypatch.setattr(outcomes.db, "connect", opened)
    build = getattr(outcomes, name)
    with pytest.raises(ValueError, match="sealed"):
        build(end_season=2022)
    assert inspect.signature(build).parameters["end_season"].default == 2021
