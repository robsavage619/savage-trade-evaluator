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


def _store(
    path, *, drafted: int, undrafted: int, busts: int = 0, war: float = 2.0, entries=()
) -> pd.DataFrame:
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
            " war_t_plus_1 DOUBLE, war_t_minus_1 DOUBLE, war_change_from_turns DOUBLE,"
            " war_change_from_play DOUBLE)"
        )
        c.execute(
            "INSERT INTO trade_player_war_window VALUES"
            " ('SDP',2000,3,1,1.5,0.5),('SDP',2000,NULL,2,NULL,NULL),('HOU',2000,1,1,0,0)"
        )
        c.execute("CREATE TABLE teams(mlb_team_id INT, bref_code VARCHAR)")
        c.execute("INSERT INTO teams VALUES (135,'SDP'),(117,'HOU')")
        c.execute("CREATE TABLE affiliate_parents(season INT, team_id INT, parent_id INT)")
        c.execute("INSERT INTO affiliate_parents VALUES (2012,900,135)")
        c.execute(
            "CREATE TABLE transactions"
            "(player_id INT, season INT, type_code VARCHAR, to_team_id INT, date DATE)"
        )
        c.execute("CREATE TABLE milb_player_seasons(mlb_player_id INT, season INT, team_id INT)")
        for statement in entries:
            c.execute(statement)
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


def test_only_players_the_club_signed_count_and_the_unknown_ones_give_a_range(club) -> None:
    """2012 class: 4 signed (1 debuts), 2 went elsewhere, 4 left no trace; 5 undrafted, 1 debuts."""
    signed, elsewhere, quiet, free = range(1001, 1005), (1005, 1006), range(1007, 1011), range(5)
    picks = [f"({p},2012,'San Diego Padres')" for p in (*signed, *elsewhere, *quiet)]
    moves = [f"({p},2012,'SGN',135,'2012-07-01')" for p in signed]
    farm = ",".join(f"({2000 + p},2012,900)" for p in free)
    moves += [f"({p},2013,'SFA',117,'2013-07-01')" for p in elsewhere]
    row = club(
        drafted=10,
        undrafted=0,
        entries=(
            f"INSERT INTO draft_picks VALUES {','.join(picks)}",
            f"INSERT INTO transactions VALUES {','.join(moves)}",
            f"INSERT INTO milb_player_seasons VALUES {farm}",
            "INSERT INTO bwar_player_seasons VALUES (1001,2015,'SDP',1,9.0),"
            "(2000,2015,'HOU',1,4.5),(99998,2026,'XXX',1,0.0)",
        ),
    )
    assert (row["n_draftees_signed"], row["n_draftees_unknown"]) == (4, 4)
    assert row["n_undrafted_signed"] == 5
    assert (row["signed_debut_rate_low"], row["signed_debut_rate_high"]) == (1 / 8, 1 / 4)
    assert row["undrafted_debut_rate_max"] == 1 / 5
    assert row["war_per_100_signed_low"] == pytest.approx(100 * 13.5 / 13)
    assert row["war_per_100_signed_high"] == pytest.approx(100 * 13.5 / 9)
    assert 1 <= row["rank_signed_best"] <= row["rank_signed_worst"] <= 2


def test_a_traded_player_with_no_next_season_is_counted_not_dropped(club) -> None:
    row = club(drafted=10, undrafted=0)
    assert (row["n_trades"], row["n_no_next_season"], row["trade_delta"]) == (1, 1, 2.0)
    assert (row["trade_delta_from_turns"], row["trade_delta_from_play"]) == (1.5, 0.5)
