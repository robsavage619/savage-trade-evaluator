"""V3 single-level Bayesian regression, the post-R-33/34/35 architecture.

R-33: regime nesting adds zero signal over team-only pooling.
R-34: team pooling adds zero signal over flat pop-intercept regression.
R-35: team pooling adds zero even without feature collinearity.

Conclusion: drop the multilevel scaffolding. Single-level Bayesian
regression with per-outcome feature selection (D-27) is the architecture.

Pieces shared with V2 (no need to re-implement):
- ``v2.features.build_feature_matrix``: feature DataFrame
- ``v2.outcomes.build_outcomes``: target matrix
- ``v2.backtest.assemble_combined``: the merged feature and outcome matrix
- ``v2.backtest._crps_empirical``: CRPS scoring

Per-outcome feature subset, set empirically by R-35 (see V3_OUTCOME_FEATURES
for the authoritative mapping):
- Small-n rate outcomes (xwoba_delta, kpct_delta, wrc_delta, fip_delta,
  xfip_delta, siera_delta) use the acquired-player subset, because they
  overfit on team-aggregate features.
- Large-n outcomes (war_delta, dollar_surplus, surplus_wins) use the full
  feature set and do get signal from the team-aggregate features.
"""

# pyright: reportAttributeAccessIssue=false, reportCallIssue=false, reportArgumentType=false

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import numpy as np
import pandas as pd
import pymc as pm

from savage_trade_evaluator.modeling.v2.backtest import (
    _crps_empirical,
    assemble_combined,
)
from savage_trade_evaluator.modeling.v2.features import (
    ACQUIRED_PLAYER_FEATURES,
    ALL_FEATURES,
)
from savage_trade_evaluator.modeling.v2.outcomes import (
    LAST_OPEN_SEASON,
    build_captured_war,
    build_outcomes,
    build_outcomes_fg,
    build_outcomes_windowed,
    refuse_sealed,
)

# Q-07: war_delta skips the transition year (T+1); the season a player changes
# teams is mostly playing-time disruption.
# Q-02: extending to T+5 adds further credible features over T+1..T+3.
# Combined T+2..T+5 is the V3 default for war_delta.  Dollar_surplus keeps
# T+1..T+3 because cap obligations in year 1 are real.
V3_WAR_WINDOW: tuple[int, int] = (2, 5)


def _build_v3_outcomes() -> pd.DataFrame:
    """Build outcomes with per-outcome window choices (D-Q02/Q07 empirical findings).

    war_delta    → T+2..T+5  (skip transition year, extend to 5yr)
    surplus_wins → T+2..T+5  (same window as war_delta; cost basis from trade season)
    dollar_surplus → T+1..T+3 (standard; shifting hurts it per Q-07)
    xwoba_delta, kpct_delta → from standard build_outcomes()
    """
    # Standard outcomes for xwoba_delta + kpct_delta + dollar_surplus + surplus_wins(T+1..T+3)
    std = build_outcomes()
    # war_delta + surplus_wins from T+2..T+5 — surplus_wins uses same window so pre-arb
    # bargains aren't penalised by the transition-year dip (same reason as war_delta).
    windowed = build_outcomes_windowed(
        war_window_start=V3_WAR_WINDOW[0],
        war_window_end=V3_WAR_WINDOW[1],
    )[["trade_event_id", "receiver_bref", "trade_season", "war_delta", "surplus_wins"]]
    merged = std.drop(columns=["war_delta", "surplus_wins"]).merge(
        windowed, on=["trade_event_id", "receiver_bref", "trade_season"], how="left"
    )
    fg = build_outcomes_fg()[
        [
            "trade_event_id",
            "receiver_bref",
            "trade_season",
            "wrc_delta",
            "fip_delta",
            "xfip_delta",
            "siera_delta",
        ]
    ]
    keys = ["trade_event_id", "receiver_bref", "trade_season"]
    return merged.merge(fg, on=keys, how="left").merge(build_captured_war(), on=keys, how="left")


def assemble_v3_combined(
    include_marcel_residual: bool = False,
    include_counterfactual: bool = False,
) -> pd.DataFrame:
    """Feature + outcome matrix with V3-specific window choices for war_delta.

    Args:
        include_marcel_residual: If True, merge Marcel expected_war_delta and
            war_delta_residual columns as supplementary outcomes. Gated behind
            D-49 go/no-go — not enabled by default.
        include_counterfactual: If True, also merge the org-adjusted counterfactual
            columns (expected_war_delta_cf, war_delta_cf) from C1a. Requires
            include_marcel_residual=True (war_delta_residual is the baseline).
    """
    combined = assemble_combined(outcomes_df=_build_v3_outcomes())
    if not include_marcel_residual and not include_counterfactual:
        return combined

    from savage_trade_evaluator.modeling.marcel import build_marcel_residuals

    residuals = build_marcel_residuals(
        war_window_start=V3_WAR_WINDOW[0],
        war_window_end=V3_WAR_WINDOW[1],
    )
    combined = combined.merge(
        residuals,
        on=["trade_event_id", "receiver_bref", "trade_season"],
        how="left",
    )
    combined["war_delta_residual"] = combined["war_delta"] - combined["expected_war_delta"]

    if not include_counterfactual:
        return combined

    from savage_trade_evaluator.modeling.counterfactuals import build_counterfactual_residuals

    cf = build_counterfactual_residuals(
        war_window_start=V3_WAR_WINDOW[0],
        war_window_end=V3_WAR_WINDOW[1],
    )
    combined = combined.merge(
        cf,
        on=["trade_event_id", "receiver_bref", "trade_season"],
        how="left",
    )
    combined["war_delta_cf"] = combined["war_delta"] - combined["expected_war_delta_cf"]
    return combined


# Per-outcome feature subsets.
#
# war_delta and dollar_surplus use ALL_FEATURES. R-57 walk-forward CV
# was run on the full set; the confirmed betas listed below are valid in the full-model
# context (Bayesian regularization via N(0,0.3) prior handles the null features).
# Pruning to a 4-feature model changes the model context — confirmed betas from the
# full model do not transfer to a smaller model without re-validation (D-38).
#
# R-57 confirmed features in full-model context (for annotation purposes):
#   war_delta:     acquired_player_quality (5/5), avg_age_at_trade (4/5),
#                  pct_international_born (4/5)
#   dev_fit_hitting (5/5) is withdrawn: R-57 read it from the season being predicted.
#   dollar_surplus: acquired_player_quality (5/5), acquired_pct_awarded (4/5),
#                  pct_international_born (4/5), pct_left_handed_bat (4/5)
#
# xwoba_delta and kpct_delta use acquired-player-only subsets (R-35) + credible
# team features from R-53/R-55. Limited to 1 CV fold (Statcast era) → EXPLORATORY.
V3_OUTCOME_FEATURES: dict[str, tuple[str, ...]] = {
    "war_delta": ALL_FEATURES,
    # WAR earned for the receiving club, T..T+5, summed per side (R-63).
    "captured_war": ALL_FEATURES,
    "dollar_surplus": ALL_FEATURES,
    # surplus_wins = dollar_surplus / $/WAR — wins above what was paid (Phase B).
    # Uses ALL_FEATURES; same contextual signal as dollar_surplus but wins-denominated.
    "surplus_wins": ALL_FEATURES,
    # xwoba_delta EXPLORATORY-1FOLD: pitcher deployment + tech context (R-53/R-55/R-57)
    "xwoba_delta": (
        *ACQUIRED_PLAYER_FEATURES,
        "receiver_tech_adoption_lead_years",
        "receiver_platoon_woba_diff",
    ),
    # kpct_delta EXPLORATORY-1FOLD: pitcher-specific features only (R-57)
    "kpct_delta": (
        *ACQUIRED_PLAYER_FEATURES,
        "receiver_alumni_network_score",
        "receiver_tech_adoption_lead_years",
    ),
    # FG alternate outcomes — exploratory, wire for metric-agnostic claim
    "wrc_delta": (
        *ACQUIRED_PLAYER_FEATURES,
        "receiver_tech_adoption_lead_years",
        "receiver_platoon_woba_diff",
    ),
    "fip_delta": (
        *ACQUIRED_PLAYER_FEATURES,
        "receiver_alumni_network_score",
        "receiver_tech_adoption_lead_years",
    ),
    "xfip_delta": (
        *ACQUIRED_PLAYER_FEATURES,
        "receiver_alumni_network_score",
        "receiver_tech_adoption_lead_years",
    ),
    "siera_delta": (
        *ACQUIRED_PLAYER_FEATURES,
        "receiver_alumni_network_score",
        "receiver_tech_adoption_lead_years",
    ),
}


@dataclass(frozen=True, slots=True)
class V3FitResult:
    """Container for one V3 fit."""

    trace: object  # arviz InferenceData
    feature_cols: tuple[str, ...]
    feature_means: pd.Series
    feature_stds: pd.Series
    feature_clip_lo: pd.Series  # training mean - 5*std  (winsorization bounds)
    feature_clip_hi: pd.Series  # training mean + 5*std
    y_mean: float
    y_std: float


@dataclass(frozen=True, slots=True)
class V3BacktestResult:
    """Container for one V3 outcome's backtest."""

    outcome: str
    fit: V3FitResult
    train_n: int
    test_n: int
    test_mae: float
    test_crps: float
    coverage_90: float
    credible_features: pd.DataFrame
    test_predictions: pd.DataFrame


def _split_and_impute(
    outcome: str,
    feature_cols: tuple[str, ...],
    train_end_season: int = 2020,
    test_end_season: int = LAST_OPEN_SEASON,
    minimum_features_present: int | None = None,
    combined: pd.DataFrame | None = None,
    meaningful_trades_only: bool = False,
    train_start_season: int = 2010,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    refuse_sealed(max(train_end_season, test_end_season))
    if combined is None:
        combined = assemble_v3_combined()
    if meaningful_trades_only:
        # Q-01: restrict to trades where at least one acquired player had ≥2 WAR
        # in T-1. Uses receiver_acquired_player_quality as an ordinal proxy —
        # the actual war_t_minus_1 filter requires a separate join.
        combined = cast(
            "pd.DataFrame",
            combined[
                combined["receiver_acquired_player_quality"].notna()
                & (combined["receiver_acquired_player_quality"] >= 1.0)
            ],
        ).copy()
    combined = cast("pd.DataFrame", combined[combined[outcome].notna()]).copy()
    # Default 5 matches V2's smoke-test convention; loose enough that
    # large-feature-set outcomes (war / dollar) keep ~3600 train rows.
    min_present = minimum_features_present if minimum_features_present is not None else 5
    present = combined[list(feature_cols)].notna().sum(axis=1)
    complete = combined[present >= min_present].copy()

    # Temporal split BEFORE imputation so train stats don't leak from test.
    train_mask = (complete["trade_season"] >= train_start_season) & (
        complete["trade_season"] <= train_end_season
    )
    test_mask = (complete["trade_season"] > train_end_season) & (
        complete["trade_season"] <= test_end_season
    )
    train_raw = complete[train_mask].copy()
    test_raw = complete[test_mask].copy()

    # Compute imputation fill values from training set only.
    for c in feature_cols:
        fill = float(train_raw[c].astype("float64").mean())
        if np.isnan(fill):
            fill = 0.0
        train_raw[c] = train_raw[c].astype("float64").fillna(fill)
        test_raw[c] = test_raw[c].astype("float64").fillna(fill)

    return (
        cast("pd.DataFrame", train_raw.reset_index(drop=True)),
        cast("pd.DataFrame", test_raw.reset_index(drop=True)),
    )


def fit_v3(
    train: pd.DataFrame,
    outcome: str,
    feature_cols: tuple[str, ...],
    draws: int = 1500,
    tune: int = 2000,
    chains: int = 4,
    seed: int = 137,
    target_accept: float = 0.99,
    sigma_prior: float = 1.0,
) -> V3FitResult:
    """Fit V3 (single-level Bayesian regression) on one outcome."""
    means = train[list(feature_cols)].mean()
    spread = train[list(feature_cols)].std()
    spread = spread.where(spread > 1e-12, 0.0)
    stds = spread.replace(0, 1.0)
    # Winsorization bounds: clip test features to ±5 SD of training distribution
    # to prevent catastrophic linear extrapolation on out-of-distribution inputs.
    # A column that never varied in training has no learned effect, so its bounds meet at the
    # mean and it adds nothing to a forecast.
    clip_lo = means - 5.0 * spread
    clip_hi = means + 5.0 * spread
    x = (
        (train[list(feature_cols)].clip(lower=clip_lo, upper=clip_hi, axis=1) - means) / stds
    ).to_numpy(dtype=float)
    y = train[outcome].to_numpy(dtype=float)
    y_mean = float(y.mean())
    y_std = float(y.std()) or 1.0
    y_z = (y - y_mean) / y_std

    coords = {"feature": list(feature_cols)}
    with pm.Model(coords=coords):
        alpha0 = pm.Normal("alpha0", mu=0.0, sigma=1.0)
        beta = pm.Normal("beta", mu=0.0, sigma=0.3, dims="feature")
        sigma = pm.HalfNormal("sigma", sigma=sigma_prior)
        # Student-t likelihood (A1): nu estimated from data; prior mean ≈ 4 (heavy
        # tails initially) but can drift toward Normal when outliers are scarce.
        # Exponential on (nu - 2) keeps nu > 2 (finite variance guaranteed).
        nu_minus_two = pm.Exponential("nu_minus_two", lam=0.5)
        nu = nu_minus_two + 2
        mu = alpha0 + pm.math.dot(x, beta)
        pm.StudentT("y_obs", nu=nu, mu=mu, sigma=sigma, observed=y_z)
        trace = pm.sample(
            draws=draws,
            tune=tune,
            chains=chains,
            random_seed=seed,
            progressbar=False,
            target_accept=target_accept,
        )
    return V3FitResult(
        trace=trace,
        feature_cols=feature_cols,
        feature_means=means,
        feature_stds=stds,
        feature_clip_lo=clip_lo,
        feature_clip_hi=clip_hi,
        y_mean=y_mean,
        y_std=y_std,
    )


def predict(
    fit: V3FitResult,
    df: pd.DataFrame,
    era_cutoff: int | None = None,
    *,
    multiple_imputation: bool = False,
) -> np.ndarray:
    """Posterior-predictive samples for a held-out set. Shape (n_rows, n_samples).

    Args:
        fit: Fitted V3 result (flat or heteroscedastic).
        df: Test DataFrame. Must contain ``trade_season`` if ``era_cutoff`` is set.
        era_cutoff: When set, compute per-row post_era from df["trade_season"] and
            use it to reconstruct the heteroscedastic sigma. Pass None (default)
            for flat-sigma fits.
        multiple_imputation: When True, rows with missing features receive per-sample
            z-space draws from N(0,1) clipped to [-5,5] instead of fixed mean imputation.
            This widens posterior intervals for sparse rows; complete rows are bit-identical
            to the non-MI code path.

            KNOWN LIMITATION: draws are MARGINAL — each missing feature is sampled
            independently from its z-space marginal, ignoring feature correlations
            (e.g. exit velocity and barrel rate). This is intentionally conservative;
            intervals are systematically over-wide relative to conditional imputation.
            Calibration is validated empirically in docs/revalidation/2026-07-post-mi.md.
    """
    cols = list(fit.feature_cols)

    # Reindex to all expected columns; absent ones become NaN (treated as fully missing).
    df_full = df.reindex(columns=cols)

    # Capture the NaN mask BEFORE any filling so MI can see which cells are missing.
    missing = df_full.isna().to_numpy()  # (n_rows, n_features)

    # Fill NaNs with training means so clip/standardize is numerically safe.
    # In MI mode the filled values are overridden per-sample for missing cells below.
    df_filled = df_full.copy()
    for c in cols:
        df_filled[c] = df_filled[c].fillna(float(fit.feature_means.get(c, 0.0)))

    # Clip test features to training ±5 SD bounds before standardizing.
    # Prevents catastrophic linear extrapolation on out-of-distribution inputs.
    df_clipped = df_filled.clip(lower=fit.feature_clip_lo, upper=fit.feature_clip_hi, axis=1)
    x_test = ((df_clipped - fit.feature_means) / fit.feature_stds).to_numpy(dtype=float)
    trained = (fit.feature_clip_hi > fit.feature_clip_lo).to_numpy()

    post = fit.trace.posterior
    n_samples = post["alpha0"].shape[0] * post["alpha0"].shape[1]
    alpha0_s = post["alpha0"].values.reshape(n_samples)
    beta_s = post["beta"].values.reshape(n_samples, len(cols))
    n_test = len(df)
    out = np.zeros((n_test, n_samples))

    heteroscedastic = era_cutoff is not None and "log_sigma_base" in post
    student_t = "nu_minus_two" in post
    if heteroscedastic:
        log_sigma_base_s = post["log_sigma_base"].values.reshape(n_samples)
        beta_sigma_era_s = post["beta_sigma_era"].values.reshape(n_samples)
        post_era_vec = (df["trade_season"].to_numpy() >= era_cutoff).astype(float)
    else:
        sigma_s = post["sigma"].values.reshape(n_samples)
    if student_t:
        nu_s = post["nu_minus_two"].values.reshape(n_samples) + 2.0

    for i in range(n_test):
        rng = np.random.default_rng(seed=137 + i)

        if multiple_imputation and missing[i].any():
            # Build per-sample x matrix: observed features fixed, missing features drawn.
            # z_draws are clipped to ±5 SD (z-space winsorization).
            missing_idx = np.where(missing[i])[0]
            n_missing = len(missing_idx)
            z_draws = np.clip(rng.normal(0.0, 1.0, (n_samples, n_missing)), -5.0, 5.0)
            z_draws *= trained[missing_idx]
            # x_i_matrix: (n_samples, n_features) — observed cols replicated, missing per-sample
            x_i_matrix = np.tile(x_test[i], (n_samples, 1))  # (n_samples, n_features)
            x_i_matrix[:, missing_idx] = z_draws
            # mu varies across samples due to imputed uncertainty
            mu = alpha0_s + (beta_s * x_i_matrix).sum(axis=1)
        else:
            # Complete row or MI disabled: bit-identical to the pre-MI code path.
            mu = alpha0_s + beta_s @ x_test[i]

        if heteroscedastic:
            sigma_i = np.exp(log_sigma_base_s + beta_sigma_era_s * post_era_vec[i])
            noise = rng.normal(0.0, sigma_i)
        elif student_t:
            noise = rng.standard_t(nu_s) * sigma_s
        else:
            noise = rng.normal(0.0, sigma_s)
        out[i] = (mu + noise) * fit.y_std + fit.y_mean
    return out


def coefficient_summary(fit: V3FitResult) -> pd.DataFrame:
    """Per-feature posterior summary + D-26 credibility flag."""
    beta = fit.trace.posterior["beta"].values.reshape(-1, len(fit.feature_cols))
    rows = []
    for i, name in enumerate(fit.feature_cols):
        v = beta[:, i]
        mean = float(v.mean())
        p05 = float(np.percentile(v, 5))
        p95 = float(np.percentile(v, 95))
        mass_pos = float((v > 0).mean())
        mass = max(mass_pos, 1 - mass_pos)
        ci_excludes_zero = (p05 > 0 and p95 > 0) or (p05 < 0 and p95 < 0)
        credible = ci_excludes_zero and mass >= 0.95
        rows.append(
            {
                "feature": name,
                "mean_beta": mean,
                "p05": p05,
                "p95": p95,
                "directional_mass": mass,
                "ci_excludes_zero": ci_excludes_zero,
                "credible": credible,
            }
        )
    return (
        pd.DataFrame(rows).sort_values("directional_mass", ascending=False).reset_index(drop=True)
    )


# Outcomes that benefit from a signed-log transform before fitting.
# Compresses extreme right-tail values and reduces the zero-inflation effect
# so the Student-t likelihood can fit a reasonable sigma rather than
# collapsing to nu=2 (Cauchy) to explain a bimodal spike+fat-tail shape.
# All metrics (MAE, CRPS, coverage) are computed in original units after
# inverse-transforming model predictions.
_SIGNED_LOG_OUTCOMES: frozenset[str] = frozenset({"dollar_surplus"})
# Scale divisor for signed-log: maps raw dollars → log(millions) units.
_SIGNED_LOG_SCALE: float = 1e6


def _signed_log(x: np.ndarray, scale: float = _SIGNED_LOG_SCALE) -> np.ndarray:
    return np.sign(x) * np.log1p(np.abs(x) / scale)


def _inv_signed_log(y: np.ndarray, scale: float = _SIGNED_LOG_SCALE) -> np.ndarray:
    # Clip to ±20 in log-space before inversion: exp(20)*1e6 ≈ $485B — beyond any
    # realistic trade surplus, but prevents expm1 overflow from Cauchy tail draws.
    y_safe = np.clip(y, -20.0, 20.0)
    return np.sign(y) * scale * (np.expm1(np.abs(y_safe)))


def backtest_outcome_v3(
    outcome: str,
    train_end_season: int = 2020,
    test_end_season: int = LAST_OPEN_SEASON,
    feature_cols: tuple[str, ...] | None = None,
    minimum_features_present: int | None = None,
    combined: pd.DataFrame | None = None,
    meaningful_trades_only: bool = False,
    sigma_prior: float = 1.0,
    train_start_season: int = 2010,
) -> V3BacktestResult:
    """Run V3 train/test backtest for one outcome."""
    cols = feature_cols if feature_cols is not None else V3_OUTCOME_FEATURES[outcome]
    train, test = _split_and_impute(
        outcome,
        cols,
        train_end_season,
        test_end_season,
        minimum_features_present,
        combined=combined,
        meaningful_trades_only=meaningful_trades_only,
        train_start_season=train_start_season,
    )
    if len(train) < 50:
        msg = f"V3 outcome={outcome}: only {len(train)} train rows after filtering"
        raise ValueError(msg)

    # Preserve original-scale test outcomes for final metric computation.
    y_test_orig = test[outcome].to_numpy(dtype=float)

    use_transform = outcome in _SIGNED_LOG_OUTCOMES
    if use_transform:
        train = train.copy()
        test = test.copy()
        train[outcome] = _signed_log(train[outcome].to_numpy(dtype=float))
        test[outcome] = _signed_log(test[outcome].to_numpy(dtype=float))

    fit = fit_v3(train, outcome, cols, sigma_prior=sigma_prior)
    test_pred_t = predict(fit, test)

    # Inverse-transform predictions back to original units if needed.
    test_pred = _inv_signed_log(test_pred_t) if use_transform else test_pred_t
    y_test = y_test_orig

    if use_transform:
        # Median is the correct central tendency for Cauchy-dominated predictions
        # (Student-t with nu≈2 has undefined mean in log-space).
        mean_pred = np.median(test_pred, axis=1)
        # Clip at ±$200M before CRPS/MAE so Cauchy tail draws don't blow up metrics.
        # $200M > max observed dollar_surplus ($150M) — captures all realistic outcomes.
        _clip = 200e6
        pred_for_metrics = np.clip(test_pred, -_clip, _clip)
        mae = float(np.mean(np.abs(mean_pred - y_test)))
        crps = _crps_empirical(y_test, pred_for_metrics)
    else:
        mean_pred = test_pred.mean(axis=1)
        mae = float(np.mean(np.abs(mean_pred - y_test)))
        crps = _crps_empirical(y_test, test_pred)
    p05 = np.percentile(test_pred, 5, axis=1)
    p95 = np.percentile(test_pred, 95, axis=1)
    cov = float(((y_test >= p05) & (y_test <= p95)).mean())

    test_predictions = test[["trade_event_id", "receiver_bref", "trade_season"]].copy()
    test_predictions["y_true"] = y_test
    test_predictions["y_pred_mean"] = mean_pred
    test_predictions["y_pred_p05"] = p05
    test_predictions["y_pred_p95"] = p95

    return V3BacktestResult(
        outcome=outcome,
        fit=fit,
        train_n=len(train),
        test_n=len(test),
        test_mae=mae,
        test_crps=crps,
        coverage_90=cov,
        credible_features=coefficient_summary(fit),
        test_predictions=test_predictions,
    )


def fit_v3_heteroscedastic(
    train: pd.DataFrame,
    outcome: str,
    feature_cols: tuple[str, ...],
    era_cutoff: int = 2021,
    draws: int = 1500,
    tune: int = 2000,
    chains: int = 4,
    seed: int = 137,
    target_accept: float = 0.99,
) -> V3FitResult:
    """Fit V3 with era-heteroscedastic sigma on one outcome.

    sigma = exp(log_sigma_base + beta_sigma_era * post_era)

    where post_era = 1 if trade_season >= era_cutoff else 0.
    Allows the model to learn that post-rule-change era has lower residual variance.
    """
    means = train[list(feature_cols)].mean()
    spread = train[list(feature_cols)].std()
    spread = spread.where(spread > 1e-12, 0.0)
    stds = spread.replace(0, 1.0)
    clip_lo = means - 5.0 * spread
    clip_hi = means + 5.0 * spread
    x = (
        (train[list(feature_cols)].clip(lower=clip_lo, upper=clip_hi, axis=1) - means) / stds
    ).to_numpy(dtype=float)
    y = train[outcome].to_numpy(dtype=float)
    y_mean = float(y.mean())
    y_std = float(y.std()) or 1.0
    y_z = (y - y_mean) / y_std

    post_era = (train["trade_season"].to_numpy() >= era_cutoff).astype(float)

    coords = {"feature": list(feature_cols)}
    with pm.Model(coords=coords):
        alpha0 = pm.Normal("alpha0", mu=0.0, sigma=1.0)
        beta = pm.Normal("beta", mu=0.0, sigma=0.3, dims="feature")
        log_sigma_base = pm.Normal("log_sigma_base", mu=0.0, sigma=1.0)
        beta_sigma_era = pm.Normal("beta_sigma_era", mu=0.0, sigma=1.0)
        sigma = pm.math.exp(log_sigma_base + beta_sigma_era * post_era)
        mu = alpha0 + pm.math.dot(x, beta)
        pm.Normal("y_obs", mu=mu, sigma=sigma, observed=y_z)
        trace = pm.sample(
            draws=draws,
            tune=tune,
            chains=chains,
            random_seed=seed,
            progressbar=False,
            target_accept=target_accept,
        )
    return V3FitResult(
        trace=trace,
        feature_cols=feature_cols,
        feature_means=means,
        feature_stds=stds,
        feature_clip_lo=clip_lo,
        feature_clip_hi=clip_hi,
        y_mean=y_mean,
        y_std=y_std,
    )


def backtest_outcome_v3_heteroscedastic(
    outcome: str,
    train_end_season: int = 2020,
    test_end_season: int = LAST_OPEN_SEASON,
    feature_cols: tuple[str, ...] | None = None,
    minimum_features_present: int | None = None,
    combined: pd.DataFrame | None = None,
    meaningful_trades_only: bool = False,
    era_cutoff: int = 2021,
) -> V3BacktestResult:
    """Run V3 heteroscedastic-sigma train/test backtest for one outcome."""
    cols = feature_cols if feature_cols is not None else V3_OUTCOME_FEATURES[outcome]
    train, test = _split_and_impute(
        outcome,
        cols,
        train_end_season,
        test_end_season,
        minimum_features_present,
        combined=combined,
        meaningful_trades_only=meaningful_trades_only,
    )
    if len(train) < 50:
        msg = f"V3 outcome={outcome}: only {len(train)} train rows after filtering"
        raise ValueError(msg)

    fit = fit_v3_heteroscedastic(train, outcome, cols, era_cutoff=era_cutoff)
    test_pred = predict(fit, test, era_cutoff=era_cutoff)
    y_test = test[outcome].to_numpy(dtype=float)

    mean_pred = test_pred.mean(axis=1)
    mae = float(np.mean(np.abs(mean_pred - y_test)))
    crps = _crps_empirical(y_test, test_pred)
    p05 = np.percentile(test_pred, 5, axis=1)
    p95 = np.percentile(test_pred, 95, axis=1)
    cov = float(((y_test >= p05) & (y_test <= p95)).mean())

    test_predictions = test[["trade_event_id", "receiver_bref", "trade_season"]].copy()
    test_predictions["y_true"] = y_test
    test_predictions["y_pred_mean"] = mean_pred
    test_predictions["y_pred_p05"] = p05
    test_predictions["y_pred_p95"] = p95

    return V3BacktestResult(
        outcome=outcome,
        fit=fit,
        train_n=len(train),
        test_n=len(test),
        test_mae=mae,
        test_crps=crps,
        coverage_90=cov,
        credible_features=coefficient_summary(fit),
        test_predictions=test_predictions,
    )


def print_backtest_report(result: V3BacktestResult) -> None:
    """Plain-English summary of one V3 backtest outcome."""
    print("=" * 88)
    print(f"V3 BACKTEST: outcome={result.outcome}  ({len(result.fit.feature_cols)} features)")
    print("=" * 88)
    print(f"  Train n: {result.train_n}, Test n: {result.test_n}")
    print(f"  Test MAE:    {result.test_mae:.4f}")
    print(f"  Test CRPS:   {result.test_crps:.4f}")
    print(f"  90% coverage: {result.coverage_90:.1%}  (target: 90%)")
    print()
    print("CREDIBLE FEATURES (D-26: 90% CI excludes zero AND mass >= 95%):")
    cred = result.credible_features[result.credible_features["credible"]]
    if cred.empty:
        print("  (none cleared the credibility threshold)")
    else:
        for _, r in cred.iterrows():
            sign = "+" if r["mean_beta"] > 0 else ""
            print(
                f"  *** {r['feature']:<48}  beta={sign}{r['mean_beta']:.4f}  "
                f"[{r['p05']:+.3f}, {r['p95']:+.3f}]  mass={r['directional_mass']:.0%}"
            )
    print()
    print("DIRECTIONAL FEATURES (mass >= 85% but not credible):")
    direc = result.credible_features[
        (~result.credible_features["credible"])
        & (result.credible_features["directional_mass"] >= 0.85)
    ]
    if direc.empty:
        print("  (none)")
    else:
        for _, r in direc.iterrows():
            sign = "+" if r["mean_beta"] > 0 else ""
            print(
                f"    {r['feature']:<48}  beta={sign}{r['mean_beta']:.4f}  "
                f"[{r['p05']:+.3f}, {r['p95']:+.3f}]  mass={r['directional_mass']:.0%}"
            )
