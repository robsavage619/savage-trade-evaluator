"""Service time and years of club control per player-season.

Spotrac stores service time as years.days ("3.127" is 3 years and 127 days; a service
year is 172 days) and carries it for every arbitration row, 98% of veterans and 72% of
pre-arbitration rows (2011-2025). Where it is missing, service time is estimated from
prior MLB seasons in bWAR, weighted by games, and flagged ``estimated``.

A club controls a player until he reaches 6 service years. ``control_years_left`` is
6 minus service time at the start of the season, floored at zero; it ignores
contracts that buy out free-agent years, which ``bref_contract_years`` covers from 2027.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import duckdb
    import pandas as pd

FULL_CONTROL_YEARS = 6.0
DAYS_PER_SERVICE_YEAR = 172

_SQL = f"""
WITH spotrac AS (
    SELECT mlb_player_id, season,
        max(floor(service_time) + round((service_time - floor(service_time)) * 1000)
            / {DAYS_PER_SERVICE_YEAR}) AS service_years
    FROM spotrac_player_contracts
    WHERE mlb_player_id IS NOT NULL AND service_time IS NOT NULL
    GROUP BY 1, 2
),
-- A season counts as min(1, games / 70) for a hitter and min(1, games / 25) for a
-- pitcher. Graded against real service time (<6 years, n=11,376): MAE 0.49 years,
-- bias -0.12, against 0.97 and +0.76 for counting every season as a full year.
seasons AS (
    SELECT mlb_id, year_id,
        max(CASE WHEN role = 'P' THEN least(1, g / 25) ELSE least(1, g / 70) END) AS w
    FROM bwar_player_seasons WHERE mlb_id IS NOT NULL
    GROUP BY 1, 2
),
players AS (
    SELECT DISTINCT mlb_player_id, season FROM spotrac_player_contracts
    WHERE mlb_player_id IS NOT NULL
),
estimated AS (
    SELECT p.mlb_player_id, p.season, coalesce(sum(s.w), 0)::DOUBLE AS service_years
    FROM players p LEFT JOIN seasons s ON s.mlb_id = p.mlb_player_id AND s.year_id < p.season
    GROUP BY 1, 2
)
SELECT e.mlb_player_id, e.season,
    coalesce(s.service_years, e.service_years) AS service_years,
    s.service_years IS NULL AS estimated,
    greatest({FULL_CONTROL_YEARS} - coalesce(s.service_years, e.service_years), 0)
        AS control_years_left
FROM estimated e LEFT JOIN spotrac s USING (mlb_player_id, season)
ORDER BY e.season, e.mlb_player_id
"""


def service_time(conn: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Service years and control years left at the start of each season.

    Args:
        conn: Read-only connection to trades.db.

    Returns:
        One row per (mlb_player_id, season) on a Spotrac payroll page, with
        service_years, estimated (True when filled from bWAR seasons) and
        control_years_left.
    """
    return conn.execute(_SQL).df()
