"""V2 outcome variables.

Four outcome metrics per ``docs/V2_DESIGN.md`` — keyed on
(trade_event_id, receiver_bref) so they align with the feature matrix:

- ``xwoba_delta``: mean Δ xwOBA of acquired hitters with Statcast data
- ``kpct_delta``:  mean Δ K-percentile-rank of acquired pitchers
- ``war_delta``:   mean per-trade Δ WAR across acquired players (3yr cumul)
- ``dollar_surplus``: rate-based WAR x $/WAR - cap-hit obligations

Each is its own model fit per D-27 (feature importance is outcome-specific).
"""

# pyright: reportAttributeAccessIssue=false, reportCallIssue=false, reportArgumentType=false

from __future__ import annotations

from typing import cast

import pandas as pd

from savage_trade_evaluator.modeling.bench import TRADE_SEAL_FROM
from savage_trade_evaluator.storage import db

LAST_OPEN_SEASON = TRADE_SEAL_FROM - 1


def refuse_sealed(end_season: int) -> None:
    """Stop a fit or a test that asks for outcomes of sealed trades, naming the seasons.

    Dropping them instead would let a one-season score be read as a four-season one
    (docs/EXPERIMENT_PROTOCOL.md).

    Raises:
        ValueError: If ``end_season`` reaches a sealed trade season.
    """
    if end_season > LAST_OPEN_SEASON:
        sealed = ", ".join(str(y) for y in range(TRADE_SEAL_FROM, end_season + 1))
        raise ValueError(
            f"trade outcomes for {sealed} are sealed; the last season open to a fit or test is"
            f" {LAST_OPEN_SEASON}"
        )


# Hand-curated league $/WAR per season. Fallback only — preferred path is
# the empirical curve from compute_empirical_dollar_per_war() below, which
# is derived from Spotrac veteran-cohort cap_hit / cohort bWAR.
LEAGUE_DOLLAR_PER_WAR: dict[int, float] = {
    2010: 4_500_000,
    2011: 5_000_000,
    2012: 5_500_000,
    2013: 6_000_000,
    2014: 6_500_000,
    2015: 7_500_000,
    2016: 8_000_000,
    2017: 8_500_000,
    2018: 9_000_000,
    2019: 9_000_000,
    2020: 8_000_000,
    2021: 8_500_000,
    2022: 9_000_000,
    2023: 9_500_000,
    2024: 10_000_000,
}


_DOLLAR_PER_WAR_CACHE: dict[int, float] | None = None


def compute_empirical_dollar_per_war() -> dict[int, float]:
    """Derive $/WAR per season empirically from Spotrac veteran contracts.

    Veterans (status='Veteran') are post-arbitration / open-market players,
    the cleanest proxy for FA-market pricing within the data we have. For
    each season: cohort cap_hit summed / cohort positive-WAR summed.

    Falls back to ``LEAGUE_DOLLAR_PER_WAR`` for any season the query
    cannot compute (notably 2010 — Spotrac coverage starts 2011).

    Result is cached at module level; call ``reset_dollar_per_war_cache()``
    to force recompute (used by tests / ablations).
    """
    global _DOLLAR_PER_WAR_CACHE
    if _DOLLAR_PER_WAR_CACHE is not None:
        return _DOLLAR_PER_WAR_CACHE

    with db.connect(read_only=True) as conn:
        rows = conn.execute(
            """
            WITH vet AS (
                SELECT season, mlb_player_id, cap_hit
                FROM spotrac_player_contracts
                WHERE status = 'Veteran' AND cap_hit IS NOT NULL
            ),
            war AS (
                SELECT year_id AS season,
                       mlb_id AS mlb_player_id,
                       GREATEST(SUM(COALESCE(war, 0)), 0.0) AS pos_war
                FROM bwar_player_seasons
                GROUP BY year_id, mlb_id
            )
            SELECT v.season,
                   SUM(v.cap_hit) AS total_cap,
                   SUM(w.pos_war) AS total_war
            FROM vet v
            LEFT JOIN war w
                ON w.season = v.season AND w.mlb_player_id = v.mlb_player_id
            GROUP BY v.season
            HAVING SUM(w.pos_war) > 50
            ORDER BY v.season
            """
        ).fetchall()

    empirical = {int(s): float(cap) / float(war) for s, cap, war in rows}
    # Fill any missing season from the hand-curated fallback.
    out = {**LEAGUE_DOLLAR_PER_WAR, **empirical}
    _DOLLAR_PER_WAR_CACHE = out
    return out


def reset_dollar_per_war_cache() -> None:
    """Clear the module-level cache (for tests / ablations)."""
    global _DOLLAR_PER_WAR_CACHE
    _DOLLAR_PER_WAR_CACHE = None


def build_outcomes_windowed(
    start_season: int = 1990,
    end_season: int = LAST_OPEN_SEASON,
    war_window_start: int = 1,
    war_window_end: int = 3,
) -> pd.DataFrame:
    """Parameterised outcome builder for Q-02/Q-07 window experiments.

    Args:
        war_window_start: First T+N year to include (1=default, 2=skip transition year).
        war_window_end:   Last T+N year to include (3=default, 5=longer window).

    Returns the same schema as ``build_outcomes`` but with ``war_delta`` computed
    from the requested window instead of the fixed T+1..T+3. ``war_delta_playing_time`` is the
    part of it a replacement player would have earned in the same playing time: a club that gave
    a player the job adds to it without his playing any better. The rest is how well he played.

    Args:
        start_season: First trade season to include.
        end_season: Last trade season to include.
        war_window_start: First T+N year to include (1=default, 2=skip transition year).
        war_window_end: Last T+N year to include (3=default, 5=longer window).

    Raises:
        ValueError: If ``end_season`` reaches a sealed trade season, or the window passes T+5.
    """
    refuse_sealed(end_season)
    if war_window_end > 5:
        msg = "war_window_end > 5 not supported (view only has T+5)"
        raise ValueError(msg)
    dollar_per_war = compute_empirical_dollar_per_war()
    values_clause = ", ".join(f"({y}, {v})" for y, v in dollar_per_war.items())
    war_cols_recv = " + ".join(
        f"COALESCE(w.war_t_plus_{i}, 0)" for i in range(war_window_start, war_window_end + 1)
    )
    rep_cols_recv = war_cols_recv.replace("w.war_t_plus", "w.war_rep_t_plus")
    with db.connect(read_only=True) as conn:
        df = conn.execute(
            f"""
            WITH r_recv AS (
                SELECT * FROM (VALUES {values_clause}) AS t(season, dollar_per_war)
            ),
            war_per_trade AS (
                SELECT
                    t.trade_event_id,
                    t.to_team_bref AS receiver_bref,
                    SUM({war_cols_recv}) / NULLIF(COUNT(DISTINCT t.leg_index), 0)
                        AS war_delta,
                    SUM({rep_cols_recv}) / NULLIF(COUNT(DISTINCT t.leg_index), 0)
                        AS war_delta_playing_time,
                    SUM({war_cols_recv}) AS war_received_total,
                    t.trade_season
                FROM trade_player_unified t
                LEFT JOIN trade_player_war_window w
                    ON w.trade_event_id = t.trade_event_id
                    AND w.leg_index = t.leg_index
                WHERE t.to_team_bref IS NOT NULL
                    AND t.trade_season BETWEEN {start_season} AND {end_season}
                GROUP BY t.trade_event_id, t.to_team_bref, t.trade_season
            )
            SELECT
                wpt.trade_event_id,
                wpt.receiver_bref,
                wpt.trade_season,
                wpt.war_delta,
                wpt.war_delta_playing_time,
                wpt.war_received_total * COALESCE(r_recv.dollar_per_war, 8000000)
                    AS war_value_received_dollars,
                COALESCE(r_recv.dollar_per_war, 8000000) AS dollar_per_war_season
            FROM war_per_trade wpt
            LEFT JOIN r_recv ON r_recv.season = wpt.trade_season
            """
        ).df()
    with db.connect(read_only=True) as conn:
        cap = conn.execute(
            """
            SELECT tpu.trade_event_id, tpu.to_team_bref AS receiver_bref,
                   SUM(spc.cap_hit) AS total_cap_acquired
            FROM trade_player_unified tpu
            LEFT JOIN spotrac_player_contracts spc
                ON spc.mlb_player_id = tpu.mlb_player_id
                AND spc.season = tpu.trade_season
            WHERE tpu.to_team_bref IS NOT NULL
            GROUP BY tpu.trade_event_id, tpu.to_team_bref
            """
        ).df()
    df = df.merge(cap, on=["trade_event_id", "receiver_bref"], how="left")
    df["dollar_surplus"] = df["war_value_received_dollars"].fillna(0.0) - df[
        "total_cap_acquired"
    ].fillna(0.0)
    # surplus_wins = dollar_surplus expressed in WAR units.
    # Dividing by the season's market $/WAR converts "dollars above cost" into
    # "wins above what was paid for" — pre-arb cap hits near zero yield surplus_wins
    # close to war_received_total, correctly scoring cheap cost-controlled players.
    df["surplus_wins"] = df["dollar_surplus"] / df["dollar_per_war_season"]
    return cast(
        "pd.DataFrame",
        df[
            [
                "trade_event_id",
                "receiver_bref",
                "trade_season",
                "war_delta",
                "war_delta_playing_time",
                "dollar_surplus",
                "surplus_wins",
            ]
        ],
    )


def build_captured_war(
    start_season: int = 1990, end_season: int = LAST_OPEN_SEASON, last_year: int = 5
) -> pd.DataFrame:
    """WAR the acquired players earned for the receiving club, T through T+last_year.

    Summed per trade side, not averaged per leg. Unlike ``war_delta`` this counts
    only stints with the club that made the trade, and includes the trade season.

    Args:
        start_season: First trade season to include.
        end_season: Last trade season to include.
        last_year: Last T+N season to include.

    Returns:
        DataFrame keyed on (trade_event_id, receiver_bref, trade_season) with
        ``captured_war``; sides whose players never appeared for the club get 0.

    Raises:
        ValueError: If ``end_season`` reaches a sealed trade season.
    """
    refuse_sealed(end_season)
    with db.connect(read_only=True) as conn:
        df = conn.execute(
            f"""
            SELECT
                t.trade_event_id,
                t.to_team_bref AS receiver_bref,
                t.trade_season,
                COALESCE(SUM(b.war), 0)::DOUBLE AS captured_war
            FROM trade_player_unified t
            LEFT JOIN bwar_player_seasons b
                ON b.mlb_id = t.mlb_player_id
                AND b.year_id BETWEEN t.trade_season AND t.trade_season + {int(last_year)}
                AND b.team_id = t.to_team_bref
            WHERE t.to_team_bref IS NOT NULL
                AND t.trade_season BETWEEN {int(start_season)} AND {int(end_season)}
            GROUP BY t.trade_event_id, t.to_team_bref, t.trade_season
            """
        ).df()
    return cast("pd.DataFrame", df)


def build_outcomes(start_season: int = 1990, end_season: int = LAST_OPEN_SEASON) -> pd.DataFrame:
    """Build the four-outcome target matrix.

    Returns a DataFrame keyed on (trade_event_id, receiver_bref) with columns:
    xwoba_delta, kpct_delta, war_delta, dollar_surplus.

    Raises:
        ValueError: If ``end_season`` reaches a sealed trade season.
    """
    refuse_sealed(end_season)
    dollar_per_war = compute_empirical_dollar_per_war()
    values_clause = ", ".join(f"({y}, {v})" for y, v in dollar_per_war.items())

    with db.connect(read_only=True) as conn:
        df = conn.execute(
            f"""
            WITH r_recv AS (
                SELECT * FROM (VALUES {values_clause})
                AS t(season, dollar_per_war)
            ),
            base AS (
                SELECT trade_event_id, receiver_bref, trade_season,
                       surplus AS war_surplus,
                       war_received,
                       war_given_up
                FROM trade_with_context
                WHERE trade_season BETWEEN {start_season} AND {end_season}
            ),
            xwoba AS (
                SELECT trade_event_id, receiver_bref, xwoba_delta_mean AS xwoba_delta
                FROM trade_xwoba_outcome
            ),
            kpct AS (
                SELECT trade_event_id, receiver_bref, kpct_delta_mean AS kpct_delta
                FROM trade_kpct_outcome
            )
            SELECT b.trade_event_id, b.receiver_bref, b.trade_season,
                   x.xwoba_delta,
                   k.kpct_delta,
                   b.war_surplus AS war_delta,
                   -- Dollar surplus: receiver-side WAR x $/WAR - cap obligation
                   (b.war_received * COALESCE(r_recv.dollar_per_war, 8000000))
                       AS war_value_received_dollars,
                   (b.war_given_up * COALESCE(r_recv.dollar_per_war, 8000000))
                       AS war_value_given_up_dollars,
                   COALESCE(r_recv.dollar_per_war, 8000000) AS dollar_per_war_season
            FROM base b
            LEFT JOIN xwoba x
                ON x.trade_event_id = b.trade_event_id
                AND x.receiver_bref = b.receiver_bref
            LEFT JOIN kpct k
                ON k.trade_event_id = b.trade_event_id
                AND k.receiver_bref = b.receiver_bref
            LEFT JOIN r_recv
                ON r_recv.season = b.trade_season
            """
        ).df()

    # Pull cap-hit obligations from Spotrac contracts for each (trade_event, receiver).
    # The receiver took on the cap_hit of players acquired; subtract it from the
    # WAR-value-received to get a real dollar surplus.
    with db.connect(read_only=True) as conn:
        cap = conn.execute(
            """
            SELECT tpu.trade_event_id, tpu.to_team_bref AS receiver_bref,
                   SUM(spc.cap_hit) AS total_cap_acquired
            FROM trade_player_unified tpu
            LEFT JOIN spotrac_player_contracts spc
                ON spc.mlb_player_id = tpu.mlb_player_id
                AND spc.season = tpu.trade_season
            WHERE tpu.to_team_bref IS NOT NULL
            GROUP BY tpu.trade_event_id, tpu.to_team_bref
            """
        ).df()
    df = df.merge(cap, on=["trade_event_id", "receiver_bref"], how="left")

    # Compute the final dollar surplus column. Skip the given-up side for V2.0
    # simplicity — that's an "other team's value out" calc that requires the
    # opposite-direction lookup; can layer in for V2.1.
    df["dollar_surplus"] = df["war_value_received_dollars"].fillna(0.0) - df[
        "total_cap_acquired"
    ].fillna(0.0)
    df["surplus_wins"] = df["dollar_surplus"] / df["dollar_per_war_season"]

    return cast(
        "pd.DataFrame",
        df[
            [
                "trade_event_id",
                "receiver_bref",
                "trade_season",
                "xwoba_delta",
                "kpct_delta",
                "war_delta",
                "dollar_surplus",
                "surplus_wins",
            ]
        ],
    )


def build_outcomes_fg(start_season: int = 2010, end_season: int = LAST_OPEN_SEASON) -> pd.DataFrame:
    """FanGraphs-based outcome metrics for the metric-agnostic validation.

    Returns DataFrame keyed on (trade_event_id, receiver_bref) with:
    wrc_delta, fip_delta, xfip_delta, siera_delta.
    FG era: 2010+. NULL for pre-2010 trades or players without FG coverage.

    Raises:
        ValueError: If ``end_season`` reaches a sealed trade season.
    """
    refuse_sealed(end_season)
    with db.connect(read_only=True) as conn:
        df = conn.execute(
            f"""
            SELECT
                twc.trade_event_id,
                twc.receiver_bref,
                twc.trade_season,
                wrc.wrc_delta_mean AS wrc_delta,
                fip.fip_delta_mean AS fip_delta,
                xfip.xfip_delta_mean AS xfip_delta,
                siera.siera_delta_mean AS siera_delta
            FROM trade_with_context twc
            LEFT JOIN trade_fg_wrc_outcome wrc
                ON wrc.trade_event_id = twc.trade_event_id
                AND wrc.receiver_bref = twc.receiver_bref
            LEFT JOIN trade_fg_fip_outcome fip
                ON fip.trade_event_id = twc.trade_event_id
                AND fip.receiver_bref = twc.receiver_bref
            LEFT JOIN trade_fg_xfip_outcome xfip
                ON xfip.trade_event_id = twc.trade_event_id
                AND xfip.receiver_bref = twc.receiver_bref
            LEFT JOIN trade_fg_siera_outcome siera
                ON siera.trade_event_id = twc.trade_event_id
                AND siera.receiver_bref = twc.receiver_bref
            WHERE twc.trade_season BETWEEN {start_season} AND {end_season}
            """
        ).df()
    return cast(
        "pd.DataFrame",
        df[
            [
                "trade_event_id",
                "receiver_bref",
                "trade_season",
                "wrc_delta",
                "fip_delta",
                "xfip_delta",
                "siera_delta",
            ]
        ],
    )
