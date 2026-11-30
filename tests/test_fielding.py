"""Fielding ingest: innings notation and split flattening (no network)."""

from __future__ import annotations

from savage_trade_evaluator.ingest.fielding import innings_to_outs, parse_fielding


def test_innings_notation_is_thirds() -> None:
    assert innings_to_outs("16.2") == 50
    assert innings_to_outs("0.1") == 1
    assert innings_to_outs(None) is None


def test_one_row_per_player_club_position() -> None:
    split = {
        "stat": {"games": 7, "gamesStarted": 0, "innings": "8.2", "chances": 4, "errors": 0},
        "player": {"id": 1},
        "team": {"id": 117},
        "position": {"abbreviation": "P"},
    }
    other_club = {**split, "team": {"id": 116}}
    no_club = {**split, "team": {}}
    rows = parse_fielding(2019, {"stats": [{"splits": [split, other_club, no_club]}]})
    assert [(r["team_id"], r["outs"]) for r in rows] == [(117, 26), (116, 26)]
