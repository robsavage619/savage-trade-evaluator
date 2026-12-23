"""The trade outcome window separates more playing time from better play (A5-11)."""

from __future__ import annotations

from typing import Any

import duckdb
import pytest

from savage_trade_evaluator.storage import outcome_views, trade_views
from savage_trade_evaluator.storage.schemas import DDL_STATEMENTS


def _store(pa: int, rep: float, war: float = 3.2) -> duckdb.DuckDBPyConnection:
    """One hitter traded in 2012: 2.0 WAR in 400 PA before, ``war`` in ``pa`` after (0: none)."""
    c = duckdb.connect(":memory:")
    for ddl in DDL_STATEMENTS:
        c.execute(ddl)
    c.execute("CREATE TABLE IF NOT EXISTS teams (mlb_team_id INTEGER, bref_code TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS team_aliases (bref_code TEXT, mlb_team_id INTEGER)")
    c.execute("INSERT INTO teams (mlb_team_id, bref_code) VALUES (135, 'SDP'), (121, 'NYM')")
    c.execute(
        "INSERT INTO transactions (transaction_id, leg_index, date, type_code, from_team_id, "
        "to_team_id, player_id, player_name, season, source) "
        "VALUES (1, 0, '2012-12-10', 'TR', 121, 135, 7, 'x', 2012, 't')"
    )
    for year, team, n, won, r in ((2011, "NYM", 400, 2.0, 1.3), (2013, "SDP", pa, war, rep)):
        if not n:
            continue
        c.execute(
            "INSERT INTO bwar_batting (bref_id, name_common, mlb_id, year_id, team_id, stint_id, "
            "g, pa, war, war_rep, source) VALUES ('b', 'x', 7, ?, ?, 1, 100, ?, ?, ?, 't')",
            [year, team, n, won, r],
        )
    trade_views.create_all(c)
    outcome_views.create_all(c)
    return c


def _window(pa: int, rep: float, war: float = 3.2) -> dict[str, Any]:
    c = _store(pa, rep, war)
    return c.execute("SELECT * FROM trade_player_war_window").df().iloc[0].to_dict()


def test_more_playing_time_and_better_play_give_different_rows() -> None:
    more, better = _window(640, 2.08), _window(400, 1.3)
    assert more["war_t_plus_1"] == better["war_t_plus_1"] == 3.2
    assert (more["pa_t_plus_1"], better["pa_t_plus_1"]) == (640, 400)
    assert more["pa_t_minus_1"] == 400
    # above replacement playing time: 0.7 before; 1.12 with more turns, 1.9 with better play
    before = more["war_t_minus_1"] - more["war_rep_t_minus_1"]
    assert before == pytest.approx(0.7)
    assert more["war_t_plus_1"] - more["war_rep_t_plus_1"] == pytest.approx(1.12)
    assert better["war_t_plus_1"] - better["war_rep_t_plus_1"] == pytest.approx(1.9)


def test_a_hitters_change_splits_into_turns_and_play_and_adds_up() -> None:
    more, better, both = _window(640, 2.08), _window(400, 1.3), _window(600, 1.9, war=4.5)
    assert more["war_change_from_turns"] == pytest.approx(1.2)
    assert more["war_change_from_play"] == pytest.approx(0)
    assert better["war_change_from_turns"] == pytest.approx(0)
    assert better["war_change_from_play"] == pytest.approx(1.2)
    assert both["war_change_from_turns"] + both["war_change_from_play"] == pytest.approx(2.5)
    assert min(both["war_change_from_turns"], both["war_change_from_play"]) > 1


def test_a_hitter_with_no_next_season_has_no_split() -> None:
    gone = _window(0, 0.0)
    assert gone["hitter_t_minus_1"]
    assert all(gone[k] != gone[k] for k in ("war_t_plus_1", "war_change_from_turns"))


def test_the_trade_outcome_carries_what_playing_time_alone_earned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two hitters with the same WAR after a trade: one was given the job, one played better."""
    from contextlib import nullcontext

    from savage_trade_evaluator.modeling.v2 import outcomes

    monkeypatch.setattr(outcomes, "compute_empirical_dollar_per_war", lambda: {2012: 6e6})
    got = []
    for pa, rep in ((640, 2.08), (400, 1.3)):
        store = _store(pa, rep)
        monkeypatch.setattr(outcomes.db, "connect", lambda c=store, **_: nullcontext(c))
        got.append(outcomes.build_outcomes_windowed(2012, 2012).iloc[0])
    assert got[0]["war_delta"] == got[1]["war_delta"] == pytest.approx(3.2)
    assert [r["war_delta_playing_time"] for r in got] == pytest.approx([2.08, 1.3])
