"""A live trade is described by the same numbers the model was fit on."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
import pytest

from savage_trade_evaluator.analysis import trade_cycles
from savage_trade_evaluator.modeling import production_fit, v3_multilevel
from savage_trade_evaluator.modeling.feature_assembler import assemble_hypothetical
from savage_trade_evaluator.modeling.v2.features import ALL_FEATURES, build_feature_matrix
from savage_trade_evaluator.storage import db, outcome_views, schemas, teams, trade_views

if TYPE_CHECKING:
    from pathlib import Path

    import duckdb

SDP, NYY = 135, 147
HITTER, PITCHER, CATCHER = 11, 22, 33


def _add(conn: duckdb.DuckDBPyConnection, table: str, **row: object) -> None:
    """Insert a row, filling any other required column with something of its type."""
    for name, kind, nullable, _, default, _ in conn.execute(f"DESCRIBE {table}").fetchall():
        if name not in row and nullable == "NO" and default is None:
            row[name] = "x" if kind == "VARCHAR" else 1
    conn.execute(
        f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
        list(row.values()),
    )


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """One 2019 trade: a hitter, a pitcher and a catcher go to San Diego."""
    monkeypatch.setattr(db, "DUCKDB_PATH", tmp_path / "t.db")
    with db.connect() as c:
        schemas.initialize(c)
        teams.initialize(c)
        trade_views.create_all(c)
        outcome_views.create_all(c)
        for leg, player in enumerate((HITTER, PITCHER, CATCHER)):
            _add(
                c, "transactions", transaction_id=1, leg_index=leg, date="2019-07-30",
                type_code="TR", from_team_id=NYY, to_team_id=SDP, player_id=player, season=2019,
            )  # fmt: skip
        _add(c, "naive_baseline_results", trade_event_id=1, trade_season=2019, team_bref="SDP")
        _add(
            c, "team_season_features", team_id=SDP, bref_code="SDP", season=2019,
            org_dev_fit_pitching=4.0, org_dev_fit_hitting=6.0,
        )  # fmt: skip
        for player, role in ((HITTER, "Outfielder"), (PITCHER, "Pitcher"), (CATCHER, "Catcher")):
            _add(
                c, "mlb_people", mlb_player_id=player, full_name=f"Player {player}",
                birth_date="1992-03-01", primary_position_type=role, bat_side="L",
            )  # fmt: skip
        for i, year in enumerate((2016, 2017, 2018, 2019)):
            for player in (HITTER, CATCHER):
                _add(
                    c, "bwar_batting", mlb_id=player, bref_id=f"b{player}", year_id=year,
                    stint_id=1, team_id="NYY", pa=500, war=1.0 + i * i,
                    runs_above_avg_off=10.0 * i,
                )  # fmt: skip
            # The hitter also mopped up an inning in the season of the trade.
            for player in (PITCHER, HITTER) if year == 2019 else (PITCHER,):
                _add(
                    c, "bwar_pitching", mlb_id=player, bref_id=f"b{player}", year_id=year,
                    stint_id=1, team_id="NYY", g=30, war=3.0 - i, era_plus=100 + 15 * i,
                )  # fmt: skip
            _add(
                c, "statcast_pitcher_percentile_ranks", player_id=PITCHER, year=year,
                k_percent=40 + 9 * i,
            )  # fmt: skip
            for pitch in ("FF", "SL"):
                _add(
                    c, "statcast_pitcher_arsenal_stats", player_id=PITCHER, year=year,
                    pitch_type=pitch, pitches=500, k_percent=20.0 + i,
                )  # fmt: skip
            _add(
                c, "statcast_catcher_poptime", player_id=CATCHER, year=year,
                maxeff_arm_2b_3b_sba=82.0 + i, pop_2b_sba_count=20 + i,
            )  # fmt: skip
            _add(
                c, "statcast_outfielder_jump", player_id=HITTER, year=year, outs_above_average=3 + i
            )
            _add(c, "statcast_outs_above_average", player_id=HITTER, year=year, oaa=-5)
            _add(
                c, "prospect_rankings", rank_year=year, fangraphs_player_id="sa1", fv=45 + 5 * i,
                player_name="Player 22", player_name_norm="player 22",
            )  # fmt: skip
        _add(c, "chadwick_register", mlb_player_id=PITCHER, fangraphs_id="sa1", birth_year=1992)
        _add(c, "mlb_awards", player_id=HITTER, season=2017, award_id="ALCSMVP")
    return tmp_path


def test_live_and_training_features_are_the_same_numbers(store: Path) -> None:
    trained = build_feature_matrix(2019, 2019)
    assert len(trained) == 1
    live = assemble_hypothetical("SDP", "NYY", [HITTER, PITCHER, CATCHER], 2019)
    cols = list(ALL_FEATURES)
    pd.testing.assert_frame_equal(live[cols], trained[cols].astype("float64"))
    got = live.iloc[0]
    assert got["receiver_acquired_avg_fv"] == 55  # the board of 2018, not the trade year's
    assert got["receiver_pct_pitchers"] == pytest.approx(1 / 3)
    assert got["receiver_acquired_pitcher_arsenal_volatility"] == 9
    # Nothing was written, and another trade is not mixed with this one.
    alone = assemble_hypothetical("SDP", "NYY", [CATCHER], 2019).iloc[0]
    assert alone["receiver_pct_pitchers"] == 0
    assert len(build_feature_matrix(2019, 2019)) == 1


def test_a_cached_fit_on_other_columns_or_meanings_is_refused_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(production_fit, "CACHE_DIR", tmp_path)
    production_fit._trace_path("war_delta").touch()
    good = {
        "model_version": production_fit.MODEL_VERSION,
        "schema_version": production_fit.SCHEMA_VERSION,
        "train_end_season": production_fit.TRAIN_END_SEASON,
        "feature_cols": list(production_fit.V3_OUTCOME_FEATURES["war_delta"]),
    }
    changes = {"model_version": "v3.2", "feature_cols": ["receiver_prior_year_war"]}
    for key, old in changes.items():
        production_fit._meta_path("war_delta").write_text(json.dumps(good | {key: old}))
        caplog.clear()
        assert not production_fit._cache_valid("war_delta")
        assert key in caplog.text
    production_fit._meta_path("war_delta").write_text(json.dumps(good))
    assert production_fit._cache_valid("war_delta")


def test_a_value_matrix_from_an_older_model_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trade_cycles, "MATRIX_DIR", tmp_path)
    matrix = pd.DataFrame({"mlb_id": [HITTER]})
    matrix.to_parquet(tmp_path / "matrix_2025.parquet")  # how it was saved up to v3.2
    monkeypatch.setattr(trade_cycles, "MODEL_VERSION", "v3.2", raising=False)
    trade_cycles.save_matrix(matrix, 2025)
    monkeypatch.setattr(trade_cycles, "MODEL_VERSION", "v3.3", raising=False)
    with pytest.raises(FileNotFoundError, match=r"scored by model v3\.3"):
        trade_cycles.load_matrix(2025)
    trade_cycles.save_matrix(matrix, 2025)
    pd.testing.assert_frame_equal(trade_cycles.load_matrix(2025), matrix)


def test_the_multilevel_fit_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(v3_multilevel.pm, "sample", lambda **_: SimpleNamespace(posterior={}))
    rng = np.random.default_rng(0)
    train = pd.DataFrame({"a": rng.normal(size=40), "b": 0.0, "y": rng.normal(size=40)})
    fit = v3_multilevel.fit_v3_multilevel(train.assign(receiver_bref="SDP"), "y", ("a", "b"))
    assert fit.feature_clip_lo["a"] < 0 < fit.feature_clip_hi["a"]
    assert fit.feature_clip_lo["b"] == fit.feature_clip_hi["b"] == 0
