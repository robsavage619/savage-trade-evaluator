"""R-68: do off-season movers miss projection by more than matched stayers?

The lab's first registered question (registry id ``q001-mover-lemons``). Rule:
docs/EXPERIMENT_PROTOCOL.md, "Bench rule".

Mechanism (the lemons market): the club that had a player knows him best, so the
players clubs let go, trade or lose are, on average, the ones they expected to
decline. If so, movers' bWAR falls short of the calibrated Marcel by more than
similar players who stayed. Predicted direction: negative.

Stages, in order:
  power   shuffle mover labels within strata and bootstrap the estimator, so the
          detectable effect is measured without seeing the real contrast
  score   only after the question is filed: one logged registry run

Run:
  uv run python scripts/r68_mover_effect.py power
  uv run python scripts/r68_mover_effect.py score
"""

from __future__ import annotations

import subprocess
import sys
from statistics import NormalDist

import duckdb
import numpy as np
import pandas as pd

from savage_trade_evaluator.modeling import registry
from savage_trade_evaluator.modeling.bench import build_offseason_bench
from savage_trade_evaluator.storage import db

QUESTION_ID = "q001-mover-lemons"
BLOCKS = ((2011, 2014), (2015, 2018), (2019, 2022), (2023, 2025))
BOOT = 400
SEED = 20261129


def load() -> pd.DataFrame:
    """Movers and stayers with their matching strata; 'left' is not in the contrast."""
    with db.connect(read_only=True) as conn:
        df = build_offseason_bench(conn)
    df = df[df["status"].isin(["mover", "stayer"])].copy()
    df["proj_band"] = pd.cut(df["projection"], [-np.inf, 0, 0.5, 1, 2, 3, np.inf]).cat.codes
    df["age_band"] = pd.cut(df["age"], [0, 25, 29, 33, 99]).cat.codes
    df["stratum"] = df.groupby(
        ["proj_band", "age_band", "is_pitcher", "season"], sort=False
    ).ngroup()
    df["mover"] = df["status"] == "mover"
    return df.reset_index(drop=True)


def effect(df: pd.DataFrame, mover: np.ndarray) -> float:
    """Mover-weighted mean of (mover mean residual - stayer mean residual) per stratum."""
    g = pd.DataFrame({"s": df["stratum"].to_numpy(), "m": mover, "r": df["residual"].to_numpy()})
    means = g.groupby(["s", "m"])["r"].mean().unstack()
    counts = g[g["m"]].groupby("s").size()
    both = means.dropna().index.intersection(counts.index)
    diff = means.loc[both, True] - means.loc[both, False]
    w = counts.loc[both]
    return float((diff * w).sum() / w.sum())


def bootstrap_se(df: pd.DataFrame, mover: np.ndarray, rng: np.random.Generator) -> float:
    """Standard error by resampling players (a player has many seasons)."""
    players = df["mlb_id"].to_numpy()
    uniq, inv = np.unique(players, return_inverse=True)
    rows_of = pd.Series(np.arange(len(df))).groupby(inv).apply(np.array).to_list()
    stats = []
    for _ in range(BOOT):
        pick = rng.integers(0, len(uniq), len(uniq))
        idx = np.concatenate([rows_of[i] for i in pick])
        stats.append(effect(df.iloc[idx].reset_index(drop=True), mover[idx]))
    return float(np.std(stats, ddof=1))


def power() -> None:
    df = load()
    rng = np.random.default_rng(SEED)
    shuffled = df["mover"].to_numpy().copy()
    for idx in df.groupby("stratum").indices.values():
        shuffled[idx] = rng.permutation(shuffled[idx])
    se = bootstrap_se(df, shuffled, rng)
    z_a = NormalDist().inv_cdf(1 - registry.per_test_alpha())
    z_b = NormalDist().inv_cdf(0.8)
    print(f"n={len(df):,} ({int(df['mover'].sum()):,} movers), strata={df['stratum'].nunique()}")
    print(f"null SE {se:.4f} WAR; detectable at 80% power: {(z_a + z_b) * se:.4f} WAR")


def score() -> None:
    df = load()
    mover = df["mover"].to_numpy()
    sha = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    with duckdb.connect(str(registry.REGISTRY_PATH)) as reg:
        registry.initialize(reg)
        run_id = registry.open_run(reg, QUESTION_ID, "folds", sha)
        try:
            est = effect(df, mover)
            se = bootstrap_se(df, mover, np.random.default_rng(SEED))
            blocks = []
            for lo, hi in BLOCKS:
                part = df["season"].between(lo, hi).to_numpy()
                blocks.append(effect(df[part].reset_index(drop=True), mover[part]))
        except Exception as exc:
            registry.close_run(reg, run_id, error=repr(exc))
            raise
        # Predicted direction is negative, so the registry is given the effect flipped.
        passed = registry.close_run(
            reg,
            run_id,
            gain=-est,
            std_error=se,
            folds_better=sum(b < 0 for b in blocks),
            n=int(mover.sum()),
        )
    print(f"run {run_id}: effect {est:+.4f} WAR per mover-season, SE {se:.4f}")
    print(f"  95% interval {est - 1.96 * se:+.4f} to {est + 1.96 * se:+.4f}")
    for (lo, hi), b in zip(BLOCKS, blocks, strict=True):
        print(f"  {lo}-{hi}: {b:+.4f}")
    print(f"  passed the bar: {passed}")


if __name__ == "__main__":
    {"power": power, "score": score}[sys.argv[1]]()
