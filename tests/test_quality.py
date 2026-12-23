from __future__ import annotations

from datetime import datetime, timedelta

import duckdb

from savage_trade_evaluator import quality as q

NOW = datetime(2026, 11, 13, 5, 30)
TODAY = NOW.date()
STALE = NOW - timedelta(days=100)


def _db(
    *, frozen: set[str] | None = None, clubs: int = 30, spotrac_stale: bool = False
) -> duckdb.DuckDBPyConnection:
    """A database that looks like a good refresh; knobs break one thing at a time."""
    frozen = frozen or set()
    conn = duckdb.connect()
    for t in q.CURRENT_TABLES:
        stale = t.name in frozen or (spotrac_stale and t.name.startswith("spotrac"))
        conn.execute(
            f"CREATE TABLE {t.name} ({t.season_col} INTEGER, ingested_at TIMESTAMP, "
            "war DOUBLE, g INTEGER, wins INTEGER, losses INTEGER, bref_id VARCHAR, "
            "stint_id INTEGER)"
        )
        for i in range(100):
            conn.execute(
                f"INSERT INTO {t.name} VALUES (2026, ?, ?, ?, ?, ?, ?, 1)",
                [STALE if stale else NOW, 1.0, 162, 80, 60, f"p{i}"],
            )
    # 30 clubs with 90 wins are 2,700 games.
    for table, rate in q.WAR_PER_GAME.items():
        conn.execute(f"UPDATE {table} SET war = ?", [rate * 27])
    conn.execute("DELETE FROM standings")
    for _ in range(clubs):
        conn.execute("INSERT INTO standings VALUES (2026, ?, 1.0, 100, 90, 72, NULL, NULL)", [NOW])
    conn.execute(
        "CREATE TABLE team_rosters (team_bref VARCHAR, season INTEGER, ingested_at TIMESTAMP)"
    )
    for club in range(30):
        for _ in range(33):
            conn.execute("INSERT INTO team_rosters VALUES (?, 2026, ?)", [f"T{club}", NOW])
    conn.execute("CREATE TABLE transactions (date DATE)")
    conn.execute("INSERT INTO transactions VALUES (?)", [TODAY - timedelta(days=1)])
    conn.execute("CREATE TABLE bref_contract_players (as_of DATE)")
    conn.execute("CREATE TABLE fg_projections (as_of DATE)")
    for _ in range(1100):
        conn.execute("INSERT INTO bref_contract_players VALUES (?)", [TODAY])
    for _ in range(4100):
        conn.execute("INSERT INTO fg_projections VALUES (?)", [TODAY])
    return conn


def _run(conn: duckdb.DuckDBPyConnection, baseline: dict | None = None) -> tuple[str, list[q.Gate]]:
    gates, _ = q.run_gates(
        conn, season=2026, since=NOW - timedelta(hours=1), today=TODAY, baseline=baseline
    )
    return q.overall(gates), gates


def _failed(gates: list[q.Gate]) -> set[str]:
    return {g.name for g in gates if not g.ok}


def test_a_good_refresh_passes_every_gate() -> None:
    status, gates = _run(_db())
    assert status == "ok", _failed(gates)


def test_a_frozen_table_blocks_publishing() -> None:
    status, gates = _run(_db(frozen={"bwar_batting"}))
    assert status == "failed" and "fresh:bwar_batting" in _failed(gates)


def test_a_lagging_spotrac_only_degrades() -> None:
    status, gates = _run(_db(spotrac_stale=True))
    assert status == "degraded"
    assert _failed(gates) == {
        "fresh:spotrac_player_contracts",
        "fresh:spotrac_team_payroll",
        "fresh:spotrac_contract_terms",
    }


def test_a_club_missing_from_standings_blocks_publishing() -> None:
    status, gates = _run(_db(clubs=29))
    assert status == "failed" and "standings:30 clubs" in _failed(gates)


def test_shrinking_tables_and_falling_war_are_caught_against_the_last_good_run() -> None:
    conn = _db()
    metrics = q.collect_metrics(conn, 2026)
    assert _run(conn, baseline=metrics)[0] == "ok"
    worse = {
        **metrics,
        "rows:bwar_batting": 1000,
        "bwar_batting_war": 5000.0,
        "standings_wins": 99999,
    }
    status, gates = _run(conn, baseline=worse)
    assert status == "failed"
    assert {"no-shrink:bwar_batting", "bwar:war-only-grows", "standings:wins-only-grow"} <= _failed(
        gates
    )


def test_a_changed_war_definition_is_caught_whichever_way_it_moves() -> None:
    """WAR times 1.3 on the same rows used to pass, because only a fall was checked (A5-15)."""
    for table in q.WAR_PER_GAME:
        for factor, caught in ((1.3, True), (0.8, True), (1.03, False)):
            conn = _db()
            good = q.collect_metrics(conn, 2026)
            conn.execute(f"UPDATE {table} SET war = war * {factor}")
            failed = _failed(_run(conn, baseline=good)[1])
            assert ({f"{table}:war per game", f"{table}:same yardstick"} <= failed) == caught


_SWAP = "UPDATE {} SET war = war + CASE WHEN rowid % 2 = 0 THEN .25 ELSE -.25 END"


def test_war_moved_between_players_is_caught_when_the_total_holds() -> None:
    """Half the league gains what the other half loses: every sum is unchanged (A5-15)."""
    for table in q.WAR_PER_GAME:
        conn = _db()
        good = q.collect_metrics(conn, 2026)
        conn.execute(_SWAP.format(table))
        assert _failed(_run(conn, baseline=good)[1]) == {
            f"{table}:same games same war",
            f"{table}:same games same war for regulars",
        }


def test_war_moved_at_one_position_is_flagged_but_does_not_block() -> None:
    """Eight of 100 regulars trade .3 WAR: .024 a player, under the league-wide limit (A5-15)."""
    for table in q.WAR_PER_GAME:
        conn = _db()
        good = q.collect_metrics(conn, 2026)
        conn.execute(
            f"UPDATE {table} SET war = war + CASE WHEN rowid % 2 = 0 THEN .3 ELSE -.3 END "
            "WHERE rowid < 8"
        )
        status, gates = _run(conn, baseline=good)
        assert _failed(gates) == {f"{table}:same games same war for regulars"}
        assert status == "degraded"


def test_small_corrections_and_new_games_are_not_a_changed_definition() -> None:
    conn = _db()
    good = q.collect_metrics(conn, 2026)
    conn.execute("UPDATE bwar_batting SET war = war + .1 WHERE rowid % 10 = 0")
    conn.execute("UPDATE bwar_pitching SET war = war + .3, g = g + 1 WHERE rowid % 2 = 0")
    assert not {n for n in _failed(_run(conn, baseline=good)[1]) if "same games" in n}


def test_a_definition_changed_over_the_winter_is_caught_on_last_season() -> None:
    conn = _db()
    conn.execute("INSERT INTO bwar_batting SELECT * REPLACE (2025 AS year_id) FROM bwar_batting")
    good = {**q.collect_metrics(conn, 2025), "season": 2025}
    conn.execute(_SWAP.format("bwar_batting"))
    assert "bwar_batting:same games same war" in _failed(_run(conn, baseline=good)[1])


def test_a_new_season_or_first_run_is_not_compared_to_nothing() -> None:
    conn = _db()
    assert _run(conn, baseline=None)[0] == "ok"
    assert _run(conn, baseline={"season": 2025, "bwar_batting_war": 1e9})[0] == "ok"


def _set_terms_ages(conn: duckdb.DuckDBPyConnection, fresh_days: int, oldest_days: int) -> None:
    """Half the terms rows were rewritten fresh_days ago, the rest oldest_days ago."""
    conn.execute(
        "UPDATE spotrac_contract_terms SET ingested_at = ? WHERE rowid % 2 = 0",
        [NOW - timedelta(days=fresh_days)],
    )
    conn.execute(
        "UPDATE spotrac_contract_terms SET ingested_at = ? WHERE rowid % 2 = 1",
        [NOW - timedelta(days=oldest_days)],
    )


def test_a_rotating_scrape_passes_when_no_row_is_older_than_a_week() -> None:
    conn = _db()
    _set_terms_ages(conn, fresh_days=0, oldest_days=4)
    status, gates = _run(conn)
    assert "fresh:spotrac_contract_terms" not in _failed(gates), gates
    assert status == "ok"


def test_a_terms_row_older_than_a_week_warns() -> None:
    conn = _db()
    _set_terms_ages(conn, fresh_days=0, oldest_days=9)
    status, gates = _run(conn)
    assert status == "degraded"
    assert _failed(gates) == {"fresh:spotrac_contract_terms"}
