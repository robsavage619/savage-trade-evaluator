"""Affiliate-to-parent map: unit tests, plus 2010-2013 snapshot figures and the official oracle."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from savage_trade_evaluator.storage.affiliate_parent import (
    club_of,
    deal_mapped,
    learn_parent_map,
    mapped_deals_by_year,
)

SNAPSHOT = Path("/Users/robsavage/Documents/Trade-Intelligence/ti-20261216-1/snapshots/trades.db")
ORACLE = Path(__file__).parent / "fixtures" / "mlb_affiliate_parents_2010_2013.json"
MLB = {133, 140}
D = "2011-01-08"


def _mem() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect(":memory:")
    c.execute("CREATE TABLE teams (mlb_team_id INTEGER)")
    c.execute("INSERT INTO teams VALUES (133), (140)")
    c.execute(
        "CREATE TABLE milb_player_seasons (mlb_player_id INTEGER, season INTEGER, team_id INTEGER)"
    )
    c.execute(
        "CREATE TABLE team_rosters "
        "(player_id INTEGER, season INTEGER, roster_type VARCHAR, team_id INTEGER)"
    )
    # 420: 4 of 4 on club 133 (kept); 448: 2/2 split (dropped); 999: 2 players (dropped)
    for pid, aff, club in [
        (1, 420, 133),
        (2, 420, 133),
        (3, 420, 133),
        (4, 420, 133),
        (5, 448, 140),
        (6, 448, 140),
        (7, 448, 133),
        (8, 448, 133),
        (9, 999, 140),
        (10, 999, 140),
    ]:
        c.execute("INSERT INTO milb_player_seasons VALUES (?, 2011, ?)", [pid, aff])
        c.execute("INSERT INTO team_rosters VALUES (?, 2011, '40Man', ?)", [pid, club])
    return c


def test_learned_map_keeps_only_large_lopsided_votes():
    assert learn_parent_map(_mem()) == {(2011, 420): 133}


def test_club_of_uses_agreeing_neighbor_seasons_only():
    pmap = {(2010, 5): 133, (2012, 5): 133, (2010, 6): 133, (2012, 6): 140}
    assert club_of(pmap, MLB, 2011, 5) == 133
    assert club_of(pmap, MLB, 2011, 6) is None
    assert club_of(pmap, MLB, 2011, 5, fallback=False) is None
    assert club_of(pmap, MLB, 2011, 140) == 140


def test_companion_leg_is_resolved_from_the_two_club_deal():
    legs = [(D, 140, 133, 1, "a"), (D, 420, 448, 2, "b")]
    assert not deal_mapped(legs, 2011, {}, MLB, repair=False)
    assert not deal_mapped(legs, 2011, {}, MLB)  # both ends unknown: stays unmapped
    assert deal_mapped(legs, 2011, {(2011, 420): 133}, MLB)  # 448 must be the other club
    assert not deal_mapped([(D, 420, 448, 2, "b")], 2011, {(2011, 420): 133, (2011, 448): 133}, MLB)


needs_snapshot = pytest.mark.skipif(
    not SNAPSHOT.exists(), reason="trade snapshot not on this machine"
)


@needs_snapshot
def test_snapshot_2011_13_agreement_figures_and_official_oracle():
    conn = duckdb.connect(str(SNAPSHOT), read_only=True)
    pmap = learn_parent_map(conn)
    oracle = {
        (int(y), int(t)): p
        for y, d in json.loads(ORACLE.read_text())["parents"].items()
        for t, p in d.items()
    }
    seasons = [(k, v) for k, v in pmap.items() if 2010 <= k[0] <= 2013]
    assert len(seasons) >= 290
    assert all(oracle[k] == v for k, v in seasons), (
        "learned map disagrees with the official parent map"
    )
    got = mapped_deals_by_year(conn, pmap, range(2011, 2014))
    assert {y: (v["raw_ids"], v["dedup_deals"], v["mapped_raw"]) for y, v in got.items()} == {
        2011: (204, 204, 65),
        2012: (237, 237, 147),
        2013: (255, 254, 160),
    }
    assert [got[y]["mapped_repaired"] for y in (2011, 2012, 2013)] == [140, 171, 185]


@needs_snapshot
def test_official_map_gives_the_upper_bound_counts():
    conn = duckdb.connect(str(SNAPSHOT), read_only=True)
    oracle = {
        (int(y), int(t)): p
        for y, d in json.loads(ORACLE.read_text())["parents"].items()
        for t, p in d.items()
    }
    got = mapped_deals_by_year(conn, oracle, range(2011, 2014))
    assert [got[y]["mapped_repaired"] for y in (2011, 2012, 2013)] == [159, 185, 195]
