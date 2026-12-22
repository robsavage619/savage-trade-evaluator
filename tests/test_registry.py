"""Scoring-contract rules the registry enforces (own DuckDB file, no trades.db)."""

from __future__ import annotations

import subprocess
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

import duckdb
import numpy as np
import pandas as pd
import pytest
from scipy.stats import t as student_t

from savage_trade_evaluator.modeling import registry

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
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


def _commit(folder: Path, name: str, text: str) -> Path:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)

    if not (folder / ".git").exists():
        git("init", "-q")
        git("config", "user.email", "t@t")
        git("config", "user.name", "t")
    (folder / name).write_text(text)
    git("add", name)
    git("commit", "-q", "-m", name)
    return folder / name


@pytest.fixture
def script(tmp_path: Path) -> Callable[..., Path]:
    """A committed scoring script: 60 trades a fold, gain ``effect`` plus noise."""

    def build(
        effect: float = 0.05,
        *,
        seed: int = 1,
        first: int = 2014,
        step: int = 1,
        sealed: int = 2024,
    ) -> Path:
        text = f"""
import numpy as np
import pandas as pd

def rows(split):
    first = {first} if split == "folds" else {sealed}
    rng = np.random.default_rng({seed})
    season = np.repeat([first + {step} * i for i in range(4)], 60)
    return pd.DataFrame({{"cluster": np.arange(240), "fold": season, "season": season,
                         "d": {effect} + rng.normal(0, 0.1, 240)}})

def gain(rows):
    return rows["d"].mean()
"""
        return _commit(tmp_path, f"s{abs(hash((effect, seed, first, step, sealed)))}.py", text)

    return build


@pytest.fixture
def in_2028(monkeypatch: pytest.MonkeyPatch) -> None:
    class Later(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return datetime(2028, 2, 1, tzinfo=UTC)

    monkeypatch.setattr(registry, "datetime", Later)


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "OPENED_BY_ROB", {"q1": "2028-02-01: open q1"}, raising=False)


def _run(conn: duckdb.DuckDBPyConnection, run_id: int) -> dict[str, Any]:
    return conn.execute("SELECT * FROM runs WHERE run_id = ?", [run_id]).df().iloc[0].to_dict()


def test_identical_spec_is_refused_even_under_a_new_id(
    conn: duckdb.DuckDBPyConnection,
) -> None:
    reordered = {"transform": "additive", "columns": ["displaced_war"]}
    with pytest.raises(registry.RegistryError, match="q1"):
        _file(conn, "q2", spec=reordered)


def test_an_honest_run_passes_and_is_bound_to_what_was_scored(conn, script) -> None:
    path = script(0.05)
    run = _run(conn, registry.score(conn, "q1", "folds", path))
    assert run["passed"] and run["folds_better"] == 4 and run["n"] == 240
    assert run["gain"] == pytest.approx(0.05, abs=0.02)
    assert run["std_error"] == pytest.approx(0.1 / 240**0.5, rel=0.2)
    assert run["script"] == path.name and len(run["rows_sha256"]) == len(run["code_sha256"]) == 64
    again = _run(conn, registry.score(conn, "q1", "folds", path))
    assert (again["gain"], again["std_error"]) == (run["gain"], run["std_error"])
    assert again["rows_sha256"] == run["rows_sha256"]


def test_nobody_can_hand_the_registry_a_result(conn, script, tmp_path) -> None:
    assert not hasattr(registry, "close_run") and not hasattr(registry, "open_run")
    path = script(0.0)
    path.write_text(path.read_text().replace("0.0 +", "9.0 +"))
    with pytest.raises(registry.RegistryError, match="commit"):
        registry.score(conn, "q1", "folds", path)
    assert conn.execute("SELECT count(*) FROM runs").fetchone() == (0,)
    with pytest.raises(registry.RegistryError, match="supported needs"):
        registry.conclude(conn, "q1", verdict="supported", lesson="it works")


@pytest.mark.parametrize("first", [2018, 2022])
def test_protected_seasons_are_refused_in_a_fold_run(conn, script, first) -> None:
    with pytest.raises(registry.RegistryError, match="do not belong"):
        registry.score(conn, "q1", "folds", script(0.05, first=first))
    (error, passed) = conn.execute("SELECT error, passed FROM runs").fetchone()
    assert "do not belong" in error and passed is False


def test_holdout_is_never_scored(conn, script) -> None:
    with pytest.raises(registry.RegistryError, match="holdout"):
        registry.score(conn, "q1", "holdout", script())  # type: ignore[arg-type]


def test_crashed_runs_spend_budget(conn, tmp_path) -> None:
    broken = _commit(tmp_path, "broken.py", "def rows(split):\n    raise ValueError('diverged')\n")
    for _ in range(registry.YEARLY_TEST_BUDGET):
        with pytest.raises(ValueError, match="diverged"):
            registry.score(conn, "q1", "folds", broken)
    with pytest.raises(registry.RegistryError, match="budget"):
        registry.score(conn, "q1", "folds", broken)


def test_an_early_sealed_look_is_refused_before_any_row_is_read(conn, script, tmp_path) -> None:
    registry.score(conn, "q1", "folds", script(0.05))
    marker = tmp_path / "read"
    peek = _commit(tmp_path, "peek.py", f"open({str(marker)!r}, 'w').close()\n")
    with pytest.raises(registry.RegistryError, match="before 2028-01-01"):
        registry.score(conn, "q1", "sealed", peek)
    assert not marker.exists()
    assert registry.SEALED_OPENS["trade"] > date(2027, 11, 30)


def test_one_sealed_look_and_only_after_a_fold_pass(conn, script, in_2028, opened) -> None:
    path = script(0.05)
    with pytest.raises(registry.RegistryError, match="not passed its folds"):
        registry.score(conn, "q1", "sealed", path)
    registry.score(conn, "q1", "folds", path)
    assert _run(conn, registry.score(conn, "q1", "sealed", path))["passed"]
    with pytest.raises(registry.RegistryError, match="one look"):
        registry.score(conn, "q1", "sealed", path)


def test_pass_needs_the_bonferroni_bar_and_three_folds(conn, script, tmp_path) -> None:
    # z at alpha 0.0025 is about 2.81; this gain is near 2.4 standard errors.
    weak = _run(conn, registry.score(conn, "q1", "folds", script(0.0155, seed=0)))
    assert 0 < weak["gain"] / weak["std_error"] < 2.81 and not weak["passed"]
    text = (
        script(0.0)
        .read_text()
        .replace(
            "0.0 + rng.normal(0, 0.1, 240)",
            "np.where(season < 2016, 0.3, -0.01) + rng.normal(0, 0.01, 240)",
        )
    )
    two = _run(conn, registry.score(conn, "q1", "folds", _commit(tmp_path, "two.py", text)))
    assert two["gain"] / two["std_error"] > 2.81
    assert two["folds_better"] == 2 and not two["passed"]


def test_a_gain_carried_by_a_few_clusters_needs_far_more_evidence(monkeypatch) -> None:
    """The error and cutoff assumed many clusters; at two, chance passed about 15% (A3-12)."""
    monkeypatch.setattr(registry, "BOOTSTRAPS", 60)
    bar, passes = registry.per_test_alpha(), {}
    for tested, clusters in ((0, 2), (0, 8), (3, 60)):
        hits = 0
        for seed in range(100):
            rng = np.random.default_rng([clusters, seed])
            value = rng.normal(0, 1, clusters)
            rows = pd.DataFrame({"cluster": np.arange(clusters), "d": value})

            def gain(r: pd.DataFrame, k: int = tested) -> float:
                own = r["cluster"] < k
                return r["d"][own].mean() - r["d"][~own].mean() if k else r["d"].mean()

            error, dof = registry._cluster_error(rows, gain)
            assert 1 <= dof <= clusters - 1
            hits += error > 0 and gain(rows) / error > student_t.isf(bar, dof)
        passes[tested, clusters] = hits
    assert max(passes.values()) <= 3, passes


def test_underpowered_question_is_refused(conn: duckdb.DuckDBPyConnection) -> None:
    with pytest.raises(registry.RegistryError, match="cannot answer"):
        _file(conn, "q2", spec={"columns": ["x"]}, expected_effect=0.005, mde=0.0175)


def test_nothing_new_until_the_last_result_is_concluded(
    conn: duckdb.DuckDBPyConnection, script
) -> None:
    registry.score(conn, "q1", "folds", script(0.0))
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
    conn: duckdb.DuckDBPyConnection, script
) -> None:
    registry.score(conn, "q1", "folds", script(0.0))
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


def test_the_date_alone_does_not_open_sealed_data(conn, script, tmp_path, in_2028) -> None:
    registry.score(conn, "q1", "folds", script(0.05))
    marker = tmp_path / "read"
    peek = _commit(tmp_path, "peek.py", f"open({str(marker)!r}, 'w').close()\n")
    with pytest.raises(registry.RegistryError, match="Rob has not opened"):
        registry.score(conn, "q1", "sealed", peek)
    assert not marker.exists()


@pytest.mark.parametrize("first", [2022, 2023])
def test_trade_classes_seen_on_december_16_cannot_confirm(
    conn, script, in_2028, opened, first
) -> None:
    registry.score(conn, "q1", "folds", script(0.05))
    with pytest.raises(registry.RegistryError, match="do not belong in a sealed run"):
        registry.score(conn, "q1", "sealed", script(0.05, sealed=first))


def test_scoreboard_grades_replication(conn, script, in_2028, opened) -> None:
    registry.score(conn, "q1", "folds", script(0.05))
    registry.score(conn, "q1", "sealed", script(0.0))

    (row,) = registry.scoreboard(conn)
    assert row["fold_passes"] == 1 and row["sealed_looks"] == 1
    assert row["confirmed"] == 0 and row["replication_rate"] == 0.0
    with pytest.raises(registry.RegistryError, match="confirmed needs"):
        registry.conclude(conn, "q1", verdict="confirmed", lesson="x")
    registry.conclude(conn, "q1", verdict="refuted", cause="chance", lesson="did not hold up")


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
