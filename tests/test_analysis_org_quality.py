"""Hermetic tests for org-quality franchise aliasing and credit aggregation."""

from __future__ import annotations

from contextlib import closing

import duckdb
import pandas as pd
import pytest

from savage_trade_evaluator.analysis import org_quality
from savage_trade_evaluator.analysis.org_quality import (
    CURRENT_30_FRANCHISES,
    DRAFT_NAME_TO_BREF,
    FRANCHISE_ALIASES,
    FULL_NAMES,
    _alias,
    _dev_credit,
    _intl_credit,
)


def test_alias_maps_historical_codes() -> None:
    assert _alias("TBD") == "TBR"
    assert _alias("MON") == "WSN"
    assert _alias("HOU") == "HOU"
    assert _alias(None) is None


def test_alias_targets_are_current_franchises() -> None:
    assert set(FRANCHISE_ALIASES.values()) <= CURRENT_30_FRANCHISES
    assert set(DRAFT_NAME_TO_BREF.values()) <= CURRENT_30_FRANCHISES
    assert set(FULL_NAMES) == CURRENT_30_FRANCHISES


def test_dev_credit_filters_and_aggregates() -> None:
    df = pd.DataFrame(
        {
            "mlb_id": [1, 2, 3, 4, 5, 6],
            "first_mlb_team": ["HOU", "HOU", "XYZ", None, "BOS", "HOU"],
            "career_war": [10.0, 5.0, 3.0, 2.0, 2.0, 4.0],
            "first_year": [2000, 1980, 2000, 2000, 1995, 2010],
        }
    )
    out = _dev_credit(df, since_year=1990)
    assert len(out) == 2
    assert out.loc["HOU", "n_mlb_debutees"] == 2
    assert out.loc["HOU", "dev_war"] == 14.0
    assert out.loc["BOS", "dev_war"] == 2.0
    assert out.index[0] == "HOU"  # sorted by dev_war desc


def test_intl_credit_excludes_drafted_and_pre_1995() -> None:
    df = pd.DataFrame(
        {
            "mlb_id": [1, 2, 3],
            "first_mlb_team": ["HOU", "HOU", "HOU"],
            "career_war": [4.0, 6.0, 1.0],
            "first_year": [2000, 2000, 1994],
            "drafting_team_bref": [None, "HOU", None],
        }
    )
    out = _intl_credit(df)
    assert len(out) == 1
    assert out.loc["HOU", "n_intl"] == 1
    assert out.loc["HOU", "intl_war"] == 4.0


def _store(path, *, drafted: int, undrafted: int, busts: int = 0, war: float = 2.0) -> pd.DataFrame:
    """One Padres class of debutees plus draftees who never debuted, and a plain rival club."""
    name = {"SDP": "San Diego Padres", "HOU": "Houston Astros"}
    seasons, picks, pid = [], [], 0
    classes = (("SDP", drafted, undrafted, busts, war), ("HOU", 10, 10, 90, 2.0))
    for club, n_drafted, n_undrafted, n_busts, each in classes:
        for i in range(n_drafted + n_undrafted + n_busts):
            pid += 1
            if i < n_drafted + n_undrafted:
                seasons.append((pid, 2000, club, 1, each))
            if i < n_drafted or i >= n_drafted + n_undrafted:
                picks.append((pid, 1997, name[club]))
    seasons.append((99999, 2020, "XXX", 1, 0.0))
    with closing(duckdb.connect(str(path))) as c:
        c.execute(
            "CREATE TABLE bwar_player_seasons"
            "(mlb_id INT, year_id INT, team_id VARCHAR, stint_id INT, war DOUBLE)"
        )
        c.executemany("INSERT INTO bwar_player_seasons VALUES (?, ?, ?, ?, ?)", seasons)
        c.execute("CREATE TABLE draft_picks(mlb_player_id INT, draft_year INT, team_name VARCHAR)")
        c.executemany("INSERT INTO draft_picks VALUES (?, ?, ?)", picks)
        c.execute(
            "CREATE TABLE trade_player_war_window(from_team_bref VARCHAR, trade_season INT,"
            " war_t_plus_1 DOUBLE, war_t_minus_1 DOUBLE)"
        )
        c.execute("INSERT INTO trade_player_war_window VALUES ('SDP',2000,1,1),('HOU',2000,1,1)")
    return org_quality.org_quality_map().set_index("franchise").loc["SDP"]


@pytest.fixture
def club(tmp_path, monkeypatch):
    def build(**kw):
        path = tmp_path / f"{len(list(tmp_path.iterdir()))}.db"
        monkeypatch.setattr(
            org_quality.db, "connect", lambda **_: closing(duckdb.connect(str(path)))
        )
        return _store(path, **kw)

    return build


def test_each_player_counts_once_drafted_or_not(club) -> None:
    totals = [club(drafted=d, undrafted=20 - d)["total_dev_war"] for d in (0, 10, 20)]
    assert totals == [40.0, 40.0, 40.0]


def test_failures_lower_the_rate_and_volume_is_not_quality(club) -> None:
    base = club(drafted=10, undrafted=0, busts=90)
    failed = club(drafted=10, undrafted=0, busts=590)
    more = club(drafted=25, undrafted=0, busts=225)
    better = club(drafted=25, undrafted=0, busts=75)
    assert failed["total_dev_war"] == base["total_dev_war"]
    assert failed["war_per_100_drafted"] < base["war_per_100_drafted"] / 4
    assert more["total_dev_war"] == better["total_dev_war"] == 2.5 * base["total_dev_war"]
    assert more["war_per_100_drafted"] == base["war_per_100_drafted"]
    assert better["war_per_100_drafted"] == 2.5 * base["war_per_100_drafted"]
    assert (failed["n_drafted"], failed["n_drafted_debuted"]) == (600, 10)
