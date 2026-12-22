"""Versioned DDL for the trade-eval DuckDB schemas.

Schemas evolve via additive migrations. Each table carries an ``ingested_at``
column for provenance and a ``source`` column naming the upstream system.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import duckdb

logger = logging.getLogger(__name__)


SCHEMA_VERSION = 39

DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS schema_version (
        version INTEGER NOT NULL,
        applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS war_room_briefs (
        team VARCHAR NOT NULL,
        as_of DATE NOT NULL,
        generated_at TIMESTAMP NOT NULL,
        model VARCHAR,
        source VARCHAR,
        brief_json JSON NOT NULL,
        PRIMARY KEY (team, as_of)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS transactions (
        transaction_id BIGINT NOT NULL,
        leg_index INTEGER NOT NULL,
        date DATE NOT NULL,
        effective_date DATE,
        resolution_date DATE,
        type_code VARCHAR NOT NULL,
        type_desc VARCHAR,
        description VARCHAR,
        from_team_id INTEGER,
        from_team_name VARCHAR,
        to_team_id INTEGER,
        to_team_name VARCHAR,
        player_id INTEGER,
        player_name VARCHAR,
        season INTEGER NOT NULL,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (transaction_id, leg_index)
    )
    """,
    # Which MLB club owned each minor-league club, by season. Filled by affiliate_parent.store.
    """
    CREATE TABLE IF NOT EXISTS affiliate_parents (
        season INTEGER NOT NULL,
        team_id INTEGER NOT NULL,
        parent_id INTEGER NOT NULL,
        basis VARCHAR NOT NULL,
        PRIMARY KEY (season, team_id)
    )
    """,
    # A feed row's earlier wordings, written when a full season reload changes or drops it.
    # Additive, so SCHEMA_VERSION stays: a bump would throw away every cached model fit.
    """
    CREATE TABLE IF NOT EXISTS transaction_history (
        transaction_id BIGINT NOT NULL,
        leg_index INTEGER NOT NULL,
        date DATE NOT NULL,
        effective_date DATE,
        resolution_date DATE,
        type_code VARCHAR NOT NULL,
        type_desc VARCHAR,
        description VARCHAR,
        from_team_id INTEGER,
        from_team_name VARCHAR,
        to_team_id INTEGER,
        to_team_name VARCHAR,
        player_id INTEGER,
        player_name VARCHAR,
        season INTEGER NOT NULL,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP,
        superseded_at TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_transactions_date ON transactions(date)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_transactions_season ON transactions(season)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_transactions_type ON transactions(type_code)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_transactions_trade_event
        ON transactions(transaction_id, type_code)
    """,
    """
    CREATE TABLE IF NOT EXISTS bwar_batting (
        mlb_id INTEGER,
        bref_id VARCHAR NOT NULL,
        name_common VARCHAR,
        year_id INTEGER NOT NULL,
        team_id VARCHAR,
        stint_id INTEGER NOT NULL,
        lg_id VARCHAR,
        is_pitcher BOOLEAN,
        g INTEGER,
        pa INTEGER,
        salary DOUBLE,
        runs_above_avg DOUBLE,
        runs_above_avg_off DOUBLE,
        runs_above_avg_def DOUBLE,
        war_rep DOUBLE,
        waa DOUBLE,
        war DOUBLE,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (bref_id, year_id, stint_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_bwar_batting_year ON bwar_batting(year_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_bwar_batting_mlb ON bwar_batting(mlb_id, year_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS bwar_pitching (
        mlb_id INTEGER,
        bref_id VARCHAR NOT NULL,
        name_common VARCHAR,
        year_id INTEGER NOT NULL,
        team_id VARCHAR,
        stint_id INTEGER NOT NULL,
        lg_id VARCHAR,
        g INTEGER,
        gs INTEGER,
        ra INTEGER,
        xra DOUBLE,
        bip DOUBLE,
        bip_perc DOUBLE,
        salary DOUBLE,
        era_plus DOUBLE,
        war_rep DOUBLE,
        waa DOUBLE,
        waa_adj DOUBLE,
        war DOUBLE,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (bref_id, year_id, stint_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_bwar_pitching_year ON bwar_pitching(year_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_bwar_pitching_mlb ON bwar_pitching(mlb_id, year_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS statcast_batting_expected (
        player_id INTEGER NOT NULL,
        player_name VARCHAR,
        year INTEGER NOT NULL,
        pa INTEGER,
        bip INTEGER,
        ba DOUBLE,
        est_ba DOUBLE,
        slg DOUBLE,
        est_slg DOUBLE,
        woba DOUBLE,
        est_woba DOUBLE,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (player_id, year)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS statcast_pitching_expected (
        player_id INTEGER NOT NULL,
        player_name VARCHAR,
        year INTEGER NOT NULL,
        pa INTEGER,
        bip INTEGER,
        ba DOUBLE,
        est_ba DOUBLE,
        slg DOUBLE,
        est_slg DOUBLE,
        woba DOUBLE,
        est_woba DOUBLE,
        era DOUBLE,
        xera DOUBLE,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (player_id, year)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS statcast_pitcher_percentile_ranks (
        player_id INTEGER NOT NULL,
        player_name VARCHAR,
        year INTEGER NOT NULL,
        xwoba DOUBLE,
        xba DOUBLE,
        xslg DOUBLE,
        xiso DOUBLE,
        xobp DOUBLE,
        brl DOUBLE,
        brl_percent DOUBLE,
        exit_velocity DOUBLE,
        max_ev DOUBLE,
        hard_hit_percent DOUBLE,
        k_percent DOUBLE,
        bb_percent DOUBLE,
        whiff_percent DOUBLE,
        chase_percent DOUBLE,
        arm_strength DOUBLE,
        xera DOUBLE,
        fb_velocity DOUBLE,
        fb_spin DOUBLE,
        curve_spin DOUBLE,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (player_id, year)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_statcast_bat_year ON statcast_batting_expected(year)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_statcast_pit_year ON statcast_pitching_expected(year)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_statcast_pct_year ON statcast_pitcher_percentile_ranks(year)
    """,
    """
    CREATE TABLE IF NOT EXISTS coaches (
        team_id INTEGER NOT NULL,
        season INTEGER NOT NULL,
        job_code VARCHAR NOT NULL,
        job_title VARCHAR,
        person_id INTEGER,
        person_name VARCHAR,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (team_id, season, job_code, person_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_coaches_team_season ON coaches(team_id, season)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_coaches_job ON coaches(job_code, season)
    """,
    """
    CREATE TABLE IF NOT EXISTS front_office (
        team_id INTEGER NOT NULL,
        bref_code VARCHAR NOT NULL,
        season INTEGER NOT NULL,
        role VARCHAR NOT NULL,
        person_name VARCHAR NOT NULL,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (team_id, season, role, person_name)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_front_office_team_season ON front_office(team_id, season)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_front_office_role ON front_office(role, season)
    """,
    """
    CREATE TABLE IF NOT EXISTS naive_baseline_results (
        trade_event_id BIGINT NOT NULL,
        trade_season INTEGER NOT NULL,
        outcome_window_years INTEGER NOT NULL,
        team_bref VARCHAR NOT NULL,
        war_received DOUBLE NOT NULL,
        war_given_up DOUBLE NOT NULL,
        surplus DOUBLE NOT NULL,
        players_received VARCHAR,
        players_given_up VARCHAR,
        evaluated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (trade_event_id, team_bref, outcome_window_years)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_nbr_season ON naive_baseline_results(trade_season)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_nbr_surplus ON naive_baseline_results(surplus)
    """,
    """
    CREATE TABLE IF NOT EXISTS team_season_features (
        team_id INTEGER NOT NULL,
        bref_code VARCHAR NOT NULL,
        season INTEGER NOT NULL,
        prior_year_wins INTEGER,
        prior_year_losses INTEGER,
        prior_year_run_diff INTEGER,
        prior_year_pyth_pct DOUBLE,
        prior_year_war DOUBLE,
        farm_war_top_10 DOUBLE,
        org_dev_fit_pitching DOUBLE,
        org_dev_fit_hitting DOUBLE,
        org_pitcher_k_jump_3yr DOUBLE,
        org_hitter_xwoba_jump_3yr DOUBLE,
        coach_hitter_xwoba_jump_3yr DOUBLE,
        tech_adoption_lead_years REAL,
        alumni_network_score DOUBLE,
        origin_sunk_cost_pressure DOUBLE,
        org_pitcher_k_jump_recency_bias DOUBLE,
        -- Retrosheet derived (v24): leverage deployment + platoon skill (#6, #7)
        reliever_leverage_ge_1_5_pct DOUBLE,
        reliever_leverage_lt_0_7_pct DOUBLE,
        platoon_woba_diff DOUBLE,
        computed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (team_id, season)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_tsf_season ON team_season_features(season)
    """,
    """
    CREATE TABLE IF NOT EXISTS standings (
        team_id INTEGER NOT NULL,
        bref_code VARCHAR NOT NULL,
        season INTEGER NOT NULL,
        wins INTEGER NOT NULL,
        losses INTEGER NOT NULL,
        win_pct DOUBLE NOT NULL,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (team_id, season)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_standings_season ON standings(season)
    """,
    """
    CREATE TABLE IF NOT EXISTS prospect_rankings (
        rank_year       INTEGER NOT NULL,
        rank            INTEGER NOT NULL,
        fangraphs_player_id VARCHAR NOT NULL,
        player_name     VARCHAR NOT NULL,
        player_name_norm VARCHAR NOT NULL,
        org             VARCHAR,
        position        VARCHAR,
        level           VARCHAR,
        fv              INTEGER,
        risk            VARCHAR,
        eta             INTEGER,
        source          VARCHAR NOT NULL,
        ingested_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (rank_year, fangraphs_player_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_prospects_year ON prospect_rankings(rank_year)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_prospects_norm ON prospect_rankings(player_name_norm)
    """,
    """
    CREATE TABLE IF NOT EXISTS draft_picks (
        draft_year INTEGER NOT NULL,
        pick_number INTEGER NOT NULL,
        pick_round VARCHAR,
        round_pick_number INTEGER,
        overall_rank INTEGER,
        pick_value DOUBLE,
        signing_bonus DOUBLE,
        is_drafted BOOLEAN,
        is_pass BOOLEAN,
        mlb_player_id INTEGER,
        player_name VARCHAR,
        team_id INTEGER,
        team_name VARCHAR,
        school_name VARCHAR,
        scouting_report VARCHAR,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (draft_year, pick_number)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_draft_player ON draft_picks(mlb_player_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_draft_year ON draft_picks(draft_year)
    """,
    """
    CREATE TABLE IF NOT EXISTS statcast_batter_percentile_ranks (
        player_id INTEGER NOT NULL,
        player_name VARCHAR,
        year INTEGER NOT NULL,
        xwoba DOUBLE,
        xba DOUBLE,
        xslg DOUBLE,
        xiso DOUBLE,
        xobp DOUBLE,
        brl DOUBLE,
        brl_percent DOUBLE,
        exit_velocity DOUBLE,
        max_ev DOUBLE,
        hard_hit_percent DOUBLE,
        k_percent DOUBLE,
        bb_percent DOUBLE,
        whiff_percent DOUBLE,
        chase_percent DOUBLE,
        arm_strength DOUBLE,
        sprint_speed DOUBLE,
        oaa DOUBLE,
        bat_speed DOUBLE,
        squared_up_rate DOUBLE,
        swing_length DOUBLE,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (player_id, year)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_batter_pct_year ON statcast_batter_percentile_ranks(year)
    """,
    """
    CREATE TABLE IF NOT EXISTS statcast_pitcher_arsenal_stats (
        player_id INTEGER NOT NULL,
        player_name VARCHAR,
        team_name VARCHAR,
        year INTEGER NOT NULL,
        pitch_type VARCHAR NOT NULL,
        pitch_name VARCHAR,
        run_value_per_100 DOUBLE,
        run_value DOUBLE,
        pitches INTEGER,
        pitch_usage DOUBLE,
        pa INTEGER,
        ba DOUBLE,
        slg DOUBLE,
        woba DOUBLE,
        whiff_percent DOUBLE,
        k_percent DOUBLE,
        put_away DOUBLE,
        est_ba DOUBLE,
        est_slg DOUBLE,
        est_woba DOUBLE,
        hard_hit_percent DOUBLE,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (player_id, year, pitch_type)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_pitcher_arsenal_player_year
        ON statcast_pitcher_arsenal_stats(player_id, year)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_pitcher_arsenal_year
        ON statcast_pitcher_arsenal_stats(year)
    """,
    """
    CREATE TABLE IF NOT EXISTS statcast_outs_above_average (
        player_id INTEGER NOT NULL,
        player_name VARCHAR,
        team_name VARCHAR,
        year INTEGER NOT NULL,
        primary_pos VARCHAR NOT NULL,
        fielding_runs_prevented DOUBLE,
        oaa DOUBLE,
        oaa_infront DOUBLE,
        oaa_lateral_toward3b DOUBLE,
        oaa_lateral_toward1b DOUBLE,
        oaa_behind DOUBLE,
        oaa_rhh DOUBLE,
        oaa_lhh DOUBLE,
        actual_success_rate DOUBLE,
        adj_estimated_success_rate DOUBLE,
        diff_success_rate DOUBLE,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (player_id, year, primary_pos)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_oaa_player_year
        ON statcast_outs_above_average(player_id, year)
    """,
    """
    CREATE TABLE IF NOT EXISTS chadwick_register (
        mlb_player_id INTEGER NOT NULL,
        retro_id VARCHAR,
        bref_id VARCHAR,
        fangraphs_id VARCHAR,
        name_first VARCHAR,
        name_last VARCHAR,
        name_given VARCHAR,
        birth_year INTEGER,
        birth_month INTEGER,
        birth_day INTEGER,
        death_year INTEGER,
        death_month INTEGER,
        death_day INTEGER,
        pro_played_first INTEGER,
        pro_played_last INTEGER,
        mlb_played_first INTEGER,
        mlb_played_last INTEGER,
        col_played_first INTEGER,
        col_played_last INTEGER,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (mlb_player_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_chadwick_bref ON chadwick_register(bref_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_chadwick_retro ON chadwick_register(retro_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS statcast_catcher_framing (
        player_id INTEGER NOT NULL,
        player_name VARCHAR,
        year INTEGER NOT NULL,
        pitches INTEGER,
        runs_total DOUBLE,
        strike_rate_total DOUBLE,
        rv_11 DOUBLE,
        pct_11 DOUBLE,
        rv_12 DOUBLE,
        pct_12 DOUBLE,
        rv_13 DOUBLE,
        pct_13 DOUBLE,
        rv_14 DOUBLE,
        pct_14 DOUBLE,
        rv_16 DOUBLE,
        pct_16 DOUBLE,
        rv_17 DOUBLE,
        pct_17 DOUBLE,
        rv_18 DOUBLE,
        pct_18 DOUBLE,
        rv_19 DOUBLE,
        pct_19 DOUBLE,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (player_id, year)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_catcher_framing_year ON statcast_catcher_framing(year)
    """,
    """
    CREATE TABLE IF NOT EXISTS mlb_awards (
        award_id VARCHAR NOT NULL,
        award_name VARCHAR,
        season INTEGER NOT NULL,
        player_id INTEGER NOT NULL,
        player_name VARCHAR,
        team_id INTEGER,
        team_name VARCHAR,
        votes DOUBLE,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (award_id, season, player_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_awards_player ON mlb_awards(player_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_awards_season ON mlb_awards(season)
    """,
    """
    CREATE TABLE IF NOT EXISTS game_logs (
        game_date DATE NOT NULL,
        game_number VARCHAR NOT NULL,
        season INTEGER NOT NULL,
        day_of_week VARCHAR,
        visitor_team_bref VARCHAR NOT NULL,
        visitor_league VARCHAR,
        visitor_game_number INTEGER,
        home_team_bref VARCHAR NOT NULL,
        home_league VARCHAR,
        home_game_number INTEGER,
        visitor_score INTEGER,
        home_score INTEGER,
        game_length_outs INTEGER,
        day_night VARCHAR,
        park_id VARCHAR,
        attendance INTEGER,
        game_time_minutes INTEGER,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (game_date, game_number, home_team_bref, visitor_team_bref)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_game_logs_season ON game_logs(season)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_game_logs_home ON game_logs(home_team_bref, season)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_game_logs_visitor ON game_logs(visitor_team_bref, season)
    """,
    """
    CREATE TABLE IF NOT EXISTS mlb_people (
        mlb_player_id INTEGER NOT NULL,
        full_name VARCHAR,
        birth_date DATE,
        birth_city VARCHAR,
        birth_state_province VARCHAR,
        birth_country VARCHAR,
        height_inches INTEGER,
        weight_lbs INTEGER,
        bat_side VARCHAR,
        pitch_hand VARCHAR,
        primary_position_code VARCHAR,
        primary_position_name VARCHAR,
        primary_position_type VARCHAR,
        mlb_debut_date DATE,
        last_played_date DATE,
        active BOOLEAN,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (mlb_player_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_people_country ON mlb_people(birth_country)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_people_position ON mlb_people(primary_position_code)
    """,
    """
    CREATE TABLE IF NOT EXISTS retrosheet_parks (
        park_id VARCHAR NOT NULL,
        name VARCHAR,
        aka VARCHAR,
        city VARCHAR,
        state VARCHAR,
        start_date VARCHAR,
        end_date VARCHAR,
        league VARCHAR,
        notes VARCHAR,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (park_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS statcast_pitch_movement (
        player_id INTEGER NOT NULL,
        player_name VARCHAR,
        team_abbrev VARCHAR,
        year INTEGER NOT NULL,
        pitch_hand VARCHAR,
        pitch_type VARCHAR NOT NULL,
        pitch_name VARCHAR,
        avg_speed DOUBLE,
        pitches_thrown INTEGER,
        pitch_usage_pct DOUBLE,
        vertical_break_inches DOUBLE,
        league_vertical_break DOUBLE,
        diff_vertical DOUBLE,
        induced_vertical DOUBLE,
        horizontal_break_inches DOUBLE,
        league_horizontal_break DOUBLE,
        diff_horizontal DOUBLE,
        percentile_diff_vertical DOUBLE,
        percentile_diff_horizontal DOUBLE,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (player_id, year, pitch_type)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_pitch_movement_year ON statcast_pitch_movement(year)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_pitch_movement_player_year
        ON statcast_pitch_movement(player_id, year)
    """,
    """
    CREATE TABLE IF NOT EXISTS team_rosters (
        team_id INTEGER NOT NULL,
        team_bref VARCHAR,
        season INTEGER NOT NULL,
        roster_type VARCHAR NOT NULL,
        player_id INTEGER NOT NULL,
        player_name VARCHAR,
        position_code VARCHAR,
        position_name VARCHAR,
        status VARCHAR,
        jersey_number VARCHAR,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (team_id, season, roster_type, player_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_rosters_player ON team_rosters(player_id, season)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_rosters_team_season ON team_rosters(team_id, season)
    """,
    """
    CREATE TABLE IF NOT EXISTS mlb_venues (
        venue_id INTEGER NOT NULL,
        name VARCHAR,
        city VARCHAR,
        state_abbrev VARCHAR,
        country VARCHAR,
        capacity INTEGER,
        turf_type VARCHAR,
        roof_type VARCHAR,
        left_field_ft INTEGER,
        left_center_ft INTEGER,
        center_field_ft INTEGER,
        right_center_ft INTEGER,
        right_field_ft INTEGER,
        active BOOLEAN,
        season VARCHAR,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (venue_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_venues_active ON mlb_venues(active)
    """,
    """
    CREATE TABLE IF NOT EXISTS team_season_stats (
        team_id INTEGER NOT NULL,
        team_bref VARCHAR,
        season INTEGER NOT NULL,
        stat_group VARCHAR NOT NULL,
        games_played INTEGER,
        runs INTEGER,
        hits INTEGER,
        doubles INTEGER,
        triples INTEGER,
        home_runs INTEGER,
        strike_outs INTEGER,
        base_on_balls INTEGER,
        avg DOUBLE,
        obp DOUBLE,
        slg DOUBLE,
        ops DOUBLE,
        era DOUBLE,
        whip DOUBLE,
        innings_pitched DOUBLE,
        earned_runs INTEGER,
        stolen_bases INTEGER,
        caught_stealing INTEGER,
        fielding_pct DOUBLE,
        errors INTEGER,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (team_id, season, stat_group)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_tss_season ON team_season_stats(season, stat_group)
    """,
    """
    CREATE TABLE IF NOT EXISTS spotrac_player_contracts (
        spotrac_id INTEGER NOT NULL,
        mlb_player_id INTEGER,
        player_name VARCHAR NOT NULL,
        team_bref VARCHAR NOT NULL,
        season INTEGER NOT NULL,
        position VARCHAR,
        service_time DOUBLE,
        acquired_method VARCHAR,
        status VARCHAR,
        base_salary BIGINT,
        cap_hit BIGINT,
        signing_bonus BIGINT,
        incentives BIGINT,
        table_type VARCHAR NOT NULL,
        spotrac_slug VARCHAR,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (spotrac_id, season, table_type, team_bref)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_spotrac_player_year
        ON spotrac_player_contracts(mlb_player_id, season)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_spotrac_team_season
        ON spotrac_player_contracts(team_bref, season)
    """,
    """
    CREATE TABLE IF NOT EXISTS spotrac_team_payroll (
        team_bref VARCHAR NOT NULL,
        team_slug VARCHAR NOT NULL,
        season INTEGER NOT NULL,
        active_players INTEGER,
        active_payroll BIGINT,
        dead_money BIGINT,
        injured_payroll BIGINT,
        total_payroll BIGINT,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (team_bref, season)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_spotrac_team_payroll_season
        ON spotrac_team_payroll(season)
    """,
    """
    -- Per-player contract terms scraped from the Spotrac player page. The team
    -- payroll table only carries the current season's cap hit; this captures the
    -- guaranteed-contract shape (total value, AAV, and the free-agent year that
    -- bounds the guaranteed window) so a multi-year veteran deal can be valued as
    -- a forward liability, not just a one-season cost. season = the scrape's
    -- reference season (the current league season).
    CREATE TABLE IF NOT EXISTS spotrac_contract_terms (
        mlb_player_id INTEGER NOT NULL,
        season INTEGER NOT NULL,
        spotrac_id INTEGER,
        contract_years INTEGER,
        contract_total BIGINT,
        aav BIGINT,
        free_agent_year INTEGER,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (mlb_player_id, season)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_spotrac_terms_fa
        ON spotrac_contract_terms(free_agent_year)
    """,
    """
    -- MiLB seasonal stats from MLB Stats API sportId={11,12,13,14}.
    -- One row per (player, season, sport_id, team_id, group) tuple — same
    -- player can appear at multiple levels in one season (promotions /
    -- demotions). 'group' is 'hitting' or 'pitching'.
    CREATE TABLE IF NOT EXISTS milb_player_seasons (
        mlb_player_id INTEGER NOT NULL,
        season INTEGER NOT NULL,
        sport_id INTEGER NOT NULL,
        team_id INTEGER NOT NULL,
        group_name VARCHAR NOT NULL,
        player_name VARCHAR,
        team_name VARCHAR,
        league_id INTEGER,
        position VARCHAR,
        age INTEGER,
        games_played INTEGER,
        plate_appearances INTEGER,
        at_bats INTEGER,
        runs INTEGER,
        hits INTEGER,
        doubles INTEGER,
        triples INTEGER,
        home_runs INTEGER,
        rbi INTEGER,
        stolen_bases INTEGER,
        strikeouts INTEGER,
        walks INTEGER,
        hbp INTEGER,
        avg DOUBLE,
        obp DOUBLE,
        slg DOUBLE,
        ops DOUBLE,
        babip DOUBLE,
        innings_pitched DOUBLE,
        era DOUBLE,
        wins INTEGER,
        losses INTEGER,
        saves INTEGER,
        games_started INTEGER,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (mlb_player_id, season, sport_id, team_id, group_name)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_milb_player_seasons_season
        ON milb_player_seasons(season, sport_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_milb_player_seasons_player
        ON milb_player_seasons(mlb_player_id, season)
    """,
    # --- Retrosheet event-log derived tables (adapter in ingest/retrosheet_events.py) ---
    """
    CREATE TABLE IF NOT EXISTS retrosheet_game_appearances (
        team VARCHAR NOT NULL,
        season INTEGER NOT NULL,
        game_id VARCHAR NOT NULL,
        pitcher_id VARCHAR NOT NULL,
        is_reliever BOOLEAN NOT NULL,
        n_batters_faced INTEGER NOT NULL,
        avg_li DOUBLE,
        leverage_ge_1_5_pct DOUBLE,
        leverage_lt_0_7_pct DOUBLE,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (game_id, pitcher_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_rga_team_season
        ON retrosheet_game_appearances(team, season)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_rga_reliever
        ON retrosheet_game_appearances(season, is_reliever)
    """,
    """
    CREATE TABLE IF NOT EXISTS retrosheet_pa_matchups (
        team VARCHAR NOT NULL,
        season INTEGER NOT NULL,
        game_id VARCHAR NOT NULL,
        bat_hand VARCHAR NOT NULL,
        pit_hand VARCHAR NOT NULL,
        event_cd INTEGER NOT NULL,
        runs_scored INTEGER NOT NULL,
        source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_rpm_team_season
        ON retrosheet_pa_matchups(team, season)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_rpm_matchup
        ON retrosheet_pa_matchups(season, bat_hand, pit_hand)
    """,
    # === TJStats tables (tjstats.ca) ===
    """
    CREATE TABLE IF NOT EXISTS tjstats_prospect_rankings (
        fetched_at       TIMESTAMP NOT NULL,
        player_id        VARCHAR   NOT NULL,
        rank_value       INTEGER,
        prev_rank        INTEGER,
        player_name      VARCHAR   NOT NULL,
        player_name_norm VARCHAR,
        position         VARCHAR,
        parent_org_id    VARCHAR,
        fv               DOUBLE,
        age              DOUBLE,
        height           VARCHAR,
        weight           DOUBLE,
        bat_side         VARCHAR,
        throw_side       VARCHAR,
        report           VARCHAR,
        PRIMARY KEY (fetched_at, player_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_tjstats_rank_playerid
        ON tjstats_prospect_rankings(player_id, fetched_at)
    """,
    """
    CREATE TABLE IF NOT EXISTS tjstats_scout_pitchers (
        fetched_at      TIMESTAMP NOT NULL,
        player_id       VARCHAR   NOT NULL,
        player_name     VARCHAR,
        rank_value      INTEGER,
        fv              DOUBLE,
        fastball_pv     DOUBLE,
        fastball_fv     DOUBLE,
        cutter_pv       DOUBLE,
        cutter_fv       DOUBLE,
        slider_pv       DOUBLE,
        slider_fv       DOUBLE,
        curveball_pv    DOUBLE,
        curveball_fv    DOUBLE,
        changeup_pv     DOUBLE,
        changeup_fv     DOUBLE,
        splitter_pv     DOUBLE,
        splitter_fv     DOUBLE,
        command_pv      DOUBLE,
        command_fv      DOUBLE,
        eta             INTEGER,
        risk            VARCHAR,
        report          VARCHAR,
        report_date     DATE,
        PRIMARY KEY (fetched_at, player_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tjstats_scout_batters (
        fetched_at      TIMESTAMP NOT NULL,
        player_id       VARCHAR   NOT NULL,
        player_name     VARCHAR,
        rank_value      INTEGER,
        fv              DOUBLE,
        hit_pv          DOUBLE,
        hit_fv          DOUBLE,
        power_pv        DOUBLE,
        power_fv        DOUBLE,
        decisions_pv    DOUBLE,
        decisions_fv    DOUBLE,
        speed_pv        DOUBLE,
        speed_fv        DOUBLE,
        defense_pv      DOUBLE,
        defense_fv      DOUBLE,
        eta             INTEGER,
        risk            VARCHAR,
        report          VARCHAR,
        report_date     DATE,
        PRIMARY KEY (fetched_at, player_id)
    )
    """,
    # === FanGraphs leaderboards (fangraphs.com, via Firecrawl stealth proxy) ===
    """
    CREATE TABLE IF NOT EXISTS fangraphs_batting_leaders (
        season        INTEGER NOT NULL,
        fg_playerid   VARCHAR NOT NULL,
        mlbam_id      INTEGER,
        player_name   VARCHAR,
        team          VARCHAR,
        position      VARCHAR,
        age           DOUBLE,
        g             INTEGER,
        pa            INTEGER,
        ab            INTEGER,
        avg           DOUBLE,
        obp           DOUBLE,
        slg           DOUBLE,
        ops           DOUBLE,
        iso           DOUBLE,
        babip         DOUBLE,
        woba          DOUBLE,
        wrc_plus      DOUBLE,
        war           DOUBLE,
        war_old       DOUBLE,
        wraa          DOUBLE,
        bb_pct        DOUBLE,
        k_pct         DOUBLE,
        batting       DOUBLE,
        fielding      DOUBLE,
        base_running  DOUBLE,
        pos_adj       DOUBLE,
        replacement   DOUBLE,
        defense       DOUBLE,
        offense       DOUBLE,
        rar           DOUBLE,
        dollars       DOUBLE,
        spd           DOUBLE,
        wbsr          DOUBLE,
        gb_pct        DOUBLE,
        fb_pct        DOUBLE,
        ld_pct        DOUBLE,
        hr_fb         DOUBLE,
        soft_pct      DOUBLE,
        med_pct       DOUBLE,
        hard_pct      DOUBLE,
        pull_pct      DOUBLE,
        cent_pct      DOUBLE,
        oppo_pct      DOUBLE,
        o_swing_pct   DOUBLE,
        z_swing_pct   DOUBLE,
        swing_pct     DOUBLE,
        contact_pct   DOUBLE,
        swstr_pct     DOUBLE,
        zone_pct      DOUBLE,
        f_strike_pct  DOUBLE,
        PRIMARY KEY (season, fg_playerid)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_fg_bat_mlbam
        ON fangraphs_batting_leaders(mlbam_id, season)
    """,
    """
    CREATE TABLE IF NOT EXISTS fangraphs_pitching_leaders (
        season        INTEGER NOT NULL,
        fg_playerid   VARCHAR NOT NULL,
        mlbam_id      INTEGER,
        player_name   VARCHAR,
        team          VARCHAR,
        age           DOUBLE,
        w             INTEGER,
        l             INTEGER,
        g             INTEGER,
        gs            INTEGER,
        ip            DOUBLE,
        tbf           INTEGER,
        era           DOUBLE,
        fip           DOUBLE,
        xfip          DOUBLE,
        siera         DOUBLE,
        whip          DOUBLE,
        war           DOUBLE,
        rar           DOUBLE,
        dollars       DOUBLE,
        k_9           DOUBLE,
        bb_9          DOUBLE,
        hr_9          DOUBLE,
        k_pct         DOUBLE,
        bb_pct        DOUBLE,
        k_bb_pct      DOUBLE,
        lob_pct       DOUBLE,
        babip         DOUBLE,
        gb_pct        DOUBLE,
        fb_pct        DOUBLE,
        ld_pct        DOUBLE,
        hr_fb         DOUBLE,
        soft_pct      DOUBLE,
        hard_pct      DOUBLE,
        o_swing_pct   DOUBLE,
        swstr_pct     DOUBLE,
        zone_pct      DOUBLE,
        f_strike_pct  DOUBLE,
        contact_pct   DOUBLE,
        fbv           DOUBLE,
        PRIMARY KEY (season, fg_playerid)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_fg_pit_mlbam
        ON fangraphs_pitching_leaders(mlbam_id, season)
    """,
    # === MLB Pipeline prospect rankings (mlb.com, public; current snapshot) ===
    """
    CREATE TABLE IF NOT EXISTS mlb_pipeline_prospects (
        fetched_at       TIMESTAMP NOT NULL,
        mlbam_id         INTEGER   NOT NULL,
        rank             INTEGER,
        player_name      VARCHAR,
        player_name_norm VARCHAR,
        team             VARCHAR,
        parent_org_id    INTEGER,
        position         VARCHAR,
        age              DOUBLE,
        eta              INTEGER,
        overall_grade    DOUBLE,
        hit              DOUBLE,
        power            DOUBLE,
        run              DOUBLE,
        arm              DOUBLE,
        field            DOUBLE,
        fastball         DOUBLE,
        slider           DOUBLE,
        curveball        DOUBLE,
        changeup         DOUBLE,
        control          DOUBLE,
        bat_side         VARCHAR,
        throw_side       VARCHAR,
        drafted          VARCHAR,
        signed           VARCHAR,
        PRIMARY KEY (fetched_at, mlbam_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_mlbpipe_mlbam
        ON mlb_pipeline_prospects(mlbam_id, fetched_at)
    """,
    # === TJStats tjbat+ (per-player, per-season, per-level hitting metric) ===
    """
    CREATE TABLE IF NOT EXISTS tjstats_tjbat (
        fetched_at        TIMESTAMP NOT NULL,
        player_id         VARCHAR   NOT NULL,
        season            INTEGER   NOT NULL,
        level             VARCHAR   NOT NULL,
        pa                INTEGER,
        woba_plus         DOUBLE,
        tjbat_plus        DOUBLE,
        tjbat_plus_pctile INTEGER,
        woba_plus_pctile  INTEGER,
        pool_size         INTEGER,
        source            VARCHAR   NOT NULL DEFAULT 'tjstats',
        ingested_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (fetched_at, player_id, season, level)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_tjbat_player
        ON tjstats_tjbat(player_id, season, level)
    """,
    # === Statcast sprint speed + exit-velocity/barrels ===
    """
    CREATE TABLE IF NOT EXISTS statcast_sprint_speed (
        player_id        INTEGER NOT NULL,
        player_name      VARCHAR,
        year             INTEGER NOT NULL,
        sprint_speed     DOUBLE,
        competitive_runs INTEGER,
        source           VARCHAR NOT NULL DEFAULT 'baseball-savant',
        ingested_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (player_id, year)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_sprint_speed_year
        ON statcast_sprint_speed(year)
    """,
    """
    CREATE TABLE IF NOT EXISTS statcast_batter_exitvelo_barrels (
        player_id    INTEGER NOT NULL,
        player_name  VARCHAR,
        year         INTEGER NOT NULL,
        attempts     INTEGER,
        avg_hit_speed DOUBLE,
        max_hit_speed DOUBLE,
        barrels      INTEGER,
        brl_percent  DOUBLE,
        source       VARCHAR NOT NULL DEFAULT 'baseball-savant',
        ingested_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (player_id, year)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_exitvelo_year
        ON statcast_batter_exitvelo_barrels(year)
    """,
    # === Statcast catcher pop-time + outfielder jump ===
    """
    CREATE TABLE IF NOT EXISTS statcast_catcher_poptime (
        player_id            INTEGER NOT NULL,
        player_name          VARCHAR,
        year                 INTEGER NOT NULL,
        team_id              INTEGER,
        age                  INTEGER,
        maxeff_arm_2b_3b_sba DOUBLE,
        exchange_2b_3b_sba   DOUBLE,
        pop_2b_sba_count     INTEGER,
        pop_2b_sba           DOUBLE,
        pop_2b_cs            DOUBLE,
        pop_2b_sb            DOUBLE,
        pop_3b_sba_count     INTEGER,
        pop_3b_sba           DOUBLE,
        pop_3b_cs            DOUBLE,
        pop_3b_sb            DOUBLE,
        source               VARCHAR NOT NULL DEFAULT 'baseball-savant',
        ingested_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (player_id, year)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_poptime_year
        ON statcast_catcher_poptime(year)
    """,
    """
    CREATE TABLE IF NOT EXISTS statcast_outfielder_jump (
        player_id                    INTEGER NOT NULL,
        player_name                  VARCHAR,
        year                         INTEGER NOT NULL,
        outs_above_average           INTEGER,
        outs_per_play                DOUBLE,
        rel_league_burst_distance    DOUBLE,
        rel_league_reaction_distance DOUBLE,
        rel_league_routing_distance  DOUBLE,
        rel_league_bootup_distance   DOUBLE,
        f_bootup_distance            DOUBLE,
        n                            INTEGER,
        n_outs                       INTEGER,
        source                       VARCHAR NOT NULL DEFAULT 'baseball-savant',
        ingested_at                  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (player_id, year)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_ofjump_year
        ON statcast_outfielder_jump(year)
    """,
    # C4: FV-to-WAR calibration curve (schema v33)
    """
    CREATE TABLE IF NOT EXISTS prospect_fv_calibration (
        fv               INTEGER NOT NULL,
        n_comparables    INTEGER NOT NULL,
        mean_war_5yr     DOUBLE  NOT NULL,
        median_war_5yr   DOUBLE  NOT NULL,
        std_war_5yr      DOUBLE  NOT NULL,
        fitted_war_5yr   DOUBLE  NOT NULL,
        fitted_war_p10   DOUBLE  NOT NULL,
        fitted_war_p90   DOUBLE  NOT NULL,
        cohort_start     INTEGER NOT NULL,
        cohort_end       INTEGER NOT NULL,
        calibrated_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (fv)
    )
    """,
    # C1a: org-adjusted Marcel counterfactual tables (schema v32)
    """
    CREATE TABLE IF NOT EXISTS org_retention_factors (
        team_bref       VARCHAR NOT NULL,
        position_group  VARCHAR NOT NULL,   -- 'SP', 'RP', or 'HIT'
        season          INTEGER NOT NULL,
        retention_factor DOUBLE NOT NULL,   -- shrunk mean(actual/Marcel) ratio
        sample_n        INTEGER NOT NULL,
        rolling_window  INTEGER NOT NULL,
        built_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (team_bref, position_group, season)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS player_counterfactuals (
        trade_event_id         INTEGER NOT NULL,
        receiver_bref          VARCHAR NOT NULL,
        trade_season           INTEGER NOT NULL,
        expected_war_delta_cf  DOUBLE,
        built_at               TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (trade_event_id, receiver_bref, trade_season)
    )
    """,
    # Phase 3: GM behavioral profiles (schema v34)
    """
    CREATE TABLE IF NOT EXISTS gm_behavioral_profiles (
        regime_id              VARCHAR NOT NULL PRIMARY KEY,
        decision_maker         VARCHAR NOT NULL,
        bref_code              VARCHAR NOT NULL,
        regime_start           INTEGER NOT NULL,
        regime_end             INTEGER NOT NULL,
        tenure_seasons         INTEGER NOT NULL,
        n_trades               INTEGER NOT NULL,
        trades_per_season      DOUBLE,
        avg_war_received       DOUBLE,
        avg_war_sent           DOUBLE,
        war_buyer_bias         DOUBLE,   -- positive = buys WAR, negative = sells
        avg_age_received       DOUBLE,
        pct_pitchers_received  DOUBLE,
        deadline_pct           DOUBLE,
        fv_received_avg        DOUBLE,
        fv_sent_avg            DOUBLE,
        prospect_hugging_ratio DOUBLE,   -- >1 = hoard prospects, <1 = trade them
        built_at               TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS gm_archetypes (
        regime_id              VARCHAR NOT NULL PRIMARY KEY,
        decision_maker         VARCHAR NOT NULL,
        bref_code              VARCHAR NOT NULL,
        regime_start           INTEGER NOT NULL,
        regime_end             INTEGER NOT NULL,
        archetype              VARCHAR NOT NULL,
        archetype_description  VARCHAR,
        cluster_id             INTEGER NOT NULL,
        built_at               TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    # Phase 5: MLBTR rumor archive (schema v35)
    """
    CREATE TABLE IF NOT EXISTS trade_rumors (
        url              VARCHAR NOT NULL PRIMARY KEY,
        post_date        DATE NOT NULL,
        slug             VARCHAR NOT NULL,
        -- post_type: trade_rumor | signing | extension | release
        --            injury | minor_move | links_roundup | other
        post_type        VARCHAR NOT NULL,
        teams_mentioned  JSON,    -- JSON array of bref team codes found in slug
        players_mentioned JSON,   -- JSON array of name tokens from slug
        is_trade_rumor   BOOLEAN NOT NULL DEFAULT false,
        source           VARCHAR NOT NULL DEFAULT 'mlbtraderumors',
        ingested_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_trade_rumors_date ON trade_rumors(post_date)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_trade_rumors_type ON trade_rumors(post_type)
    """,
)


def _migrate_v25_to_v26(conn: duckdb.DuckDBPyConnection) -> None:
    """Drop prospect_rankings if it has the v25 schema (missing fv column).

    The table has always been empty so this is safe. The CREATE TABLE IF NOT
    EXISTS in DDL_STATEMENTS will recreate it with the new schema.
    """
    cols = {
        r[0]
        for r in conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'prospect_rankings'"
        ).fetchall()
    }
    if cols and "fv" not in cols:
        conn.execute("DROP TABLE IF EXISTS prospect_rankings")
        logger.info("migration 25→26: dropped prospect_rankings for schema update")


def _migrate_v37_to_v38(conn: duckdb.DuckDBPyConnection) -> None:
    """Drop spotrac_player_contracts if its PK omits team_bref.

    The v37 PK ``(spotrac_id, season, table_type)`` collides when the same
    player's dead/retained salary sits on two clubs' books, which also masked a
    per-team DELETE clobber that capped every backfill at one team. The new PK
    adds team_bref; the table is fully re-scrapeable, so dropping is safe.
    """
    exists = conn.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'spotrac_player_contracts'"
    ).fetchone()
    if not exists:
        return
    pk_cols = {
        r[0]
        for r in conn.execute(
            "SELECT column_name FROM information_schema.key_column_usage "
            "WHERE table_name = 'spotrac_player_contracts'"
        ).fetchall()
    }
    if "team_bref" not in pk_cols:
        conn.execute("DROP TABLE IF EXISTS spotrac_player_contracts")
        logger.info("migration 37→38: dropped spotrac_player_contracts for PK update")


def initialize(conn: duckdb.DuckDBPyConnection) -> None:
    """Apply all DDL idempotently and record the schema version.

    Args:
        conn: An open DuckDB connection.
    """
    _migrate_v25_to_v26(conn)
    _migrate_v37_to_v38(conn)
    for stmt in DDL_STATEMENTS:
        conn.execute(stmt)

    current = conn.execute("SELECT max(version) FROM schema_version").fetchone()
    if current is None or current[0] != SCHEMA_VERSION:
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", [SCHEMA_VERSION])
        logger.info("schema initialized at version %d", SCHEMA_VERSION)
