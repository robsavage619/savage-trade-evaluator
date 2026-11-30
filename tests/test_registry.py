"""Scoring-contract rules the registry enforces (own DuckDB file, no trades.db)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import duckdb
import pytest

from savage_trade_evaluator.modeling import registry

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

SPEC = {"columns": ["displaced_war"], "transform": "additive"}


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    c = duckdb.connect(str(tmp_path / "registry.db"))
    registry.initialize(c)
    registry.file_question(c, "q1", "displacement lowers captured WAR", "negative", SPEC)
    yield c
    c.close()


def test_identical_spec_is_refused_even_under_a_new_id(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    reordered = {"transform": "additive", "columns": ["displaced_war"]}
    with pytest.raises(registry.RegistryError, match="q1"):
        registry.file_question(conn, "q2", "same thing again", "negative", reordered)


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
