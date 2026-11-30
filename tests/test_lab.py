"""lab.db: the seal is in what the file holds, and agents cannot reach past it."""

from __future__ import annotations

from typing import TYPE_CHECKING

import duckdb
import pytest

from savage_trade_evaluator import lab
from savage_trade_evaluator.modeling import registry

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    src = tmp_path / "trades.db"
    with duckdb.connect(str(src)) as c:
        for table, col in lab.SEASON_TABLES.items():
            c.execute(f"CREATE TABLE {table} AS SELECT * FROM range(2010, 2028) t({col})")
        c.execute("CREATE TABLE teams AS SELECT 1 AS id")
        # One player still active in 2026 who debuted in 2011, one who debuted in 2019.
        c.execute(
            "CREATE TABLE chadwick_register AS SELECT * FROM (VALUES "
            "(1, 2008, 2026, 2011, 2026, NULL), (2, 2016, 2026, 2019, 2026, NULL)) "
            "t(mlb_player_id, pro_played_first, pro_played_last, mlb_played_first, "
            "mlb_played_last, death_year)"
        )
        c.execute(
            "CREATE TABLE mlb_people AS SELECT * FROM (VALUES "
            "(1, DATE '2011-05-01', DATE '2026-09-28', true), "
            "(2, DATE '2019-06-01', DATE '2026-09-28', true)) "
            "t(mlb_player_id, mlb_debut_date, last_played_date, active)"
        )
        c.execute("CREATE TABLE statcast_batting_expected AS SELECT 2015 AS season")
    dst = tmp_path / "lab.db"
    lab.build_snapshot(src, dst)
    return dst


def test_outcomes_stop_at_the_open_zone(snapshot: Path) -> None:
    got = lab.query("SELECT max(year_id) AS m FROM bwar_player_seasons", snapshot)
    assert int(got["m"].iloc[0]) == lab.OPEN_ZONE_LAST


def test_exposures_stop_at_the_open_zone_too(snapshot: Path) -> None:
    for table, col in (("transactions", "season"), ("trade_player_unified", "trade_season")):
        got = lab.query(f"SELECT max({col}) AS m FROM {table}", snapshot)
        assert int(got["m"].iloc[0]) == lab.OPEN_ZONE_LAST


def test_reference_tables_know_only_what_2013_knew(snapshot: Path) -> None:
    cr = lab.query("SELECT * FROM chadwick_register ORDER BY mlb_player_id", snapshot)
    assert cr["mlb_played_last"].tolist() == [2013, 2013]
    assert cr["mlb_played_first"].iloc[0] == 2011 and cr["mlb_played_first"].isna().iloc[1]
    people = lab.query("SELECT * FROM mlb_people ORDER BY mlb_player_id", snapshot)
    assert "active" not in people.columns
    assert str(people["last_played_date"].iloc[0])[:10] == "2013-12-31"
    assert people["mlb_debut_date"].isna().iloc[1]


def test_tables_off_the_allowlist_are_absent(snapshot: Path) -> None:
    with pytest.raises(duckdb.CatalogException):
        lab.query("SELECT * FROM statcast_batting_expected", snapshot)


@pytest.mark.parametrize(
    "sql",
    [
        "ATTACH 'trades.db' AS t",
        "SELECT 1; DROP TABLE teams",
        "DELETE FROM teams",
    ],
)
def test_only_single_read_statements(snapshot: Path, sql: str) -> None:
    with pytest.raises(ValueError, match="one SELECT"):
        lab.query(sql, snapshot)


def test_no_files_outside_lab_db(snapshot: Path, tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("sealed")
    with pytest.raises(duckdb.PermissionException):
        lab.query(f"SELECT * FROM read_text('{secret}')", snapshot)


def test_proposals_wait_for_one_ruling(tmp_path: Path) -> None:
    with duckdb.connect(str(tmp_path / "registry.db")) as c:
        registry.initialize(c)
        lead = registry.add_lead(c, "club_context", "an idea", "exploration")
        registry.propose(c, lead, "club-context specialist", "test it this way")
        assert [p["lead_id"] for p in registry.pending_proposals(c)] == [lead]
        with pytest.raises(registry.RegistryError, match="verdict"):
            registry.rule(c, lead, "methodologist", "maybe", "unsure")
        registry.rule(c, lead, "methodologist", "reject", "underpowered")
        assert registry.pending_proposals(c) == []
        with pytest.raises(registry.RegistryError, match="no pending"):
            registry.rule(c, lead, "methodologist", "approve", "second ruling")


def test_reading_is_baseball_only_and_never_the_lab_results(tmp_path: Path) -> None:
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    notes = {
        lab.READING_PACK: "[[sawchik-2015-big-data-baseball]] [[trade-eval--decisions]] "
        "[[question-router]] [[retrieval-pack-health-training]]",
        "sawchik-2015-big-data-baseball": "book",
        "sawchik-2015-ch3-shift": "chapter",
        "lewis-2003-moneyball": "charter book",
        "trade-eval--decisions": "fold and sealed results",
        "question-router": "[[attia-2023-outlive]]",
        "retrieval-pack-health-training": "health",
        "attia-2023-outlive": "private",
    }
    for name, text in notes.items():
        (wiki / f"{name}.md").write_text(text)

    picked = lab.build_reading(wiki, tmp_path / "reading")

    assert picked == sorted(
        [
            lab.READING_PACK,
            "lewis-2003-moneyball",
            "sawchik-2015-big-data-baseball",
            "sawchik-2015-ch3-shift",
        ]
    )
    assert sorted(p.stem for p in (tmp_path / "reading").glob("*.md")) == picked
