"""suggest-trades ranks on captured WAR, never on the V3 model that lost to the median null."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb
import pytest
from typer.testing import CliRunner

from savage_trade_evaluator.cli import app
from savage_trade_evaluator.modeling import production_fit, structural
from savage_trade_evaluator.rules import trade_validity
from savage_trade_evaluator.rules.trade_validity import ControlEnd, TradeCheck
from savage_trade_evaluator.storage import affiliate_parent

STAR, STEADY, BARRED, MISSING = 1, 2, 3, 4
NAMES = {STAR: "Maybe Long", STEADY: "Known Short", BARRED: "Not Tradable", MISSING: "No Seasons"}
# Mean captured WAR by (player, last season of control).
WAR = {(STAR, 2025): 1.0, (STAR, 2030): 9.0, (STEADY, 2027): 3.0}


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "test.db"
    with duckdb.connect(str(path)) as conn:
        conn.execute("CREATE TABLE standings (bref_code VARCHAR)")
        conn.execute("CREATE TABLE team_season_features (bref_code VARCHAR, season INTEGER)")
        conn.execute("INSERT INTO standings VALUES ('HOU'), ('NYY')")
        conn.execute("CREATE TABLE mlb_people (mlb_player_id INTEGER, full_name VARCHAR)")
        for table in ("bwar_batting", "bwar_pitching"):
            conn.execute(
                f"CREATE TABLE {table} (mlb_id INTEGER, name_common VARCHAR, team_id VARCHAR,"
                " year_id INTEGER, war DOUBLE)"
            )
        for pid, name in NAMES.items():
            conn.execute("INSERT INTO mlb_people VALUES (?, ?)", [pid, name])
            conn.execute("INSERT INTO bwar_batting VALUES (?, ?, 'NYY', 2024, 4.0)", [pid, name])
    monkeypatch.setattr("savage_trade_evaluator.cli.db.DUCKDB_PATH", path)

    def check(_conn: object, *, player_ids: list[int], **_: object) -> TradeCheck:
        pid = player_ids[0]
        if pid == BARRED:
            return TradeCheck("refused", ("no-trade: he belongs to someone else",), ())
        ends = (2025, 2030) if pid == STAR else (2027,)
        assumed = ("lockout unconfirmed", "holder unclear")[: 2 if pid == STAR else 1]
        return TradeCheck("unverified", (), assumed, {pid: ControlEnd(ends, "test")})

    def score(ids: list[int], _when: date, control: dict[int, int]) -> dict[str, object]:
        if ids[0] == MISSING:
            raise ValueError("no bWAR season in the store")
        mean = WAR[ids[0], control[ids[0]]]
        return {"mean": mean, "p5": mean - 1, "p95": mean + 5, "p_positive": 0.7, "note": "dated"}

    def no_v3(*_: object, **__: object) -> None:
        raise AssertionError("suggest-trades must not load the V3 fit")

    monkeypatch.setattr(trade_validity, "current_clubs", lambda _c, last, _w: dict(last))
    monkeypatch.setattr(trade_validity, "check_trade", check)
    monkeypatch.setattr(affiliate_parent, "learn_parent_map", lambda _c: {})
    monkeypatch.setattr(structural, "score_players", score)
    monkeypatch.setattr(production_fit, "get_fit", no_v3)


@pytest.mark.usefixtures("store")
def test_ranks_on_the_shortest_control_the_record_allows() -> None:
    out = CliRunner().invoke(app, ["suggest-trades", "--receiver", "HOU", "--season", "2025"])
    assert out.exit_code == 0, out.output
    assert out.output.index("Known Short") < out.output.index("Maybe Long")
    assert "+9.00" in out.output  # the long-control case is shown, not ranked on
    assert "V3" not in out.output


@pytest.mark.usefixtures("store")
def test_says_who_was_left_out_and_what_the_list_is_not() -> None:
    out = CliRunner().invoke(app, ["suggest-trades", "--receiver", "HOU", "--season", "2025"])
    assert "Not Tradable" in out.output
    assert "belongs to someone else" in out.output
    assert "no bWAR season" in out.output
    assert "same for every club" in out.output
    assert "extension" in out.output
    assert "dated" in out.output


@pytest.mark.usefixtures("store")
def test_flags_only_the_player_whose_doubt_is_his_own() -> None:
    out = CliRunner().invoke(app, ["suggest-trades", "--receiver", "HOU", "--season", "2025"])
    row = {n: next(x for x in out.output.splitlines() if n in x) for n in ("Maybe", "Known")}
    assert row["Maybe"].endswith("?")
    assert not row["Known"].endswith("?")
    assert out.output.count("lockout unconfirmed") == 1
