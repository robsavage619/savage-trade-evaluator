"""Sealed trades: no outcome is read, no fit or test includes them, and they can be forecast."""

from __future__ import annotations

import inspect
import json

import numpy as np
import pandas as pd
import pytest

from savage_trade_evaluator.modeling import production_fit, scenario_engine, v3, v3_multilevel
from savage_trade_evaluator.modeling.v2 import backtest, outcomes

KEYS = ["trade_event_id", "receiver_bref", "trade_season"]


def _frame(seasons: range, per: int = 20) -> pd.DataFrame:
    """Every trade has a feature; the outcome column is filled for all of them."""
    n = len(seasons) * per
    return pd.DataFrame(
        {
            "trade_event_id": range(n),
            "receiver_bref": "AAA",
            "trade_season": np.repeat(list(seasons), per),
            "f": np.arange(n, dtype=float),
            "receiver_acquired_player_quality": 1.0,
            "war_delta": np.arange(n, dtype=float),
        }
    )


@pytest.mark.parametrize(
    "name", ["build_outcomes", "build_outcomes_fg", "build_outcomes_windowed", "build_captured_war"]
)
def test_sealed_trades_are_refused_before_any_read(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    def opened(*_: object, **__: object) -> None:
        raise AssertionError("the store was opened")

    monkeypatch.setattr(outcomes.db, "connect", opened)
    build = getattr(outcomes, name)
    with pytest.raises(ValueError, match="2022, 2023, 2024 are sealed"):
        build(end_season=2024)
    assert inspect.signature(build).parameters["end_season"].default == 2021


def test_a_test_to_2024_is_refused_by_name_not_cut_to_one_season(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frame = _frame(range(2010, 2025))
    for run in (
        lambda **k: v3._split_and_impute("war_delta", ("f",), combined=frame, **k),
        lambda **k: v3.backtest_outcome_v3("war_delta", combined=frame, **k),
        lambda **k: v3_multilevel.backtest_outcome_v3_multilevel("war_delta", combined=frame, **k),
        lambda **k: backtest.backtest_outcome("war_delta", **k),
    ):
        with pytest.raises(ValueError, match="2022, 2023, 2024 are sealed"):
            run(test_end_season=2024)
        with pytest.raises(ValueError, match="2022 are sealed"):
            run(train_end_season=2022, test_end_season=2022)
    train, test = v3._split_and_impute(
        "war_delta", ("f",), 2018, 2021, minimum_features_present=1, combined=frame
    )
    assert (len(train), sorted(test["trade_season"].unique())) == (180, [2019, 2020, 2021])


def test_sealed_trades_keep_features_and_lose_outcomes(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = _frame(range(2019, 2025))
    known = frame[(frame["trade_season"] <= 2021) & (frame["trade_event_id"] != 3)]
    monkeypatch.setattr(backtest, "build_feature_matrix", lambda: frame[[*KEYS, "f"]])
    monkeypatch.setattr(backtest, "build_outcomes", lambda: known[[*KEYS, "war_delta"]])
    got = backtest.assemble_combined()
    assert 3 not in set(got["trade_event_id"])  # an open trade with no outcome is still dropped
    sealed = got["trade_season"] >= 2022
    assert (sealed.sum(), (~sealed).sum()) == (60, 59)
    assert got.loc[sealed, "war_delta"].isna().all() and got.loc[sealed, "f"].notna().all()
    assert got.loc[~sealed, "war_delta"].notna().all()


def test_a_sealed_season_can_still_be_forecast(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = _frame(range(2023, 2025)).assign(war_delta=np.nan)
    monkeypatch.setattr(scenario_engine, "get_fit", lambda _: None)
    monkeypatch.setattr(scenario_engine, "coverage_report", lambda *_: {})
    monkeypatch.setattr(scenario_engine, "attribute_score", lambda *_, **__: {})
    monkeypatch.setattr(scenario_engine, "_score_df", lambda df, *_: [{"mean": 1.0}] * len(df))
    got = scenario_engine.score_historical_scenarios(2024, combined=frame, outcomes=("war_delta",))
    assert len(got) == 20 and {s["train_end_season"] for s in got} == {2021}


def test_a_cached_fit_trained_on_a_sealed_season_is_not_reused(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setattr(production_fit, "CACHE_DIR", tmp_path)
    production_fit._trace_path("war_delta").touch()
    meta = {
        "model_version": production_fit.MODEL_VERSION,
        "schema_version": production_fit.SCHEMA_VERSION,
        "feature_cols": list(v3.V3_OUTCOME_FEATURES["war_delta"]),
    }
    for end, usable in ((2022, False), (2021, True)):
        path = production_fit._meta_path("war_delta")
        path.write_text(json.dumps(meta | {"train_end_season": end}))
        assert production_fit._cache_valid("war_delta") is usable


def test_the_production_fit_trains_on_open_seasons_only(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[int] = []
    monkeypatch.setattr(production_fit, "V3_OUTCOME_FEATURES", {"war_delta": ("f",)})
    monkeypatch.setattr(
        production_fit, "fit_v3", lambda train, *_: seen.extend(train["trade_season"])
    )
    monkeypatch.setattr(production_fit, "_save", lambda *_: None)
    production_fit._train_and_cache("war_delta", _frame(range(2015, 2025)))
    assert (min(seen), max(seen)) == (2015, 2021)
