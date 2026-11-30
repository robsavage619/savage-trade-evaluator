"""R-69: does a smooth aging curve beat the two straight lines in the calibrated Marcel?

Same panel and target as R-67 (next-season bWAR, missing season = 0). Three specs,
fixed before running:

  S0  three lags, years under 27, years over 30 (the current projection's form)
  S1  three lags, cubic regression spline on age
  S2  S1 plus the spline times last season's WAR (aging depends on how good he was)

Choice: walk-forward inside 1990-2009 only (train on seasons before s, test season s,
s = 2000..2009); lowest pooled MAE wins. The winner then gets one grade on 2010-2021
against S0, both fit on 1990-2009. 2022 on is left out: those seasons overlap the
sealed trade windows. 2020 is not a target. Players are the cluster for the standard
error of the paired difference.

What it does NOT show: that the gain is about aging. A follow-up on the 2000-2009
folds only, after the grade: curvature in last season's WAR with no age term scores
0.6649, better than S2's 0.6703 (S0 0.6792), and both together 0.6570. The gain is
mostly the projection's shape in talent. A next version should be chosen among those
specs on folds, and graded on data that is not already used.

The production constants in modeling/marcel.py are NOT changed here: q001 is waiting
for its sealed look and runs on them.

Run:
  uv run python scripts/r69_aging_curve.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from r67_marcel_calibration import design, load

FIT = (1990, 2009)
CV_SEASONS = range(2000, 2010)
GRADE = (2010, 2021)
KNOTS = (23.0, 26.0, 29.0, 32.0, 35.0)
SPECS = ("S0", "S1", "S2")
BOOT = 1000
SEED = 20261129


def _spline(age: np.ndarray) -> np.ndarray:
    """Truncated-power cubic spline basis on age (centred at 29 to keep it stable)."""
    x = (np.clip(age, 18, 42) - 29.0) / 5.0
    knots = (np.array(KNOTS) - 29.0) / 5.0
    cols = [x, x**2, x**3]
    cols += [np.clip(x - k, 0, None) ** 3 for k in knots]
    return np.column_stack(cols)


def matrix(df: pd.DataFrame, spec: str) -> np.ndarray:
    """Design matrix for one spec."""
    if spec == "S0":
        return design(df)
    lags = df[["w1", "w2", "w3"]].to_numpy(float)
    basis = _spline(df["age"].to_numpy(float))
    parts = [lags, basis, np.ones((len(df), 1))]
    if spec == "S2":
        parts.append(basis * df["w1"].to_numpy(float)[:, None])
    return np.column_stack(parts)


def predict(train: pd.DataFrame, test: pd.DataFrame, spec: str) -> np.ndarray:
    """OLS fit on ``train``, predictions for ``test``."""
    coef, *_ = np.linalg.lstsq(matrix(train, spec), train["war"].to_numpy(float), rcond=None)
    return matrix(test, spec) @ coef


def main() -> None:
    df = load()
    dev = df[df["season"].between(*FIT)]
    errs: dict[str, list[np.ndarray]] = {s: [] for s in SPECS}
    for season in CV_SEASONS:
        train, test = dev[dev["season"] < season], dev[dev["season"] == season]
        for spec in SPECS:
            errs[spec].append(np.abs(predict(train, test, spec) - test["war"].to_numpy(float)))
    cv = {s: float(np.concatenate(errs[s]).mean()) for s in SPECS}
    print(f"walk-forward {CV_SEASONS.start}-{CV_SEASONS.stop - 1} (choice only)")
    for spec, mae in cv.items():
        print(f"  {spec}  MAE {mae:.4f}")
    best = min(cv, key=lambda s: cv[s])
    if best == "S0":
        print("S0 wins on the folds; the grade window is not touched.")
        return

    grade = df[df["season"].between(*GRADE)].reset_index(drop=True)
    y = grade["war"].to_numpy(float)
    p0, p1 = predict(dev, grade, "S0"), predict(dev, grade, best)
    diff = np.abs(p0 - y) - np.abs(p1 - y)  # positive = the new spec is better
    sums = pd.DataFrame({"id": grade["mlb_id"], "d": diff}).groupby("id")["d"].agg(["sum", "size"])
    rng = np.random.default_rng(SEED)
    picks = rng.integers(0, len(sums), (BOOT, len(sums)))
    s, n = sums["sum"].to_numpy(), sums["size"].to_numpy()
    boot = s[picks].sum(axis=1) / n[picks].sum(axis=1)
    print(f"\ngrade {GRADE} (no 2020), n={len(grade):,}, chosen spec {best}")
    for name, p in (("S0", p0), (best, p1)):
        err = p - y
        print(f"  {name}  MAE {np.abs(err).mean():.4f}  RMSE {np.sqrt((err**2).mean()):.4f}")
    lo, hi = np.percentile(boot, [2.5, 97.5])
    print(f"  MAE gain {diff.mean():+.4f}  95% interval {lo:+.4f} to {hi:+.4f}")
    regular = grade["w1"].to_numpy() >= 1.0
    print(f"  players with prior WAR >= 1 (n={regular.sum():,}): gain {diff[regular].mean():+.4f}")
    for label, mask in (
        ("age <= 25", grade["age"] <= 25),
        ("26-30", grade["age"].between(26, 30)),
        ("31+", grade["age"] >= 31),
    ):
        m = mask.to_numpy()
        print(
            f"  {label:9s} gain {diff[m].mean():+.4f}  bias S0 {(p0 - y)[m].mean():+.3f} "
            f"{best} {(p1 - y)[m].mean():+.3f}"
        )


if __name__ == "__main__":
    main()
