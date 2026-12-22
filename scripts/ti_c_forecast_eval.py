"""Worker C: rolling-origin, matured-label evaluation of the side forecasts.

Run (snapshot, read-only):
  STE_DUCKDB_PATH=<run>/snapshots/trades.db TI_OUT=<dir> \
  python scripts/ti_c_forecast_eval.py

For each test year Y a model is fit only on legs whose label window was final on
Jan 1 of Y (``first_season + h <= Y - 1``) and scored on sides whose first season is Y.
It also reproduces the benchmark's leaky split (train through 2017 with labels that run
to 2022) beside the matured split on the same 2018-2020 test sides.

The 2018-2021 holdout is spent, so its years are never pooled with the open ones. Every
block of results says which it is, and only the open years can support a choice.

Trades from 2022 on are sealed and not scored. The run of 2026-12-16 did score 2022 and
2023 at h=2, outside the registry; see docs/EXPERIMENT_PROTOCOL.md.
"""

from __future__ import annotations

import json
import os
import warnings
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from savage_trade_evaluator.modeling import structural, ti_eval, ti_forecast, ti_labels
from savage_trade_evaluator.modeling.bench import TRADE_SEAL_FROM
from savage_trade_evaluator.storage import db

warnings.filterwarnings("ignore")
LAST_FINAL_SEASON = 2025
N_DRAWS = 400
SPENT_FROM = 2018  # the 2018-2021 holdout has been scored already
SPENT = "2018-2021 holdout, already spent: reported, never confirming"
OUT = Path(os.environ.get("TI_OUT", os.environ.get("TMPDIR", "/tmp")))


def prepare(h: int) -> pd.DataFrame:
    """Leg frame with features and labels for horizon ``h`` (receiving MLB club only)."""
    with db.connect(read_only=True) as conn:
        legs = ti_labels.build_legs(conn)
        legs = ti_labels.add_labels(legs, conn)
        feats = ti_forecast.leg_features(legs, conn, horizon=h)
    keep = ["trade_event_id", "leg_index"] + [c for c in feats.columns if c not in legs.columns]
    d = legs.merge(feats[keep], on=["trade_event_id", "leg_index"], how="left")
    d = d[d["to_team_bref"].notna() & ~d["intermediate"]].copy()
    d["receiver_bref"] = d["to_team_bref"]
    d["war"] = d[f"rights_war_{h}"]
    d["games"] = d[f"rights_games_{h}"]
    d["same"] = d[f"same_club_war_{h}"]
    d["n_legs"] = 1.0
    return d


def side_frame(d: pd.DataFrame) -> pd.DataFrame:
    """Aggregate legs to sides, keeping slice flags."""
    g = d.groupby(["trade_event_id", "receiver_bref"])
    s = g.agg(
        first_season=("first_season", "min"),
        war=("war", "sum"),
        same=("same", "sum"),
        games=("games", "sum"),
        n_legs=("n_legs", "sum"),
        n_no_mlb=("n_no_mlb", "sum"),
        held_ctrl_war=("held_ctrl_war", "sum"),
        held_post_war=("held_post_war", "sum"),
        on_il=("on_il", "max"),
        ctrl_min=("control_left", "min"),
        ctrl_max=("control_left", "max"),
        has_ptbnl=("has_ptbnl", "max"),
    ).reset_index()
    s["any_appeared"] = (s["games"] > 0).astype(int)
    s["slice_rental"] = ((s["ctrl_max"] <= 1) & (s["n_no_mlb"] == 0)).astype(int)
    s["slice_long_control"] = (s["ctrl_max"] >= 3).astype(int)
    s["slice_prospect"] = (s["n_no_mlb"] == s["n_legs"]).astype(int)
    s["slice_injury"] = (s["on_il"] > 0).astype(int)
    return s


def fit_score(
    train_legs: pd.DataFrame, test_legs: pd.DataFrame, target: str, h: int, seed: int
) -> pd.DataFrame:
    """Fit all models on ``train_legs`` and return per-side scores on ``test_legs``.

    Args:
        train_legs: Mature legs.
        test_legs: Legs of the test sides.
        target: ``war`` (rights) or ``same`` (same-club, existing definition).
        h: Horizon.
        seed: RNG seed.

    Returns:
        One row per test side: realized target, per-model CRPS/abs error/coverage hits and
        appearance probabilities.
    """
    rng = np.random.default_rng(seed)
    tr_s, te_s = side_frame(train_legs), side_frame(test_legs)
    y_tr, y_te = tr_s[target].to_numpy(), te_s[target].to_numpy()
    out = te_s[
        ["trade_event_id", "receiver_bref", "first_season", "any_appeared"]
        + [c for c in te_s.columns if c.startswith("slice_")]
    ].copy()
    out["y"] = y_te

    med = float(np.median(y_tr))
    out["mae_null"] = np.abs(y_te - med)
    clim = np.tile(np.sort(y_tr), (len(y_te), 1))
    out["crps_clim"] = ti_eval.crps_rows(y_te, clim)
    lo, hi = np.percentile(y_tr, [5, 95])
    out["cov_clim"] = ((y_te >= lo) & (y_te <= hi)).astype(float)

    feats = list(structural.FEATURES)
    st = structural.fit(tr_s[feats], y_tr)
    draws, _ = structural.predict(st, te_s, rng, N_DRAWS)
    out["mae_struct"] = np.abs(y_te - np.median(draws, axis=1))
    out["crps_struct"] = ti_eval.crps_rows(y_te, draws)
    a, b = np.percentile(draws, [5, 95], axis=1)
    out["cov_struct"] = ((y_te >= a) & (y_te <= b)).astype(float)
    xs = st.scaler.transform(te_s[feats].astype("float64").fillna(st.means))
    out["p_app_struct"] = st.clf.predict_proba(xs)[:, 1]

    lm = ti_forecast.fit_legs(
        train_legs, train_legs[target].to_numpy(), train_legs["games"].to_numpy(), h
    )
    side_idx = test_legs.groupby(["trade_event_id", "receiver_bref"]).ngroup().to_numpy()
    ldraws, p_any = ti_forecast.side_draws(lm, test_legs, side_idx, len(te_s), rng, N_DRAWS)
    out["mae_leg"] = np.abs(y_te - np.median(ldraws, axis=1))
    out["crps_leg"] = ti_eval.crps_rows(y_te, ldraws)
    a, b = np.percentile(ldraws, [5, 95], axis=1)
    out["cov_leg"] = ((y_te >= a) & (y_te <= b)).astype(float)
    out["p_app_leg"] = p_any
    return out


def summarize(df: pd.DataFrame) -> dict[str, object]:
    """Metrics and paired intervals for one set of scored sides."""
    y_app = df["any_appeared"].to_numpy()
    res: dict[str, object] = {"n_sides": len(df), "n_events": int(df.trade_event_id.nunique())}
    for m in ("null", "struct", "leg"):
        res[f"mae_{m}"] = float(df[f"mae_{m}"].mean())
    for m in ("clim", "struct", "leg"):
        res[f"crps_{m}"] = float(df[f"crps_{m}"].mean())
        res[f"cov90_{m}"] = float(df[f"cov_{m}"].mean())
    for m in ("struct", "leg"):
        res[f"brier_{m}"] = ti_eval.brier(df[f"p_app_{m}"].to_numpy(), y_app)
        res[f"calibration_{m}"] = ti_eval.calibration_bins(df[f"p_app_{m}"].to_numpy(), y_app)
    res["brier_base_rate"] = float(np.mean((y_app.mean() - y_app) ** 2))
    d = (df["crps_struct"] - df["crps_leg"]).to_numpy()
    res["crps_gain_leg_vs_struct_event_boot"] = ti_eval.cluster_bootstrap_mean(
        d, df["trade_event_id"].to_numpy()
    )
    d = (df["crps_clim"] - df["crps_struct"]).to_numpy()
    res["crps_gain_struct_vs_clim_event_boot"] = ti_eval.cluster_bootstrap_mean(
        d, df["trade_event_id"].to_numpy()
    )
    d = (df["crps_clim"] - df["crps_leg"]).to_numpy()
    res["crps_gain_leg_vs_clim_event_boot"] = ti_eval.cluster_bootstrap_mean(
        d, df["trade_event_id"].to_numpy()
    )
    res["crps_gain_leg_vs_struct_season_boot"] = ti_eval.cluster_bootstrap_mean(
        (df["crps_struct"] - df["crps_leg"]).to_numpy(), df["first_season"].to_numpy(), 2000
    )
    return res


def by_slice(df: pd.DataFrame) -> dict[str, dict[str, object]]:
    """Per-slice means (rentals, longer control, prospects, injury)."""
    out = {}
    for c in [c for c in df.columns if c.startswith("slice_")]:
        s = df[df[c] == 1]
        if len(s) >= 20:
            out[c] = {
                "n": len(s),
                **{
                    k: float(s[k].mean())
                    for k in (
                        "mae_null",
                        "mae_struct",
                        "mae_leg",
                        "crps_clim",
                        "crps_struct",
                        "crps_leg",
                        "cov_struct",
                        "cov_leg",
                    )
                },
                "brier_struct": ti_eval.brier(
                    s["p_app_struct"].to_numpy(), s["any_appeared"].to_numpy()
                ),
                "brier_leg": ti_eval.brier(s["p_app_leg"].to_numpy(), s["any_appeared"].to_numpy()),
            }
    return out


def by_status(scored: pd.DataFrame) -> dict[str, dict[str, object]]:
    """Results for the open test years and, apart from them, the spent holdout years."""
    spent = scored["test_year"] >= SPENT_FROM
    out: dict[str, dict[str, object]] = {}
    for key, status, part in (
        ("open", "open test years", scored[~spent]),
        ("spent_holdout", SPENT, scored[spent]),
    ):
        if len(part):
            out[key] = {
                "status": status,
                "test_years": sorted(part["test_year"].unique().tolist()),
                "pooled": summarize(part),
                "by_year": {int(y): summarize(g) for y, g in part.groupby("test_year")},
                "by_slice": by_slice(part),
            }
    return out


def main() -> None:
    results: dict[str, object] = {
        "snapshot": os.environ.get("STE_DUCKDB_PATH"),
        "last_final_season": LAST_FINAL_SEASON,
        "folds": {},
    }
    for h, years in ((2, range(2014, TRADE_SEAL_FROM)), (5, range(2018, 2021))):
        d = prepare(h)
        scored = []
        for y in years:
            cutoff = date(y, 1, 1)
            fs = d["first_season"].to_numpy()
            tr = d[ti_labels.is_mature(fs, h, cutoff) & (d["first_season"] >= 2010)]
            te = d[(d["first_season"] == y) & (y + h <= LAST_FINAL_SEASON)]
            if len(tr) < 200 or len(te) == 0:
                continue
            for target in ("war",):
                sc = fit_score(tr, te, target, h, seed=y)
                sc["test_year"], sc["h"], sc["n_train_legs"] = y, h, len(tr)
                scored.append(sc)
        allsc = pd.concat(scored, ignore_index=True)
        results["folds"][f"h{h}"] = by_status(allsc)
        allsc.to_pickle(OUT / f"scored_h{h}.pkl")

    # Leaky split (benchmark protocol) versus matured, on the same 2018-2020 test sides.
    d = prepare(5)
    te = d[(d["first_season"].between(2018, 2020))]
    leaky_tr = d[(d["first_season"] < 2018) & (d["first_season"] >= 2010)]
    sc_leaky = fit_score(leaky_tr, te, "war", 5, seed=1)
    sc_leaky_same = fit_score(leaky_tr, te, "same", 5, seed=1)
    mat_tr = d[
        ti_labels.is_mature(d["first_season"].to_numpy(), 5, date(2018, 1, 1))
        & (d["first_season"] >= 2010)
    ]
    sc_mat = fit_score(mat_tr, te, "war", 5, seed=1)
    results["leaky_vs_matured_2018_2020_h5"] = {
        "status": SPENT,
        "train_legs_leaky": len(leaky_tr),
        "train_legs_matured_as_of_2018_01_01": len(mat_tr),
        "leaky_rights": summarize(sc_leaky),
        "leaky_same_club": summarize(sc_leaky_same),
        "matured_rights": summarize(sc_mat),
    }
    (OUT / "results_forecast.json").write_text(json.dumps(results, indent=1, default=float))
    print(
        json.dumps({k: v for k, v in results.items() if k != "folds"}, indent=1, default=float)[
            :6000
        ]
    )
    for k, blocks in results["folds"].items():  # type: ignore[union-attr]
        for v in blocks.values():
            print(k, v["status"], json.dumps(v["pooled"], default=float)[:3000])


if __name__ == "__main__":
    main()
