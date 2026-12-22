"""C3: Hypothetical trade feature assembly for scenario scoring.

Builds the ALL_FEATURES vector for a trade that hasn't happened yet (or any
arbitrary player list + receiving team combination), enabling the production
model to score hypothetical trades the same way it scores historical ones.

Primary entry point::

    from savage_trade_evaluator.modeling.feature_assembler import assemble_hypothetical
    row = assemble_hypothetical(
        receiver_bref="HOU",
        sender_bref="NYY",
        player_mlb_ids=[592518, 605483],
        trade_season=2025,
    )
    # row is a 1-row pd.DataFrame with all ALL_FEATURES columns; NaN where data
    # is unavailable (filled from fit.feature_means at score time).

    from savage_trade_evaluator.modeling.scenario_engine import score_hypothetical
    result = score_hypothetical(row)  # posterior dict per outcome

Design notes:
- The training views run on a stand-in trade, so each feature has one definition.
  Do not query a feature here by hand: the hand-written copies drifted apart.
- Output columns match ALL_FEATURES exactly so the result can be passed
  directly to ``production_fit.get_fit()`` → ``predict()``.
- Phase 3 only — do not call in the main ingest path.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from savage_trade_evaluator.modeling.v2.features import ALL_FEATURES, read_features
from savage_trade_evaluator.storage import db, outcome_views

if TYPE_CHECKING:
    import duckdb
    import pandas as pd

logger = logging.getLogger(__name__)

# Confirmed features from R-60 (in order of fold credibility).
# These are prioritised in assembly; NaN on others is acceptable.
PRIORITY_FEATURES = frozenset(
    {
        "receiver_acquired_player_quality",
        "receiver_acquired_player_avg_war_trajectory",
        "receiver_avg_age_at_trade",
        "receiver_pct_pitchers",
        "receiver_acquired_milb_hit_quality",
        "receiver_acquired_milb_pitch_quality",
        "receiver_acquired_milb_age_advantage",
        "receiver_pct_international_born",
        "receiver_acquired_avg_prior_awards",
    }
)


def _stand_in_trade(
    conn: duckdb.DuckDBPyConnection,
    receiver_bref: str,
    sender_bref: str,
    player_mlb_ids: list[int],
    trade_season: int,
) -> None:
    """Make the hypothetical the only trade this connection sees.

    Temporary tables hide the stored trades, and the feature views are built again on top of them,
    so each feature is the one the model was fit on. Nothing is written to the store.
    """
    for table in ("trade_player_unified", "naive_baseline_results"):
        conn.execute(f"CREATE TEMP TABLE {table} AS SELECT * FROM main.{table} LIMIT 0")
    for stmt in outcome_views.VIEW_STATEMENTS:
        view = stmt.split("CREATE OR REPLACE VIEW", 1)[1].split()[0]
        if view != "trade_player_unified":
            conn.execute(stmt.replace("CREATE OR REPLACE VIEW", "CREATE TEMP VIEW", 1))
    conn.execute(
        "INSERT INTO naive_baseline_results (trade_event_id, trade_season, team_bref) "
        "VALUES (0, ?, ?)",
        [trade_season, receiver_bref],
    )
    conn.execute(
        """
        INSERT INTO trade_player_unified
            (trade_event_id, leg_index, trade_season, mlb_player_id, player_name,
             from_team_bref, to_team_bref)
        SELECT 0, row_number() OVER (), ?, id, p.full_name, NULLIF(?, ''), ?
        FROM (SELECT unnest(?::INTEGER[]) AS id)
        LEFT JOIN mlb_people p ON p.mlb_player_id = id
        """,
        [trade_season, sender_bref, receiver_bref, player_mlb_ids],
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def assemble_hypothetical(
    receiver_bref: str,
    sender_bref: str,
    player_mlb_ids: list[int],
    trade_season: int,
) -> pd.DataFrame:
    """Assemble a 1-row feature DataFrame for a hypothetical trade.

    Queries all relevant tables for the given receiver team context and
    player list. Missing features are left as NaN (``production_fit.get_fit()``
    → ``scenario_engine._score_df()`` fills them from training-set means).

    Args:
        receiver_bref: Baseball Reference code for the acquiring team.
        sender_bref: Baseball Reference code for the sending team.
        player_mlb_ids: MLBAM integer player IDs of players being acquired.
        trade_season: Season of the hypothetical trade (e.g. 2025).

    Returns:
        Single-row DataFrame with columns matching ALL_FEATURES.
    """
    if not player_mlb_ids:
        raise ValueError("player_mlb_ids must not be empty")

    with db.connect(read_only=True) as conn:
        _stand_in_trade(conn, receiver_bref, sender_bref, player_mlb_ids, trade_season)
        found = read_features(conn, trade_season, trade_season)
        df = cast("pd.DataFrame", found[list(ALL_FEATURES)].astype("float64"))
        if not conn.execute(
            "SELECT 1 FROM team_season_features WHERE bref_code = ? AND season = ?",
            [receiver_bref, trade_season],
        ).fetchone():
            logger.warning("no team_season_features for %s / %d", receiver_bref, trade_season)

    n_populated = int(df.iloc[0].count())
    n_priority = int(df.iloc[0][list(PRIORITY_FEATURES)].count())
    logger.info(
        "assembled %d/%d total features (%d/%d priority) for %s ← %s [%d players]",
        n_populated,
        len(ALL_FEATURES),
        n_priority,
        len(PRIORITY_FEATURES),
        receiver_bref,
        sender_bref,
        len(player_mlb_ids),
    )
    if n_priority < 5:
        logger.warning(
            "only %d/%d priority features populated — "
            "posterior will rely heavily on training-set means",
            n_priority,
            len(PRIORITY_FEATURES),
        )

    df.attrs["n_populated"] = n_populated
    df.attrs["n_priority"] = n_priority
    return df
