"""R-67: grade the hand-set Marcel against a calibrated one, next-season bWAR.

Population: every player with MLB time in any of the three seasons before the target
season. Missing seasons count as 0 WAR (no MLB value), as does a missing target
season: a projection has to price players who drop out.

Forecasts compared:
  zero         predict 0
  persistence  last season's WAR
  old          modeling/marcel.py as it stands (3:2:1, weight-1 regression, flat aging)
  calibrated   OLS on (T-1, T-2, T-3 WAR, years under 27, years over 30, intercept)

Fit on target seasons 1990-2009; graded on 2010-2021. 2020 is not a target, and as
an input it is scaled to 162 games. Later seasons sit inside sealed trade
windows. The run on record, before 2026-12-22, was graded through 2025.

Run:
  uv run python scripts/r67_marcel_calibration.py
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from savage_trade_evaluator.modeling.marcel import _age_adjustment, _marcel_projection
from savage_trade_evaluator.modeling.v2.outcomes import LAST_OPEN_SEASON
from savage_trade_evaluator.storage import db

FIT = (1990, 2009)
GRADE = (2010, LAST_OPEN_SEASON)
SHORT_SEASON = {2020: 162 / 60}

_SQL = """
WITH w AS (
    SELECT mlb_id, year_id, SUM(war) AS war
    FROM bwar_player_seasons
    WHERE mlb_id IS NOT NULL AND year_id BETWEEN 1985 AND $last
    GROUP BY 1, 2
),
targets AS (
    SELECT DISTINCT w.mlb_id, y.year_id AS season
    FROM w, range(1990, $last + 1) y(year_id)
    WHERE w.year_id BETWEEN y.year_id - 3 AND y.year_id - 1
)
SELECT t.mlb_id, t.season,
    t.season - c.birth_year AS age,
    coalesce(w0.war, 0) AS war,
    coalesce(w1.war, 0) AS w1, coalesce(w2.war, 0) AS w2, coalesce(w3.war, 0) AS w3,
    w1.war IS NULL AS m1, w2.war IS NULL AS m2, w3.war IS NULL AS m3
FROM targets t
JOIN chadwick_register c ON c.mlb_player_id = t.mlb_id AND c.birth_year IS NOT NULL
LEFT JOIN w w0 ON w0.mlb_id = t.mlb_id AND w0.year_id = t.season
LEFT JOIN w w1 ON w1.mlb_id = t.mlb_id AND w1.year_id = t.season - 1
LEFT JOIN w w2 ON w2.mlb_id = t.mlb_id AND w2.year_id = t.season - 2
LEFT JOIN w w3 ON w3.mlb_id = t.mlb_id AND w3.year_id = t.season - 3
"""


def load() -> pd.DataFrame:
    """Player-season panel with the three prior seasons, short seasons scaled."""
    with db.connect(read_only=True) as conn:
        df = conn.execute(_SQL, {"last": LAST_OPEN_SEASON}).df()
    for lag in (1, 2, 3):
        scale = (df["season"] - lag).map(SHORT_SEASON).fillna(1.0)
        df[f"w{lag}"] = df[f"w{lag}"] * scale
    return df[df["season"] != 2020].reset_index(drop=True)


def design(df: pd.DataFrame) -> np.ndarray:
    """Calibrated-model features: three lags, two age hinges, intercept."""
    age = df["age"].to_numpy(float)
    return np.column_stack(
        [
            df["w1"],
            df["w2"],
            df["w3"],
            np.clip(27 - age, 0, None),
            np.clip(age - 30, 0, None),
            np.ones(len(df)),
        ]
    )


def old_marcel(df: pd.DataFrame) -> np.ndarray:
    """modeling/marcel.py one season ahead, missing seasons passed as None."""
    out = []
    for r in df.itertuples():
        lags = [None if m else w for w, m in ((r.w1, r.m1), (r.w2, r.m2), (r.w3, r.m3))]
        out.append(_marcel_projection(*lags) + _age_adjustment(float(r.age) - 1, 1))
    return np.array(out)


def main() -> None:
    df = load()
    fit = df[df["season"].between(*FIT)]
    grade = df[df["season"].between(*GRADE)]
    coef, *_ = np.linalg.lstsq(design(fit), fit["war"].to_numpy(float), rcond=None)
    names = ["w1", "w2", "w3", "years_under_27", "years_over_30", "intercept"]
    print(f"fit {FIT}, n={len(fit):,}")
    for n, c in zip(names, coef, strict=True):
        print(f"  {n:15s} {c:+.4f}")

    y = grade["war"].to_numpy(float)
    preds = {
        "zero": np.zeros(len(grade)),
        "persistence": grade["w1"].to_numpy(float),
        "old": old_marcel(grade),
        "calibrated": design(grade) @ coef,
    }
    print(f"\ngrade {GRADE} (no 2020), n={len(grade):,} player-seasons")
    print(f"  {'forecast':12s} {'MAE':>7s} {'RMSE':>7s} {'corr':>6s} {'bias':>7s}")
    for name, p in preds.items():
        err = p - y
        corr = np.corrcoef(p, y)[0, 1] if p.std() > 0 else float("nan")
        print(
            f"  {name:12s} {np.abs(err).mean():7.4f} {np.sqrt((err**2).mean()):7.4f} "
            f"{corr:6.3f} {err.mean():+7.4f}"
        )
    regular = grade["w1"] >= 1.0
    print(f"\nplayers with prior-season WAR >= 1 (n={int(regular.sum()):,})")
    for name, p in preds.items():
        print(f"  {name:12s} MAE {np.abs(p[regular] - y[regular]).mean():.4f}")


if __name__ == "__main__":
    main()
