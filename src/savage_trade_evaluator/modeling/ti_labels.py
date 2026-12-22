"""Dated per-leg labels for trade pricing (run ti-20261216-1, worker C).

Two outcome labels are kept side by side for every acquired player:

* ``rights_war``: bWAR for the receiving club from the first season the player can
  appear for it until the first later exit (traded onward, released, or declared
  free agency by that club), through T+H. This is production during the rights period
  the trade conveyed.
* ``same_club_war``: every bWAR season with the receiving club inside T..T+H. This is the
  existing ``captured_war`` definition, so it also counts a reunion after an exit and a
  re-signing.  ``same_club_war_dedup`` stops counting a window where the same player and
  club have a later deal, so a reunion is not counted by two events.

A label is mature at decision date ``d`` only when every season in its window is over
at ``d`` (:func:`season_complete`). Trades from ``TRADE_SEAL_FROM`` on are the lab's
unseen confirmation data (docs/EXPERIMENT_PROTOCOL.md): their outcomes are never read
here, their labels are empty and they are never mature.
"""

# pyright: reportAttributeAccessIssue=false, reportCallIssue=false, reportArgumentType=false

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from savage_trade_evaluator.modeling.bench import TRADE_SEAL_FROM

if TYPE_CHECKING:
    import duckdb

HORIZON = 5
FIRST_SEASON = 2010

_LEGS_SQL = """
SELECT t.trade_event_id, t.leg_index, t.date, t.trade_season, t.mlb_player_id,
       COALESCE(t.from_org_id, t.from_team_id) AS from_team_id, t.from_team_bref,
       COALESCE(t.to_org_id, t.to_team_id) AS to_team_id, t.to_team_bref,
       t.description
FROM trade_player_unified t
WHERE t.mlb_player_id IS NOT NULL AND t.trade_season >= ?
"""


def season_complete(season: int, as_of: date) -> bool:
    """True when ``season`` was over (and its bWAR final) on ``as_of``.

    Args:
        season: Baseball season year.
        as_of: Decision date.

    Returns:
        True for seasons before ``as_of``'s year, and for the same year from November 1.
    """
    return season < as_of.year or (season == as_of.year and as_of.month >= 11)


def mature_through(as_of: date) -> int:
    """Latest season whose full-season bWAR was final on ``as_of``."""
    return as_of.year if as_of.month >= 11 else as_of.year - 1


def build_legs(conn: duckdb.DuckDBPyConnection, start_season: int = FIRST_SEASON) -> pd.DataFrame:
    """One row per player leg with dated, trade-day-knowable fields and rights exit.

    Adds ``first_season``, ``intermediate`` (the player moved onward inside the same
    event), ``has_ptbnl`` (the event names a player to be named later), and
    ``exit_date`` (first later move away from the receiving club, from transactions).

    Args:
        conn: Open DuckDB connection (read-only is fine).
        start_season: First trade season to include.

    Returns:
        DataFrame, one row per (trade_event_id, leg_index).
    """
    legs = conn.execute(_LEGS_SQL, [start_season]).df()
    legs["date"] = pd.to_datetime(legs["date"])
    legs["first_season"] = legs["trade_season"] + (legs["date"].dt.month >= 11).astype(int)
    legs["has_ptbnl"] = legs["description"].str.contains("to be named", case=False, na=False)
    onward = legs[["trade_event_id", "mlb_player_id", "from_team_id"]].rename(
        columns={"from_team_id": "to_team_id"}
    )
    onward["intermediate"] = True
    legs = legs.merge(
        onward.drop_duplicates(), on=["trade_event_id", "mlb_player_id", "to_team_id"], how="left"
    )
    legs["intermediate"] = legs["intermediate"].fillna(False).astype(bool)

    conn.register(
        "ti_legs", legs[["trade_event_id", "leg_index", "mlb_player_id", "to_team_id", "date"]]
    )
    try:
        ex = conn.execute(
            """
            SELECT l.trade_event_id, l.leg_index, MIN(x.date) AS exit_date
            FROM ti_legs l
            JOIN transactions x
              ON x.player_id = l.mlb_player_id
            LEFT JOIN affiliate_parents fp
              ON fp.season = x.season AND fp.team_id = x.from_team_id
            LEFT JOIN affiliate_parents tp
              ON tp.season = x.season AND tp.team_id = x.to_team_id
            WHERE ((x.type_code IN ('TR', 'CLW')
                    AND COALESCE(fp.parent_id, x.from_team_id) = l.to_team_id)
               OR (x.type_code IN ('REL', 'DFA')
                    AND COALESCE(tp.parent_id, x.to_team_id) = l.to_team_id))
             AND x.transaction_id <> l.trade_event_id
             AND x.date >= l.date
            GROUP BY 1, 2
            """
        ).df()
    finally:
        conn.unregister("ti_legs")
    ex["exit_date"] = pd.to_datetime(ex["exit_date"])
    return legs.merge(ex, on=["trade_event_id", "leg_index"], how="left")


def add_labels(
    legs: pd.DataFrame, conn: duckdb.DuckDBPyConnection, horizon: int = HORIZON
) -> pd.DataFrame:
    """Attach realized labels per leg for horizons 0..``horizon``.

    Columns added: ``same_club_war_h``, ``same_club_war_dedup_h``, ``rights_war_h``,
    ``rights_games_h``, and ``rights_appeared_h`` (any game for the club in the rights
    period) for every h in 0..horizon, where h counts seasons after the first season.

    Args:
        legs: Output of :func:`build_legs`.
        conn: Open DuckDB connection.
        horizon: Largest h.

    Returns:
        ``legs`` plus label columns. Labels use whatever bWAR exists; the caller applies
        :func:`mature_through` before scoring. Sealed trades get empty labels.
    """
    legs = legs.copy()
    legs["exit_year"] = legs["exit_date"].dt.year.fillna(9999).astype(int)
    # Next deal moving the same player to the same club (reunion): window stops before it.
    key = legs.sort_values(["mlb_player_id", "to_team_bref", "date", "trade_event_id"])
    nxt = key.groupby(["mlb_player_id", "to_team_bref"])["first_season"].shift(-1)
    legs["next_same_club_first_season"] = nxt.reindex(legs.index).fillna(9999).astype(int)
    conn.register(
        "ti_labels_in",
        legs[
            [
                "trade_event_id",
                "leg_index",
                "mlb_player_id",
                "to_team_bref",
                "trade_season",
                "first_season",
                "exit_year",
                "next_same_club_first_season",
            ]
        ],
    )
    try:
        rows = conn.execute(
            f"""
            SELECT l.trade_event_id, l.leg_index, b.year_id,
                   SUM(b.war) AS war, SUM(b.g) AS g,
                   MAX(CASE WHEN b.year_id >= l.first_season AND b.year_id <= l.exit_year
                            THEN 1 ELSE 0 END) AS in_rights,
                   MAX(CASE WHEN b.year_id < l.next_same_club_first_season THEN 1 ELSE 0 END)
                       AS in_dedup
            FROM ti_labels_in l
            JOIN bwar_player_seasons b
              ON b.mlb_id = l.mlb_player_id
             AND b.year_id BETWEEN l.trade_season AND l.trade_season + {int(horizon)}
             AND b.team_id = l.to_team_bref
            WHERE l.trade_season < {TRADE_SEAL_FROM}
            GROUP BY 1, 2, 3
            """
        ).df()
    finally:
        conn.unregister("ti_labels_in")
    base = legs.set_index(["trade_event_id", "leg_index"])
    rows = rows.join(base[["trade_season", "first_season"]], on=["trade_event_id", "leg_index"])
    rows["h"] = rows["year_id"] - rows["first_season"]
    rows["war"] = rows["war"].fillna(0.0)
    rows["g"] = rows["g"].fillna(0)
    out = legs.set_index(["trade_event_id", "leg_index"])
    for h in range(horizon + 1):
        win = rows[rows["h"] <= h]
        # existing label: T..T+h by trade_season, no exit logic
        same = rows[rows["year_id"] <= rows["trade_season"] + h]
        out[f"same_club_war_{h}"] = same.groupby(["trade_event_id", "leg_index"])["war"].sum()
        sd = same[same["in_dedup"] == 1]
        out[f"same_club_war_dedup_{h}"] = sd.groupby(["trade_event_id", "leg_index"])["war"].sum()
        rt = win[(win["in_rights"] == 1) & (win["h"] >= 0)]
        g = rt.groupby(["trade_event_id", "leg_index"])
        out[f"rights_war_{h}"] = g["war"].sum()
        out[f"rights_games_{h}"] = g["g"].sum()
    war_cols = [c for c in out.columns if c.startswith(("same_club", "rights_war"))]
    out[war_cols] = out[war_cols].fillna(0.0)
    gcols = [c for c in out.columns if c.startswith("rights_games")]
    out[gcols] = out[gcols].fillna(0.0)
    for h in range(horizon + 1):
        out[f"rights_appeared_{h}"] = (out[f"rights_games_{h}"] > 0).astype(int)
    labels = [c for c in out.columns if c.startswith(("same_club_war", "rights_"))]
    out[labels] = out[labels].where(out["trade_season"] < TRADE_SEAL_FROM)
    return out.reset_index()


def side_table(legs: pd.DataFrame, h: int) -> pd.DataFrame:
    """Aggregate legs to one row per (event, receiving club) for horizon ``h``.

    Args:
        legs: Output of :func:`add_labels`.
        h: Horizon, seasons after the first season.

    Returns:
        DataFrame keyed on ``trade_event_id, receiver_bref`` with summed labels.
    """
    cols = [
        f"same_club_war_{h}",
        f"same_club_war_dedup_{h}",
        f"rights_war_{h}",
        f"rights_games_{h}",
        f"rights_appeared_{h}",
    ]
    d = legs[legs["to_team_bref"].notna() & ~legs["intermediate"]]
    g = d.groupby(["trade_event_id", "to_team_bref"], as_index=False)
    out = g[cols].sum()
    out = out.rename(columns={"to_team_bref": "receiver_bref"})
    out["any_appeared"] = (out[f"rights_games_{h}"] > 0).astype(int)
    meta = g.agg(
        trade_season=("trade_season", "min"),
        date=("date", "min"),
        has_ptbnl=("has_ptbnl", "max"),
        n_legs=("mlb_player_id", "size"),
    )
    meta = meta.rename(columns={"to_team_bref": "receiver_bref"})
    return out.merge(meta, on=["trade_event_id", "receiver_bref"])


def is_mature(first_season: pd.Series | np.ndarray, h: int, as_of: date) -> np.ndarray:
    """Mask of unsealed legs whose window (through first_season + h) is final at ``as_of``."""
    first = np.asarray(first_season)
    return (first + h <= mature_through(as_of)) & (first < TRADE_SEAL_FROM)
