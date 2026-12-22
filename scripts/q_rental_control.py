"""Registry script: does a fit per length of control beat S0 on players held one part season?

For the registry runner only (``registry.score``). Each row is a July or August trade leg, valued
as if control ended that season, so the answer is WAR for the new club that same season and no
contract is needed. Both fits stop at the season before the trade.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from savage_trade_evaluator.modeling import structural
from savage_trade_evaluator.modeling.registry import FOLD_SEASONS
from savage_trade_evaluator.storage import db

if TYPE_CHECKING:
    from collections.abc import Iterable


def _crps(values: np.ndarray, weights: np.ndarray, seen: float) -> float:
    spread = weights @ np.abs(values[:, None] - values[None, :]) @ weights
    return float(weights @ np.abs(values - seen) - spread / 2)


def season_rows(seasons: Iterable[int]) -> pd.DataFrame:
    """One row per July or August leg: both forecasts, their CRPS and the WAR earned."""
    out: list[dict[str, float]] = []
    for season in seasons:
        s0 = structural.export_params(structural.window_fit(season - 1))
        held = structural.export_params(structural.control_fit(season - 1, 0))
        with db.connect(read_only=True) as conn:
            legs = structural.control_legs(conn, season, season)
            summer = pd.to_datetime(legs["date"]).dt.month.isin([7, 8])
            legs = structural.held_war(conn, legs.loc[summer].reset_index(drop=True), 0)
        for leg in legs.to_dict("records"):
            row = {"cluster": leg["trade_event_id"], "fold": season, "season": season}
            row["earned"] = leg["held_war"]
            for name, params in (("s0", s0), ("held", held)):
                values, weights = structural.side_atoms(params, leg)
                row[f"{name}_mean"] = float(values @ weights)
                row[f"{name}_crps"] = _crps(values, weights, leg["held_war"])
            out.append(row)
    return pd.DataFrame(out)


def rows(split: str) -> pd.DataFrame:
    """Rows for the registry runner."""
    if split != "folds":
        raise ValueError("this question has no sealed look yet")
    return season_rows(FOLD_SEASONS["trade"])


def gain(rows: pd.DataFrame) -> float:
    """Mean CRPS gain of the fit per length of control over S0."""
    return float((rows["s0_crps"] - rows["held_crps"]).mean())
