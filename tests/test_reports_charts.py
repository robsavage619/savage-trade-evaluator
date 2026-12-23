"""The before-and-after charts say what their span covers."""

from __future__ import annotations

import pandas as pd

from savage_trade_evaluator.reports import charts


def test_sell_high_chart_does_not_present_the_span_as_a_trade_effect() -> None:
    summary = pd.DataFrame(
        {"regime": ["SDP_A"], "vet_mean": [-1.0], "young_mean": [0.1], "middle_mean": [0.0]}
    ).assign(mean_delta_all=-0.3)
    fig = charts.sell_high_bars(summary)
    assert "does not show what the trade did" in str(fig.to_json())
