"""Trade-with-outcome views. Metric-agnostic: any future outcome stat can plug in.

The trade-eval thesis (D-01) does not pre-commit to a single outcome metric.
This module exposes the trade *structure* — which player went where, with team
mappings resolved across sources — and lets any downstream model layer compute
"what happened next" using whichever outcome stat is relevant.

Views provided:

* ``trade_player_unified``: one row per (trade_event, player_movement) joined
  to the canonical team mapping. Includes both MLB integer IDs and Baseball
  Reference codes, so it can join cleanly to bWAR (string team codes) or
  Statcast (MLB integer player IDs).
* ``bwar_player_seasons``: union of bwar_batting + bwar_pitching at the
  player-season-stint grain, tagged by role. The single "everything WAR" table.
* ``trade_player_war_window``: for every trade movement, expose the player's
  WAR in the years T-1 (the last season before the trade year), T (split by
  stint; all of it comes before a trade made in October to December), T+1,
  T+2, T+3 (realized outcome window). Default outcome metric = WAR; swap
  by editing this view or building a sibling with a different stat.
* ``trade_player_war_record``: the same columns for every trade, sealed ones included.

What followed a trade from ``TRADE_SEAL_FROM`` on is sealed (docs/EXPERIMENT_PROTOCOL.md). Every
``*_window`` and ``*_outcome`` view and ``naive_baseline_open`` leave those trades out, and
``trade_with_context`` keeps their features but not their surplus, so a comparison cannot reach
them by accident. The ``*_record`` views hold them, for showing one trade's own history or reading
pre-trade columns; do not average or compare post-trade columns from a record view.

These are *views*, not materialized tables — DuckDB recomputes on demand. The
joins are cheap given the indexes we have on transactions and bwar_*.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from savage_trade_evaluator.modeling.bench import TRADE_SEAL_FROM
from savage_trade_evaluator.storage import affiliate_parent

if TYPE_CHECKING:
    import duckdb


def _open_window(kind: str) -> str:
    """The record view's trades that are not sealed.

    Rows are left out, not blanked: a reader that counts a missing season as 0 WAR would turn a
    blank into a result.
    """
    return f"""
    CREATE OR REPLACE VIEW trade_player_{kind}_window AS
    SELECT * FROM trade_player_{kind}_record WHERE trade_season < {TRADE_SEAL_FROM}
    """


VIEW_STATEMENTS: tuple[str, ...] = (
    # Every player leg of the feed's trades, with each end resolved to an MLB organization. The feed
    # files many legs under a farm club's id, and often files one deal twice: once for the MLB clubs
    # and once for the affiliates, or once per source. ``excluded`` says why a leg is not a trade of
    # its own; trade_player_unified drops those, and counting it here shows what was dropped.
    """
    CREATE OR REPLACE VIEW trade_player_legs AS
    WITH resolved AS (
        SELECT
            tm.*,
            COALESCE(f.mlb_team_id, fp.parent_id) AS from_org_id,
            COALESCE(t.mlb_team_id, tp.parent_id) AS to_org_id,
            CASE
                WHEN t.mlb_team_id IS NOT NULL THEN 'mlb'
                WHEN tp.parent_id IS NOT NULL THEN 'affiliate'
                WHEN tm.season IN (
                    SELECT season FROM affiliate_parents WHERE basis = 'official'
                ) THEN 'not an MLB organization'
                ELSE 'parent unknown'
            END AS receiver_basis,
            (f.mlb_team_id IS NULL OR t.mlb_team_id IS NULL)::INTEGER AS farm_level
        FROM trade_movements tm
        LEFT JOIN teams f ON f.mlb_team_id = tm.from_team_id
        LEFT JOIN teams t ON t.mlb_team_id = tm.to_team_id
        LEFT JOIN affiliate_parents fp
            ON fp.season = tm.season AND fp.team_id = tm.from_team_id
        LEFT JOIN affiliate_parents tp
            ON tp.season = tm.season AND tp.team_id = tm.to_team_id
    ),
    twins AS (
        SELECT DISTINCT b.trade_event_id, b.leg_index
        FROM resolved a
        JOIN resolved b
            ON a.player_id = b.player_id
            AND a.from_org_id = b.from_org_id
            AND a.to_org_id = b.to_org_id
            AND abs(a.date - b.date) <= 3
            AND (a.farm_level, a.trade_event_id, a.leg_index)
                < (b.farm_level, b.trade_event_id, b.leg_index)
    )
    SELECT
        r.*,
        CASE
            WHEN r.player_id <= 0 THEN 'cash or a player to be named'
            WHEN w.leg_index IS NOT NULL THEN 'second row for the same move'
        END AS excluded
    FROM resolved r
    LEFT JOIN twins w USING (trade_event_id, leg_index)
    """,
    """
    CREATE OR REPLACE VIEW trade_player_unified AS
    SELECT
        l.trade_event_id,
        l.leg_index,
        l.date,
        l.season AS trade_season,
        l.player_id AS mlb_player_id,
        l.player_name,
        l.from_team_id,
        from_org.bref_code AS from_team_bref,
        l.from_team_name,
        l.to_team_id,
        to_org.bref_code AS to_team_bref,
        l.to_team_name,
        l.description,
        l.from_org_id,
        l.to_org_id,
        l.receiver_basis
    FROM trade_player_legs l
    LEFT JOIN teams AS from_org ON l.from_org_id = from_org.mlb_team_id
    LEFT JOIN teams AS to_org   ON l.to_org_id   = to_org.mlb_team_id
    WHERE l.excluded IS NULL
    """,
    # ``team_id`` is the franchise's present code, the one ``teams`` and every trade view use, so a
    # 2010 Florida season joins to Miami. ``team_code`` is what bWAR printed that year.
    """
    CREATE OR REPLACE VIEW bwar_player_seasons AS
    SELECT
        'B' AS role,
        mlb_id, bref_id, name_common,
        year_id, COALESCE(m.bref_code, b.team_id) AS team_id, stint_id, lg_id,
        g,
        pa,
        salary,
        war,
        war_rep,
        waa,
        runs_above_avg,
        runs_above_avg_off,
        runs_above_avg_def,
        b.team_id AS team_code
    FROM bwar_batting b
    LEFT JOIN team_aliases a ON a.bref_code = b.team_id
    LEFT JOIN teams m ON m.mlb_team_id = a.mlb_team_id
    UNION ALL
    SELECT
        'P' AS role,
        mlb_id, bref_id, name_common,
        year_id, COALESCE(m.bref_code, b.team_id) AS team_id, stint_id, lg_id,
        g,
        NULL::INTEGER AS pa,
        salary,
        war,
        war_rep,
        waa,
        NULL::DOUBLE AS runs_above_avg,
        NULL::DOUBLE AS runs_above_avg_off,
        NULL::DOUBLE AS runs_above_avg_def,
        b.team_id AS team_code
    FROM bwar_pitching b
    LEFT JOIN team_aliases a ON a.bref_code = b.team_id
    LEFT JOIN teams m ON m.mlb_team_id = a.mlb_team_id
    """,
    """
    CREATE OR REPLACE VIEW trade_player_war_record AS
    -- war_rep is the part of WAR that playing time alone earns (replacement runs), for hitters and
    -- pitchers; war minus war_rep is how well he played. pa is batting only.
    -- For hitters, the change from T-1 to T+1 splits into turns at bat (at his average rate) and
    -- WAR per turn (at his average turns); the two add up to the change. A hitter with no T+1
    -- season has no rate, so both are empty: count him, or the average covers only survivors.
    WITH hitter_season AS (
        SELECT mlb_id, year_id FROM bwar_batting
        WHERE mlb_id IS NOT NULL
        GROUP BY mlb_id, year_id
        HAVING NOT BOOL_OR(COALESCE(is_pitcher, FALSE)) AND SUM(pa) > 0
    ),
    season_war AS (
        -- one row per (player, year): total WAR summed across roles & stints
        SELECT
            mlb_id,
            year_id,
            SUM(war)::DOUBLE AS war,
            SUM(pa)::INTEGER AS pa,
            SUM(war_rep)::DOUBLE AS war_rep
        FROM bwar_player_seasons
        WHERE mlb_id IS NOT NULL
        GROUP BY mlb_id, year_id
    ),
    receiving_team_war AS (
        -- one row per (player, year, team): WAR earned with that specific team
        SELECT
            ps.mlb_id,
            ps.year_id,
            ps.team_id AS bref_code,
            SUM(ps.war)::DOUBLE AS war_with_receiver
        FROM bwar_player_seasons AS ps
        WHERE ps.mlb_id IS NOT NULL
        GROUP BY ps.mlb_id, ps.year_id, ps.team_id
    )
    SELECT
        t.trade_event_id,
        t.leg_index,
        t.date,
        t.trade_season,
        t.mlb_player_id,
        t.player_name,
        t.from_team_bref,
        t.to_team_bref,
        prior.war  AS war_t_minus_1,
        same.war   AS war_t_total,
        rcvr.war_with_receiver AS war_t_with_receiver,
        t1.war     AS war_t_plus_1,
        t2.war     AS war_t_plus_2,
        t3.war     AS war_t_plus_3,
        t4.war     AS war_t_plus_4,
        t5.war     AS war_t_plus_5,
        prior.pa AS pa_t_minus_1,
        same.pa AS pa_t_total,
        t1.pa AS pa_t_plus_1,
        t2.pa AS pa_t_plus_2,
        t3.pa AS pa_t_plus_3,
        t4.pa AS pa_t_plus_4,
        t5.pa AS pa_t_plus_5,
        prior.war_rep AS war_rep_t_minus_1,
        same.war_rep AS war_rep_t_total,
        t1.war_rep AS war_rep_t_plus_1,
        t2.war_rep AS war_rep_t_plus_2,
        t3.war_rep AS war_rep_t_plus_3,
        t4.war_rep AS war_rep_t_plus_4,
        t5.war_rep AS war_rep_t_plus_5,
        h0.mlb_id IS NOT NULL AS hitter_t_minus_1,
        CASE WHEN h0.mlb_id IS NOT NULL AND h1.mlb_id IS NOT NULL THEN
            (t1.pa - prior.pa) * (t1.war / t1.pa + prior.war / prior.pa) / 2 END
            AS war_change_from_turns,
        CASE WHEN h0.mlb_id IS NOT NULL AND h1.mlb_id IS NOT NULL THEN
            (t1.war / t1.pa - prior.war / prior.pa) * (t1.pa + prior.pa) / 2 END
            AS war_change_from_play
    FROM trade_player_unified t
    LEFT JOIN hitter_season h0 ON h0.mlb_id = t.mlb_player_id
                              AND h0.year_id = t.trade_season - 1
    LEFT JOIN hitter_season h1 ON h1.mlb_id = t.mlb_player_id
                              AND h1.year_id = t.trade_season + 1
    LEFT JOIN season_war prior ON prior.mlb_id = t.mlb_player_id
                              AND prior.year_id = t.trade_season - 1
    LEFT JOIN season_war same  ON same.mlb_id  = t.mlb_player_id
                              AND same.year_id  = t.trade_season
    LEFT JOIN season_war t1    ON t1.mlb_id    = t.mlb_player_id
                              AND t1.year_id    = t.trade_season + 1
    LEFT JOIN season_war t2    ON t2.mlb_id    = t.mlb_player_id
                              AND t2.year_id    = t.trade_season + 2
    LEFT JOIN season_war t3    ON t3.mlb_id    = t.mlb_player_id
                              AND t3.year_id    = t.trade_season + 3
    LEFT JOIN season_war t4    ON t4.mlb_id    = t.mlb_player_id
                              AND t4.year_id    = t.trade_season + 4
    LEFT JOIN season_war t5    ON t5.mlb_id    = t.mlb_player_id
                              AND t5.year_id    = t.trade_season + 5
    LEFT JOIN receiving_team_war rcvr
                              ON rcvr.mlb_id    = t.mlb_player_id
                              AND rcvr.year_id  = t.trade_season
                              AND rcvr.bref_code = t.to_team_bref
    """,
    _open_window("war"),
    """
    CREATE OR REPLACE VIEW trade_player_xwoba_record AS
    -- Statcast-era only (2015+). xwOBA is the regression-to-mean baseline that
    -- filters BABIP noise out of trade-outcome assessment. Returns NULL for
    -- pre-2015 trades or players without Savant coverage.
    SELECT
        t.trade_event_id,
        t.leg_index,
        t.date,
        t.trade_season,
        t.mlb_player_id,
        t.player_name,
        t.from_team_bref,
        t.to_team_bref,
        prior.est_woba AS xwoba_t_minus_1,
        same.est_woba  AS xwoba_t,
        t1.est_woba    AS xwoba_t_plus_1,
        t2.est_woba    AS xwoba_t_plus_2,
        t3.est_woba    AS xwoba_t_plus_3,
        t4.est_woba    AS xwoba_t_plus_4,
        t5.est_woba    AS xwoba_t_plus_5
    FROM trade_player_unified t
    LEFT JOIN statcast_batting_expected prior
        ON prior.player_id = t.mlb_player_id AND prior.year = t.trade_season - 1
    LEFT JOIN statcast_batting_expected same
        ON same.player_id  = t.mlb_player_id AND same.year  = t.trade_season
    LEFT JOIN statcast_batting_expected t1
        ON t1.player_id    = t.mlb_player_id AND t1.year    = t.trade_season + 1
    LEFT JOIN statcast_batting_expected t2
        ON t2.player_id    = t.mlb_player_id AND t2.year    = t.trade_season + 2
    LEFT JOIN statcast_batting_expected t3
        ON t3.player_id    = t.mlb_player_id AND t3.year    = t.trade_season + 3
    LEFT JOIN statcast_batting_expected t4
        ON t4.player_id    = t.mlb_player_id AND t4.year    = t.trade_season + 4
    LEFT JOIN statcast_batting_expected t5
        ON t5.player_id    = t.mlb_player_id AND t5.year    = t.trade_season + 5
    """,
    _open_window("xwoba"),
    """
    CREATE OR REPLACE VIEW trade_player_xera_record AS
    -- Pitcher analog: xERA windows from Statcast pitching-expected. Lower is
    -- better. Returns NULL for non-pitcher trades or pre-2015 events.
    SELECT
        t.trade_event_id,
        t.leg_index,
        t.date,
        t.trade_season,
        t.mlb_player_id,
        t.player_name,
        t.from_team_bref,
        t.to_team_bref,
        prior.xera AS xera_t_minus_1,
        same.xera  AS xera_t,
        t1.xera    AS xera_t_plus_1,
        t2.xera    AS xera_t_plus_2,
        t3.xera    AS xera_t_plus_3
    FROM trade_player_unified t
    LEFT JOIN statcast_pitching_expected prior
        ON prior.player_id = t.mlb_player_id AND prior.year = t.trade_season - 1
    LEFT JOIN statcast_pitching_expected same
        ON same.player_id  = t.mlb_player_id AND same.year  = t.trade_season
    LEFT JOIN statcast_pitching_expected t1
        ON t1.player_id    = t.mlb_player_id AND t1.year    = t.trade_season + 1
    LEFT JOIN statcast_pitching_expected t2
        ON t2.player_id    = t.mlb_player_id AND t2.year    = t.trade_season + 2
    LEFT JOIN statcast_pitching_expected t3
        ON t3.player_id    = t.mlb_player_id AND t3.year    = t.trade_season + 3
    """,
    _open_window("xera"),
    """
    CREATE OR REPLACE VIEW trade_player_dev_signature AS
    -- Per (trade_event, receiving_team), aggregate the acquired players' pre-trade
    -- 2-year rate-based performance into a unified "acquired-player-quality" signal.
    -- WITHIN-team variation (different trades have different player mixes);
    -- satisfies the D-24 architectural rule against static team features.
    --
    -- Per-player measure (each player contributes ONE value regardless of position):
    --   hitters: avg of (runs_above_avg_off / pa) * 600 over (t-1, t-2), per-600-PA basis
    --   pitchers: avg of (era_plus - 100) / 10 over (t-1, t-2), SD-like deviation from avg
    -- These two are on roughly comparable scales (~-5 to +5 for both elite/replacement).
    --
    -- Per D-11 (components, not aggregate WAR). Pitchers use era_plus which is
    -- era- and park-adjusted with 1871+ coverage. Hitters use runs_above_avg_off
    -- which is offense-only (sidesteps DRS/UZR noise).
    WITH hitter_perf AS (
        SELECT mlb_id, year_id,
               (SUM(runs_above_avg_off) / NULLIF(SUM(pa), 0)) * 600.0 AS off_per_600
        FROM bwar_batting
        WHERE mlb_id IS NOT NULL AND pa >= 30
        GROUP BY mlb_id, year_id
    ),
    pitcher_perf AS (
        SELECT mlb_id, year_id,
               (AVG(era_plus) - 100.0) / 10.0 AS era_plus_dev
        FROM bwar_pitching
        WHERE mlb_id IS NOT NULL AND era_plus IS NOT NULL AND g >= 5
        GROUP BY mlb_id, year_id
    ),
    per_player_unified AS (
        -- Each player contributes one row with one value (hitter OR pitcher; if both,
        -- we average both — two-way players are rare and acceptable noise).
        SELECT
            tpu.trade_event_id,
            tpu.to_team_bref AS receiver_bref,
            tpu.mlb_player_id,
            AVG(COALESCE(h_prior.off_per_600, h_prior2.off_per_600,
                         p_prior.era_plus_dev, p_prior2.era_plus_dev,
                         (h_prior.off_per_600 + p_prior.era_plus_dev) / 2.0)) AS quality_signal,
            -- explicit fallback chain: prefer t-1 if available, else t-2, else other class
            CASE
                WHEN h_prior.off_per_600 IS NOT NULL AND p_prior.era_plus_dev IS NOT NULL
                    THEN (h_prior.off_per_600 + p_prior.era_plus_dev) / 2.0
                WHEN h_prior.off_per_600 IS NOT NULL THEN h_prior.off_per_600
                WHEN p_prior.era_plus_dev IS NOT NULL THEN p_prior.era_plus_dev
                WHEN h_prior2.off_per_600 IS NOT NULL THEN h_prior2.off_per_600
                WHEN p_prior2.era_plus_dev IS NOT NULL THEN p_prior2.era_plus_dev
                ELSE NULL
            END AS pre_trade_quality
        FROM trade_player_unified tpu
        LEFT JOIN hitter_perf h_prior
            ON h_prior.mlb_id = tpu.mlb_player_id
            AND h_prior.year_id = tpu.trade_season - 1
        LEFT JOIN hitter_perf h_prior2
            ON h_prior2.mlb_id = tpu.mlb_player_id
            AND h_prior2.year_id = tpu.trade_season - 2
        LEFT JOIN pitcher_perf p_prior
            ON p_prior.mlb_id = tpu.mlb_player_id
            AND p_prior.year_id = tpu.trade_season - 1
        LEFT JOIN pitcher_perf p_prior2
            ON p_prior2.mlb_id = tpu.mlb_player_id
            AND p_prior2.year_id = tpu.trade_season - 2
        WHERE tpu.to_team_bref IS NOT NULL
        GROUP BY tpu.trade_event_id, tpu.to_team_bref, tpu.mlb_player_id,
                 h_prior.off_per_600, h_prior2.off_per_600,
                 p_prior.era_plus_dev, p_prior2.era_plus_dev
    )
    SELECT
        trade_event_id,
        receiver_bref,
        AVG(pre_trade_quality) AS receiver_acquired_player_quality,
        COUNT(pre_trade_quality) AS n_acquired_with_signal,
        COUNT(*) AS n_acquired_total
    FROM per_player_unified
    GROUP BY trade_event_id, receiver_bref
    """,
    """
    CREATE OR REPLACE VIEW trade_acquired_player_age_trajectory AS
    -- More within-team-variation features per D-24:
    --  - avg experience (years since first MLB season) of acquired players
    --  - avg WAR trajectory (war_t_minus_1 - war_t_minus_2) — improving vs declining
    -- Both vary across trades involving the same team, so they can claim
    -- residual variance against team-cluster intercepts.
    WITH first_season AS (
        SELECT mlb_id, MIN(year_id) AS first_year
        FROM bwar_player_seasons
        WHERE mlb_id IS NOT NULL
        GROUP BY mlb_id
    ),
    season_war AS (
        SELECT mlb_id, year_id, SUM(war) AS war
        FROM bwar_player_seasons
        WHERE mlb_id IS NOT NULL
        GROUP BY mlb_id, year_id
    ),
    per_player AS (
        SELECT
            tpu.trade_event_id,
            tpu.to_team_bref AS receiver_bref,
            (tpu.trade_season - fs.first_year) AS experience,
            (w1.war - w2.war) AS war_trajectory
        FROM trade_player_unified tpu
        LEFT JOIN first_season fs ON fs.mlb_id = tpu.mlb_player_id
        LEFT JOIN season_war w1
            ON w1.mlb_id = tpu.mlb_player_id AND w1.year_id = tpu.trade_season - 1
        LEFT JOIN season_war w2
            ON w2.mlb_id = tpu.mlb_player_id AND w2.year_id = tpu.trade_season - 2
        WHERE tpu.to_team_bref IS NOT NULL
    )
    SELECT
        trade_event_id,
        receiver_bref,
        AVG(experience) AS receiver_acquired_player_avg_experience,
        AVG(war_trajectory) AS receiver_acquired_player_avg_war_trajectory
    FROM per_player
    WHERE experience IS NOT NULL
    GROUP BY trade_event_id, receiver_bref
    """,
    """
    CREATE OR REPLACE VIEW team_regime_assignments AS
    -- Map each (team, season) to a regime_id defined by the top baseball-ops
    -- decision-maker. Priority: President (POBO) > General Manager > fallback.
    -- The regime_id is the team's bref_code concatenated with the decision-maker
    -- name; same name across seasons = same regime. Used to swap team-cluster
    -- random intercepts for (team, regime) clusters in V2-style ablations.
    --
    -- D-28: org-stability decade-split (R-25) showed 90% of variance in per-org
    -- effects is within-team across regimes. Regime-aware clustering is the
    -- methodological fix for that finding.
    --
    -- Coverage: front_office is 2010+ only (D-15). Pre-2010 trades fall back
    -- to the team-only cluster (no regime info available). 2010-2024 is the
    -- regime-control window.
    WITH top_role AS (
        SELECT bref_code, season,
               -- Pick the top-ranking baseball-ops person available per (team, season).
               COALESCE(
                   MAX(CASE WHEN role = 'President' THEN person_name END),
                   MAX(CASE WHEN role = 'General Manager' THEN person_name END),
                   MAX(CASE WHEN role = 'POBO' THEN person_name END)
               ) AS decision_maker,
               MAX(CASE WHEN role = 'President' THEN person_name END) AS president,
               MAX(CASE WHEN role = 'General Manager' THEN person_name END) AS gm
        FROM front_office
        GROUP BY bref_code, season
    )
    SELECT
        bref_code,
        season,
        decision_maker,
        president,
        gm,
        -- Regime identifier: bref_code + decision_maker. Same person across
        -- seasons = same regime. Changes = new regime.
        bref_code || '_' || COALESCE(decision_maker, 'UNKNOWN') AS regime_id
    FROM top_role
    """,
    f"""
    CREATE OR REPLACE VIEW trade_xera_outcome AS
    -- Rate-based pitcher outcome per (trade_event, receiver): mean Δ xERA of
    -- acquired pitchers with Statcast data. xERA inverts the goodness scale
    -- (lower = better), so we store delta_xera where NEGATIVE = improvement.
    SELECT
        t.trade_event_id,
        t.to_team_bref AS receiver_bref,
        AVG(post.xera - prior.xera) AS xera_delta_mean,
        COUNT(*) AS n_pitchers_with_signal
    FROM trade_player_unified t
    JOIN statcast_pitching_expected prior
        ON prior.player_id = t.mlb_player_id AND prior.year = t.trade_season - 1
    JOIN statcast_pitching_expected post
        ON post.player_id = t.mlb_player_id AND post.year = t.trade_season + 1
    WHERE t.to_team_bref IS NOT NULL
      AND t.trade_season < {TRADE_SEAL_FROM}
      AND prior.xera IS NOT NULL AND post.xera IS NOT NULL
    GROUP BY t.trade_event_id, t.to_team_bref
    """,
    f"""
    CREATE OR REPLACE VIEW trade_kpct_outcome AS
    -- Rate-based pitcher outcome per (trade_event, receiver): mean Δ K-pct
    -- percentile rank of acquired pitchers. Higher = more strikeouts.
    SELECT
        t.trade_event_id,
        t.to_team_bref AS receiver_bref,
        AVG(post.k_percent - prior.k_percent) AS kpct_delta_mean,
        COUNT(*) AS n_pitchers_with_signal
    FROM trade_player_unified t
    JOIN statcast_pitcher_percentile_ranks prior
        ON prior.player_id = t.mlb_player_id AND prior.year = t.trade_season - 1
    JOIN statcast_pitcher_percentile_ranks post
        ON post.player_id = t.mlb_player_id AND post.year = t.trade_season + 1
    WHERE t.to_team_bref IS NOT NULL
      AND t.trade_season < {TRADE_SEAL_FROM}
      AND prior.k_percent IS NOT NULL AND post.k_percent IS NOT NULL
    GROUP BY t.trade_event_id, t.to_team_bref
    """,
    """
    CREATE OR REPLACE VIEW trade_xwoba_surplus AS
    -- Rate-based "surplus" per (trade_event, team): xwOBA received minus
    -- xwOBA given up. Same shape as the WAR-based naive baseline surplus
    -- but uses post-trade hitter rate stats. Statcast 2015+ only.
    --
    -- For each (trade_event, team), partition acquired vs given-up players.
    -- Received side: sum of (xwoba_t_plus_1 - xwoba_t_minus_1) for players
    -- this team acquired. Given-up: same sum for players this team sent away.
    -- Surplus = received - given_up. Positive = team gained xwOBA-quality.
    WITH leg_deltas AS (
        SELECT
            w.trade_event_id,
            w.to_team_bref AS team,
            'received' AS side,
            (w.xwoba_t_plus_1 - w.xwoba_t_minus_1) AS delta
        FROM trade_player_xwoba_window w
        WHERE w.xwoba_t_minus_1 IS NOT NULL AND w.xwoba_t_plus_1 IS NOT NULL
          AND w.to_team_bref IS NOT NULL
        UNION ALL
        SELECT
            w.trade_event_id,
            w.from_team_bref AS team,
            'given_up' AS side,
            (w.xwoba_t_plus_1 - w.xwoba_t_minus_1) AS delta
        FROM trade_player_xwoba_window w
        WHERE w.xwoba_t_minus_1 IS NOT NULL AND w.xwoba_t_plus_1 IS NOT NULL
          AND w.from_team_bref IS NOT NULL
    )
    SELECT
        trade_event_id,
        team AS receiver_bref,
        SUM(CASE WHEN side = 'received' THEN delta ELSE 0 END) AS xwoba_received,
        SUM(CASE WHEN side = 'given_up' THEN delta ELSE 0 END) AS xwoba_given_up,
        (SUM(CASE WHEN side = 'received' THEN delta ELSE 0 END)
         - SUM(CASE WHEN side = 'given_up' THEN delta ELSE 0 END)) AS xwoba_surplus,
        COUNT(*) AS n_legs
    FROM leg_deltas
    GROUP BY trade_event_id, team
    """,
    """
    CREATE OR REPLACE VIEW trade_acquired_pitcher_arsenal_features AS
    -- Within-team-variation pitcher features (D-24 compliant), aggregated to
    -- (trade_event, receiver) level. Two features:
    --  - avg K% trajectory: how much each acquired pitcher's K% moved from
    --    t-2 to t-1 (positive = improving going into the trade).
    --  - avg arsenal stability: absolute change in K% from t-2 to t-1 (low =
    --    consistent pitcher; high = volatile recent profile).
    -- Statcast era only. Tested against xwOBA + xERA + K% outcomes in R-24.
    WITH per_pitcher AS (
        SELECT
            t.trade_event_id,
            t.to_team_bref AS receiver_bref,
            t.mlb_player_id,
            (prior.k_percent - prior2.k_percent) AS k_trajectory,
            ABS(prior.k_percent - prior2.k_percent) AS arsenal_volatility
        FROM trade_player_unified t
        LEFT JOIN statcast_pitcher_percentile_ranks prior
            ON prior.player_id = t.mlb_player_id
            AND prior.year = t.trade_season - 1
        LEFT JOIN statcast_pitcher_percentile_ranks prior2
            ON prior2.player_id = t.mlb_player_id
            AND prior2.year = t.trade_season - 2
        WHERE t.to_team_bref IS NOT NULL
          AND prior.k_percent IS NOT NULL
          AND prior2.k_percent IS NOT NULL
    )
    SELECT
        trade_event_id,
        receiver_bref,
        AVG(k_trajectory) AS receiver_acquired_pitcher_k_trajectory,
        AVG(arsenal_volatility) AS receiver_acquired_pitcher_arsenal_volatility
    FROM per_pitcher
    GROUP BY trade_event_id, receiver_bref
    """,
    """
    CREATE OR REPLACE VIEW trade_xwoba_outcome AS
    -- Rate-based aggregate outcome per (trade_event, receiver): mean Δ xwOBA
    -- of acquired hitters with Statcast data both pre- and post-trade.
    -- This is the non-WAR outcome variable for testing R-15's player-quality
    -- finding against a metric that isn't mechanically WAR-derivative (D-25).
    SELECT
        trade_event_id,
        to_team_bref AS receiver_bref,
        AVG(xwoba_t_plus_1 - xwoba_t_minus_1) AS xwoba_delta_mean,
        COUNT(*) AS n_hitters_with_signal
    FROM trade_player_xwoba_window
    WHERE xwoba_t_minus_1 IS NOT NULL
      AND xwoba_t_plus_1 IS NOT NULL
      AND to_team_bref IS NOT NULL
    GROUP BY trade_event_id, to_team_bref
    """,
    """
    CREATE OR REPLACE VIEW trade_origin_dev_cluster AS
    -- Per (trade_event, receiving_team), the average "dev-cluster" score of
    -- the origin teams the receiver acquired players from. R-12/13 found two
    -- camps among analytics-leader orgs:
    --   +1 = HOU, CLE: improvements installed travel with the departed player
    --   -1 = LAD, TBR, SDP, BOS: improvements don't travel; departures drop
    --    0 = everyone else
    -- A receiver who acquires players FROM the +1 cluster should expect those
    -- players to keep their improvement post-trade; from -1, expect dropoff.
    SELECT
        tpu.trade_event_id,
        tpu.to_team_bref AS receiver_bref,
        AVG(CASE
            WHEN tpu.from_team_bref IN ('HOU', 'CLE') THEN 1.0
            WHEN tpu.from_team_bref IN ('LAD', 'TBR', 'SDP', 'BOS') THEN -1.0
            ELSE 0.0
        END) AS receiver_acquired_from_dev_cluster_score,
        COUNT(*) AS n_acquired_players
    FROM trade_player_unified tpu
    WHERE tpu.to_team_bref IS NOT NULL
      AND tpu.from_team_bref IS NOT NULL
    GROUP BY tpu.trade_event_id, tpu.to_team_bref
    """,
    """
    CREATE OR REPLACE VIEW trade_pedigree AS
    -- Per (trade_event, receiving_team), aggregate draft-pick pedigree of
    -- players acquired. Lower pick_number = higher pedigree. Players without
    -- a matching draft record (international FAs, pre-1990 draftees) are
    -- dropped from the aggregate; n_with_pick tells you the coverage.
    SELECT
        tpu.trade_event_id,
        tpu.to_team_bref AS receiver_bref,
        MIN(d.pick_number) AS receiver_best_draft_pick,
        AVG(d.pick_number) AS receiver_avg_draft_pick,
        COUNT(d.pick_number) AS receiver_n_with_pick,
        COUNT(*) AS receiver_n_players
    FROM trade_player_unified tpu
    LEFT JOIN draft_picks d ON d.mlb_player_id = tpu.mlb_player_id
    WHERE tpu.to_team_bref IS NOT NULL
    GROUP BY tpu.trade_event_id, tpu.to_team_bref
    """,
    f"""
    CREATE OR REPLACE VIEW trade_with_context AS
    -- Joins naïve baseline surplus to per-team-season context features for
    -- both receiving and giving sides. This is the row shape the V2 model
    -- fits on: (surplus, receiver_features, giver_features) per trade event.
    SELECT
        nbr.trade_event_id,
        nbr.trade_season,
        nbr.outcome_window_years,
        nbr.team_bref AS receiver_bref,
        CASE WHEN nbr.trade_season < {TRADE_SEAL_FROM} THEN nbr.surplus END AS surplus,
        CASE WHEN nbr.trade_season < {TRADE_SEAL_FROM} THEN nbr.war_received END AS war_received,
        CASE WHEN nbr.trade_season < {TRADE_SEAL_FROM} THEN nbr.war_given_up END AS war_given_up,
        tsf.prior_year_war AS receiver_prior_year_war,
        tsf.org_dev_fit_pitching AS receiver_dev_fit_pitching,
        tsf.org_dev_fit_hitting AS receiver_dev_fit_hitting,
        tsf.prior_year_wins AS receiver_prior_year_wins,
        tsf.prior_year_pyth_pct AS receiver_prior_year_pyth_pct,
        tsf.org_pitcher_k_jump_3yr AS receiver_org_pitcher_k_jump_3yr,
        tsf.org_hitter_xwoba_jump_3yr AS receiver_org_hitter_xwoba_jump_3yr,
        tsf.coach_hitter_xwoba_jump_3yr AS receiver_coach_hitter_xwoba_jump_3yr,
        tsf.tech_adoption_lead_years AS receiver_tech_adoption_lead_years,
        tsf.alumni_network_score AS receiver_alumni_network_score,
        tsf.org_pitcher_k_jump_recency_bias AS receiver_org_pitcher_k_jump_recency_bias,
        tsf.reliever_leverage_ge_1_5_pct AS receiver_reliever_leverage_ge_1_5_pct,
        tsf.platoon_woba_diff AS receiver_platoon_woba_diff,
        tp.receiver_best_draft_pick,
        tp.receiver_avg_draft_pick,
        tdc.receiver_acquired_from_dev_cluster_score,
        pds.receiver_acquired_player_quality,
        pat.receiver_acquired_player_avg_experience,
        pat.receiver_acquired_player_avg_war_trajectory,
        pa.receiver_acquired_pitcher_k_trajectory,
        pa.receiver_acquired_pitcher_arsenal_volatility
    FROM naive_baseline_results nbr
    LEFT JOIN team_season_features tsf
        ON tsf.bref_code = nbr.team_bref
        AND tsf.season = nbr.trade_season
    LEFT JOIN trade_pedigree tp
        ON tp.trade_event_id = nbr.trade_event_id
        AND tp.receiver_bref = nbr.team_bref
    LEFT JOIN trade_origin_dev_cluster tdc
        ON tdc.trade_event_id = nbr.trade_event_id
        AND tdc.receiver_bref = nbr.team_bref
    LEFT JOIN trade_player_dev_signature pds
        ON pds.trade_event_id = nbr.trade_event_id
        AND pds.receiver_bref = nbr.team_bref
    LEFT JOIN trade_acquired_player_age_trajectory pat
        ON pat.trade_event_id = nbr.trade_event_id
        AND pat.receiver_bref = nbr.team_bref
    LEFT JOIN trade_acquired_pitcher_arsenal_features pa
        ON pa.trade_event_id = nbr.trade_event_id
        AND pa.receiver_bref = nbr.team_bref
    """,
    """
    CREATE OR REPLACE VIEW trade_player_arsenal_record AS
    -- Pitcher-arsenal percentile ranks at T-1 and T+1. The "did the receiving
    -- team's dev system change this pitcher's arsenal" question lives here.
    -- Higher percentile = better. Statcast-era only.
    SELECT
        t.trade_event_id,
        t.leg_index,
        t.date,
        t.trade_season,
        t.mlb_player_id,
        t.player_name,
        t.from_team_bref,
        t.to_team_bref,
        prior.fb_velocity   AS fb_velocity_t_minus_1,
        post.fb_velocity    AS fb_velocity_t_plus_1,
        prior.fb_spin       AS fb_spin_t_minus_1,
        post.fb_spin        AS fb_spin_t_plus_1,
        prior.curve_spin    AS curve_spin_t_minus_1,
        post.curve_spin     AS curve_spin_t_plus_1,
        prior.k_percent     AS k_percent_t_minus_1,
        post.k_percent      AS k_percent_t_plus_1,
        prior.bb_percent    AS bb_percent_t_minus_1,
        post.bb_percent     AS bb_percent_t_plus_1,
        prior.whiff_percent AS whiff_percent_t_minus_1,
        post.whiff_percent  AS whiff_percent_t_plus_1,
        prior.chase_percent AS chase_percent_t_minus_1,
        post.chase_percent  AS chase_percent_t_plus_1
    FROM trade_player_unified t
    LEFT JOIN statcast_pitcher_percentile_ranks prior
        ON prior.player_id = t.mlb_player_id AND prior.year = t.trade_season - 1
    LEFT JOIN statcast_pitcher_percentile_ranks post
        ON post.player_id  = t.mlb_player_id AND post.year  = t.trade_season + 1
    """,
    _open_window("arsenal"),
    """
    CREATE OR REPLACE VIEW trade_player_demographics AS
    -- Each trade leg joined to real demographic data from mlb_people +
    -- chadwick_register. Replaces the years-since-debut age proxy used in
    -- R-13/R-25/R-27/R-29/R-30 with actual age at trade time.
    --
    -- prefers mlb_people.birth_date (96.6% coverage) over chadwick's birth_year/month/day.
    -- birth_country lets us cleanly tag international vs domestic without the
    -- post-1995-not-in-draft-picks heuristic from R-31.
    SELECT
        t.trade_event_id,
        t.leg_index,
        t.trade_season,
        t.mlb_player_id,
        t.player_name,
        t.from_team_bref,
        t.to_team_bref,
        COALESCE(mp.birth_date, MAKE_DATE(
            COALESCE(cr.birth_year, 1900),
            COALESCE(cr.birth_month, 7),
            COALESCE(cr.birth_day, 1)
        )) AS birth_date,
        COALESCE(mp.birth_country, '?') AS birth_country,
        (t.trade_season - COALESCE(EXTRACT(YEAR FROM mp.birth_date)::INTEGER, cr.birth_year))
            AS age_at_trade,
        mp.bat_side,
        mp.pitch_hand,
        mp.primary_position_code,
        mp.primary_position_type,
        mp.height_inches,
        mp.weight_lbs,
        mp.mlb_debut_date,
        CASE WHEN COALESCE(mp.birth_country, 'USA') NOT IN ('USA', 'Puerto Rico')
             THEN 1 ELSE 0 END AS is_international_born
    FROM trade_player_unified t
    LEFT JOIN mlb_people mp ON mp.mlb_player_id = t.mlb_player_id
    LEFT JOIN chadwick_register cr ON cr.mlb_player_id = t.mlb_player_id
    """,
    """
    CREATE OR REPLACE VIEW trade_receiver_demographic_mix AS
    -- Per (trade_event, receiver) aggregate of the acquired-player demographics.
    -- Adds within-team-variation features (D-24 compliant): avg age at trade,
    -- proportion left-handed bat side, proportion international-born, position mix.
    SELECT
        trade_event_id,
        to_team_bref AS receiver_bref,
        AVG(age_at_trade) AS avg_age_at_trade,
        STDDEV_SAMP(age_at_trade) AS age_stddev,
        SUM(CASE WHEN bat_side = 'L' THEN 1 ELSE 0 END)::DOUBLE / COUNT(*)
            AS pct_left_handed_bat,
        SUM(CASE WHEN pitch_hand = 'L' THEN 1 ELSE 0 END)::DOUBLE / COUNT(*)
            AS pct_left_handed_pitch,
        SUM(is_international_born)::DOUBLE / COUNT(*) AS pct_international_born,
        SUM(CASE WHEN primary_position_type = 'Pitcher' THEN 1 ELSE 0 END)::DOUBLE
            / NULLIF(COUNT(*), 0) AS pct_pitchers,
        AVG(height_inches) AS avg_height_inches,
        AVG(weight_lbs) AS avg_weight_lbs,
        COUNT(*) AS n_players
    FROM trade_player_demographics
    WHERE to_team_bref IS NOT NULL
    GROUP BY trade_event_id, to_team_bref
    """,
    """
    CREATE OR REPLACE VIEW trade_player_pitch_movement_record AS
    -- Per trade leg, the acquired pitcher's pitch arsenal physics at T-1 vs T+1
    -- (Statcast 2015+ only). Lets us test whether the pitcher's intrinsic stuff
    -- changed pre/post-trade — separates dev-fit from RTM.
    SELECT
        t.trade_event_id,
        t.leg_index,
        t.trade_season,
        t.mlb_player_id,
        t.player_name,
        t.from_team_bref,
        t.to_team_bref,
        pm_prior.pitch_type,
        pm_prior.avg_speed AS speed_t_minus_1,
        pm_post.avg_speed  AS speed_t_plus_1,
        pm_prior.vertical_break_inches AS vert_break_t_minus_1,
        pm_post.vertical_break_inches  AS vert_break_t_plus_1,
        pm_prior.horizontal_break_inches AS horiz_break_t_minus_1,
        pm_post.horizontal_break_inches  AS horiz_break_t_plus_1,
        pm_prior.pitch_usage_pct AS usage_t_minus_1,
        pm_post.pitch_usage_pct  AS usage_t_plus_1
    FROM trade_player_unified t
    JOIN statcast_pitch_movement pm_prior
        ON pm_prior.player_id = t.mlb_player_id
        AND pm_prior.year = t.trade_season - 1
    JOIN statcast_pitch_movement pm_post
        ON pm_post.player_id = t.mlb_player_id
        AND pm_post.year = t.trade_season + 1
        AND pm_post.pitch_type = pm_prior.pitch_type
    """,
    _open_window("pitch_movement"),
    """
    CREATE OR REPLACE VIEW team_season_run_environment AS
    -- Per (team, season): average runs per game scored at home vs road games
    -- using Retrosheet game logs. Park-factor candidate baseline.
    WITH home_runs_scored AS (
        SELECT home_team_bref AS team, season, park_id,
               AVG(home_score) AS avg_runs_scored_home,
               AVG(visitor_score) AS avg_runs_allowed_home,
               COUNT(*) AS home_games
        FROM game_logs
        WHERE home_score IS NOT NULL AND visitor_score IS NOT NULL
        GROUP BY home_team_bref, season, park_id
    ),
    road_runs_scored AS (
        SELECT visitor_team_bref AS team, season,
               AVG(visitor_score) AS avg_runs_scored_road,
               AVG(home_score) AS avg_runs_allowed_road,
               COUNT(*) AS road_games
        FROM game_logs
        WHERE home_score IS NOT NULL AND visitor_score IS NOT NULL
        GROUP BY visitor_team_bref, season
    )
    SELECT
        h.team,
        h.season,
        h.park_id,
        h.avg_runs_scored_home,
        h.avg_runs_allowed_home,
        h.home_games,
        r.avg_runs_scored_road,
        r.avg_runs_allowed_road,
        r.road_games,
        (h.avg_runs_scored_home + h.avg_runs_allowed_home)
            / NULLIF((r.avg_runs_scored_road + r.avg_runs_allowed_road), 0)
            AS park_factor_raw
    FROM home_runs_scored h
    LEFT JOIN road_runs_scored r
        ON r.team = h.team AND r.season = h.season
    """,
    """
    CREATE OR REPLACE VIEW milb_player_season_aggregate AS
    -- Collapse multi-stint MiLB rows to one row per (player, season, group)
    -- at the HIGHEST level the player reached that year. Highest = lowest
    -- sport_id (11=AAA, 12=AA, 13=Hi-A, 14=Lo-A). Aggregate stats are PA-
    -- weighted within that level.
    WITH best_level AS (
        SELECT mlb_player_id, season, group_name, MIN(sport_id) AS top_sport_id
        FROM milb_player_seasons
        GROUP BY mlb_player_id, season, group_name
    )
    SELECT
        m.mlb_player_id,
        m.season,
        m.group_name,
        m.sport_id AS top_sport_id,
        SUM(m.plate_appearances) AS pa,
        SUM(m.at_bats) AS ab,
        SUM(m.hits) AS hits,
        SUM(m.home_runs) AS hr,
        SUM(m.strikeouts) AS k,
        SUM(m.walks) AS bb,
        -- PA-weighted OPS (some rows have NULL OPS — drop those).
        SUM(m.ops * m.plate_appearances) / NULLIF(SUM(
            CASE WHEN m.ops IS NOT NULL THEN m.plate_appearances ELSE 0 END
        ), 0) AS ops_pa_weighted,
        AVG(m.age) AS age,
        SUM(m.innings_pitched) AS ip,
        SUM(m.era * m.innings_pitched) / NULLIF(SUM(
            CASE WHEN m.era IS NOT NULL THEN m.innings_pitched ELSE 0 END
        ), 0) AS era_ip_weighted
    FROM milb_player_seasons m
    INNER JOIN best_level bl
        ON bl.mlb_player_id = m.mlb_player_id
        AND bl.season = m.season
        AND bl.group_name = m.group_name
        AND bl.top_sport_id = m.sport_id
    GROUP BY m.mlb_player_id, m.season, m.group_name, m.sport_id
    """,
    """
    CREATE OR REPLACE VIEW trade_acquired_milb_quality AS
    -- Per (trade_event, receiver): aggregate MiLB-quality signal for the
    -- acquired players, using the prior-season stats at their highest level.
    -- Level multiplier reflects how MLB-translatable performance at each
    -- level is (rough MLE-style weighting). MiLB age-vs-level signal kept
    -- as a separate column.
    WITH leveled AS (
        SELECT
            t.trade_event_id,
            t.to_team_bref AS receiver_bref,
            t.mlb_player_id,
            t.trade_season,
            a.top_sport_id,
            a.pa,
            a.ip,
            a.ops_pa_weighted,
            a.era_ip_weighted,
            a.age,
            CASE a.top_sport_id
                WHEN 11 THEN 1.00  -- AAA
                WHEN 12 THEN 0.85  -- AA
                WHEN 13 THEN 0.70  -- Hi-A
                WHEN 14 THEN 0.55  -- Lo-A
                ELSE 0.40
            END AS level_mult,
            CASE a.top_sport_id
                WHEN 11 THEN 25  -- typical AAA age
                WHEN 12 THEN 23
                WHEN 13 THEN 21
                WHEN 14 THEN 20
                ELSE 22
            END AS expected_age
        FROM trade_player_unified t
        LEFT JOIN milb_player_season_aggregate a
            ON a.mlb_player_id = t.mlb_player_id
            AND a.season = t.trade_season - 1
        WHERE t.to_team_bref IS NOT NULL
    ),
    per_player AS (
        SELECT
            trade_event_id, receiver_bref,
            CASE WHEN pa >= 50 THEN ops_pa_weighted * level_mult END AS hit_quality,
            CASE WHEN ip >= 20 AND era_ip_weighted > 0
                THEN (5.00 / era_ip_weighted) * level_mult END AS pitch_quality,
            CASE WHEN COALESCE(pa, ip) IS NOT NULL
                THEN expected_age - age END AS age_advantage,
            top_sport_id
        FROM leveled
    )
    SELECT
        trade_event_id,
        receiver_bref,
        AVG(hit_quality) AS receiver_acquired_milb_hit_quality,
        AVG(pitch_quality) AS receiver_acquired_milb_pitch_quality,
        AVG(age_advantage) AS receiver_acquired_milb_age_advantage,
        MIN(top_sport_id) AS receiver_acquired_milb_highest_level,
        COUNT(top_sport_id) AS receiver_acquired_n_with_milb_data
    FROM per_player
    GROUP BY trade_event_id, receiver_bref
    """,
    """
    CREATE OR REPLACE VIEW trade_acquired_player_pedigree AS
    -- Per (trade_event, receiver) aggregate of acquired-player career awards
    -- (strictly prior to the trade season — no leakage). Awards count as a
    -- proxy for scouting / front-office consensus on player pedigree, which
    -- is orthogonal to recent-season WAR (player_quality). Major-only awards
    -- (MVP / Cy Young / ROY / All-Star / Gold Glove / Silver Slugger / HoF /
    -- LCS-MVP / WS-MVP) — we ignore the noisy MoY / monthly votes.
    WITH major_awards AS (
        SELECT player_id, season, award_id
        FROM mlb_awards
        WHERE award_id IN (
            'ALMVP', 'NLMVP', 'ALCY', 'NLCY', 'ALROY', 'NLROY',
            'ALGG', 'NLGG', 'ALSS', 'NLSS',
            'ALCSMVP', 'NLCSMVP', 'WSMVP', 'MLBHOF'
        )
    ),
    player_award_counts AS (
        SELECT t.trade_event_id, t.to_team_bref AS receiver_bref,
               t.mlb_player_id,
               COALESCE(SUM(CASE WHEN ma.season < t.trade_season THEN 1 ELSE 0 END), 0)
                   AS prior_award_count
        FROM trade_player_unified t
        LEFT JOIN major_awards ma ON ma.player_id = t.mlb_player_id
        WHERE t.to_team_bref IS NOT NULL
        GROUP BY t.trade_event_id, t.to_team_bref, t.mlb_player_id, t.trade_season
    )
    SELECT
        trade_event_id,
        receiver_bref,
        AVG(prior_award_count)::DOUBLE AS avg_prior_awards,
        MAX(prior_award_count)::DOUBLE AS max_prior_awards,
        SUM(CASE WHEN prior_award_count > 0 THEN 1 ELSE 0 END)::DOUBLE
            / NULLIF(COUNT(*), 0) AS pct_awarded_players
    FROM player_award_counts
    GROUP BY trade_event_id, receiver_bref
    """,
    """
    CREATE OR REPLACE VIEW team_season_payroll_context AS
    -- Per (team, season): payroll as pct of luxury-tax threshold + 3yr trend.
    -- Threshold hard-coded per collective bargaining agreement.
    -- payroll_pct_of_cap: how much of the budget is committed (0=empty, 1=at cap)
    -- payroll_trend_3yr: normalized 3yr payroll growth (positive = increasing spend)
    WITH luxury_cap AS (
        SELECT * FROM (VALUES
            (2011, 178000000), (2012, 178000000), (2013, 178000000),
            (2014, 189000000), (2015, 189000000), (2016, 189000000),
            (2017, 195000000), (2018, 197000000), (2019, 206000000),
            (2020, 208000000), (2021, 210000000), (2022, 230000000),
            (2023, 233000000), (2024, 237000000), (2025, 241000000)
        ) AS t(season, threshold)
    )
    SELECT
        stp.team_bref,
        stp.season,
        stp.total_payroll,
        lc.threshold AS luxury_tax_threshold,
        stp.total_payroll / NULLIF(lc.threshold, 0) AS payroll_pct_of_cap,
        (stp.total_payroll - stp3.total_payroll)
            / NULLIF(stp3.total_payroll, 0) AS payroll_trend_3yr
    FROM spotrac_team_payroll stp
    LEFT JOIN luxury_cap lc ON lc.season = stp.season
    LEFT JOIN spotrac_team_payroll stp3
        ON stp3.team_bref = stp.team_bref
        AND stp3.season   = stp.season - 3
    """,
    # D-42: Origin year-to-date WAR for acquired players (R-61).
    # Uses the bWAR stint with the FROM team in the trade_season to capture
    # within-season form. For deadline trades this is the pre-trade partial season;
    # for offseason trades it is the prior team's full season (same year as trade_season
    # for players traded before the season ends) or zero if no stint exists.
    # Catches Correa 2025: T-1 quality = 3.65 WAR (2024), but origin YTD = 0.14 WAR.
    """
    CREATE OR REPLACE VIEW trade_acquired_origin_ytd_war AS
    WITH per_player AS (
        SELECT
            tpu.trade_event_id,
            tpu.to_team_bref AS receiver_bref,
            COALESCE(bb.war, bp.war, 0.0) AS origin_ytd_war
        FROM trade_player_unified tpu
        LEFT JOIN bwar_player_seasons bb
            ON bb.role = 'B'
            AND bb.mlb_id   = tpu.mlb_player_id
            AND bb.year_ID  = tpu.trade_season
            AND bb.team_ID  = tpu.from_team_bref
        LEFT JOIN bwar_player_seasons bp
            ON bp.role = 'P'
            AND bp.mlb_id   = tpu.mlb_player_id
            AND bp.year_ID  = tpu.trade_season
            AND bp.team_ID  = tpu.from_team_bref
        WHERE tpu.to_team_bref  IS NOT NULL
          AND tpu.from_team_bref IS NOT NULL
          AND tpu.from_team_bref != tpu.to_team_bref
    )
    SELECT
        trade_event_id,
        receiver_bref,
        AVG(origin_ytd_war) AS receiver_acquired_origin_ytd_war
    FROM per_player
    GROUP BY trade_event_id, receiver_bref
    """,
    # D-44: WAR trajectory acceleration — second derivative of WAR curve (R-63).
    # acceleration = [W(T-1) - W(T-2)] - [W(T-2) - W(T-3)] = W(T-1) - 2*W(T-2) + W(T-3).
    # Negative = declining faster each year (accelerating collapse).
    # Catches Semien: trajectory -3.2 (1st deriv), acceleration adding further signal.
    """
    CREATE OR REPLACE VIEW trade_acquired_war_acceleration AS
    WITH season_war AS (
        SELECT mlb_id, year_id, SUM(war) AS war
        FROM bwar_player_seasons
        WHERE mlb_id IS NOT NULL
        GROUP BY mlb_id, year_id
    ),
    per_player AS (
        SELECT
            tpu.trade_event_id,
            tpu.to_team_bref AS receiver_bref,
            (w1.war - 2.0 * w2.war + w3.war) AS war_acceleration
        FROM trade_player_unified tpu
        LEFT JOIN season_war w1
            ON w1.mlb_id = tpu.mlb_player_id AND w1.year_id = tpu.trade_season - 1
        LEFT JOIN season_war w2
            ON w2.mlb_id = tpu.mlb_player_id AND w2.year_id = tpu.trade_season - 2
        LEFT JOIN season_war w3
            ON w3.mlb_id = tpu.mlb_player_id AND w3.year_id = tpu.trade_season - 3
        WHERE tpu.to_team_bref IS NOT NULL
    )
    SELECT
        trade_event_id,
        receiver_bref,
        AVG(war_acceleration) AS receiver_acquired_war_acceleration
    FROM per_player
    WHERE war_acceleration IS NOT NULL
    GROUP BY trade_event_id, receiver_bref
    """,
    # FG alternate outcome views — metric-agnostic claim (wRC+, FIP, xFIP, SIERA).
    # FG batting leaders keyed on mlbam_id (100% populated after last ingest, 2010-2024).
    f"""
    CREATE OR REPLACE VIEW trade_fg_wrc_outcome AS
    SELECT
        t.trade_event_id,
        t.to_team_bref AS receiver_bref,
        AVG(post.wrc_plus - prior.wrc_plus) AS wrc_delta_mean,
        COUNT(*) AS n_batters_with_signal
    FROM trade_player_unified t
    JOIN fangraphs_batting_leaders prior
        ON prior.mlbam_id = t.mlb_player_id AND prior.season = t.trade_season - 1
    JOIN fangraphs_batting_leaders post
        ON post.mlbam_id  = t.mlb_player_id AND post.season  = t.trade_season + 1
    WHERE t.to_team_bref IS NOT NULL
      AND t.trade_season < {TRADE_SEAL_FROM}
      AND prior.wrc_plus IS NOT NULL AND post.wrc_plus IS NOT NULL
    GROUP BY t.trade_event_id, t.to_team_bref
    """,
    f"""
    CREATE OR REPLACE VIEW trade_fg_fip_outcome AS
    SELECT
        t.trade_event_id,
        t.to_team_bref AS receiver_bref,
        AVG(post.fip - prior.fip) AS fip_delta_mean,
        COUNT(*) AS n_pitchers_with_signal
    FROM trade_player_unified t
    JOIN fangraphs_pitching_leaders prior
        ON prior.mlbam_id = t.mlb_player_id AND prior.season = t.trade_season - 1
    JOIN fangraphs_pitching_leaders post
        ON post.mlbam_id  = t.mlb_player_id AND post.season  = t.trade_season + 1
    WHERE t.to_team_bref IS NOT NULL
      AND t.trade_season < {TRADE_SEAL_FROM}
      AND prior.fip IS NOT NULL AND post.fip IS NOT NULL
    GROUP BY t.trade_event_id, t.to_team_bref
    """,
    f"""
    CREATE OR REPLACE VIEW trade_fg_xfip_outcome AS
    SELECT
        t.trade_event_id,
        t.to_team_bref AS receiver_bref,
        AVG(post.xfip - prior.xfip) AS xfip_delta_mean,
        COUNT(*) AS n_pitchers_with_signal
    FROM trade_player_unified t
    JOIN fangraphs_pitching_leaders prior
        ON prior.mlbam_id = t.mlb_player_id AND prior.season = t.trade_season - 1
    JOIN fangraphs_pitching_leaders post
        ON post.mlbam_id  = t.mlb_player_id AND post.season  = t.trade_season + 1
    WHERE t.to_team_bref IS NOT NULL
      AND t.trade_season < {TRADE_SEAL_FROM}
      AND prior.xfip IS NOT NULL AND post.xfip IS NOT NULL
    GROUP BY t.trade_event_id, t.to_team_bref
    """,
    f"""
    CREATE OR REPLACE VIEW trade_fg_siera_outcome AS
    SELECT
        t.trade_event_id,
        t.to_team_bref AS receiver_bref,
        AVG(post.siera - prior.siera) AS siera_delta_mean,
        COUNT(*) AS n_pitchers_with_signal
    FROM trade_player_unified t
    JOIN fangraphs_pitching_leaders prior
        ON prior.mlbam_id = t.mlb_player_id AND prior.season = t.trade_season - 1
    JOIN fangraphs_pitching_leaders post
        ON post.mlbam_id  = t.mlb_player_id AND post.season  = t.trade_season + 1
    WHERE t.to_team_bref IS NOT NULL
      AND t.trade_season < {TRADE_SEAL_FROM}
      AND prior.siera IS NOT NULL AND post.siera IS NOT NULL
    GROUP BY t.trade_event_id, t.to_team_bref
    """,
    f"""
    CREATE OR REPLACE VIEW naive_baseline_open AS
    -- naive_baseline_results without the sealed trades: for averages and comparisons.
    SELECT * FROM naive_baseline_results WHERE trade_season < {TRADE_SEAL_FROM}
    """,
    # FV consensus view: TJStats + MLB Pipeline (MLBAM-keyed sources only).
    # FG Board excluded — name-matched, not MLBAM-keyed.
    # Mostly NULL for pre-2026 trades; contributes to V3 forward-scoring mode.
    # NULL imputed with training-mean fill in _split_and_impute.
    """
    CREATE OR REPLACE VIEW trade_acquired_fv_consensus AS
    WITH player_fv AS (
        SELECT player_id::INTEGER AS mlbam_id, AVG(fv) AS fv_tjstats
        FROM tjstats_prospect_rankings
        WHERE fetched_at = (SELECT MAX(fetched_at) FROM tjstats_prospect_rankings)
        GROUP BY player_id
    ),
    pipeline_fv AS (
        SELECT mlbam_id, overall_grade AS fv_pipeline
        FROM mlb_pipeline_prospects
        WHERE fetched_at = (SELECT MAX(fetched_at) FROM mlb_pipeline_prospects)
          AND overall_grade IS NOT NULL
    ),
    per_acquired AS (
        SELECT
            tpu.trade_event_id,
            tpu.to_team_bref AS receiver_bref,
            (COALESCE(pf.fv_tjstats, 0.0) + COALESCE(pp.fv_pipeline, 0.0))
                / NULLIF((CASE WHEN pf.fv_tjstats IS NOT NULL THEN 1 ELSE 0 END
                         + CASE WHEN pp.fv_pipeline IS NOT NULL THEN 1 ELSE 0 END), 0)
                AS consensus_fv,
            ABS(COALESCE(pf.fv_tjstats, 0.0) - COALESCE(pp.fv_pipeline, 0.0))
                AS fv_divergence
        FROM trade_player_unified tpu
        LEFT JOIN player_fv pf ON pf.mlbam_id = tpu.mlb_player_id
        LEFT JOIN pipeline_fv pp ON pp.mlbam_id = tpu.mlb_player_id
        WHERE tpu.to_team_bref IS NOT NULL
    )
    SELECT
        trade_event_id,
        receiver_bref,
        AVG(consensus_fv) AS receiver_acquired_consensus_fv,
        MAX(consensus_fv) AS receiver_acquired_max_consensus_fv,
        AVG(fv_divergence) AS receiver_acquired_fv_divergence
    FROM per_acquired
    GROUP BY trade_event_id, receiver_bref
    """,
    """
    CREATE OR REPLACE VIEW trade_acquired_player_exitvelo AS
    -- Statcast-era only (2015+). Per-trade, per-receiver aggregate of acquired
    -- hitters' exit-velocity profile at T-1. NULLs for pitcher-only trades or
    -- pre-2015 events.
    SELECT
        t.trade_event_id,
        t.to_team_bref AS receiver_bref,
        AVG(ev.avg_hit_speed) AS receiver_acquired_avg_exit_speed,
        AVG(ev.brl_percent)   AS receiver_acquired_barrel_rate
    FROM trade_player_unified t
    LEFT JOIN statcast_batter_exitvelo_barrels ev
        ON ev.player_id = t.mlb_player_id
        AND ev.year = t.trade_season - 1
    WHERE t.to_team_bref IS NOT NULL
    GROUP BY t.trade_event_id, t.to_team_bref
    """,
    """
    CREATE OR REPLACE VIEW trade_acquired_player_sprint AS
    -- Statcast-era only (2015+). Per-trade, per-receiver aggregate of acquired
    -- players' sprint speed at T-1. Applies to all positions (sprint_speed
    -- covers pitchers too); NULLs where Statcast has no coverage.
    SELECT
        t.trade_event_id,
        t.to_team_bref AS receiver_bref,
        AVG(ss.sprint_speed) AS receiver_acquired_sprint_speed
    FROM trade_player_unified t
    LEFT JOIN statcast_sprint_speed ss
        ON ss.player_id = t.mlb_player_id
        AND ss.year = t.trade_season - 1
    WHERE t.to_team_bref IS NOT NULL
    GROUP BY t.trade_event_id, t.to_team_bref
    """,
    """
    CREATE OR REPLACE VIEW trade_acquired_catcher_poptime AS
    -- Statcast catcher pop-time at T-1. maxeff_arm_2b_3b_sba is the combined
    -- 2b/3b attempt-weighted effective arm — the standard "pop time" metric.
    -- NULL for trades with no catchers or pre-2015 events.
    SELECT
        t.trade_event_id,
        t.to_team_bref AS receiver_bref,
        AVG(cp.maxeff_arm_2b_3b_sba) AS receiver_acquired_catcher_poptime
    FROM trade_player_unified t
    LEFT JOIN statcast_catcher_poptime cp
        ON cp.player_id = t.mlb_player_id
        AND cp.year = t.trade_season - 1
    WHERE t.to_team_bref IS NOT NULL
    GROUP BY t.trade_event_id, t.to_team_bref
    """,
    """
    CREATE OR REPLACE VIEW trade_acquired_outfielder_jump AS
    -- Statcast outfielder OAA at T-1. outs_above_average aggregates burst,
    -- reaction, routing, and bootup — the catch-probability fielding metric.
    -- NULL for trades with no outfielders or pre-2016 events.
    SELECT
        t.trade_event_id,
        t.to_team_bref AS receiver_bref,
        AVG(oj.outs_above_average) AS receiver_acquired_outfielder_oaa
    FROM trade_player_unified t
    LEFT JOIN statcast_outfielder_jump oj
        ON oj.player_id = t.mlb_player_id
        AND oj.year = t.trade_season - 1
    WHERE t.to_team_bref IS NOT NULL
    GROUP BY t.trade_event_id, t.to_team_bref
    """,
    """
    CREATE OR REPLACE VIEW trade_acquired_milb_tjbat AS
    -- TJStats tjbat+ for acquired players at T-1 (MiLB context).
    -- tjbat+ > 100 = above-average hitter relative to level peers.
    -- player_id in tjstats_tjbat is VARCHAR (MLBAM); cast for join.
    -- Multiple levels per player-season are averaged.
    SELECT
        t.trade_event_id,
        t.to_team_bref AS receiver_bref,
        AVG(tb.tjbat_plus) AS receiver_acquired_milb_tjbat_plus
    FROM trade_player_unified t
    LEFT JOIN tjstats_tjbat tb
        ON tb.player_id = t.mlb_player_id::VARCHAR
        AND tb.season = t.trade_season - 1
    WHERE t.to_team_bref IS NOT NULL
    GROUP BY t.trade_event_id, t.to_team_bref
    """,
    # D-45: Receiving team 3-year rolling park factor (R-64).
    # Aggregates multi-park seasons by home_games weight; 3-year rolling average
    # reduces single-season noise. Indexed at 1.0 = neutral.
    # BOS Fenway ~1.10, SFG Oracle ~0.93 — captures the full Devers park shift.
    """
    CREATE OR REPLACE VIEW team_park_factor AS
    WITH yearly AS (
        SELECT
            team,
            season,
            SUM(park_factor_raw * home_games) / NULLIF(SUM(home_games), 0) AS park_factor_yr
        FROM team_season_run_environment
        WHERE park_factor_raw IS NOT NULL AND home_games >= 10
        GROUP BY team, season
    )
    SELECT
        team,
        season,
        AVG(park_factor_yr) OVER (
            PARTITION BY team
            ORDER BY season
            ROWS BETWEEN 2 PRECEDING AND CURRENT ROW
        ) AS receiver_park_factor_3yr
    FROM yearly
    """,
    """
    CREATE OR REPLACE VIEW trade_acquired_prospect_fv AS
    -- A4 fix: join on FG-id bridge (chadwick) where available; fall back to
    -- name-norm only when chadwick lacks a fangraphs_id for that player.
    -- Average over MATCHED rows only (no COALESCE to 0) so the model can
    -- distinguish "no prospects received" from "prospects with unknown FV."
    -- The board is last season's: this season's may have come out after the trade (A3-10).
    WITH name_norm AS (
        SELECT mlb_player_id,
               regexp_replace(lower(trim(player_name)), '[^a-z0-9 ]', '', 'g')
                   AS name_norm_key
        FROM trade_player_unified
        WHERE mlb_player_id IS NOT NULL
    ),
    ranked AS (
        -- ID-bridge path (preferred): prospect_rankings.fangraphs_player_id
        -- → chadwick_register.fangraphs_id → mlb_player_id
        SELECT
            tpu.trade_event_id,
            tpu.trade_season,
            tpu.to_team_bref     AS receiver_bref,
            pr.fv,
            'id_bridge'          AS match_method
        FROM trade_player_unified tpu
        JOIN chadwick_register cr
            ON cr.mlb_player_id  = tpu.mlb_player_id
            AND cr.fangraphs_id  IS NOT NULL
        JOIN prospect_rankings pr
            ON pr.fangraphs_player_id = cr.fangraphs_id
            AND pr.rank_year          = tpu.trade_season - 1
        WHERE tpu.to_team_bref IS NOT NULL

        UNION ALL

        -- Name-norm fallback: only for players where chadwick has no fangraphs_id
        SELECT
            tpu.trade_event_id,
            tpu.trade_season,
            tpu.to_team_bref     AS receiver_bref,
            pr.fv,
            'name_norm'          AS match_method
        FROM trade_player_unified tpu
        JOIN prospect_rankings pr
            ON pr.rank_year       = tpu.trade_season - 1
            AND pr.player_name_norm
                = regexp_replace(lower(trim(tpu.player_name)), '[^a-z0-9 ]', '', 'g')
        LEFT JOIN chadwick_register cr
            ON cr.mlb_player_id = tpu.mlb_player_id
            AND cr.fangraphs_id IS NOT NULL
        WHERE tpu.to_team_bref IS NOT NULL
          AND cr.mlb_player_id IS NULL
    ),
    deduped AS (
        -- Guard against double-counting if both paths match the same prospect.
        SELECT DISTINCT trade_event_id, trade_season, receiver_bref, fv, match_method
        FROM ranked
    )
    SELECT
        d.trade_event_id,
        d.receiver_bref,
        AVG(d.fv)::DOUBLE                          AS receiver_acquired_avg_fv,
        MAX(d.fv)::INTEGER                         AS receiver_acquired_max_fv,
        COUNT(*)::INTEGER                          AS n_acquired_prospects,
        SUM(CASE WHEN d.match_method = 'id_bridge' THEN 1 ELSE 0 END)::INTEGER
                                                   AS n_id_bridge_matches
    FROM deduped d
    GROUP BY d.trade_event_id, d.receiver_bref
    """,
)


def create_all(conn: duckdb.DuckDBPyConnection) -> None:
    """Create or replace every outcome view.

    Args:
        conn: Open DuckDB connection. Requires transactions, bwar_batting,
            bwar_pitching, teams, trade_movements, chadwick_register, and
            prospect_rankings to already exist.
    """
    affiliate_parent.store(conn)
    for stmt in VIEW_STATEMENTS:
        conn.execute(stmt)
