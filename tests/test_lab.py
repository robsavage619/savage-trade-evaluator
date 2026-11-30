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
        for table, col in {**lab.OUTCOME_TABLES, **lab.EXPOSURE_TABLES}.items():
            c.execute(f"CREATE TABLE {table} AS SELECT * FROM range(2010, 2028) t({col})")
        for table in lab.STATIC_TABLES:
            c.execute(f"CREATE TABLE {table} AS SELECT 1 AS id")
        c.execute("CREATE TABLE statcast_batting_expected AS SELECT 2015 AS season")
    dst = tmp_path / "lab.db"
    lab.build_snapshot(src, dst)
    return dst


def test_outcomes_stop_at_the_open_zone(snapshot: Path) -> None:
    got = lab.query("SELECT max(year_id) AS m FROM bwar_player_seasons", snapshot)
    assert int(got["m"].iloc[0]) == lab.OPEN_ZONE_LAST


def test_exposures_stop_before_the_sealed_seasons(snapshot: Path) -> None:
    got = lab.query("SELECT max(season) AS m FROM transactions", snapshot)
    assert int(got["m"].iloc[0]) == 2025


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
