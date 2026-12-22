"""E/X/U classes: hand cases, no use of eventual free agency, snapshot July totals."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb
import pytest

from savage_trade_evaluator.rules.control_evidence import (
    classify,
    cohort_by_year,
    conflicting,
    last_season,
)

SNAPSHOT = Path("/Users/robsavage/Documents/Trade-Intelligence/ti-20261216-1/snapshots/trades.db")
DEAL = date(2015, 7, 20)


def test_last_season_counts_a_fall_signing_from_next_year():
    assert last_season(date(2014, 12, 10), 1) == 2015
    assert last_season(date(2014, 12, 10), 3) == 2017
    assert last_season(date(2015, 2, 20), 1) == 2015  # spring signing starts that season
    assert last_season(date(2014, 9, 1), 2) == 2016


def test_classes_by_hand():
    seasons = {
        1: {2010, 2011, 2012, 2013, 2014},
        2: {2013, 2014},
        3: {2008, 2009, 2010, 2011, 2012, 2013, 2014},
    }
    signings = {
        1: [(date(2014, 12, 1), 2015)],
        3: [(date(2012, 12, 1), 2014)],
        4: [(date(2014, 12, 1), 2015)],
    }
    assert (
        classify(1, DEAL, seasons, signings) == "E"
    )  # 5 earlier seasons, one-year deal ending 2015
    assert classify(2, DEAL, seasons, signings) == "X"  # 2 earlier seasons: still controlled
    assert classify(3, DEAL, seasons, signings) == "U"  # deal ended 2014; no evidence about 2015
    assert classify(5, DEAL, seasons, signings) == "X"  # never played before: zero earlier seasons


def test_signing_after_the_deal_is_ignored():
    seasons = {1: set(range(2005, 2015))}
    assert classify(1, DEAL, seasons, {1: [(date(2015, 8, 1), 2015)]}) == "U"


def test_same_day_signings_that_disagree_settle_nothing():
    seasons = {1: set(range(2005, 2015))}
    day, older = date(2014, 12, 1), (date(2013, 12, 1), 2014)
    for rows in (
        [(day, 2015), (day, 2016)],
        [(day, 2016), (day, 2015)],
        [(day, 2016), (day, 2018)],
    ):
        assert classify(1, DEAL, seasons, {1: rows}) == "U" and conflicting(1, DEAL, {1: rows})
    assert classify(1, DEAL, seasons, {1: [older, (day, 2015), (day, 2015)]}) == "E"


def test_classification_does_not_read_eventual_free_agency():
    import inspect

    from savage_trade_evaluator.rules import control_evidence as ce

    assert "date_declared" not in inspect.getsource(ce.classify)
    assert "declared_fa_after" not in inspect.getsource(ce.cohort_by_year)


@pytest.mark.skipif(not SNAPSHOT.exists(), reason="trade snapshot not on this machine")
def test_snapshot_july_denominators_2012_2025():
    out = cohort_by_year(duckdb.connect(str(SNAPSHOT), read_only=True), range(2012, 2026))
    assert (
        sum(o["raw_ids"] for o in out.values()),
        sum(o["dedup_deals"] for o in out.values()),
    ) == (4327, 4316)
    assert sum(o["window_deals"] for o in out.values()) == 907
    assert sum(o["window_mlb_deals"] for o in out.values()) == 660
    tot = {k: sum(o[k] for o in out.values()) for k in ("legs", "E", "X", "U", "conflicts")}
    assert tot == {"legs": 1512, "E": 137, "X": 1041, "U": 334, "conflicts": 0}
    assert out[2016]["E"] == 0 and out[2021]["E"] == 24
