"""lab.db: the seal is in what the file holds, and agents cannot reach past it."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import duckdb
import pytest

from savage_trade_evaluator import lab
from savage_trade_evaluator.modeling import registry

REPO = Path(__file__).resolve().parents[1]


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


def test_a_cut_off_result_says_so(snapshot: Path) -> None:
    full = lab.query("SELECT * FROM range(200)", snapshot)
    assert len(full) == 200 and not full.attrs["truncated"]
    assert "cut at" not in lab.render(full)
    cut = lab.query("SELECT * FROM range(201)", snapshot)
    assert len(cut) == 200 and cut.attrs["truncated"]
    assert "cut at 200 rows" in lab.render(cut)


def _run_lab_head() -> str:
    """The lines of run-lab.sh that pick today's area and detour, ready to run under zsh."""
    text = (REPO / "deploy" / "run-lab.sh").read_text()
    start = text.index("doy=$(")
    end = text.index("run_agent()")
    return text[start:end]


@pytest.mark.skipif(shutil.which("zsh") is None, reason="run-lab.sh runs under zsh")
def test_a_third_of_passes_are_detours_in_every_area() -> None:
    head = _run_lab_head().replace("$(date +%j | sed 's/^0*//')", "$DOY")
    head = head.replace("$(( $(date +%s) / 86400 ))", "$DAYS")
    seen: dict[str, int] = {}
    total = 0
    for day in range(20_000, 21_100):
        doy = day % 365 + 1
        out = subprocess.run(
            ["zsh", "-c", head + 'print -r -- "$area|$detour"'],
            env={"DOY": str(doy), "DAYS": str(day), "PATH": os.environ["PATH"]},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        area, detour = out.strip().split("|", 1)
        total += 1
        if detour.startswith("Today is a detour pass"):
            seen[area] = seen.get(area, 0) + 1
    assert set(seen) == set(registry.AREAS)
    assert 0.30 < sum(seen.values()) / total < 0.37


def test_the_specialist_prompt_carries_the_curiosity_pass() -> None:
    prompt = (REPO / "deploy" / "jobs" / "lab-specialist.md").read_text()
    for needle in ("Curiosity pass", "HUNCH:", "where nothing should happen", "__DETOUR__"):
        assert needle in prompt
    sed = (REPO / "deploy" / "run-lab.sh").read_text()
    assert "s#__DETOUR__#$detour#g" in sed
    assert not any(ch in _run_lab_head().split("detour=", 1)[1].split("fi")[0] for ch in "#&")
