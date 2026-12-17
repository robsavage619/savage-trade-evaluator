"""Rolling-origin evaluation helpers for the dated forecasts (worker C)."""

from __future__ import annotations

import numpy as np


def crps_rows(observed: np.ndarray, samples: np.ndarray) -> np.ndarray:
    """Per-row empirical CRPS: E|X-y| - 0.5 E|X-X'| (same estimator as ``metrics``)."""
    _, m = samples.shape
    t1 = np.mean(np.abs(samples - observed[:, None]), axis=1)
    s = np.sort(samples, axis=1)
    k = np.arange(1, m, dtype=np.float64)
    spread = np.sum(np.diff(s, axis=1) * (k * (m - k))[None, :], axis=1)
    return t1 - spread / m**2


def brier(p: np.ndarray, y: np.ndarray) -> float:
    """Brier score of probabilities ``p`` against 0/1 outcomes ``y``."""
    return float(np.mean((p - y) ** 2))


def calibration_bins(p: np.ndarray, y: np.ndarray, n_bins: int = 5) -> list[dict[str, float]]:
    """Equal-count calibration table: mean forecast and observed frequency per bin."""
    order = np.argsort(p, kind="stable")
    out = []
    for idx in np.array_split(order, n_bins):
        if len(idx):
            out.append(
                {"n": len(idx), "mean_p": float(p[idx].mean()), "obs": float(y[idx].mean())}
            )
    return out


def interval_coverage(
    observed: np.ndarray, samples: np.ndarray, lo: float = 5.0, hi: float = 95.0
) -> float:
    """Share of observations inside the central [lo, hi] percentile interval of the draws."""
    a, b = np.percentile(samples, [lo, hi], axis=1)
    return float(np.mean((observed >= a) & (observed <= b)))


def cluster_bootstrap_mean(
    values: np.ndarray, clusters: np.ndarray, n_boot: int = 2000, seed: int = 0
) -> tuple[float, float, float]:
    """Mean of ``values`` with a 95% interval from resampling whole clusters.

    Args:
        values: Per-row values (e.g. a paired CRPS difference).
        clusters: Cluster label per row (deal id, or season for a season bootstrap).
        n_boot: Bootstrap replications.
        seed: RNG seed.

    Returns:
        (mean, lower, upper).
    """
    rng = np.random.default_rng(seed)
    labels, inv = np.unique(clusters, return_inverse=True)
    sums = np.bincount(inv, weights=values, minlength=len(labels))
    cnt = np.bincount(inv, minlength=len(labels)).astype(float)
    draws = np.empty(n_boot)
    for b in range(n_boot):
        pick = rng.integers(0, len(labels), len(labels))
        draws[b] = sums[pick].sum() / cnt[pick].sum()
    return float(values.mean()), float(np.percentile(draws, 2.5)), float(np.percentile(draws, 97.5))
