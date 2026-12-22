"""Worker C: dated deal prices, comparable medians versus alternatives, price records.

Run (snapshot, read-only):
  STE_DUCKDB_PATH=<run>/snapshots/trades.db TI_OUT=<dir> python scripts/ti_c_price_eval.py

Outputs in TI_OUT: ``results_price.json`` (machine-readable validation), ``price_records.jsonl``
(INTERFACE.md ``price`` records), ``forecast_records.jsonl`` (per-leg forecasts).
Every year Y uses a leg model fit only on legs whose h=2 label window was final on Jan 1 of
Y and a prospect tier map built only from boards whose window was final then.
"""

from __future__ import annotations

import hashlib
import json
import os
import warnings
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import RidgeCV

from savage_trade_evaluator.modeling import ti_eval, ti_forecast, ti_labels, ti_price
from savage_trade_evaluator.modeling.bench import TRADE_SEAL_FROM
from savage_trade_evaluator.storage import db

warnings.filterwarnings("ignore")
H = 2
LAST_FINAL = 2025
MODEL_VERSION = "ti-c-price-0.1+leg-h2"
OUT = Path(os.environ.get("TI_OUT", os.environ.get("TMPDIR", "/tmp")))
QS = (0.1, 0.5, 0.9)


def snapshot_id() -> str:
    """12-char sha256 prefix of the snapshot file named by STE_DUCKDB_PATH."""
    h = hashlib.sha256()
    with open(os.environ["STE_DUCKDB_PATH"], "rb") as f:
        for chunk in iter(lambda: f.read(1 << 24), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def board_season(deal: pd.Series) -> pd.Series:
    """The newest prospect board certain to have been public on each deal date.

    A board carries no publication date and was fetched years later. None lists that June's
    draftees, which suggests a preseason list, but a grade could still have been revised after a
    July trade. Only a board from a finished year is certainly earlier.
    """
    return deal.dt.year - 1


def load() -> pd.DataFrame:
    """All legs with features, labels, prospect grade and salary, nothing filtered."""
    with db.connect(read_only=True) as conn:
        legs = ti_labels.build_legs(conn)
        legs = ti_labels.add_labels(legs, conn)
        feats = ti_forecast.leg_features(legs, conn, horizon=H)
        keep = ["trade_event_id", "leg_index"] + [c for c in feats.columns if c not in legs.columns]
        d = legs.merge(feats[keep], on=["trade_event_id", "leg_index"], how="left")
        d["board_season"] = board_season(d["date"])
        conn.register(
            "ti_p_in",
            d[["trade_event_id", "leg_index", "mlb_player_id", "board_season", "first_season"]],
        )
        fv = conn.execute(
            """SELECT l.trade_event_id, l.leg_index, MAX(b.fv) AS fv FROM ti_p_in l
               JOIN fangraphs_board b ON b.mlbam_id = l.mlb_player_id AND b.season = l.board_season
               GROUP BY 1, 2"""
        ).df()
        sal = conn.execute(
            """SELECT l.trade_event_id, l.leg_index, MAX(s.salary) AS salary_usd FROM ti_p_in l
               JOIN bwar_player_seasons s
                 ON s.mlb_id = l.mlb_player_id AND s.year_id = l.first_season
               GROUP BY 1, 2"""
        ).df()
        conn.unregister("ti_p_in")
    d = d.merge(fv, on=["trade_event_id", "leg_index"], how="left")
    d = d.merge(sal, on=["trade_event_id", "leg_index"], how="left")
    d["has_hist"] = d["n_no_mlb"] == 0
    d["mentions_cash"] = d["description"].str.contains(r"\bcash\b", case=False, na=False)
    d["mentions_pick"] = d["description"].str.contains(
        r"draft pick|competitive balance|international", case=False, na=False
    )
    return d


def board_outcomes(through_board_season: int) -> pd.DataFrame:
    """Board players of seasons <= ``through_board_season`` with any-club WAR over S..S+H."""
    with db.connect(read_only=True) as conn:
        return conn.execute(
            f"""SELECT b.season, b.mlbam_id, b.fv,
                   COALESCE((SELECT SUM(w.war) FROM bwar_player_seasons w
                             WHERE w.mlb_id = b.mlbam_id AND w.year_id BETWEEN b.season AND b.season + {H}), 0) AS war
                FROM fangraphs_board b
                WHERE b.mlbam_id IS NOT NULL AND b.season <= {int(through_board_season)}"""
        ).df()


def leg_values(
    d: pd.DataFrame, y: int
) -> tuple[pd.DataFrame, dict[str, float], ti_forecast.LegFit]:
    """Fit the year-``y`` models and value every leg dated in ``y``."""
    cutoff = date(y, 1, 1)
    base = d[d["to_team_bref"].notna() & ~d["intermediate"] & (d["first_season"] >= 2010)]
    tr = base[ti_labels.is_mature(base["first_season"].to_numpy(), H, cutoff)]
    model = ti_forecast.fit_legs(
        tr, tr[f"rights_war_{H}"].to_numpy(), tr[f"rights_games_{H}"].to_numpy(), H
    )
    tmap = ti_price.tier_map(board_outcomes(ti_labels.mature_through(cutoff) - H))
    cur = d[d["first_season"] == y].copy()
    p, mu, scale = ti_forecast.predict_legs(model, cur)
    cur["e_war"] = p * (mu + scale * float(model.z_pool.mean()))
    cur["p_appear"] = p
    tier = cur["fv"].map(lambda v: tmap.get(ti_price.tier_bucket(v)) if pd.notna(v) else np.nan)
    cur["value"] = np.where(cur["has_hist"], cur["e_war"], tier)
    cur["value_src"] = np.where(
        cur["has_hist"], "forecast", np.where(tier.notna(), "fv_tier", "none")
    )
    return cur, tmap, model


def deals_for_year(
    cur: pd.DataFrame, y: int, model_cutoff: str, snap: str
) -> list[dict[str, object]]:
    """One row per (event, buying club) with dimensions, price and realized outcome."""
    rows = []
    for eid, ev in cur.groupby("trade_event_id"):
        complete = bool(
            ev["to_team_bref"].notna().all()
            and ev["from_team_bref"].notna().all()
            and not ev["intermediate"].any()
        )
        for club in ev["to_team_bref"].dropna().unique():
            acq = ev[ev["to_team_bref"] == club]
            sur = ev[ev["from_team_bref"] == club]
            ah = acq[acq["has_hist"]]
            flags = [
                "control_proxy_service_years_only",
                "fv_from_prior_year_board",
                "three_term_value_terms_2_3_unavailable",
            ]
            reason = None
            if not complete:
                flags.append("event_partial_unmapped_legs")
                reason = "unmapped_club_legs"
            if sur.empty:
                flags.append("no_player_surrendered")
                reason = reason or "no_player_surrendered_cash_or_ptbnl_unknown"
            elif sur["value"].isna().any():
                n_bad = int(sur["value"].isna().sum())
                reason = reason or f"surrendered_legs_unresolved:{n_bad}"
            price = None if reason else float(sur["value"].sum())
            d0 = ev["date"].min()
            deadline, deadline_fallback = ti_price.deadline_for(int(d0.year))
            sal = ah["salary_usd"]
            mature = y + H <= LAST_FINAL and y < TRADE_SEAL_FROM
            rows.append(
                {
                    "event_id": int(eid),
                    "receiver": club,
                    "date": d0,
                    "season": int(y),
                    "model_cutoff": model_cutoff,
                    "snapshot_id": snap,
                    "n_acq": float(len(acq)),
                    "n_acq_hist": float(len(ah)),
                    "acq_war": float(ah["e_war"].sum()) if len(ah) else np.nan,
                    "control_left_max": float(ah["control_left"].max()) if len(ah) else np.nan,
                    "pitcher_share": float(ah["is_pitcher"].mean()) if len(ah) else np.nan,
                    "deadline_gap_days": float(ti_price.deadline_gap_days(d0, deadline)),
                    "deadline_fallback_july_31": deadline_fallback,
                    "acq_salary_usd": float(sal.sum()) if sal.notna().any() else np.nan,
                    "acq_il": float(ah["on_il"].max()) if len(ah) else np.nan,
                    "is_rental": bool(
                        len(ah)
                        and ah["control_left"].max() <= 1
                        and 4 <= d0.month <= 10
                        and len(ah) == len(acq)
                    ),
                    "n_sur": float(len(sur)),
                    "n_sur_unresolved": float(sur["value"].isna().sum()),
                    "sur_max_fv": float(sur["fv"].max()) if sur["fv"].notna().any() else np.nan,
                    "sur_war_forecast": float(
                        sur.loc[sur["value_src"] == "forecast", "value"].sum()
                    ),
                    "sur_war_fv_tier": float(sur.loc[sur["value_src"] == "fv_tier", "value"].sum()),
                    "has_ptbnl": bool(ev["has_ptbnl"].any()),
                    "mentions_cash": bool(ev["mentions_cash"].any()),
                    "mentions_pick": bool(ev["mentions_pick"].any()),
                    "price_war": price,
                    "price_missing_reason": reason,
                    "flags": flags,
                    "outcome_obs": float(sur[f"rights_war_{H}"].sum())
                    if (mature and not sur.empty)
                    else None,
                }
            )
    return rows


def pinball(y: float, qv: dict[float, float]) -> float:
    """Mean pinball loss at the three quantile levels."""
    return float(np.mean([max(q * (y - v), (q - 1) * (y - v)) for q, v in qv.items()]))


def evaluate(deals: pd.DataFrame) -> tuple[pd.DataFrame, list[dict[str, object]]]:
    """Score estimators on priced MLB-acquisition deals from 2014 on, using past deals only."""
    feats = list(ti_price.DIST_DIMS)
    scored, records = [], []
    ridge_by_year: dict[int, tuple[RidgeCV, np.ndarray, pd.Series] | None] = {}
    for y in sorted(deals["season"].unique()):
        past = deals[
            (deals["season"] < y) & deals["price_war"].notna() & deals[feats].notna().all(axis=1)
        ]
        if len(past) < 60:
            ridge_by_year[y] = None
            continue
        mean = past[feats].mean()
        m = RidgeCV(alphas=(1.0, 10.0, 100.0)).fit(past[feats] - mean, past["price_war"])
        ridge_by_year[y] = (m, (past["price_war"] - m.predict(past[feats] - mean)).to_numpy(), mean)
    for _, t in deals.iterrows():
        pool = deals[deals["event_id"] != t["event_id"]]
        est = ti_price.comparable_estimate(t, pool, k=10)
        est_ep = ti_price.comparable_estimate(t, pool, k=10, same_epoch_only=True)
        rec = {
            "event_id": t["event_id"],
            "receiver": t["receiver"],
            "model_version": MODEL_VERSION,
            "training_cutoff": t["model_cutoff"],
            "snapshot_id": t["snapshot_id"],
            "known_date": str(t["date"].date()),
            "effective_date": str(t["date"].date()),
            "rule_version": f"provisional:{ti_price.epoch_of(int(t['season']))}",
            "comparable_ids": [c["event_id"] for c in est.comparables],
            "package_dims": {
                k: (None if pd.isna(t[k]) else t[k])
                for k in (
                    "n_acq",
                    "n_acq_hist",
                    "acq_war",
                    "control_left_max",
                    "pitcher_share",
                    "deadline_gap_days",
                    "acq_salary_usd",
                    "is_rental",
                    "n_sur",
                    "n_sur_unresolved",
                    "sur_max_fv",
                    "sur_war_forecast",
                    "sur_war_fv_tier",
                    "has_ptbnl",
                    "mentions_cash",
                    "mentions_pick",
                )
            },
            "p10": est.p10,
            "p50": est.p50,
            "p90": est.p90,
            "n_comparables": est.n_comparables,
            "price_obs": t["price_war"],
            "price_unit": "expected_rights_WAR_h2_surrendered",
            "outcome_obs": t["outcome_obs"],
            "quality_flags": list(t["flags"]),
            "missing_reason": est.missing_reason or t["price_missing_reason"],
            "comparables_detail": est.comparables,
            "agreement_check": est.agreement,
            "exclusions": est.exclusions,
            "p50_without_closest": est.p50_without_closest,
        }
        records.append(rec)
        eligible = (
            t["season"] >= 2014
            and pd.notna(t["price_war"])
            and t["n_acq_hist"] > 0
            and est.p50 is not None
            and t["is_rental"] is not None
        )
        if not eligible:
            continue
        past = pool[(pool["date"] < t["date"]) & pool["price_war"].notna()]
        y = float(t["price_war"])
        row = {
            "event_id": t["event_id"],
            "season": t["season"],
            "is_rental": bool(t["is_rental"]),
            "long_control": bool(t["control_left_max"] >= 3),
            "y": y,
            "has_prospect_leg": bool(t["sur_war_fv_tier"] != 0),
        }
        g = past["price_war"].to_numpy()
        ests = {"global": {q: float(np.quantile(g, q)) for q in QS}}
        cls = past[past["is_rental"] == t["is_rental"]]["price_war"].to_numpy()
        ests["class"] = {q: float(np.quantile(cls if len(cls) >= 10 else g, q)) for q in QS}
        ests["comparable"] = {0.1: est.p10, 0.5: est.p50, 0.9: est.p90}
        if est_ep.p50 is not None:
            ests["comparable_same_epoch"] = {0.1: est_ep.p10, 0.5: est_ep.p50, 0.9: est_ep.p90}
        rg = ridge_by_year.get(int(t["season"]))
        if (
            rg is not None
            and t[ti_price.DIST_DIMS[0]] == t[ti_price.DIST_DIMS[0]]
            and pd.Series(t[list(ti_price.DIST_DIMS)]).notna().all()
        ):
            m, resid, mean = rg
            mu = float(
                m.predict((t[list(ti_price.DIST_DIMS)].astype(float) - mean).to_frame().T)[0]
            )
            ests["ridge"] = {q: mu + float(np.quantile(resid, q)) for q in QS}
        for name, qv in ests.items():
            row[f"pin_{name}"] = pinball(y, qv)
            row[f"abs_{name}"] = abs(y - qv[0.5])
            row[f"in80_{name}"] = float(qv[0.1] <= y <= qv[0.9])
        row["closest_effect"] = est.closest_effect
        row["n_comparables"] = est.n_comparables
        scored.append(row)
    return pd.DataFrame(scored), records


def summarize(sc: pd.DataFrame) -> dict[str, object]:
    """Pooled and per-slice scores plus paired cluster-bootstrap gains over the global median."""
    names = [c[4:] for c in sc.columns if c.startswith("pin_")]
    ok = sc.dropna(subset=[f"pin_{n}" for n in names])
    out: dict[str, object] = {"n_deals": len(sc), "n_deals_all_estimators": len(ok)}
    for n in names:
        out[n] = {
            "pinball": float(ok[f"pin_{n}"].mean()),
            "mae_p50": float(ok[f"abs_{n}"].mean()),
            "coverage_p10_p90": float(ok[f"in80_{n}"].mean()),
        }
    for n in names:
        if n != "global":
            out[f"gain_{n}_vs_global_pinball"] = ti_eval.cluster_bootstrap_mean(
                (ok["pin_global"] - ok[f"pin_{n}"]).to_numpy(), ok["event_id"].to_numpy()
            )
            out[f"gain_{n}_vs_global_season_boot"] = ti_eval.cluster_bootstrap_mean(
                (ok["pin_global"] - ok[f"pin_{n}"]).to_numpy(), ok["season"].to_numpy()
            )
    if "ridge" in names:
        out["gain_ridge_vs_comparable_pinball"] = ti_eval.cluster_bootstrap_mean(
            (ok["pin_comparable"] - ok["pin_ridge"]).to_numpy(), ok["event_id"].to_numpy()
        )
    ce = sc["closest_effect"].dropna().abs()
    out["closest_deal_removal_abs_shift_p50"] = {
        "median": float(ce.median()),
        "p90": float(ce.quantile(0.9)),
        "n": len(ce),
    }
    return out


def main() -> None:
    snap = snapshot_id()
    d = load()
    all_deals, fc_records = [], []
    for y in range(2013, LAST_FINAL + 1):
        cur, _tmap, model = leg_values(d, y)
        if cur.empty:
            continue
        cutoff = f"{y}-01-01"
        all_deals += deals_for_year(cur, y, cutoff, snap)
        for _, r in cur[cur["to_team_bref"].notna()].iterrows():
            x = pd.DataFrame([r])
            sc = ti_forecast.scenario_table(model, x)
            fc_records.append(
                {
                    "event_id": int(r["trade_event_id"]),
                    "leg_id": f"{int(r['trade_event_id'])}:{int(r['leg_index'])}",
                    "player_id": int(r["mlb_player_id"]),
                    "receiver": r["to_team_bref"],
                    "snapshot_id": snap,
                    "model_version": f"ti-c-forecast-0.1+leg-h{H}",
                    "training_cutoff": cutoff,
                    "known_date": str(r["date"].date()),
                    "effective_date": str(r["date"].date()),
                    "horizon_seasons_after_first": H,
                    "p_appear": float(r["p_appear"]),
                    "expected_rights_war": float(r["e_war"]),
                    "scenarios": sc,
                    "quality_flags": [
                        "control_proxy_service_years_only",
                        "three_term_value_terms_2_3_unavailable",
                    ]
                    + (["on_il_flag_unverified"] if r["on_il"] else []),
                    "missing_reason": None,
                }
            )
    deals = pd.DataFrame(all_deals)
    scored, records = evaluate(deals)
    res = {
        "model_version": MODEL_VERSION,
        "snapshot_id": snap,
        "price_unit": "expected rights-period WAR, h=2",
        "n_deal_rows": len(deals),
        "n_priced": int(deals["price_war"].notna().sum()),
        "price_missing_reasons": deals["price_missing_reason"]
        .fillna("resolved")
        .str.split(":")
        .str[0]
        .value_counts()
        .to_dict(),
        "priced_by_season": deals.groupby("season")["price_war"]
        .apply(lambda s: int(s.notna().sum()))
        .to_dict(),
        "overall": summarize(scored),
        "rentals": summarize(scored[scored["is_rental"]])
        if scored["is_rental"].sum() >= 30
        else None,
        "long_control": summarize(scored[scored["long_control"]]),
        "non_rental": summarize(scored[~scored["is_rental"]]),
        "by_year": {int(y): {"n": len(g)} for y, g in scored.groupby("season")},
    }
    (OUT / "results_price.json").write_text(json.dumps(res, indent=1, default=float))
    with (OUT / "price_records.jsonl").open("w") as f:
        for r in records:
            f.write(
                json.dumps(r, default=lambda o: o.item() if hasattr(o, "item") else str(o)) + "\n"
            )
    with (OUT / "forecast_records.jsonl").open("w") as f:
        for r in fc_records:
            f.write(json.dumps(r, default=float) + "\n")
    scored.to_pickle(OUT / "scored_price.pkl")
    deals.to_pickle(OUT / "deals.pkl")
    print(
        json.dumps({k: v for k, v in res.items() if k != "by_year"}, indent=1, default=float)[:9000]
    )


if __name__ == "__main__":
    main()
