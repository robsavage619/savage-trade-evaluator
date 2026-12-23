"""What a public observer could have measured about a hitter by a given day.

Joins process measures to dated moves without looking ahead. It says what was visible. Whether a
club saw it, or acted because of it, is not in any table here.
"""

from __future__ import annotations

from datetime import date

import duckdb
import pandas as pd

from savage_trade_evaluator.analysis.traded_hitters import LAST_OUTCOME

# First season each stored table measures. Before it there is nothing to join.
FIRST_SEASON = {
    ("fangraphs_batting_leaders", "o_swing_pct"): 2010,
    ("fangraphs_batting_leaders", "z_swing_pct"): 2010,
    ("fangraphs_batting_leaders", "swing_pct"): 2010,
    ("fangraphs_batting_leaders", "contact_pct"): 2010,
}
LAST_MOVE = date(LAST_OUTCOME, 9, 30)


class NotYetKnownError(ValueError):
    """A figure was asked for on a day when it did not exist yet, or never will."""


def season_known_from(season: int) -> date:
    """First day a full-season figure may be used: November 1, after the last World Series game."""
    return date(season, 11, 1)


def require_known(season: int, day: date) -> None:
    """Refuse a full-season figure on a day before that season was over.

    Raises:
        NotYetKnownError: If ``day`` comes before the season's figure existed.
    """
    if day < season_known_from(season):
        raise NotYetKnownError(f"the {season} full-season figure was not known on {day}")


def _asked(asks: pd.DataFrame) -> pd.DataFrame:
    a = asks.loc[:, ["pid", "day"]].drop_duplicates()
    a["day"] = pd.to_datetime(a.day)
    if a.isna().to_numpy().any():
        raise ValueError("every ask needs a player and a day")
    if len(a) and a.day.max().date() > LAST_MOVE:
        raise NotYetKnownError(f"moves after {LAST_MOVE} are closed")
    return a.sort_values(["day", "pid"], ignore_index=True)


def season_change(
    conn: duckdb.DuckDBPyConnection, table: str, measure: str, asks: pd.DataFrame
) -> pd.DataFrame:
    """The newest full-season figure known on each day, and its change from the season before.

    Args:
        conn: Store holding ``table``.
        table: Season table, one of ``FIRST_SEASON``.
        measure: Its column.
        asks: ``pid`` and ``day``.

    Returns:
        ``pid, day, season, value, before, change, pa, pa_before``. ``season`` is the newest
        season over by that day. A figure that is not on file is blank, never 0.

    Raises:
        NotYetKnownError: If a day comes before the table's first season was over, or is closed.
        KeyError: If the measure has no recorded first season.
    """
    first = FIRST_SEASON[table, measure]
    a = _asked(asks)
    a["season"] = [d.year - (d.date() < season_known_from(d.year)) for d in a.day]
    if len(a) and a.season.min() < first:
        raise NotYetKnownError(f"{measure} starts in {first}; it cannot describe an earlier day")
    held = conn.execute(
        f"SELECT mlbam_id AS pid, season, {measure} AS value, pa FROM {table} "
        "WHERE mlbam_id IS NOT NULL AND season BETWEEN ? AND ?",
        [first, LAST_OUTCOME],
    ).df()
    if held.duplicated(["pid", "season"]).any():
        raise ValueError(f"{table} holds a hitter twice in one season")
    earlier = held.assign(season=held.season + 1).rename(
        columns={"value": "before", "pa": "pa_before"}
    )
    out = a.merge(held, how="left", on=["pid", "season"]).merge(
        earlier, how="left", on=["pid", "season"]
    )
    out["change"] = out.value - out.before
    return out.loc[:, ["pid", "day", "season", "value", "before", "change", "pa", "pa_before"]]


def to_date(games: pd.DataFrame, asks: pd.DataFrame, last_days: int = 30) -> pd.DataFrame:
    """Season-to-date sums of daily lines, using games dated before each day only.

    Args:
        games: One row per hitter-game: ``pid``, ``date`` and numeric columns to add up.
        asks: ``pid`` and ``day``.
        last_days: Length of the recent window, also summed as ``<column>_recent``.

    Returns:
        One row per ask. A hitter with no game yet that season gets 0 in every sum.
    """
    a = _asked(asks)
    g = games.assign(date=pd.to_datetime(games.date))
    sums = [c for c in g.columns if c not in ("pid", "date")]
    j = a.merge(g, on="pid")
    j = j.loc[(j.date < j.day) & (j.date.dt.year == j.day.dt.year)]
    recent = j.loc[j.date >= j.day - pd.Timedelta(days=last_days)]
    keys = ["pid", "day"]
    names = {c: f"{c}_recent" for c in sums}
    whole = j.groupby(keys)[sums].sum().reset_index()
    late = recent.groupby(keys)[sums].sum().reset_index().rename(columns=names)
    return a.merge(whole, how="left", on=keys).merge(late, how="left", on=keys).fillna(0)
