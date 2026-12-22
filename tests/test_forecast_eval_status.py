"""The spent 2018-2021 holdout is never pooled with the open test years (A3-06)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pandas as pd
import pytest


def test_spent_holdout_years_are_kept_apart_and_named(monkeypatch: pytest.MonkeyPatch) -> None:
    path = Path(__file__).parents[1] / "scripts" / "ti_c_forecast_eval.py"
    spec = importlib.util.spec_from_file_location("ti_c_forecast_eval", path)
    assert spec is not None and spec.loader is not None
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(script, "summarize", lambda df: {"years": sorted(df["test_year"].unique())})
    monkeypatch.setattr(script, "by_slice", lambda df: {})

    blocks = script.by_status(pd.DataFrame({"test_year": [2016, 2017, 2018, 2021]}))
    assert blocks["open"]["pooled"] == {"years": [2016, 2017]}
    assert blocks["spent_holdout"]["pooled"] == {"years": [2018, 2021]}
    assert "already spent" in blocks["spent_holdout"]["status"]
    assert set(script.by_status(pd.DataFrame({"test_year": [2018, 2020]}))) == {"spent_holdout"}
