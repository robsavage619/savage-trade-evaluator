"""V2 feature pipeline.

Assembles the three-bucket feature matrix per ``docs/V2_DESIGN.md``:

1. Acquired-player features (within-trade variation per D-24)
2. Receiver-team context (per team-season)
3. Origin-side features (per origin team-season; derivative)

Returns a single DataFrame keyed on (trade_event_id, receiver_bref) ready
to feed into the multilevel fit.
"""

# pyright: reportAttributeAccessIssue=false, reportCallIssue=false, reportArgumentType=false

from __future__ import annotations

import pandas as pd

from savage_trade_evaluator.modeling.v2.regimes import attach_regime_id
from savage_trade_evaluator.storage import db

# V2 feature columns, three buckets. All from existing views.
ACQUIRED_PLAYER_FEATURES: tuple[str, ...] = (
    "receiver_acquired_player_quality",
    "receiver_acquired_player_avg_war_trajectory",
    "receiver_acquired_pitcher_k_trajectory",
    "receiver_acquired_pitcher_arsenal_volatility",
    "receiver_avg_age_at_trade",
    "receiver_pct_international_born",
    "receiver_pct_left_handed_bat",
    "receiver_pct_pitchers",
    # Pedigree from mlb_awards (career awards strictly prior to trade season).
    "receiver_acquired_avg_prior_awards",
    "receiver_acquired_pct_awarded",
    # MiLB quality signals (from trade_acquired_milb_quality).
    "receiver_acquired_milb_hit_quality",
    "receiver_acquired_milb_pitch_quality",
    "receiver_acquired_milb_age_advantage",
    # FanGraphs The Board FV grades (2017-2024, trade_acquired_prospect_fv view).
    # NULL when no listed prospect in the trade (pre-2017 or no board match).
    "receiver_acquired_avg_fv",
    "receiver_acquired_max_fv",
    # 3-source FV consensus (TJStats + MLB Pipeline, MLBAM-keyed).
    # Mostly NULL pre-2026; contributes to V3 forward-scoring mode.
    "receiver_acquired_consensus_fv",
    "receiver_acquired_fv_divergence",
    # Statcast quality signals at T-1 (2015+).
    # Exit velo / barrel rate: physics-grounded batter quality, more stable
    # than wRC+ for small-sample acquired players. Sprint speed is stable
    # year-to-year and captures value floor independent of hitting environment.
    "receiver_acquired_avg_exit_speed",
    "receiver_acquired_barrel_rate",
    "receiver_acquired_sprint_speed",
    # receiver_acquired_origin_ytd_war: D-42 (R-61) — NULL (avg mass 72-75%); collinear
    # with acquired_player_quality; bWAR stint is annual, not date-stamped. Dropped.
    # receiver_acquired_war_acceleration: D-44 (R-63) — NULL (avg mass 53-57%); collinear
    # with avg_war_trajectory + only 30% non-null. Dropped.
    # receiver_acquired_contract_year_pct: D-36 (R-56) — null on all outcomes;
    # bWAR salary proxy too sparse without Cot's Contracts. Dropped from feature set.
    # Catcher pop-time (Statcast 2015+). NULL when no catchers in the trade.
    # Arm quality is sticky year-to-year; lower pop = better arm = higher dev ceiling.
    "receiver_acquired_catcher_poptime",
    # Outfielder OAA (Statcast 2016+). NULL when no OFs in the trade.
    # Range/jump directly predicts defensive value contribution.
    "receiver_acquired_outfielder_oaa",
    # TJStats tjbat+ at T-1 (MiLB context). NULL for MLB-only or pre-TJStats players.
    # Level-adjusted batting; higher = better MiLB hitting prospect.
    "receiver_acquired_milb_tjbat_plus",
)

RECEIVER_TEAM_FEATURES: tuple[str, ...] = (
    # receiver_prior_year_war is the sum of the next two, so it is left out.
    "receiver_dev_fit_pitching",
    "receiver_dev_fit_hitting",
    "receiver_org_pitcher_k_jump_3yr",
    "receiver_org_hitter_xwoba_jump_3yr",
    "receiver_total_payroll",
    # Contention window features: D-32 (R-47) — all null on war_delta; dropped.
    # payroll_pct_of_cap, payroll_trend_3yr, prior_year_pyth_pct, contention_window_score
    # are still columns in the DB but removed from ALL_FEATURES.
    # Technology adoption earliness — credible on kpct_delta + xwoba_delta (D-33/R-53).
    "receiver_tech_adoption_lead_years",
    # Front-office alumni network — credible on kpct_delta (D-33/R-53).
    "receiver_alumni_network_score",
    # receiver_org_pitcher_k_jump_recency_bias: D-34 (R-54) — null; market-efficiency
    # decay unrecoverable by EWMA. Column kept in DB; removed from feature sets.
    # Retrosheet platoon deployment (#7 — D-35/R-55: credible on xwoba_delta).
    # platoon_woba_diff: opposite-hand wOBA - same-hand wOBA (positive = platoon skill).
    "receiver_platoon_woba_diff",
    # receiver_reliever_leverage_ge_1_5_pct: D-35 (R-55) — null on all outcomes; dropped.
    # Column kept in team_season_features for exploratory use.
    # receiver_devfit_x_peak_age: D-43 (R-62) — NULL (avg mass 54-68%); collinear with
    # dev_fit_hitting + avg_age_at_trade; age gate at 32 too coarse. Dropped.
    # receiver_park_factor_3yr: D-45 (R-64) — NULL (avg mass 51-52%); signal absorbed by
    # existing receiver-team features; overall run factor too coarse. Dropped.
)

ORIGIN_FEATURES: tuple[str, ...] = (
    # receiver_acquired_from_dev_cluster_score: its clubs were picked from trade outcomes of
    # every season (R-12, R-13), so it is not known before a trade. Left out.
    # origin_sunk_cost_pressure: null on all outcomes (R-52/R-53). Column kept in DB.
)

# Binary indicator for the Statcast/analytics era structural break (~2015).
# The pre-2015 data has weaker dev-fit signal; including this lets the model
# absorb the level-shift rather than attributing it to contextual features.
ERA_FEATURES: tuple[str, ...] = ("post_2015_era",)

ALL_FEATURES: tuple[str, ...] = (
    ACQUIRED_PLAYER_FEATURES + RECEIVER_TEAM_FEATURES + ORIGIN_FEATURES + ERA_FEATURES
)


def build_feature_matrix(start_season: int = 1990, end_season: int = 2024) -> pd.DataFrame:
    """Assemble the V2 feature matrix from existing views.

    Returns a DataFrame with one row per (trade_event_id, receiver_bref),
    every column in ALL_FEATURES plus ``regime_id`` for cluster lookup.
    """
    with db.connect(read_only=True) as conn:
        df = conn.execute(
            f"""
            SELECT
                twc.trade_event_id,
                twc.trade_season,
                twc.receiver_bref,
                -- Acquired-player features (from trade_with_context)
                twc.receiver_acquired_player_quality,
                twc.receiver_acquired_player_avg_war_trajectory,
                twc.receiver_acquired_pitcher_k_trajectory,
                twc.receiver_acquired_pitcher_arsenal_volatility,
                -- Demographic mix (from trade_receiver_demographic_mix)
                trdm.avg_age_at_trade AS receiver_avg_age_at_trade,
                trdm.pct_international_born AS receiver_pct_international_born,
                trdm.pct_left_handed_bat AS receiver_pct_left_handed_bat,
                trdm.pct_pitchers AS receiver_pct_pitchers,
                -- Receiver-team context (from trade_with_context)
                twc.receiver_prior_year_war,
                twc.receiver_dev_fit_pitching,
                twc.receiver_dev_fit_hitting,
                twc.receiver_prior_year_pyth_pct,
                twc.receiver_org_pitcher_k_jump_3yr,
                twc.receiver_org_hitter_xwoba_jump_3yr,
                -- Payroll context (NEW from Spotrac)
                stp.total_payroll AS receiver_total_payroll,
                -- Contention window features (thesis core)
                tspc.payroll_pct_of_cap AS receiver_payroll_pct_of_cap,
                tspc.payroll_trend_3yr  AS receiver_payroll_trend_3yr,
                -- Composite: high pyth_pct x low payroll commitment = win-now capacity
                twc.receiver_prior_year_pyth_pct
                    * GREATEST(0.0, 1.0 - COALESCE(tspc.payroll_pct_of_cap, 0.5))
                    AS receiver_contention_window_score,
                -- Origin features
                twc.receiver_acquired_from_dev_cluster_score,
                -- Sunk-cost trap: origin team's pre-trade bad-contract pressure.
                -- Joined on from_team_bref at trade_season (season-1 pressure baked in
                -- during team_season_features computation — feature_season = season+1).
                tsf_origin.origin_sunk_cost_pressure,
                -- Pedigree (NEW from mlb_awards)
                tpp.avg_prior_awards AS receiver_acquired_avg_prior_awards,
                tpp.pct_awarded_players AS receiver_acquired_pct_awarded,
                -- MiLB quality (NEW from trade_acquired_milb_quality)
                tamq.receiver_acquired_milb_hit_quality,
                tamq.receiver_acquired_milb_pitch_quality,
                tamq.receiver_acquired_milb_age_advantage,
                -- FanGraphs The Board FV grades (2017-2024)
                tapf.receiver_acquired_avg_fv,
                tapf.receiver_acquired_max_fv,
                -- FV consensus (TJStats + MLB Pipeline, MLBAM-keyed)
                tfc.receiver_acquired_consensus_fv,
                tfc.receiver_acquired_fv_divergence,
                -- Statcast quality at T-1 (exit velo + sprint speed)
                taev.receiver_acquired_avg_exit_speed,
                taev.receiver_acquired_barrel_rate,
                tasp.receiver_acquired_sprint_speed,
                -- Catcher pop-time at T-1 (Statcast 2015+)
                tacp.receiver_acquired_catcher_poptime,
                -- Outfielder OAA at T-1 (Statcast 2016+)
                taoj.receiver_acquired_outfielder_oaa,
                -- TJStats tjbat+ at T-1 (MiLB context)
                tatb.receiver_acquired_milb_tjbat_plus,
                -- Statcast era structural break indicator
                (twc.trade_season >= 2015)::INTEGER AS post_2015_era,
                -- D-42 (R-61): origin-team year-to-date WAR at trade time
                oyw.receiver_acquired_origin_ytd_war,
                -- D-44 (R-63): WAR trajectory second derivative (acceleration)
                wac.receiver_acquired_war_acceleration,
                -- Technology adoption earliness (Reiter/Longenhagen)
                twc.receiver_tech_adoption_lead_years,
                -- Front-office alumni network (Reiter 2018: pioneer-org lineage)
                twc.receiver_alumni_network_score,
                -- R-54: recency-bias signal (ewma - flat-3yr) for org pitcher K-jump
                twc.receiver_org_pitcher_k_jump_recency_bias,
                -- Retrosheet platoon deployment (#7 — D-35/R-55: credible on xwoba_delta)
                twc.receiver_platoon_woba_diff,
                -- Contract-year selection bias (ATT correction proxy, #11)
                cy.receiver_acquired_contract_year_pct,
                -- D-43 (R-62): dev_fit_hitting x peak-age gate (max 0 for age 32+)
                twc.receiver_dev_fit_hitting
                    * GREATEST(0.0, 32.0 - COALESCE(trdm.avg_age_at_trade, 32.0))
                    AS receiver_devfit_x_peak_age,
                -- D-45 (R-64): 3-year rolling park factor for receiving team
                tpf.receiver_park_factor_3yr
            FROM trade_with_context twc
            LEFT JOIN trade_receiver_demographic_mix trdm
                ON trdm.trade_event_id = twc.trade_event_id
                AND trdm.receiver_bref = twc.receiver_bref
            LEFT JOIN spotrac_team_payroll stp
                ON stp.team_bref = twc.receiver_bref
                AND stp.season = twc.trade_season
            LEFT JOIN team_season_payroll_context tspc
                ON tspc.team_bref = twc.receiver_bref
                AND tspc.season   = twc.trade_season
            LEFT JOIN trade_acquired_player_pedigree tpp
                ON tpp.trade_event_id = twc.trade_event_id
                AND tpp.receiver_bref = twc.receiver_bref
            LEFT JOIN trade_acquired_milb_quality tamq
                ON tamq.trade_event_id = twc.trade_event_id
                AND tamq.receiver_bref = twc.receiver_bref
            LEFT JOIN trade_acquired_prospect_fv tapf
                ON tapf.trade_event_id = twc.trade_event_id
                AND tapf.receiver_bref  = twc.receiver_bref
            LEFT JOIN trade_acquired_fv_consensus tfc
                ON tfc.trade_event_id = twc.trade_event_id
                AND tfc.receiver_bref  = twc.receiver_bref
            LEFT JOIN trade_acquired_player_exitvelo taev
                ON taev.trade_event_id = twc.trade_event_id
                AND taev.receiver_bref = twc.receiver_bref
            LEFT JOIN trade_acquired_player_sprint tasp
                ON tasp.trade_event_id = twc.trade_event_id
                AND tasp.receiver_bref = twc.receiver_bref
            LEFT JOIN trade_acquired_catcher_poptime tacp
                ON tacp.trade_event_id = twc.trade_event_id
                AND tacp.receiver_bref = twc.receiver_bref
            LEFT JOIN trade_acquired_outfielder_jump taoj
                ON taoj.trade_event_id = twc.trade_event_id
                AND taoj.receiver_bref = twc.receiver_bref
            LEFT JOIN trade_acquired_milb_tjbat tatb
                ON tatb.trade_event_id = twc.trade_event_id
                AND tatb.receiver_bref = twc.receiver_bref
            LEFT JOIN (
                -- Resolve origin team per (trade_event_id, receiver_bref): the
                -- primary team giving players TO the receiver. In multi-team trades
                -- this picks the first non-receiver sender by FIRST() — good enough
                -- for a continuous pressure score that will be averaged in the model.
                SELECT tpu.trade_event_id,
                    tpu.to_team_bref AS receiver_bref,
                    FIRST(tpu.from_team_bref) AS from_team_bref
                FROM trade_player_unified tpu
                WHERE tpu.from_team_bref IS NOT NULL
                    AND tpu.from_team_bref != tpu.to_team_bref
                GROUP BY tpu.trade_event_id, tpu.to_team_bref
            ) origin_map
                ON origin_map.trade_event_id = twc.trade_event_id
                AND origin_map.receiver_bref  = twc.receiver_bref
            LEFT JOIN team_season_features tsf_origin
                ON tsf_origin.bref_code = origin_map.from_team_bref
                AND tsf_origin.season   = twc.trade_season
            LEFT JOIN (
                -- Contract-year bias flag: fraction of acquired players whose
                -- bWAR salary record covers the trade season but NOT the next
                -- season. Approximation only — Cot's Contracts not available.
                -- Join path: tpu.mlb_player_id → bwar_player_seasons.mlb_id.
                SELECT
                    tpu.trade_event_id,
                    tpu.to_team_bref AS receiver_bref,
                    SUM(CASE
                        WHEN has_salary_now = 1 AND has_salary_next = 0 THEN 1
                        ELSE 0
                    END)::DOUBLE / NULLIF(COUNT(*), 0)
                        AS receiver_acquired_contract_year_pct
                FROM trade_player_unified tpu
                LEFT JOIN (
                    SELECT mlb_id, year_id,
                        MAX(CASE WHEN salary IS NOT NULL THEN 1 ELSE 0 END) AS has_salary_now
                    FROM bwar_player_seasons
                    GROUP BY mlb_id, year_id
                ) bps_now
                    ON bps_now.mlb_id = tpu.mlb_player_id
                    AND bps_now.year_id = tpu.trade_season
                LEFT JOIN (
                    SELECT mlb_id, year_id,
                        MAX(CASE WHEN salary IS NOT NULL THEN 1 ELSE 0 END) AS has_salary_next
                    FROM bwar_player_seasons
                    GROUP BY mlb_id, year_id
                ) bps_next
                    ON bps_next.mlb_id = tpu.mlb_player_id
                    AND bps_next.year_id = tpu.trade_season + 1
                WHERE tpu.to_team_bref IS NOT NULL
                GROUP BY tpu.trade_event_id, tpu.to_team_bref
            ) cy
                ON cy.trade_event_id = twc.trade_event_id
                AND cy.receiver_bref  = twc.receiver_bref
            LEFT JOIN trade_acquired_origin_ytd_war oyw
                ON oyw.trade_event_id = twc.trade_event_id
                AND oyw.receiver_bref  = twc.receiver_bref
            LEFT JOIN trade_acquired_war_acceleration wac
                ON wac.trade_event_id = twc.trade_event_id
                AND wac.receiver_bref  = twc.receiver_bref
            LEFT JOIN team_park_factor tpf
                ON tpf.team    = twc.receiver_bref
                AND tpf.season = twc.trade_season
            WHERE twc.trade_season BETWEEN {start_season} AND {end_season}
            """
        ).df()

    df = attach_regime_id(df)
    return df


def filter_complete_cases(
    df: pd.DataFrame, required_cols: tuple[str, ...] | None = None
) -> pd.DataFrame:
    """Drop rows missing any required feature.

    Required cols default to ALL_FEATURES. Pass a subset to allow partial
    coverage (e.g. early seasons where Spotrac payroll is unavailable).
    """
    cols = list(required_cols or ALL_FEATURES)
    return df.dropna(subset=cols).reset_index(drop=True)
