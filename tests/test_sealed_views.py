"""Comparisons cannot reach what followed a sealed trade; one trade's own record can be read."""

from __future__ import annotations

import runpy
from pathlib import Path

import duckdb
import pytest

from savage_trade_evaluator.analysis import backtest, gm_profiles, sell_high, trade_summary
from savage_trade_evaluator.modeling import naive_baseline
from savage_trade_evaluator.storage import db, outcome_views, trade_views
from savage_trade_evaluator.storage.schemas import DDL_STATEMENTS

TRADES = range(2019, 2025)


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> duckdb.DuckDBPyConnection:
    """One trade a year, 2019 to 2024: a player worth 2 WAR before and 5 after, from NYM to SDP."""
    path = tmp_path / "trades.db"
    monkeypatch.setattr(db, "DUCKDB_PATH", path)
    c = duckdb.connect(str(path))
    for ddl in DDL_STATEMENTS:
        c.execute(ddl)
    c.execute("CREATE TABLE IF NOT EXISTS teams (mlb_team_id INTEGER, bref_code TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS team_aliases (bref_code TEXT, mlb_team_id INTEGER)")
    c.execute("INSERT INTO teams (mlb_team_id, bref_code) VALUES (135, 'SDP'), (121, 'NYM')")
    for t in TRADES:
        c.execute(
            "INSERT INTO transactions (transaction_id, leg_index, date, type_code, from_team_id, "
            "to_team_id, player_id, player_name, season, source) "
            "VALUES (?, 0, make_date(?, 7, 1), 'TR', 121, 135, ?, 'p', ?, 't')",
            [t, t, t, t],
        )
        c.execute(
            "INSERT INTO naive_baseline_results (trade_event_id, trade_season, "
            "outcome_window_years, team_bref, war_received, war_given_up, surplus) "
            "VALUES (?, ?, 3, 'SDP', 5, 1, 4)",
            [t, t],
        )
        c.execute(
            "INSERT INTO front_office (team_id, bref_code, season, role, person_name, source) "
            "VALUES (121, 'NYM', ?, 'General Manager', 'S', 't'), "
            "(135, 'SDP', ?, 'General Manager', 'R', 't')",
            [t, t],
        )
        for year, team, v in ((t - 1, "NYM", 2.0), (t + 1, "SDP", 5.0)):
            c.execute(
                "INSERT INTO bwar_batting (bref_id, name_common, mlb_id, year_id, team_id, "
                "stint_id, g, pa, war, war_rep, source) "
                "VALUES (?, 'x', ?, ?, ?, 1, 100, 400, ?, 1, 't')",
                [f"b{t}", t, year, team, v],
            )
            for table, cols, also in (
                ("statcast_batting_expected", ["est_woba"], "player_id, year, source"),
                ("statcast_pitching_expected", ["xera"], "player_id, year, source"),
                ("statcast_pitcher_percentile_ranks", ["k_percent"], "player_id, year, source"),
                ("fangraphs_batting_leaders", ["wrc_plus"], "mlbam_id, season, fg_playerid"),
                (
                    "fangraphs_pitching_leaders",
                    ["fip", "xfip", "siera"],
                    "mlbam_id, season, fg_playerid",
                ),
            ):
                c.execute(
                    f"INSERT INTO {table} ({also}, {', '.join(cols)}) VALUES "
                    f"({t}, {year}, '{t}', {', '.join([str(v)] * len(cols))})"
                )
            c.execute(
                "INSERT INTO statcast_pitch_movement (player_id, year, pitch_type, avg_speed, "
                "source) VALUES (?, ?, 'FF', ?, 't')",
                [t, year, v],
            )
    trade_views.create_all(c)
    outcome_views.create_all(c)
    return c


def _outcome_views(c: duckdb.DuckDBPyConnection) -> list[str]:
    names = [r[0] for r in c.execute("SELECT view_name FROM duckdb_views()").fetchall()]
    ends = ("_window", "_outcome", "_xwoba_surplus", "naive_baseline_open")
    return sorted(n for n in names if n.endswith(ends))


def test_every_outcome_view_holds_the_open_trades_and_no_sealed_one(
    store: duckdb.DuckDBPyConnection,
) -> None:
    views = _outcome_views(store)
    assert len(views) == 14
    for view in views:
        got = {r[0] for r in store.execute(f"SELECT trade_event_id FROM {view}").fetchall()}
        assert got == {2019, 2020, 2021}, view


def test_context_keeps_a_sealed_trade_without_its_surplus(store: duckdb.DuckDBPyConnection) -> None:
    rows = store.execute(
        "SELECT trade_season, surplus, war_received, war_given_up FROM trade_with_context "
        "ORDER BY 1"
    ).fetchall()
    assert rows == [(y, *((4, 5, 1) if y < 2022 else (None,) * 3)) for y in TRADES]


def test_group_comparisons_stop_at_the_seal_and_pre_trade_facts_do_not(
    store: duckdb.DuckDBPyConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.close()
    assert sorted(sell_high.load_all_trades()["trade_season"]) == [2019, 2020, 2021]
    assert backtest.surplus_distribution()["trade_season"].tolist() == [2019, 2020, 2021]
    window = trade_summary.war_outcome_window_summary(1)
    assert sorted(window["trade_season"]) == [2019, 2020, 2021]
    assert trade_summary.trades_with_war_player(2.0).counts_by_season == dict.fromkeys(TRADES, 1)
    monkeypatch.setattr(gm_profiles, "MIN_TRADES", 1)
    profile = gm_profiles.build_gm_profiles()
    assert profile["n_trades"].tolist() == [6] and profile["avg_war_received"].tolist() == [2.0]


def test_one_sealed_trade_can_still_be_looked_up(store: duckdb.DuckDBPyConnection) -> None:
    got = naive_baseline.evaluate(2023, 1, conn=store)
    assert got is not None and got.winning_team == "SDP"
    assert {t.team_bref: t.surplus for t in got.team_ledgers} == {"NYM": -5.0, "SDP": 5.0}


def test_a_ranked_list_stops_at_the_seal_and_refuses_a_sealed_season(
    store: duckdb.DuckDBPyConnection,
) -> None:
    store.close()
    for ranked in (backtest.top_surpluses, backtest.bottom_surpluses):
        assert sorted(ranked()["trade_season"]) == [2019, 2020, 2021]
        assert ranked(season=2021)["surplus"].tolist() == [4.0]
        with pytest.raises(ValueError, match="2022, 2023 are sealed"):
            ranked(season=2023)
    assert trade_summary.biggest_dev_fit_jumps(2021)["k_pct_jump"].tolist() == [3.0]
    with pytest.raises(ValueError, match="2022 are sealed"):
        trade_summary.biggest_dev_fit_jumps(2022)


def test_the_trade_index_ranks_open_trades_only(store: duckdb.DuckDBPyConnection) -> None:
    index = runpy.run_path("scripts/export_seed.py")["export_trade_index"](store)
    assert {r["trade_event_id"]: r["total_war_flow"] for r in index} == {
        2019: 5.0,
        2020: 5.0,
        2021: 5.0,
    }
