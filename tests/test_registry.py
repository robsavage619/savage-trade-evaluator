"""Scoring-contract rules the registry enforces (own DuckDB file, no trades.db)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import duckdb
import pytest

from savage_trade_evaluator.modeling import registry

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

SPEC = {"columns": ["displaced_war"], "transform": "additive"}


def _file(conn: duckdb.DuckDBPyConnection, qid: str, **overrides: Any) -> None:
    kwargs: dict[str, Any] = {
        "area": "club_context",
        "hypothesis": "displacement lowers captured WAR",
        "predicted_direction": "negative",
        "expected_effect": 0.02,
        "mde": 0.01,
        "spec": SPEC,
    }
    kwargs.update(overrides)
    registry.file_question(conn, qid, **kwargs)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    c = duckdb.connect(str(tmp_path / "registry.db"))
    registry.initialize(c)
    _file(c, "q1")
    yield c
    c.close()


def test_identical_spec_is_refused_even_under_a_new_id(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    reordered = {"transform": "additive", "columns": ["displaced_war"]}
    with pytest.raises(registry.RegistryError, match="q1"):
        _file(conn, "q2", spec=reordered)


def test_holdout_cannot_be_scored(conn: duckdb.DuckDBPyConnection) -> None:
    with pytest.raises(registry.RegistryError, match="holdout"):
        registry.open_run(conn, "q1", "holdout", "abc")  # type: ignore[arg-type]


def test_crashed_runs_spend_budget_until_it_is_gone(conn: duckdb.DuckDBPyConnection) -> None:
    for _ in range(registry.YEARLY_TEST_BUDGET):
        run_id = registry.open_run(conn, "q1", "folds", "abc")
        registry.close_run(conn, run_id, error="fit diverged")
    with pytest.raises(registry.RegistryError, match="budget"):
        registry.open_run(conn, "q1", "folds", "abc")


def test_one_look_at_sealed_data(conn: duckdb.DuckDBPyConnection) -> None:
    registry.open_run(conn, "q1", "sealed", "abc")
    with pytest.raises(registry.RegistryError, match="one look"):
        registry.open_run(conn, "q1", "sealed", "abc")


def test_pass_needs_the_bonferroni_bar_and_three_folds(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    # z at alpha 0.0025 is about 2.81: a gain of 2.7 standard errors clears r65's
    # old 99% bar (2.58) but not this one.
    weak = registry.open_run(conn, "q1", "folds", "abc")
    assert not registry.close_run(conn, weak, gain=0.027, std_error=0.01, folds_better=4)
    strong_two_folds = registry.open_run(conn, "q1", "folds", "abc")
    assert not registry.close_run(conn, strong_two_folds, gain=0.05, std_error=0.01, folds_better=2)
    strong = registry.open_run(conn, "q1", "folds", "abc")
    assert registry.close_run(conn, strong, gain=0.05, std_error=0.01, folds_better=3)


def test_underpowered_question_is_refused(conn: duckdb.DuckDBPyConnection) -> None:
    with pytest.raises(registry.RegistryError, match="cannot answer"):
        _file(conn, "q2", spec={"columns": ["x"]}, expected_effect=0.005, mde=0.0175)


def test_nothing_new_until_the_last_result_is_concluded(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    run_id = registry.open_run(conn, "q1", "folds", "abc")
    registry.close_run(conn, run_id, gain=0.001, std_error=0.01, folds_better=1)
    with pytest.raises(registry.RegistryError, match="conclude q1"):
        _file(conn, "q2", spec={"columns": ["x"]})

    with pytest.raises(registry.RegistryError, match="cause"):
        registry.conclude(conn, "q1", verdict="killed", lesson="no signal on folds")
    with pytest.raises(registry.RegistryError, match="lesson"):
        registry.conclude(conn, "q1", verdict="killed", cause="underpowered", lesson=" ")

    registry.conclude(
        conn,
        "q1",
        verdict="killed",
        cause="underpowered",
        lesson="44% side coverage left too few rows",
        next_lead="retry displacement once fielding innings replace career position",
    )
    _file(conn, "q2", spec={"columns": ["x"]})


def test_lessons_become_leads_and_untested_areas_rank_first(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    run_id = registry.open_run(conn, "q1", "folds", "abc")
    registry.close_run(conn, run_id, gain=0.0, std_error=0.01, folds_better=0)
    registry.add_lead(conn, "talent_aging", "does a real Marcel shrink the mover gap?", "rob")
    lesson_lead = registry.conclude(
        conn,
        "q1",
        verdict="killed",
        cause="mechanism_wrong",
        lesson="context does not move captured WAR",
        next_lead="test playing time instead of rate",
    )
    leads = registry.next_leads(conn)

    assert [lead["area"] for lead in leads] == ["talent_aging", "club_context"]
    assert leads[1]["lead_id"] == lesson_lead and leads[1]["source"] == "lesson"


def test_scoreboard_grades_replication(conn: duckdb.DuckDBPyConnection) -> None:
    fold = registry.open_run(conn, "q1", "folds", "abc")
    registry.close_run(conn, fold, gain=0.05, std_error=0.01, folds_better=4)
    sealed = registry.open_run(conn, "q1", "sealed", "abc")
    registry.close_run(conn, sealed, gain=0.0, std_error=0.01)

    (row,) = registry.scoreboard(conn)
    assert row["fold_passes"] == 1 and row["sealed_looks"] == 1
    assert row["confirmed"] == 0 and row["replication_rate"] == 0.0


def test_scores_only_come_from_committed_code(tmp_path: Path) -> None:
    import subprocess

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    script = tmp_path / "r99.py"
    script.write_text("x = 1\n")
    with pytest.raises(registry.RegistryError, match="commit"):
        registry.committed_sha(script)  # untracked
    git("add", "r99.py")
    git("commit", "-q", "-m", "r99")
    sha = registry.committed_sha(script)
    assert len(sha) >= 7
    script.write_text("x = 2\n")
    with pytest.raises(registry.RegistryError, match="commit"):
        registry.committed_sha(script)  # edited after commit


def test_a_deployed_copy_scores_only_the_deployed_bytes(tmp_path: Path) -> None:
    import hashlib

    script = tmp_path / "scripts" / "r99.py"
    script.parent.mkdir()
    script.write_bytes(b"x = 1\n")
    blob = hashlib.sha1(b"blob 6\0x = 1\n").hexdigest()
    (tmp_path / registry.DEPLOY_MANIFEST).write_text(f"abc1234\n{blob} scripts/r99.py\n")

    assert registry.committed_sha(script) == "abc1234"
    script.write_bytes(b"x = 2\n")  # edited on the deployed machine
    with pytest.raises(registry.RegistryError, match="redeploy"):
        registry.committed_sha(script)
    extra = script.with_name("r100.py")  # never deployed
    extra.write_bytes(b"x = 1\n")
    with pytest.raises(registry.RegistryError, match="redeploy"):
        registry.committed_sha(extra)


def test_a_note_leads_the_lead_text_and_keeps_it_open(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    lead = registry.add_lead(conn, "club_context", "the idea", "rob")
    registry.annotate_lead(conn, lead, "checked once: thin data")
    (row,) = registry.next_leads(conn)
    assert row["lead_id"] == lead
    assert row["idea"] == "checked once: thin data | the idea"
    with pytest.raises(registry.RegistryError, match="does not exist"):
        registry.annotate_lead(conn, 999, "note")


def test_closed_leads_are_listed_apart_and_cannot_be_proposed(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    live = registry.add_lead(conn, "club_context", "a live idea", "rob")
    dead = registry.add_lead(conn, "club_context", "another idea", "rob")
    registry.annotate_lead(conn, dead, "CLOSED: too weak to test")

    assert [row["lead_id"] for row in registry.next_leads(conn, limit=100)] == [live]
    assert [lead_id for lead_id, _ in registry.closed_leads(conn)] == [dead]
    with pytest.raises(registry.RegistryError, match="not open"):
        registry.propose(conn, dead, "specialist", "test it")
