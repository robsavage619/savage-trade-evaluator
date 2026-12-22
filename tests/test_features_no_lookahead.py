"""A season's team features use only seasons that ended before it."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pandas as pd
import pytest

from savage_trade_evaluator.modeling import context_aware, features, tech_adoption
from savage_trade_evaluator.modeling.v2.features import ALL_FEATURES
from savage_trade_evaluator.storage import db, schemas, teams

if TYPE_CHECKING:
    from pathlib import Path

SEASONS = range(2012, 2019)
TARGET = 2016
WATCHED = [
    "prior_year_wins", "prior_year_war", "org_dev_fit_pitching", "org_dev_fit_hitting",
    "org_pitcher_k_jump_3yr", "org_pitcher_k_jump_recency_bias", "org_hitter_xwoba_jump_3yr",
    "coach_hitter_xwoba_jump_3yr", "origin_sunk_cost_pressure",
    "reliever_leverage_ge_1_5_pct", "reliever_leverage_lt_0_7_pct", "platoon_woba_diff",
]  # fmt: skip


def _build(path: Path, monkeypatch: pytest.MonkeyPatch, bumped: set[int]) -> pd.DataFrame:
    """Features of a store where every measure of the ``bumped`` seasons is one unit higher.

    One pitcher and one hitter join the club in every season, so each season's trade is judged
    on the season after it, as the real windows do.
    """

    def level(season: int) -> float:
        return (season - 2010) ** 1.5 + (season in bumped)

    monkeypatch.setattr(db, "DUCKDB_PATH", path)
    with db.connect() as conn:
        schemas.initialize(conn)
        kinds = dict(
            conn.execute("SELECT table_name, table_type FROM information_schema.tables").fetchall()
        )
        for name in ("trade_player_arsenal_window", "trade_player_xwoba_window"):
            if name in kinds:
                conn.execute(f"DROP {'VIEW' if kinds[name] == 'VIEW' else 'TABLE'} {name}")
        for name, column in (("arsenal", "k_percent"), ("xwoba", "xwoba")):
            conn.execute(
                f"CREATE TABLE trade_player_{name}_window (to_team_bref VARCHAR, "
                f"trade_season INTEGER, {column}_t_minus_1 DOUBLE, {column}_t_plus_1 DOUBLE)"
            )
            conn.executemany(
                f"INSERT INTO trade_player_{name}_window VALUES ('SDP', ?, 0, ?)",
                [(s, level(s + 1)) for s in SEASONS],
            )
        conn.execute("CREATE TABLE teams AS SELECT 135 AS mlb_team_id, 'SDP' AS bref_code")
        conn.execute(
            "CREATE OR REPLACE VIEW bwar_player_seasons AS SELECT 'B' AS role, * FROM bwar_batting "
            "UNION ALL BY NAME SELECT 'P' AS role, * FROM bwar_pitching"
        )
        for s in SEASONS:
            for table in ("bwar_batting", "bwar_pitching"):
                conn.execute(
                    f"INSERT INTO {table} (bref_id, mlb_id, team_id, year_id, stint_id, "
                    "war, salary, source) VALUES ('a', 1, 'SDP', ?, 1, ?, 0, 't'), "
                    "('b', 2, 'SDP', ?, 1, -1, ?, 't')",
                    [s, level(s), s, 13e6 + 1e6 * level(s)],
                )
            conn.execute(
                "INSERT INTO standings (team_id, bref_code, season, wins, losses, win_pct, source) "
                "VALUES (135, 'SDP', ?, ?, 60, .5, 't')",
                [s, round(10 * level(s))],
            )
            conn.execute(
                "INSERT INTO coaches (team_id, season, person_id, person_name, job_code, source) "
                "VALUES (135, ?, 9, 'A Coach', 'COAT', 't')",
                [s],
            )
    monkeypatch.setattr(features.schemas, "initialize", lambda conn: None)
    base = pd.DataFrame({"bref_code": "SDP", "season": list(SEASONS)})
    values = [level(s) for s in SEASONS]
    lev = base.assign(reliever_leverage_ge_1_5_pct=values, reliever_leverage_lt_0_7_pct=values)
    monkeypatch.setattr(features, "derive_team_season_leverage_features", lambda: lev)
    platoon = base.assign(platoon_woba_diff=values)
    monkeypatch.setattr(features, "derive_team_season_platoon_features", lambda: platoon)
    features.compute_all()
    with db.connect(read_only=True) as conn:
        out = conn.execute("SELECT * FROM team_season_features ORDER BY season").df()
    monkeypatch.undo()
    return cast(pd.DataFrame, out.set_index("season")[WATCHED])


@pytest.mark.parametrize("column", WATCHED)
def test_a_season_is_described_only_by_seasons_that_ended_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, column: str
) -> None:
    plain = _build(tmp_path / "a.db", monkeypatch, set())[column]
    later = _build(tmp_path / "b.db", monkeypatch, {s for s in SEASONS if s >= TARGET})[column]
    assert bool(pd.Series(plain).notna()[TARGET])
    pd.testing.assert_series_equal(plain.loc[:TARGET], later.loc[:TARGET])
    # What had already happened by then still counts.
    before = _build(tmp_path / "c.db", monkeypatch, {TARGET - 1})[column]
    assert before[TARGET] != pytest.approx(plain[TARGET])


@pytest.mark.parametrize("model_columns", [ALL_FEATURES, context_aware.FEATURE_COLUMNS])
def test_models_leave_out_hindsight_and_the_repeated_total(model_columns: tuple[str, ...]) -> None:
    # Clubs scored after seeing how their trades turned out, 2022 on included.
    assert "receiver_acquired_from_dev_cluster_score" not in model_columns
    # Grades of 2026, and clubs named in books of 2015-2020, put on earlier trades.
    assert not {
        "receiver_acquired_consensus_fv",
        "receiver_acquired_fv_divergence",
        "receiver_tech_adoption_lead_years",
        "receiver_alumni_network_score",
    } & set(model_columns)
    # Exactly the two dev-fit columns added together, so none of the three could be read.
    assert "receiver_prior_year_war" not in model_columns


def test_every_early_adopter_is_a_club_the_store_knows() -> None:
    """Tampa Bay was listed as TB; the store says TBR, so its lead was always zero."""
    known = {bref for _, _, bref, _ in teams.TEAMS}
    assert set(tech_adoption.MINOR_LEAGUE_TECH_ADOPTION_YEAR) <= known
    assert tech_adoption.tech_adoption_score("TBR", 2016) == 4.0
