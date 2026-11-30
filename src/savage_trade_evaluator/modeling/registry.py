"""Question registry and scoreboard for the research lab.

Implements the scoring contract in ``docs/EXPERIMENT_PROTOCOL.md`` (v2.0). Lives in
its own DuckDB file so the daily refresh's write lock on ``trades.db`` cannot block it.

A run is reserved before it is scored (``open_run``) and closed after
(``close_run``), so a crashed run still spends budget: that is the point.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from statistics import NormalDist
from typing import TYPE_CHECKING, Any, Literal

from savage_trade_evaluator.config import DATA_DIR

if TYPE_CHECKING:
    import duckdb

REGISTRY_PATH = DATA_DIR / "duckdb" / "registry.db"
YEARLY_TEST_BUDGET = 20
FAMILY_ALPHA = 0.05
MIN_FOLDS_BETTER = 3

Split = Literal["folds", "sealed"]

_DDL = """
CREATE TABLE IF NOT EXISTS questions (
    question_id VARCHAR PRIMARY KEY,
    filed_at TIMESTAMP NOT NULL,
    hypothesis VARCHAR NOT NULL,
    predicted_direction VARCHAR NOT NULL CHECK (predicted_direction IN ('positive', 'negative')),
    spec_json VARCHAR NOT NULL,
    spec_hash VARCHAR NOT NULL UNIQUE
);
CREATE SEQUENCE IF NOT EXISTS run_id_seq;
CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY DEFAULT nextval('run_id_seq'),
    question_id VARCHAR NOT NULL REFERENCES questions (question_id),
    split VARCHAR NOT NULL CHECK (split IN ('folds', 'sealed')),
    started_at TIMESTAMP NOT NULL,
    finished_at TIMESTAMP,
    git_sha VARCHAR,
    gain DOUBLE,
    std_error DOUBLE,
    folds_better INTEGER,
    n INTEGER,
    passed BOOLEAN,
    error VARCHAR
);
"""


class RegistryError(RuntimeError):
    """A request the scoring contract forbids."""


def initialize(conn: duckdb.DuckDBPyConnection) -> None:
    """Create the registry tables if they do not exist."""
    conn.execute(_DDL)


def spec_hash(spec: dict[str, Any]) -> str:
    """Stable hash of a spec, independent of key order."""
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def file_question(
    conn: duckdb.DuckDBPyConnection,
    question_id: str,
    hypothesis: str,
    predicted_direction: str,
    spec: dict[str, Any],
) -> None:
    """Pre-register a question before any run.

    Raises:
        RegistryError: If the id exists or an identical spec was already filed.
    """
    digest = spec_hash(spec)
    clash = conn.execute(
        "SELECT question_id FROM questions WHERE question_id = ? OR spec_hash = ?",
        [question_id, digest],
    ).fetchone()
    if clash:
        raise RegistryError(f"already filed as {clash[0]}: same id or identical spec")
    conn.execute(
        "INSERT INTO questions VALUES (?, ?, ?, ?, ?, ?)",
        [
            question_id,
            datetime.now(UTC),
            hypothesis,
            predicted_direction,
            json.dumps(spec, sort_keys=True),
            digest,
        ],
    )


def budget_left(conn: duckdb.DuckDBPyConnection, year: int) -> int:
    """Fold tests still available this calendar year; reserved runs count."""
    row = conn.execute(
        "SELECT count(*) FROM runs WHERE split = 'folds' AND year(started_at) = ?", [year]
    ).fetchone()
    return YEARLY_TEST_BUDGET - (int(row[0]) if row else 0)


def per_test_alpha() -> float:
    """Bonferroni share of the family alpha for one fold test."""
    return FAMILY_ALPHA / YEARLY_TEST_BUDGET


def open_run(conn: duckdb.DuckDBPyConnection, question_id: str, split: Split, git_sha: str) -> int:
    """Reserve a run before scoring. Returns the run id.

    Raises:
        RegistryError: Unknown question, holdout or other split, budget spent, or a
            second look at sealed data.
    """
    if split not in ("folds", "sealed"):
        raise RegistryError(
            f"split {split!r} is not scoreable; the 2018-2021 holdout is reported only"
        )
    if not conn.execute("SELECT 1 FROM questions WHERE question_id = ?", [question_id]).fetchone():
        raise RegistryError(f"{question_id} is not filed")
    now = datetime.now(UTC)
    if split == "folds" and budget_left(conn, now.year) <= 0:
        raise RegistryError(f"{now.year} fold-test budget of {YEARLY_TEST_BUDGET} is spent")
    if (
        split == "sealed"
        and conn.execute(
            "SELECT 1 FROM runs WHERE question_id = ? AND split = 'sealed'", [question_id]
        ).fetchone()
    ):
        raise RegistryError(f"{question_id} already had its one look at sealed data")
    row = conn.execute(
        "INSERT INTO runs (question_id, split, started_at, git_sha) VALUES (?, ?, ?, ?) "
        "RETURNING run_id",
        [question_id, split, now, git_sha],
    ).fetchone()
    assert row is not None
    return int(row[0])


def close_run(
    conn: duckdb.DuckDBPyConnection,
    run_id: int,
    *,
    gain: float | None = None,
    std_error: float | None = None,
    folds_better: int | None = None,
    n: int | None = None,
    error: str | None = None,
) -> bool:
    """Record a run's result, or its error, and return whether it passed the bar.

    The bar is a one-sided z test of the pooled gain at ``per_test_alpha()`` and,
    for fold runs, improvement in at least ``MIN_FOLDS_BETTER`` folds.
    """
    split_row = conn.execute("SELECT split FROM runs WHERE run_id = ?", [run_id]).fetchone()
    if split_row is None:
        raise RegistryError(f"run {run_id} does not exist")
    passed = False
    if error is None and gain is not None and std_error is not None and std_error > 0:
        z = NormalDist().inv_cdf(1 - per_test_alpha())
        passed = gain / std_error > z
        if split_row[0] == "folds":
            passed = passed and (folds_better or 0) >= MIN_FOLDS_BETTER
    conn.execute(
        "UPDATE runs SET finished_at = ?, gain = ?, std_error = ?, folds_better = ?, "
        "n = ?, passed = ?, error = ? WHERE run_id = ?",
        [datetime.now(UTC), gain, std_error, folds_better, n, passed, error, run_id],
    )
    return passed
