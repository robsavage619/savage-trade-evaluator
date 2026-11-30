"""Question registry, scoreboard and research backlog for the lab.

Implements the scoring contract in ``docs/EXPERIMENT_PROTOCOL.md`` (v2.0). Lives in
its own DuckDB file so the daily refresh's write lock on ``trades.db`` cannot block it.

Three loops are enforced here, not requested:

- Scoring: a run is reserved before it is scored (``open_run``) and closed after
  (``close_run``), so a crashed run still spends budget.
- Learning: once a question has a result, nothing new can be filed until it is
  concluded with a verdict, a cause from ``CAUSES`` and a lesson (``conclude``).
  ``scoreboard`` reports how often fold passes survive the sealed look.
- Exploring: ideas wait as leads (``add_lead``); ``next_leads`` ranks the least
  tested areas first, and a question must clear its own power check to be filed.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import UTC, datetime
from statistics import NormalDist
from typing import TYPE_CHECKING, Any, Literal

from savage_trade_evaluator.config import DATA_DIR

if TYPE_CHECKING:
    from pathlib import Path

    import duckdb

REGISTRY_PATH = DATA_DIR / "duckdb" / "registry.db"
YEARLY_TEST_BUDGET = 20
FAMILY_ALPHA = 0.05
MIN_FOLDS_BETTER = 3

AREAS = ("talent_aging", "club_context", "contracts_prospects")
VERDICTS = ("supported", "killed", "confirmed", "refuted")
CAUSES = ("leak", "underpowered", "mechanism_wrong", "data_error", "chance")
LEAD_SOURCES = ("exploration", "lesson", "rob")

Split = Literal["folds", "sealed"]

_DDL = f"""
CREATE SEQUENCE IF NOT EXISTS lead_id_seq;
CREATE TABLE IF NOT EXISTS leads (
    lead_id INTEGER PRIMARY KEY DEFAULT nextval('lead_id_seq'),
    created_at TIMESTAMP NOT NULL,
    area VARCHAR NOT NULL CHECK (area IN {AREAS}),
    idea VARCHAR NOT NULL,
    source VARCHAR NOT NULL CHECK (source IN {LEAD_SOURCES}),
    status VARCHAR NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'filed', 'dropped'))
);
CREATE TABLE IF NOT EXISTS questions (
    question_id VARCHAR PRIMARY KEY,
    filed_at TIMESTAMP NOT NULL,
    area VARCHAR NOT NULL CHECK (area IN {AREAS}),
    hypothesis VARCHAR NOT NULL,
    predicted_direction VARCHAR NOT NULL CHECK (predicted_direction IN ('positive', 'negative')),
    expected_effect DOUBLE NOT NULL,
    mde DOUBLE NOT NULL,
    spec_json VARCHAR NOT NULL,
    spec_hash VARCHAR NOT NULL UNIQUE,
    -- No foreign keys: DuckDB rejects UPDATEs on rows a foreign key points at.
    lead_id INTEGER,
    verdict VARCHAR CHECK (verdict IN {VERDICTS}),
    cause VARCHAR CHECK (cause IN {CAUSES}),
    lesson VARCHAR,
    concluded_at TIMESTAMP
);
CREATE SEQUENCE IF NOT EXISTS run_id_seq;
CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY DEFAULT nextval('run_id_seq'),
    question_id VARCHAR NOT NULL,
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
-- Which data a run read: a lab.db snapshot id or a trades.db stamp. Added after q001.
ALTER TABLE runs ADD COLUMN IF NOT EXISTS snapshot VARCHAR;
-- A specialist proposes a lead for a scored test; the methodologist rules on it.
CREATE SEQUENCE IF NOT EXISTS review_id_seq;
CREATE TABLE IF NOT EXISTS reviews (
    review_id INTEGER PRIMARY KEY DEFAULT nextval('review_id_seq'),
    lead_id INTEGER NOT NULL,
    created_at TIMESTAMP NOT NULL,
    author VARCHAR NOT NULL,
    kind VARCHAR NOT NULL CHECK (kind IN ('proposal', 'ruling')),
    verdict VARCHAR CHECK (verdict IN ('approve', 'revise', 'reject')),
    body VARCHAR NOT NULL
);
"""

RULINGS = ("approve", "revise", "reject")


class RegistryError(RuntimeError):
    """A request the scoring contract forbids."""


def initialize(conn: duckdb.DuckDBPyConnection) -> None:
    """Create the registry tables if they do not exist."""
    conn.execute(_DDL)


def spec_hash(spec: dict[str, Any]) -> str:
    """Stable hash of a spec, independent of key order."""
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def add_lead(conn: duckdb.DuckDBPyConnection, area: str, idea: str, source: str) -> int:
    """Put an idea in the backlog. Returns the lead id."""
    row = conn.execute(
        "INSERT INTO leads (created_at, area, idea, source) VALUES (?, ?, ?, ?) RETURNING lead_id",
        [datetime.now(UTC), area, idea, source],
    ).fetchone()
    assert row is not None
    return int(row[0])


def annotate_lead(conn: duckdb.DuckDBPyConnection, lead_id: int, note: str) -> None:
    """Prefix a note to a lead's text, so every later brief shows it.

    The lead stays open on purpose: a dropped lead leaves the brief, and an agent
    that cannot see a dead end is likely to file it again.

    Raises:
        RegistryError: Unknown lead or empty note.
    """
    if not note.strip():
        raise RegistryError("a note cannot be empty")
    row = conn.execute(
        "UPDATE leads SET idea = ? || ' | ' || idea WHERE lead_id = ? RETURNING lead_id",
        [note.strip(), lead_id],
    ).fetchone()
    if row is None:
        raise RegistryError(f"lead {lead_id} does not exist")


def unconcluded(conn: duckdb.DuckDBPyConnection) -> list[str]:
    """Questions with a finished run newer than their last verdict."""
    rows = conn.execute(
        """
        SELECT DISTINCT q.question_id FROM questions q JOIN runs r USING (question_id)
        WHERE r.finished_at IS NOT NULL
          AND r.finished_at > coalesce(q.concluded_at, TIMESTAMP '1900-01-01')
        ORDER BY 1
        """
    ).fetchall()
    return [r[0] for r in rows]


def file_question(
    conn: duckdb.DuckDBPyConnection,
    question_id: str,
    *,
    area: str,
    hypothesis: str,
    predicted_direction: str,
    expected_effect: float,
    mde: float,
    spec: dict[str, Any],
    lead_id: int | None = None,
) -> None:
    """Pre-register a question before any run.

    Args:
        conn: Registry connection.
        question_id: Short unique id.
        area: One of ``AREAS``.
        hypothesis: The mechanism, in a sentence.
        predicted_direction: ``positive`` or ``negative``.
        expected_effect: CRPS gain the mechanism implies if true.
        mde: Smallest gain the folds can detect, from a planted-effect check.
        spec: The exact spec the runner will score.
        lead_id: The backlog lead this question came from, if any.

    Raises:
        RegistryError: A result still awaits its verdict, the question cannot clear
            its own power check, or the id or an identical spec was already filed.
    """
    pending = unconcluded(conn)
    if pending:
        raise RegistryError(f"conclude {', '.join(pending)} before filing anything new")
    if expected_effect < mde:
        raise RegistryError(
            f"expected effect {expected_effect} is below the detectable {mde}: "
            "the folds cannot answer this question"
        )
    digest = spec_hash(spec)
    clash = conn.execute(
        "SELECT question_id FROM questions WHERE question_id = ? OR spec_hash = ?",
        [question_id, digest],
    ).fetchone()
    if clash:
        raise RegistryError(f"already filed as {clash[0]}: same id or identical spec")
    conn.execute(
        "INSERT INTO questions (question_id, filed_at, area, hypothesis, "
        "predicted_direction, expected_effect, mde, spec_json, spec_hash, lead_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            question_id,
            datetime.now(UTC),
            area,
            hypothesis,
            predicted_direction,
            expected_effect,
            mde,
            json.dumps(spec, sort_keys=True),
            digest,
            lead_id,
        ],
    )
    if lead_id is not None:
        conn.execute("UPDATE leads SET status = 'filed' WHERE lead_id = ?", [lead_id])


def conclude(
    conn: duckdb.DuckDBPyConnection,
    question_id: str,
    *,
    verdict: str,
    lesson: str,
    cause: str | None = None,
    next_lead: str | None = None,
) -> int | None:
    """Record the verdict on a question's latest result. Returns a new lead id, if any.

    Args:
        conn: Registry connection.
        question_id: The question to conclude.
        verdict: One of ``VERDICTS``. ``supported`` means it passed the folds and
            waits for sealed data.
        lesson: What the result taught, in a sentence. Required for every verdict.
        cause: One of ``CAUSES``. Required when the verdict is killed or refuted.
        next_lead: The follow-up this result suggests; added to the backlog in the
            same area with source ``lesson``.

    Raises:
        RegistryError: Missing lesson, or missing cause on a negative verdict.
    """
    if not lesson.strip():
        raise RegistryError("every verdict needs a lesson")
    if verdict in ("killed", "refuted") and cause is None:
        raise RegistryError(f"a {verdict} question needs a cause from {CAUSES}")
    row = conn.execute(
        "UPDATE questions SET verdict = ?, cause = ?, lesson = ?, concluded_at = ? "
        "WHERE question_id = ? RETURNING area",
        [verdict, cause, lesson, datetime.now(UTC), question_id],
    ).fetchone()
    if row is None:
        raise RegistryError(f"{question_id} is not filed")
    return add_lead(conn, row[0], next_lead, "lesson") if next_lead else None


# A lead whose text starts with this is a recorded dead end: listed so nobody repeats
# it, but not offered as work and not open to a proposal.
CLOSED_PREFIX = "CLOSED"


def closed_leads(conn: duckdb.DuckDBPyConnection) -> list[tuple[int, str]]:
    """(lead id, idea text) of every recorded dead end, oldest first."""
    return conn.execute(
        "SELECT lead_id, idea FROM leads WHERE starts_with(idea, ?) ORDER BY lead_id",
        [CLOSED_PREFIX],
    ).fetchall()


def next_leads(conn: duckdb.DuckDBPyConnection, limit: int = 5) -> list[dict[str, Any]]:
    """Open leads that are not dead ends, least-tested area first, then oldest first."""
    rows = conn.execute(
        """
        WITH tested AS (
            SELECT q.area, count(r.run_id) AS fold_tests
            FROM questions q LEFT JOIN runs r ON r.question_id = q.question_id
                AND r.split = 'folds'
            GROUP BY q.area
        )
        SELECT l.lead_id, l.area, l.idea, l.source, coalesce(t.fold_tests, 0) AS area_tests
        FROM leads l LEFT JOIN tested t USING (area)
        WHERE l.status = 'open' AND NOT starts_with(l.idea, ?)
        ORDER BY area_tests, l.created_at
        LIMIT ?
        """,
        [CLOSED_PREFIX, limit],
    ).fetchall()
    cols = ("lead_id", "area", "idea", "source", "area_tests")
    return [dict(zip(cols, r, strict=True)) for r in rows]


def scoreboard(conn: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """Per area: tests, passes, sealed looks, confirmations and replication rate.

    Replication rate is confirmed / sealed looks: how often a fold pass held up on
    data nobody had seen. It is the lab's own grade.
    """
    rows = conn.execute(
        """
        SELECT q.area,
            count(DISTINCT q.question_id) AS questions,
            count(r.run_id) FILTER (WHERE r.split = 'folds') AS fold_tests,
            count(r.run_id) FILTER (WHERE r.split = 'folds' AND r.passed) AS fold_passes,
            count(r.run_id) FILTER (WHERE r.split = 'sealed') AS sealed_looks,
            count(r.run_id) FILTER (WHERE r.split = 'sealed' AND r.passed) AS confirmed,
            confirmed / nullif(sealed_looks, 0) AS replication_rate
        FROM questions q LEFT JOIN runs r USING (question_id)
        GROUP BY q.area ORDER BY q.area
        """
    ).fetchall()
    cols = (
        "area",
        "questions",
        "fold_tests",
        "fold_passes",
        "sealed_looks",
        "confirmed",
        "replication_rate",
    )
    return [dict(zip(cols, r, strict=True)) for r in rows]


# Written by deploy/imac.sh: line 1 is the deployed commit, then "<git blob> <path>".
DEPLOY_MANIFEST = ".deployed-manifest"


def committed_sha(script: Path) -> str:
    """The commit that identifies ``script``, refusing code no commit holds.

    A run's logged sha has to identify the code that produced its score. In a git
    checkout the script must be committed and unedited. A deployed copy has no git
    folder, so there it must match, byte for byte, the blob listed in the manifest
    the deploy wrote.

    Raises:
        RegistryError: If the script is untracked, edited, or not in the manifest.
    """
    script = script.resolve()
    for root in script.parents:
        if (root / DEPLOY_MANIFEST).is_file() and not (root / ".git").exists():
            return _deployed_sha(root, script)

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=script.parent, capture_output=True, text=True, check=True
        ).stdout.strip()

    if git("status", "--porcelain", "--ignored", "--", script.name):
        raise RegistryError(f"commit {script} before scoring with it")
    return git("rev-parse", "--short", "HEAD")


def _deployed_sha(root: Path, script: Path) -> str:
    head, *entries = (root / DEPLOY_MANIFEST).read_text().splitlines()
    blobs = {path: blob for blob, path in (line.split(" ", 1) for line in entries)}
    content = script.read_bytes()
    # git's blob id: sha1 over "blob <size>\0<content>".
    actual = hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()
    if blobs.get(script.relative_to(root).as_posix()) != actual:
        raise RegistryError(
            f"{script} differs from the deployed commit {head}; commit it and redeploy"
        )
    return head


def budget_left(conn: duckdb.DuckDBPyConnection, year: int) -> int:
    """Fold tests still available this calendar year; reserved runs count."""
    row = conn.execute(
        "SELECT count(*) FROM runs WHERE split = 'folds' AND year(started_at) = ?", [year]
    ).fetchone()
    return YEARLY_TEST_BUDGET - (int(row[0]) if row else 0)


def per_test_alpha() -> float:
    """Bonferroni share of the family alpha for one fold test."""
    return FAMILY_ALPHA / YEARLY_TEST_BUDGET


def propose(conn: duckdb.DuckDBPyConnection, lead_id: int, author: str, body: str) -> None:
    """A specialist asks for a scored test of a lead: mechanism, size, decision.

    Raises:
        RegistryError: If the lead is not open.
    """
    row = conn.execute("SELECT status, idea FROM leads WHERE lead_id = ?", [lead_id]).fetchone()
    if row is None or row[0] != "open" or row[1].startswith(CLOSED_PREFIX):
        raise RegistryError(f"lead {lead_id} is not open")
    conn.execute(
        "INSERT INTO reviews (lead_id, created_at, author, kind, body) "
        "VALUES (?, ?, ?, 'proposal', ?)",
        [lead_id, datetime.now(UTC), author, body],
    )


def pending_proposals(conn: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """Proposals with no ruling after them, oldest first."""
    rows = conn.execute(
        """
        SELECT p.lead_id, p.created_at, p.author, p.body, l.area, l.idea
        FROM reviews p JOIN leads l USING (lead_id)
        WHERE p.kind = 'proposal' AND NOT EXISTS (
            SELECT 1 FROM reviews r
            WHERE r.lead_id = p.lead_id AND r.kind = 'ruling' AND r.created_at > p.created_at
        )
        ORDER BY p.created_at
        """
    ).fetchall()
    cols = ("lead_id", "created_at", "author", "proposal", "area", "idea")
    return [dict(zip(cols, r, strict=True)) for r in rows]


def rule(
    conn: duckdb.DuckDBPyConnection, lead_id: int, author: str, verdict: str, body: str
) -> None:
    """The methodologist's ruling on a pending proposal.

    Raises:
        RegistryError: Unknown verdict, or no pending proposal for the lead.
    """
    if verdict not in RULINGS:
        raise RegistryError(f"verdict must be one of {RULINGS}")
    if not any(p["lead_id"] == lead_id for p in pending_proposals(conn)):
        raise RegistryError(f"lead {lead_id} has no pending proposal")
    conn.execute(
        "INSERT INTO reviews (lead_id, created_at, author, kind, verdict, body) "
        "VALUES (?, ?, ?, 'ruling', ?, ?)",
        [lead_id, datetime.now(UTC), author, verdict, body],
    )


def open_run(
    conn: duckdb.DuckDBPyConnection,
    question_id: str,
    split: Split,
    git_sha: str,
    snapshot: str | None = None,
) -> int:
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
        "INSERT INTO runs (question_id, split, started_at, git_sha, snapshot) "
        "VALUES (?, ?, ?, ?, ?) RETURNING run_id",
        [question_id, split, now, git_sha, snapshot],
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
