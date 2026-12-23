"""A forecast for a past date learns only from what had happened by then."""

from __future__ import annotations

from datetime import date
from functools import partial

import numpy as np
import pytest

from savage_trade_evaluator.modeling import structural
from savage_trade_evaluator.rules import trade_validity as tv
from savage_trade_evaluator.storage import db, outcome_views, schemas, teams, trade_views

WHEN = date(2006, 7, 30)
SOLID, MATE, STAR = 20040, 20032, 20037  # about 1.4, 1.7 and 7.4 WAR a year
CAREER = 8


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """Two clubs, ten debuts a year with 8-season careers, and 24 Retrosheet trades a year."""
    monkeypatch.setattr(db, "connect", partial(db.connect, tmp_path / "t.db"))
    rng = np.random.default_rng(3)
    with db.connect() as conn:
        schemas.initialize(conn)
        teams.initialize(conn)
        conn.execute(
            "CREATE TABLE mlb_free_agents (mlb_player_id INTEGER, date_signed DATE, "
            "contract_years INTEGER, notes TEXT, kind TEXT, is_minor_league BOOLEAN)"
        )
        trade_views.create_all(conn)
        outcome_views.create_all(conn)
        seasons, moves = [], []
        for year in range(1980, 2013):
            active = [d * 10 + k for d in range(year - CAREER + 1, year + 1) for k in range(10)]
            for p in active:
                club = "LAA" if (p + year) % 2 else "ARI"
                war = round(p % 10 / 2 + rng.normal(0, 1), 2)
                seasons.append((p, f"b{p}", year, club, 1, war, 150))
            picks = rng.choice(active, 24, replace=False)
            for k in range(24):
                home = k % 2
                # one in four has never played and never will; Retrosheet gives him no id
                pid = None if k % 4 == 3 else int(picks[k])
                day = date(year, 7, 20) if k % 3 else date(year, 2, 1)
                name = f"P{pid}" if pid else f"Prospect {k}"
                moves.append(
                    (year * 100 + k, day, 108 + home, 109 - home, pid, name, year, "retrosheet")
                )
        for table in ("bwar_batting", "bwar_pitching"):
            conn.executemany(
                f"INSERT INTO {table} "
                "(mlb_id, bref_id, year_id, team_id, stint_id, war, g, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 't')",
                seasons,
            )
        conn.executemany(
            "INSERT INTO transactions (transaction_id, leg_index, date, type_code, from_team_id, "
            "to_team_id, player_id, player_name, season, source) "
            "VALUES (?, 0, ?, 'TR', ?, ?, ?, ?, ?, ?)",
            moves,
        )
    _forget()
    yield
    _forget()


def _forget() -> None:
    structural.window_fit.cache_clear()
    structural.control_fit.cache_clear()


def _score(through: int = 2006) -> dict:
    _forget()
    out = structural.score_players([SOLID], WHEN, {SOLID: through})
    return {k: out[k] for k in ("mean", "p5", "p95", "under_control", "train_end_season")}


def test_nothing_after_the_trade_moves_its_forecast(store) -> None:
    before = _score()
    assert before["train_end_season"] == 2000
    with db.connect() as conn:
        for table in ("bwar_batting", "bwar_pitching"):
            conn.execute(f"UPDATE {table} SET war = war * 3 + 1 WHERE year_id >= 2006")
        conn.execute("DELETE FROM transactions WHERE date > ?", [WHEN])
    assert _score() == before
    with db.connect() as conn:
        conn.execute("UPDATE bwar_batting SET war = war + 1 WHERE year_id = 2004")
    assert _score() != before
    note = structural.score_players([SOLID], WHEN)["note"]
    assert "today's version of past WAR" in note  # the correction above moved a 2006 forecast


def test_players_who_never_reached_mlb_are_in_the_training_trades(store) -> None:
    sides = structural.side_features(1995, 2005)
    assert sides["n_legs"].sum() == 11 * 24
    with db.connect(read_only=True) as conn:
        legs = structural.held_war(conn, structural.control_legs(conn, 1995, 2005), 0)
    assert legs.loc[legs["mlb_player_id"] < 0, "held_war"].eq(0).all()


def test_two_months_held_are_worth_less_than_three_seasons_and_the_candidate_says_it_failed(
    store,
) -> None:
    short, long = _score(2006)["under_control"], _score(2008)["under_control"]
    assert short["mean"] < long["mean"]
    assert "not adopted" in short["note"] and "failed" in short["note"]
    assert structural.score_players([SOLID], WHEN)["under_control"] is None  # no end given


def test_a_star_is_priced_as_a_rental_and_refused_with_five_more_seasons(store) -> None:
    rental = structural.score_players([STAR], WHEN, {STAR: 2006})["under_control"]
    long = structural.score_players([STAR], WHEN, {STAR: 2011})["under_control"]
    assert rental["mean"] > 0
    assert set(long) == {"note"} and "5 more seasons of control" in long["note"]
    # one player without support leaves the package without a number too
    both = structural.score_players([SOLID, STAR], WHEN, {SOLID: 2006, STAR: 2011})
    assert set(both["under_control"]) == {"note"}
    assert both["mean"]  # the printed forecast still answers


def test_a_package_is_the_sum_of_its_players(store) -> None:
    def mean(control: dict[int, int]) -> float:
        out = structural.score_players(list(control), WHEN, control)["under_control"]
        return out["mean"]

    apart = mean({SOLID: 2006}) + mean({MATE: 2008})
    assert mean({SOLID: 2006, MATE: 2008}) == pytest.approx(apart, abs=0.02)


def test_the_shortest_end_in_bulk_matches_the_check_for_one_player(store) -> None:
    with db.connect(read_only=True) as conn:
        legs = structural.control_legs(conn, 2003, 2005)
        for leg in legs.head(12).to_dict("records"):
            when = leg["date"].date()
            one = min(tv.control_end(conn, int(leg["mlb_player_id"]), when, {}).ends)
            assert leg["sure"] == min(one - when.year, structural.WINDOW_SEASONS)


def test_a_small_early_league_is_whole_and_a_half_loaded_season_is_not(store) -> None:
    with db.connect() as conn:
        conn.execute("DELETE FROM bwar_batting WHERE year_id < 1995 AND mlb_id % 10 > 6")
        structural.require_whole_seasons(conn, 1985, 1991)
        structural.require_whole_seasons(conn, 1980, 2012)
        conn.execute("DELETE FROM bwar_batting WHERE year_id = 2003 AND mlb_id % 10 > 3")
        with pytest.raises(ValueError, match="2003"):
            structural.require_whole_seasons(conn, 1980, 2012)
