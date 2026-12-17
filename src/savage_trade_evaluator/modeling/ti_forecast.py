"""Regressed-rate player forecast with workload scenarios (run ti-20261216-1, worker C).

Per acquired player, using only facts known on the trade date:

1. ``p_appear``: chance the player appears in a game for the receiving club during the
   rights period (logistic on prior workload, service, role, held seasons).
2. Given an appearance, rights-period WAR is a ridge regression on a regressed rate
   (3-2-1 weighted prior WAR) times the seasons held, with an empirical residual pool.
   WAR can be negative. No appearance is exactly zero and is kept as its own state.
3. Workload scenarios split the appearance branch into terciles of games played
   (``low``, ``mid``, ``high``), with tercile odds taken from empirical cells.

A side's distribution sums independent per-player draws. Independence is an assumption
and is checked through side-level coverage in the validation report.
"""

# pyright: reportAttributeAccessIssue=false, reportCallIssue=false, reportArgumentType=false

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression, RidgeCV
from sklearn.preprocessing import StandardScaler

from savage_trade_evaluator.modeling import structural

if TYPE_CHECKING:
    import duckdb

FEATURES: tuple[str, ...] = (
    "held_ctrl_war",
    "held_post_war",
    "rate",
    "held_ctrl",
    "held_post",
    "g1_share",
    "is_pitcher",
    "n_no_mlb",
    "on_il",
)
SCENARIOS = ("low", "mid", "high")

_EXTRA_SQL = """
WITH g AS (
    SELECT mlb_id, year_id, role, SUM(g) AS g FROM bwar_player_seasons
    WHERE mlb_id IS NOT NULL GROUP BY 1, 2, 3
)
SELECT l.trade_event_id, l.leg_index,
    COALESCE((SELECT SUM(g) FROM g WHERE mlb_id = l.mlb_player_id
              AND year_id = l.first_season - 1), 0) AS g1,
    COALESCE((SELECT SUM(g) FROM g WHERE mlb_id = l.mlb_player_id
              AND year_id < l.first_season AND role = 'P'), 0) AS pitch_games,
    COALESCE((SELECT SUM(g) FROM g WHERE mlb_id = l.mlb_player_id
              AND year_id < l.first_season AND role = 'B'), 0) AS bat_games
FROM ti_extra_in l
"""

_IL_SQL = """
SELECT DISTINCT l.trade_event_id, l.leg_index, 1 AS on_il
FROM ti_extra_in l
JOIN il_stints s ON s.player_id = l.mlb_player_id
 AND s.placement_date <= l.date AND s.placement_date >= l.date - INTERVAL 120 DAY
 AND (s.activation_date IS NULL OR s.activation_date > l.date)
"""


def held_seasons_h(
    month: np.ndarray, season_left: np.ndarray, n_prior: np.ndarray, horizon: int
) -> tuple[np.ndarray, np.ndarray]:
    """``structural.held_seasons`` for a window of ``horizon`` seasons after the first."""
    first_weight = np.where(month <= 3, 1.0, np.where(month >= 11, 0.0, season_left))
    control = np.clip(6 - n_prior, 0, 6)
    ctrl_after = np.clip(control - (month <= 10).astype(int), 0, horizon)
    held_ctrl = np.where(control > 0, first_weight, 0.0) + ctrl_after
    held_post = np.where(control > 0, 0.0, first_weight) + (horizon - ctrl_after)
    return held_ctrl, held_post


def leg_features(
    legs: pd.DataFrame, conn: duckdb.DuckDBPyConnection, horizon: int = 5
) -> pd.DataFrame:
    """Trade-day-knowable features for every leg (no label columns are read).

    Args:
        legs: Output of ``ti_labels.build_legs`` (needs ``date`` and ``mlb_player_id``).
        conn: Open DuckDB connection.
        horizon: Seasons after the first season in the label window.

    Returns:
        ``legs`` index columns plus FEATURES, ``w1``..``w3`` and ``n_prior_seasons``.
    """
    keep = ["trade_event_id", "leg_index", "mlb_player_id", "date", "first_season"]
    base = structural.player_features(legs[keep].copy(), conn)
    conn.register("ti_extra_in", legs[keep])
    try:
        extra = conn.execute(_EXTRA_SQL).df()
        il = conn.execute(_IL_SQL).df()
    finally:
        conn.unregister("ti_extra_in")
    out = base.merge(extra, on=["trade_event_id", "leg_index"], how="left")
    out = out.merge(il, on=["trade_event_id", "leg_index"], how="left")
    out["on_il"] = out["on_il"].fillna(0).astype(float)
    when = pd.to_datetime(out["date"])
    month = when.dt.month.to_numpy()
    season_end = pd.to_datetime(when.dt.year.astype(str) + "-10-01")
    left = np.clip((season_end - when).dt.days.to_numpy() / structural.SEASON_DAYS, 0.0, 1.0)
    hc, hp = held_seasons_h(month, left, out["n_prior_seasons"].to_numpy(), horizon)
    out["held_ctrl"], out["held_post"] = hc, hp
    out["control_left"] = np.clip(6 - out["n_prior_seasons"].to_numpy(), 0, 6)
    out["held_ctrl_war"] = out["rate"] * hc
    out["held_post_war"] = out["rate"] * hp
    out["g1_share"] = np.clip(out["g1"].to_numpy() / 162.0, 0.0, 1.5)
    out["is_pitcher"] = (out["pitch_games"] > out["bat_games"]).astype(float)
    return out


@dataclass(frozen=True)
class LegFit:
    """Fitted leg model.

    Attributes:
        scaler: Feature scaler.
        means: Training means for NaN imputation.
        clf: Appearance classifier.
        reg: Ridge on appearing legs.
        z_pool: Standardized residuals of appearing legs.
        slope: Residual scale per unit of absolute prediction.
        intercept: Residual scale at zero prediction.
        floor: Lower bound on the residual scale.
        tercile_edges: Games cut points (33rd, 67th percentile) among appearing legs.
        tercile_war: Empirical WAR pools per workload tercile.
        tercile_odds: P(tercile | appear) by is_pitcher (0 or 1).
        horizon: Label horizon the fit was trained on.
        n_train: Training legs.
    """

    scaler: StandardScaler
    means: pd.Series
    clf: LogisticRegression
    reg: RidgeCV
    z_pool: np.ndarray
    slope: float
    intercept: float
    floor: float
    tercile_edges: tuple[float, float]
    tercile_war: dict[str, np.ndarray]
    tercile_odds: dict[int, np.ndarray]
    horizon: int
    n_train: int


def fit_legs(x: pd.DataFrame, war: np.ndarray, games: np.ndarray, horizon: int) -> LegFit:
    """Fit the appearance and conditional-WAR parts on mature legs.

    Args:
        x: Leg features with FEATURES columns and ``is_pitcher``.
        war: Realized rights-period WAR per leg (sum over the horizon).
        games: Realized rights-period games per leg.
        horizon: Label horizon in seasons after the first season.

    Returns:
        A :class:`LegFit`.
    """
    xf = x[list(FEATURES)].astype("float64")
    means = xf.mean().fillna(0.0)
    scaler = StandardScaler().fit(xf.fillna(means))
    xs = scaler.transform(xf.fillna(means))
    app = games > 0
    clf = LogisticRegression(C=0.5, max_iter=2000).fit(xs, app)
    reg = RidgeCV(alphas=(1.0, 10.0, 100.0)).fit(xs[app], war[app])
    mu = reg.predict(xs[app])
    resid = war[app] - mu
    slope, intercept = np.polyfit(np.abs(mu), np.abs(resid), 1)
    floor = float(np.abs(resid).mean()) * 0.25
    scale = np.maximum(intercept + slope * np.abs(mu), floor)
    g_app = games[app]
    edges = (float(np.quantile(g_app, 1 / 3)), float(np.quantile(g_app, 2 / 3)))
    tier = np.digitize(g_app, edges)
    pools = {s: war[app][tier == i] for i, s in enumerate(SCENARIOS)}
    pit = x["is_pitcher"].to_numpy()[app]
    odds = {}
    for p in (0, 1):
        sel = tier[pit == p] if (pit == p).sum() >= 30 else tier
        odds[p] = np.bincount(sel, minlength=3) / max(len(sel), 1)
    return LegFit(
        scaler=scaler,
        means=means,
        clf=clf,
        reg=reg,
        z_pool=resid / scale,
        slope=float(slope),
        intercept=float(intercept),
        floor=floor,
        tercile_edges=edges,
        tercile_war=pools,
        tercile_odds=odds,
        horizon=horizon,
        n_train=len(x),
    )


def predict_legs(model: LegFit, x: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Appearance probability, conditional mean and conditional scale per leg."""
    xf = x[list(FEATURES)].astype("float64").fillna(model.means)
    xs = model.scaler.transform(xf)
    p = model.clf.predict_proba(xs)[:, 1]
    mu = model.reg.predict(xs)
    scale = np.maximum(model.intercept + model.slope * np.abs(mu), model.floor)
    return p, mu, scale


def side_draws(
    model: LegFit,
    x: pd.DataFrame,
    side_index: np.ndarray,
    n_sides: int,
    rng: np.random.Generator,
    n_draws: int = 400,
) -> tuple[np.ndarray, np.ndarray]:
    """Draw side-level rights WAR and the any-appearance probability.

    Args:
        model: Fitted :class:`LegFit`.
        x: Features for the legs of all sides.
        side_index: Integer side id per row of ``x``, in 0..n_sides-1.
        n_sides: Number of sides.
        rng: Random generator.
        n_draws: Draws per side.

    Returns:
        (draws of shape (n_sides, n_draws), P(at least one player appears) per side).
    """
    p, mu, scale = predict_legs(model, x)
    n = len(x)
    z = rng.choice(model.z_pool, size=(n, n_draws))
    appear = rng.random((n, n_draws)) < p[:, None]
    leg_draws = np.where(appear, mu[:, None] + scale[:, None] * z, 0.0)
    draws = np.zeros((n_sides, n_draws))
    np.add.at(draws, side_index, leg_draws)
    log_none = np.zeros(n_sides)
    np.add.at(log_none, side_index, np.log1p(-np.clip(p, 0, 1 - 1e-9)))
    return draws, 1.0 - np.exp(log_none)


def scenario_table(model: LegFit, x_row: pd.DataFrame) -> dict[str, dict[str, float | None]]:
    """Workload scenarios for one player: no appearance and three appearance workloads.

    Args:
        model: Fitted :class:`LegFit`.
        x_row: One-row frame of leg features.

    Returns:
        Mapping scenario -> probability and WAR quantiles (None for ``none``).
    """
    p, _, _ = predict_legs(model, x_row)
    odds = model.tercile_odds[int(x_row["is_pitcher"].iloc[0])]
    out: dict[str, dict[str, float | None]] = {
        "no_appearance": {"prob": float(1 - p[0]), "p10": None, "p50": None, "p90": None}
    }
    for i, s in enumerate(SCENARIOS):
        pool = model.tercile_war[s]
        q10, q50, q90 = np.quantile(pool, [0.1, 0.5, 0.9])
        out[f"appear_{s}"] = {
            "prob": float(p[0] * odds[i]),
            "p10": float(q10),
            "p50": float(q50),
            "p90": float(q90),
        }
    return out
