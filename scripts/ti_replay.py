"""Replay one real deadline rental and two control cases through the merged A, B, C and D code.

Run (read-only snapshot; outputs go to TI_OUT, copy them into lead/replay afterwards):
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=<tl-lead>/src:<pa-D>/src \
  STE_DUCKDB_PATH=<run>/snapshots/trades.db TI_OUT=$TMPDIR TI_LEDGER=<run>/A/ledger \
  python scripts/ti_replay.py [case_key ...]
"""

from __future__ import annotations

import functools
import importlib.util
import json
import os
import sys
import warnings
from datetime import date
from pathlib import Path
from typing import Any, cast

import pandas as pd

from savage_trade_evaluator.modeling import ti_forecast
from savage_trade_evaluator.replay import data as D  # noqa: N812
from savage_trade_evaluator.replay import page, run
from savage_trade_evaluator.replay.cases import CASES, Case
from savage_trade_evaluator.rules import control_evidence, trade_validity
from savage_trade_evaluator.storage import db

warnings.filterwarnings("ignore")
OUT = Path(os.environ.get("TI_OUT", os.environ.get("TMPDIR", "/tmp")))
LEDGER = Path(os.environ["TI_LEDGER"])


def load_c_pricing() -> Any:
    """Import worker C's price script as a module (it is a script, not a package member)."""
    path = Path(__file__).with_name("ti_c_price_eval.py")
    spec = importlib.util.spec_from_file_location("ti_c_price_eval", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ti_c_price_eval"] = mod
    spec.loader.exec_module(mod)
    return mod


def starter_flags(conn: Any, acq: pd.DataFrame) -> pd.DataFrame:
    """Per (event, receiver): did it acquire a starter (10+ starts and starts in at least half
    his games the season before the deal; a pre-cutoff fact)."""
    bp = conn.execute(
        "SELECT mlb_id, year_id, SUM(g) g, SUM(gs) gs FROM bwar_pitching "
        "WHERE mlb_id IS NOT NULL GROUP BY 1, 2"
    ).df()
    a = acq.assign(prior=acq["first_season"] - 1).merge(
        bp, left_on=["mlb_player_id", "prior"], right_on=["mlb_id", "year_id"], how="left"
    )
    a["sp"] = (a["gs"].fillna(0) >= 10) & (a["gs"].fillna(0) >= 0.5 * a["g"].fillna(1))
    sp = cast(pd.Series, a.groupby(["trade_event_id", "to_team_bref"])["sp"].any())
    return sp.reset_index(name="acq_starter").rename(
        columns={"trade_event_id": "event_id", "to_team_bref": "receiver"}
    )


@functools.cache
def control_left(conn: Any, pid: int, when: date, first: int) -> float:
    """Seasons of control from ``first`` on by the shared rule; NaN if a rental is not ruled out."""
    ends = trade_validity.control_end(conn, pid, when, signings(conn)).ends
    if min(ends) == first and len(ends) > 1:
        return float("nan")
    return float(min(ends) - first + 1)


@functools.cache
def signings(conn: Any) -> Any:
    """Dated free-agent signings, read once."""
    return control_evidence.load_signings(conn)


def with_control(conn: Any, cur: pd.DataFrame) -> pd.DataFrame:
    """Replace the seasons-played proxy with control on record, for players with MLB history."""
    fit = cur["has_hist"].astype(bool) & cur["to_team_bref"].notna()
    left = [
        control_left(conn, int(p), pd.Timestamp(d).date(), int(f)) if h else float("nan")
        for p, d, f, h in zip(
            cur["mlb_player_id"], cur["date"], cur["first_season"], fit, strict=True
        )
    ]
    return cur.assign(control_left=left, control_open=fit & pd.isna(pd.Series(left, cur.index)))


def pricing_context(
    mod: Any, case: Case, snap: str, legs: pd.DataFrame, descs: dict[int, str], conn: Any
) -> dict[str, Any]:
    """Deals for 2013 through the case season, each priced by a model fit before that Jan 1."""
    y = int(case.deal_date[:4])
    rows: list[dict[str, Any]] = []
    acq: list[pd.DataFrame] = []
    unres: list[pd.DataFrame] = []
    cur_y: Any = None
    model_y: Any = None
    tmap_y: dict[str, float] = {}
    for yy in range(2013, y + 1):
        cur, tmap, model = mod.leg_values(legs, yy)
        if cur.empty:
            continue
        cur = with_control(conn, cur)
        gone = cur[cur["value"].isna() & cur["from_team_bref"].notna()]
        unres.append(
            gone.assign(graded=gone["fv"].notna())
            .groupby(["trade_event_id", "from_team_bref", "graded"])
            .size()
            .unstack("graded", fill_value=0)
            .reindex(columns=[True, False], fill_value=0)
            .rename(columns={True: "n_unres_graded", False: "n_unres_ungraded"})
            .reset_index()
            .rename(columns={"trade_event_id": "event_id", "from_team_bref": "receiver"})
        )
        rows += mod.deals_for_year(cur, yy, f"{yy}-01-01", snap)
        acq.append(
            cur[["trade_event_id", "to_team_bref", "mlb_player_id", "first_season", "control_open"]]
        )
        if yy == y:
            cur_y, model_y, tmap_y = cur, model, tmap
    deals = pd.DataFrame(rows)
    deals = deals.merge(pd.concat(unres), on=["event_id", "receiver"], how="left")
    deals[["n_unres_graded", "n_unres_ungraded"]] = deals[
        ["n_unres_graded", "n_unres_ungraded"]
    ].fillna(0)
    flags = starter_flags(conn, pd.concat(acq).dropna(subset=["to_team_bref", "mlb_player_id"]))
    deals = deals.merge(flags, on=["event_id", "receiver"], how="left")
    deals["acq_starter"] = deals["acq_starter"].fillna(False).astype(bool)
    all_acq = pd.concat(acq)
    open_ = all_acq[all_acq["control_open"]]
    unknown = set(zip(open_["trade_event_id"], open_["to_team_bref"], strict=True))
    is_open = pd.Series(
        [k in unknown for k in zip(deals["event_id"], deals["receiver"], strict=True)], deals.index
    )
    starter = deals["acq_starter"] & (deals["pitcher_share"] >= 0.5)
    before = deals["date"] < pd.Timestamp(case.deal_date)
    summer = deals["date"].dt.month.isin(run.DEADLINE_MONTHS)
    maybe = deals.loc[is_open & starter & before & summer]
    deals = deals[~is_open | (deals["event_id"] == case.event_id)]
    leg = cur_y[
        (cur_y["trade_event_id"] == case.event_id) & (cur_y["mlb_player_id"] == case.player_id)
    ]
    scenarios = ti_forecast.scenario_table(model_y, leg.iloc[[0]]) if len(leg) else None
    p_app = None
    if len(leg):
        p, _, _ = ti_forecast.predict_legs(model_y, leg.iloc[[0]])
        p_app = float(p[0])
    sur = cur_y[
        (cur_y["trade_event_id"] == case.event_id) & (cur_y["from_team_bref"] == case.buyer.bref)
    ]
    ids = [int(i) for i in sur["mlb_player_id"].dropna()]
    names = dict(
        conn.execute(
            "SELECT mlb_player_id, name_first || ' ' || name_last FROM chadwick_register "
            f"WHERE mlb_player_id IN ({','.join(map(str, ids)) or 'NULL'})"
        ).fetchall()
    )
    boards = conn.execute(
        "SELECT MIN(season), MAX(season) FROM fangraphs_board WHERE mlbam_id IS NOT NULL"
    ).fetchone()
    return {
        "deals": deals,
        "desc": descs,
        "maybe": maybe,
        "tier_map": tmap_y,
        "board_seasons": [int(boards[0]), int(boards[1])] if boards and boards[0] else None,
        "surrendered_legs": [
            {
                "player_id": int(r["mlb_player_id"]),
                "name": names.get(int(r["mlb_player_id"])),
                "has_mlb_history": bool(r["has_hist"]),
                "fv": None if pd.isna(r["fv"]) else float(r["fv"]),
                "board_season": int(r["board_season"]),
                "value": None if pd.isna(r["value"]) else float(r["value"]),
                "value_src": r["value_src"],
            }
            for _, r in sur.iterrows()
        ],
        "model_version": mod.MODEL_VERSION,
        "training_cutoff": f"{y}-01-01",
        "scenarios": scenarios,
        "p_appear": p_app,
        "surrendered_text": [
            f"player {int(r['mlb_player_id'])} (value {r['value']:.3f} via {r['value_src']})"
            if pd.notna(r["value"])
            else f"player {int(r['mlb_player_id'])} (value unresolved)"
            for _, r in sur.iterrows()
        ],
    }


def main() -> None:
    keys = sys.argv[1:] or list(CASES)
    mod = load_c_pricing()
    snap = mod.snapshot_id()
    legs = mod.load()
    with db.connect(read_only=True) as conn:
        descs = {
            int(a): b
            for a, b in conn.execute(
                "SELECT trade_event_id, description FROM trade_events"
            ).fetchall()
        }
        for key in keys:
            case = CASES[key]
            season = int(case.deal_date[:4])
            validity = run.validity_block(conn, case)
            sal = {
                int(a): int(b)
                for a, b in conn.execute(
                    "SELECT mlb_player_id, MAX(base_salary) FROM spotrac_player_contracts "
                    "WHERE season = ? AND mlb_player_id IS NOT NULL GROUP BY 1 "
                    "HAVING MAX(base_salary) IS NOT NULL",
                    [season],
                ).fetchall()
            }
            inp = D.load_season(
                conn, season, case.deal_date, (case.player_id, *case.surrendered_ids)
            )
            ctx = pricing_context(mod, case, snap, legs, descs, conn)
            led = run.ledger_block(case, LEDGER, snap)
            st = run.staff_block(conn, case, inp)
            tgt = run.rate_block(inp, case)
            alloc = run.allocation_block(st, tgt)
            rules = run.rules_block(case, st, run.on_40man(conn, case))
            through = rules["rights_projection"]["control_through"]
            fut = run.future_block(case, st, tgt, through)
            price = run.price_block(case, ctx, snap, through - season + 1)
            rec: dict[str, Any] = {
                "record_type": "decision_replay",
                "version": run.REPLAY_VERSION,
                "case": case.key,
                "role": case.role,
                "label": case.label,
                "substitution": case.substitution,
                "snapshot_id": snap,
                "cutoff": f"{case.deal_date} morning",
                "seed": run.SEED,
                "validity": validity,
                "ledger": led,
                "staff": st,
                "target_rate": tgt,
                "rate_fit": inp.fit,
                "workload_fit": inp.wl_fit,
                "allocation": alloc,
                "future": fut,
                "price": price,
                "rules": rules,
                "economics": run.econ_block(case, D.league_calendar(conn, season), sal),
                "season_end_cash_payroll_usd": run.season_end_payroll(conn, case),
                "store_gaps": run.store_gaps(conn, case),
                "contract_notes": list(case.contract_notes),
                "ceiling": run.ceiling_block(
                    case,
                    alloc,
                    fut,
                    price["band"] if price["status"] == "priced" else run.NO_BAND,
                    verdict=rules["transaction"],
                    tier_map=ctx["tier_map"],
                ),
                "switch_point": run.case_switch_point(case, alloc, fut, rules["transaction"]),
                "control_usability": run.control_usability(
                    case,
                    ledger_status=led["status"],
                    innings_mid=alloc["target_scenarios"]["mid"]["innings"][case.player_name],
                ),
                "retrospective": {
                    "status": "subsequent production, never an input",
                    "rows": run.retrospective(conn, case),
                },
            }
            rec = run._j(rec)
            (OUT / f"{case.key}.json").write_text(json.dumps(rec, separators=(",", ":")))
            (OUT / f"{case.key}.md").write_text(page.render(rec))
            print(case.key, "ok", file=sys.stderr)


if __name__ == "__main__":
    main()
