"""Question registry, scoreboard and research backlog for the lab.

Implements the scoring contract in ``docs/EXPERIMENT_PROTOCOL.md`` (v2.0). Lives in
its own DuckDB file so the daily refresh's write lock on ``trades.db`` cannot block it.

Three loops are enforced here, not requested:

- Scoring: ``score`` reserves a run, runs a committed script, computes the gain, its
  error and the folds itself, and stores a hash of the rows. No caller can hand it a
  number, and a crashed run still spends budget.
- Learning: once a question has a result, nothing new can be filed until it is
  concluded with a verdict, a cause from ``CAUSES`` and a lesson (``conclude``).
  ``scoreboard`` reports how often fold passes survive the sealed look.
- Exploring: ideas wait as leads (``add_lead``); ``next_leads`` ranks the least
  tested areas first, and a question must clear its own power check to be filed.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
from scipy.stats import t as student_t

from savage_trade_evaluator.config import DATA_DIR

if TYPE_CHECKING:
    from types import ModuleType

    import duckdb
    import pandas as pd

REGISTRY_PATH = DATA_DIR / "duckdb" / "registry.db"
YEARLY_TEST_BUDGET = 20
FAMILY_ALPHA = 0.05
MIN_FOLDS_BETTER = 3
BOOTSTRAPS = 400

# Per instrument: the seasons a fold run may score, and when its sealed data may be read.
# A trade side from 2022 needs its T+5 season, 2027; a bench season needs only itself.
FOLD_SEASONS = {"trade": range(2014, 2018), "bench": range(2011, 2026)}
SEALED_SEASONS = {"trade": 2022, "bench": 2026}
SEALED_OPENS = {"trade": date(2028, 1, 1), "bench": date(2027, 1, 1)}
# Trade classes already scored once, on 2026-12-16, without Rob's leave. They confirm nothing.
EXPOSED_SEASONS = {"trade": frozenset({2022, 2023}), "bench": frozenset()}
# Question id to the date and words Rob opened its sealed look with. A date alone opens nothing.
OPENED_BY_ROB: dict[str, str] = {}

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
-- What the registry itself scored. Empty on q001, which was closed from supplied numbers.
ALTER TABLE runs ADD COLUMN IF NOT EXISTS script VARCHAR;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS rows_sha256 VARCHAR;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS code_sha256 VARCHAR;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS fold_gains VARCHAR;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS degrees_freedom DOUBLE;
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
        RegistryError: Missing lesson, missing cause on a negative verdict, or a verdict
            the logged runs do not support.
    """
    if not lesson.strip():
        raise RegistryError("every verdict needs a lesson")
    if verdict in ("killed", "refuted") and cause is None:
        raise RegistryError(f"a {verdict} question needs a cause from {CAUSES}")
    needs = {
        "supported": ("folds", True), "confirmed": ("sealed", True),
        "refuted": ("sealed", False),
    }.get(verdict)  # fmt: skip
    if needs and _last_result(conn, question_id, needs[0]) is not needs[1]:
        outcome = "passed" if needs[1] else "failed"
        raise RegistryError(f"{verdict} needs a {needs[0]} run that {outcome}; none is logged")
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


def _last_result(conn: duckdb.DuckDBPyConnection, question_id: str, split: str) -> bool | None:
    """Whether the newest finished, error-free run of a split passed; None without one."""
    row = conn.execute(
        "SELECT passed FROM runs WHERE question_id = ? AND split = ? AND error IS NULL "
        "AND finished_at IS NOT NULL ORDER BY run_id DESC LIMIT 1",
        [question_id, split],
    ).fetchone()
    return None if row is None else bool(row[0])


def _open_run(conn: duckdb.DuckDBPyConnection, question_id: str, split: str, script: Path) -> int:
    """Reserve a run before any data is read. Returns the run id."""
    if split not in ("folds", "sealed"):
        raise RegistryError(
            f"split {split!r} is not scoreable; the 2018-2021 holdout is reported only"
        )
    instrument = _instrument(conn, question_id)
    sha = committed_sha(script)
    now = datetime.now(UTC)
    if split == "folds" and budget_left(conn, now.year) <= 0:
        raise RegistryError(f"{now.year} fold-test budget of {YEARLY_TEST_BUDGET} is spent")
    if split == "sealed":
        if conn.execute(
            "SELECT 1 FROM runs WHERE question_id = ? AND split = 'sealed'", [question_id]
        ).fetchone():
            raise RegistryError(f"{question_id} already had its one look at sealed data")
        if now.date() < SEALED_OPENS[instrument]:
            raise RegistryError(
                f"sealed {instrument} data cannot be read before {SEALED_OPENS[instrument]}"
            )
        if _last_result(conn, question_id, "folds") is not True:
            raise RegistryError(f"{question_id} has not passed its folds")
        if question_id not in OPENED_BY_ROB:
            raise RegistryError(f"Rob has not opened sealed data for {question_id} (OPENED_BY_ROB)")
    row = conn.execute(
        "INSERT INTO runs (question_id, split, started_at, git_sha, script) "
        "VALUES (?, ?, ?, ?, ?) RETURNING run_id",
        [question_id, split, now, sha, script.name],
    ).fetchone()
    assert row is not None
    return int(row[0])


def _instrument(conn: duckdb.DuckDBPyConnection, question_id: str) -> str:
    row = conn.execute(
        "SELECT spec_json FROM questions WHERE question_id = ?", [question_id]
    ).fetchone()
    if row is None:
        raise RegistryError(f"{question_id} is not filed")
    # The stricter seal applies to a spec that does not say.
    instrument = json.loads(row[0]).get("instrument", "trade")
    if instrument not in FOLD_SEASONS:
        raise RegistryError(f"instrument {instrument!r} is not one of {tuple(FOLD_SEASONS)}")
    return instrument


def _load(script: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"_scored_{script.stem}", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _package_sha() -> str:
    """Hash of every module of this package the run loaded."""
    package = __name__.partition(".")[0]
    files = {
        name: Path(path).read_bytes()
        for name, m in list(sys.modules.items())
        if name.partition(".")[0] == package and (path := getattr(m, "__file__", None))
    }
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(name.encode() + b"\0" + files[name])
    return digest.hexdigest()


def _check_rows(rows: pd.DataFrame, split: str, instrument: str) -> None:
    missing = {"cluster", "fold", "season"} - set(rows.columns)
    if missing or rows.empty:
        raise RegistryError(f"scored rows are empty or lack {sorted(missing)}")
    seasons = {int(s) for s in rows["season"]}
    if split == "folds":
        wrong = sorted(seasons - set(FOLD_SEASONS[instrument]))
    else:
        wrong = sorted(
            s for s in seasons if s < SEALED_SEASONS[instrument] or s in EXPOSED_SEASONS[instrument]
        )
    if wrong:
        raise RegistryError(f"seasons {wrong} do not belong in a {split} run")


def score(conn: duckdb.DuckDBPyConnection, question_id: str, split: Split, script: Path) -> int:
    """Run a committed script and log what the registry computes from it. Returns the run id.

    The script defines ``rows(split)``, a frame with ``cluster`` (the unit resampled for
    the error, such as a trade or a player), ``fold`` and ``season``, and ``gain(rows)``,
    the improvement in the predicted direction on any subset of those rows. The registry
    calls ``gain`` on all rows, on each fold and on resampled clusters. The bar is a
    one-sided t test at ``per_test_alpha()``, with degrees of freedom from the clusters
    that move the gain, and for fold runs a better score in at least ``MIN_FOLDS_BETTER``
    folds.

    Raises:
        RegistryError: The contract forbids the run, or its rows. A run that got as far
            as reading data stays logged with its error and still counts.
    """
    script = script.resolve()
    run_id = _open_run(conn, question_id, split, script)
    try:
        module = _load(script)
        rows = module.rows(split).reset_index(drop=True)
        _check_rows(rows, split, _instrument(conn, question_id))
        gain = float(module.gain(rows))
        folds = {str(k): float(module.gain(g)) for k, g in rows.groupby("fold")}
        std_error, dof = _cluster_error(rows, module.gain)
    except Exception as exc:
        conn.execute(
            "UPDATE runs SET finished_at = ?, passed = FALSE, error = ? WHERE run_id = ?",
            [datetime.now(UTC), repr(exc), run_id],
        )
        raise
    better = sum(g > 0 for g in folds.values())
    passed = bool(std_error > 0 and gain / std_error > student_t.isf(per_test_alpha(), dof))
    if split == "folds":
        passed = passed and better >= MIN_FOLDS_BETTER
    content = rows.to_csv(index=False).encode()
    conn.execute(
        "UPDATE runs SET finished_at = ?, gain = ?, std_error = ?, folds_better = ?, n = ?, "
        "passed = ?, rows_sha256 = ?, code_sha256 = ?, fold_gains = ?, degrees_freedom = ? "
        "WHERE run_id = ?",
        [
            datetime.now(UTC), gain, std_error, better, len(rows), passed,
            hashlib.sha256(content).hexdigest(), _package_sha(), json.dumps(folds),
            dof, run_id,
        ],
    )  # fmt: skip
    return run_id


def _cluster_error(rows: pd.DataFrame, gain: Any) -> tuple[float, float]:
    """Standard error of ``gain`` over whole clusters, and its degrees of freedom.

    The bootstrap error is too small when few clusters carry the gain, so the
    leave-one-cluster-out error is used when it is larger. The degrees of freedom come from
    how unevenly dropping each cluster moves the gain: three tested players among two
    hundred count as about three.
    """
    rng = np.random.default_rng(20261129)
    owner, names = rows["cluster"].factorize()
    if len(names) < 2:
        return 0.0, 1.0
    members = [np.flatnonzero(owner == i) for i in range(len(names))]
    draws = (rng.integers(0, len(members), len(members)) for _ in range(BOOTSTRAPS))
    gains = [gain(rows.iloc[np.concatenate([members[i] for i in d])]) for d in draws]
    without = np.array([gain(rows[owner != i]) for i in range(len(names))], dtype=float)
    moved = without - without.mean()
    if not moved.any():
        return 0.0, 1.0
    left_out = np.sqrt((1 - 1 / len(names)) * (moved**2).sum())
    dof = (moved**2).sum() ** 2 / (moved**4).sum()
    error = float(np.maximum(np.std(gains, ddof=1), left_out))
    return error, float(np.clip(dof, 1, len(names) - 1))
