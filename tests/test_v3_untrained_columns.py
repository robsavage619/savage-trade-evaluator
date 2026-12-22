"""A column V3 never saw vary in training adds nothing to a forecast."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import numpy as np
import pandas as pd
import pytest

from savage_trade_evaluator.modeling import v3

if TYPE_CHECKING:
    from savage_trade_evaluator.modeling.v3 import V3FitResult


@pytest.mark.parametrize("fill_missing", [False, True])
def test_a_column_with_no_training_values_is_not_multiplied_by_a_guess(
    synthetic_fit: V3FitResult, monkeypatch: pytest.MonkeyPatch, fill_missing: bool
) -> None:
    """Its coefficient is only the prior; real values used to turn it into noise."""
    monkeypatch.setattr(v3.pm, "sample", lambda **_: synthetic_fit.trace)
    rng = np.random.default_rng(3)
    train = pd.DataFrame({"feat_a": rng.normal(size=40), "feat_b": 0.0, "feat_c": 0.1})
    train["y"] = rng.normal(size=40)
    fit = v3.fit_v3(train, "y", ("feat_a", "feat_b", "feat_c"))

    cast(Any, synthetic_fit.trace).posterior["beta"][..., 1] = 1000.0  # what a bad guess would do
    row = pd.DataFrame({"feat_a": [0.5], "feat_b": [np.nan if fill_missing else 50.0]})
    row["feat_c"] = 7.0
    samples = v3.predict(fit, row, multiple_imputation=fill_missing)
    assert abs(samples.mean()) < 2 and samples.std() < 5
    higher = v3.predict(fit, row.assign(feat_a=1.5), multiple_imputation=fill_missing)
    assert higher.mean() > samples.mean()


def test_the_older_models_drop_a_column_that_never_varied() -> None:
    from savage_trade_evaluator.modeling.v2.multilevel import _standardize

    train = pd.DataFrame({"feat_a": [0.0, 1.0, 2.0], "feat_b": 0.1})
    x, means, stds = _standardize(train, ("feat_a", "feat_b"))
    assert np.isfinite(x).all()
    later = pd.DataFrame({"feat_a": [1.0], "feat_b": [50.0]})
    assert ((later - means) / stds).loc[0, "feat_b"] == 0.0
