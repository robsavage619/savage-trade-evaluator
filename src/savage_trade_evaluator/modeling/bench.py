"""Org-change benches: one row per player per season, mover or not.

The lab's second instrument (docs/decision-drafts/2026-11-lab-plan.md, Phase 3).
Population: every player with MLB time in season Y-1. Status comes from the
transaction log in a window, never from whether he played in Y, so a mover who never
reaches the majors again stays in with 0 WAR:

- off-season bench: moves between October 1 of Y-1 and April 1 of Y, measured from
  the club he ended Y-1 with
- mid-season bench: moves between April 1 and October 1 of Y-1, measured from the
  club he started Y-1 with (deadline trades, in-season claims, releases that sign
  elsewhere)

- mover:   last trade, waiver claim or signing in the window went to another club
- left:    released, elected free agency or retired, and signed nowhere in the window
- stayer:  everyone else

The outcome is season-Y bWAR (0 if none). Each row carries the calibrated Marcel
projection, so movers and stayers are scored by the same yardstick and its bias
cancels in a matched comparison. Outcome seasons from 2026 on are sealed (scoring
contract) and refused, and so is any season inside the T..T+5 window of a trade
from 2022 on, which belongs to the sealed trade cohorts.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from savage_trade_evaluator.modeling.marcel import (
    CALIBRATED_INTERCEPT,
    CALIBRATED_LAGS,
    CALIBRATED_OVER_30,
    CALIBRATED_UNDER_27,
)

if TYPE_CHECKING:
    import duckdb
    import pandas as pd

FIRST_SEASON = 2011
SEALED_FROM = 2026
# Rob, 2026-11-29: the trade-cohort seal also keeps those players out of the benches.
TRADE_SEAL_FROM = 2022
SHORT_SEASON_SCALE = {2020: 162 / 60}

_SQL = """
WITH w AS (
    SELECT mlb_id, year_id, SUM(war) AS war
    FROM bwar_player_seasons WHERE mlb_id IS NOT NULL
    GROUP BY 1, 2
),
-- Club at the start and end of a season: first and last stint. bWAR codes the A's as
-- ATH from 2025.
club AS (
    SELECT mlb_id, year_id,
        arg_min(CASE WHEN team_id = 'ATH' THEN 'OAK' ELSE team_id END, stint_id) AS first_club,
        arg_max(CASE WHEN team_id = 'ATH' THEN 'OAK' ELSE team_id END, stint_id) AS last_club,
        bool_or(role = 'P') AS is_pitcher
    FROM bwar_player_seasons WHERE mlb_id IS NOT NULL
    GROUP BY 1, 2
),
pop AS (
    SELECT c.mlb_id, c.year_id + 1 AS season, c.is_pitcher,
        CASE WHEN $from_first_club THEN c.first_club ELSE c.last_club END AS prior_club,
        make_date(c.year_id + $start_year_offset, $start_month, 1) AS win_start,
        make_date(c.year_id + $end_year_offset, $end_month, 1) AS win_end
    FROM club c WHERE c.year_id + 1 BETWEEN $first AND $last
),
-- Affiliate -> parent club per year, read off option assignments (an MLB club
-- optioning players to that affiliate). One parent per affiliate-year in 2010-2025.
affiliate AS (
    SELECT o.to_team_id AS affiliate_id, o.yr, arg_max(p.bref_code, o.n) AS parent
    FROM (
        SELECT to_team_id, from_team_id, year(date) AS yr, count(*) AS n
        FROM transactions WHERE type_code = 'OPT' AND to_team_id IS NOT NULL
        GROUP BY ALL
    ) o JOIN teams p ON p.mlb_team_id = o.from_team_id
    GROUP BY 1, 2
),
-- Destination club: the MLB club id, else the parent of the affiliate it names (for
-- the season the deal is for), else the club named at the start of the description.
-- Winter-league and Mexican League moves resolve to nothing and are ignored.
moves AS (
    SELECT t.player_id AS mlb_id, t.date, t.transaction_id, t.leg_index, t.type_code,
        coalesce(tm.bref_code, a1.parent, a0.parent, tn.bref_code) AS dest
    FROM transactions t
    LEFT JOIN teams tm ON tm.mlb_team_id = t.to_team_id
    LEFT JOIN affiliate a1 ON a1.affiliate_id = t.to_team_id
        AND a1.yr = year(t.date) + (month(t.date) >= 10)::INT
    LEFT JOIN affiliate a0 ON a0.affiliate_id = t.to_team_id AND a0.yr = year(t.date)
    LEFT JOIN teams tn ON tm.mlb_team_id IS NULL AND starts_with(t.description, tn.name)
    WHERE t.type_code IN ('TR', 'CLW', 'SFA', 'SGN')
),
last_move AS (
    SELECT p.mlb_id, p.season,
        arg_max(m.dest, (m.date, m.transaction_id, m.leg_index)) AS dest,
        arg_max(m.type_code, (m.date, m.transaction_id, m.leg_index)) AS move_type
    FROM pop p JOIN moves m ON m.mlb_id = p.mlb_id
        AND m.date >= p.win_start AND m.date < p.win_end
        AND m.dest IS NOT NULL
    GROUP BY 1, 2
),
-- Trade sides from TRADE_SEAL_FROM on are the trade instrument's confirmation data
-- (T..T+5). Any bench season of a player inside such a window is sealed too.
sealed_trade AS (
    SELECT DISTINCT mlb_player_id AS mlb_id, trade_season
    FROM trade_player_unified
    WHERE mlb_player_id IS NOT NULL AND trade_season >= $trade_seal_from
),
departed AS (
    SELECT DISTINCT p.mlb_id, p.season
    FROM pop p JOIN transactions t ON t.player_id = p.mlb_id
        AND t.date >= p.win_start AND t.date < p.win_end
        AND t.type_code IN ('REL', 'DFA', 'RET')
)
SELECT p.mlb_id, p.season, p.prior_club, p.is_pitcher,
    p.season - cr.birth_year AS age,
    CASE
        WHEN lm.dest IS NOT NULL AND lm.dest <> p.prior_club THEN 'mover'
        WHEN lm.dest IS NULL AND d.mlb_id IS NOT NULL THEN 'left'
        ELSE 'stayer'
    END AS status,
    CASE WHEN lm.dest <> p.prior_club THEN lm.dest END AS new_club,
    CASE WHEN lm.dest <> p.prior_club THEN lm.move_type END AS move_type,
    coalesce(w0.war, 0) AS war,
    w1.war AS war_t1, w2.war AS war_t2, w3.war AS war_t3
FROM pop p
JOIN chadwick_register cr ON cr.mlb_player_id = p.mlb_id AND cr.birth_year IS NOT NULL
LEFT JOIN last_move lm USING (mlb_id, season)
LEFT JOIN departed d USING (mlb_id, season)
LEFT JOIN w w0 ON w0.mlb_id = p.mlb_id AND w0.year_id = p.season
LEFT JOIN w w1 ON w1.mlb_id = p.mlb_id AND w1.year_id = p.season - 1
LEFT JOIN w w2 ON w2.mlb_id = p.mlb_id AND w2.year_id = p.season - 2
LEFT JOIN w w3 ON w3.mlb_id = p.mlb_id AND w3.year_id = p.season - 3
WHERE NOT EXISTS (
    SELECT 1 FROM sealed_trade s
    WHERE s.mlb_id = p.mlb_id AND p.season BETWEEN s.trade_season AND s.trade_season + 5
)
ORDER BY p.season, p.mlb_id
"""


# Window relative to Y-1 (years added, month) and which club in Y-1 counts as prior.
_OFFSEASON = {"start_year_offset": 0, "start_month": 10, "end_year_offset": 1, "end_month": 4}
_MIDSEASON = {"start_year_offset": 0, "start_month": 4, "end_year_offset": 0, "end_month": 10}


def build_offseason_bench(
    conn: duckdb.DuckDBPyConnection, first: int = FIRST_SEASON, last: int = SEALED_FROM - 1
) -> pd.DataFrame:
    """Off-season movers (October to April) against the club they ended Y-1 with.

    Args:
        conn: Read-only connection to trades.db.
        first: First outcome season.
        last: Last outcome season; must be before ``SEALED_FROM``.

    Returns:
        One row per (mlb_id, season) with status, new_club, move_type, war, the three
        prior seasons, projection and residual (war minus projection).

    Raises:
        ValueError: If ``last`` reaches into the sealed seasons.
    """
    return _build(conn, first, last, _OFFSEASON, from_first_club=False)


def build_midseason_bench(
    conn: duckdb.DuckDBPyConnection, first: int = FIRST_SEASON, last: int = SEALED_FROM - 1
) -> pd.DataFrame:
    """Mid-season movers (April to October of Y-1) against the club they started it with.

    Same columns and rules as ``build_offseason_bench``; the outcome is still season Y.

    Raises:
        ValueError: If ``last`` reaches into the sealed seasons.
    """
    return _build(conn, first, last, _MIDSEASON, from_first_club=True)


def _build(
    conn: duckdb.DuckDBPyConnection,
    first: int,
    last: int,
    window: dict[str, int],
    *,
    from_first_club: bool,
) -> pd.DataFrame:
    if last >= SEALED_FROM:
        raise ValueError(f"seasons from {SEALED_FROM} are sealed; last={last}")
    params = {
        "first": first,
        "last": last,
        "from_first_club": from_first_club,
        "trade_seal_from": TRADE_SEAL_FROM,
        **window,
    }
    df = conn.execute(_SQL, params).df()
    lags = []
    for k, col in enumerate(("war_t1", "war_t2", "war_t3"), start=1):
        scale = (df["season"] - k).map(SHORT_SEASON_SCALE).fillna(1.0)
        lags.append(df[col].fillna(0.0).to_numpy(float) * scale.to_numpy(float))
    age = df["age"].to_numpy(float)
    df["projection"] = (
        sum(c * lag for c, lag in zip(CALIBRATED_LAGS, lags, strict=True))
        + CALIBRATED_UNDER_27 * np.clip(27 - age, 0, None)
        + CALIBRATED_OVER_30 * np.clip(age - 30, 0, None)
        + CALIBRATED_INTERCEPT
    )
    df["residual"] = df["war"] - df["projection"]
    return df
