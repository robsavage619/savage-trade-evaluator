"""R-31: 2D org-quality coordinate map — dev credit vs trade outcome.

Extracted from scripts/dev_credit_full.py for use in reports and CLI.
"""

from __future__ import annotations

from typing import cast

import numpy as np
import pandas as pd

from savage_trade_evaluator.storage import db

FRANCHISE_ALIASES: dict[str, str] = {
    "TBD": "TBR",
    "FLA": "MIA",
    "FLO": "MIA",
    "MON": "WSN",
    "ANA": "LAA",
    "CAL": "LAA",
    "CHA": "CHW",
    "KCA": "OAK",
    "PHA": "OAK",
    "LAN": "LAD",
    "BRO": "LAD",
    "NYA": "NYY",
    "NYN": "NYM",
    "NYG": "SFG",
    "SDN": "SDP",
    "SFN": "SFG",
    "SLN": "STL",
    "BSN": "ATL",
    "MLN": "ATL",
    "SLB": "BAL",
    "WS1": "MIN",
    "WS2": "TEX",
}

CURRENT_30_FRANCHISES: set[str] = {
    "ARI",
    "ATL",
    "BAL",
    "BOS",
    "CHC",
    "CHW",
    "CIN",
    "CLE",
    "COL",
    "DET",
    "HOU",
    "KCR",
    "LAA",
    "LAD",
    "MIA",
    "MIL",
    "MIN",
    "NYM",
    "NYY",
    "OAK",
    "PHI",
    "PIT",
    "SDP",
    "SEA",
    "SFG",
    "STL",
    "TBR",
    "TEX",
    "TOR",
    "WSN",
}

DRAFT_NAME_TO_BREF: dict[str, str] = {
    "San Diego Padres": "SDP",
    "Los Angeles Dodgers": "LAD",
    "Boston Red Sox": "BOS",
    "New York Yankees": "NYY",
    "New York Mets": "NYM",
    "Atlanta Braves": "ATL",
    "Houston Astros": "HOU",
    "Cleveland Indians": "CLE",
    "Cleveland Guardians": "CLE",
    "Texas Rangers": "TEX",
    "Tampa Bay Devil Rays": "TBR",
    "Tampa Bay Rays": "TBR",
    "Florida Marlins": "MIA",
    "Miami Marlins": "MIA",
    "Montreal Expos": "WSN",
    "Washington Nationals": "WSN",
    "Anaheim Angels": "LAA",
    "California Angels": "LAA",
    "Los Angeles Angels": "LAA",
    "Los Angeles Angels of Anaheim": "LAA",
    "Athletics": "OAK",
    "Oakland Athletics": "OAK",
    "Toronto Blue Jays": "TOR",
    "Chicago Cubs": "CHC",
    "Chicago White Sox": "CHW",
    "Cincinnati Reds": "CIN",
    "Detroit Tigers": "DET",
    "Milwaukee Brewers": "MIL",
    "Minnesota Twins": "MIN",
    "Philadelphia Phillies": "PHI",
    "Pittsburgh Pirates": "PIT",
    "St. Louis Cardinals": "STL",
    "Seattle Mariners": "SEA",
    "San Francisco Giants": "SFG",
    "Baltimore Orioles": "BAL",
    "Kansas City Royals": "KCR",
    "Colorado Rockies": "COL",
    "Arizona Diamondbacks": "ARI",
}

FULL_NAMES: dict[str, str] = {
    "ARI": "Arizona Diamondbacks",
    "ATL": "Atlanta Braves",
    "BAL": "Baltimore Orioles",
    "BOS": "Boston Red Sox",
    "CHC": "Chicago Cubs",
    "CHW": "Chicago White Sox",
    "CIN": "Cincinnati Reds",
    "CLE": "Cleveland Guardians",
    "COL": "Colorado Rockies",
    "DET": "Detroit Tigers",
    "HOU": "Houston Astros",
    "KCR": "Kansas City Royals",
    "LAA": "LA Angels",
    "LAD": "LA Dodgers",
    "MIA": "Miami Marlins",
    "MIL": "Milwaukee Brewers",
    "MIN": "Minnesota Twins",
    "NYM": "NY Mets",
    "NYY": "NY Yankees",
    "OAK": "Oakland A's",
    "PHI": "Philadelphia Phillies",
    "PIT": "Pittsburgh Pirates",
    "SDP": "San Diego Padres",
    "SEA": "Seattle Mariners",
    "SFG": "San Francisco Giants",
    "STL": "St. Louis Cardinals",
    "TBR": "Tampa Bay Rays",
    "TEX": "Texas Rangers",
    "TOR": "Toronto Blue Jays",
    "WSN": "Washington Nationals",
}


def _alias(bref: str | None) -> str | None:
    if bref is None:
        return None
    return FRANCHISE_ALIASES.get(bref, bref)


def _load_player_facts() -> pd.DataFrame:
    """One row per player: first_mlb_team, career WAR, drafted-by."""
    with db.connect(read_only=True) as conn:
        df = conn.execute(
            """
            WITH career AS (
                SELECT mlb_id, SUM(war) AS career_war, MIN(year_id) AS first_year
                FROM bwar_player_seasons
                WHERE mlb_id IS NOT NULL
                GROUP BY mlb_id
            ),
            first_stint AS (
                SELECT mlb_id, team_id AS first_mlb_team_raw
                FROM (
                    SELECT mlb_id, team_id, year_id,
                           ROW_NUMBER() OVER (PARTITION BY mlb_id ORDER BY year_id, stint_id) AS rn
                    FROM bwar_player_seasons
                    WHERE mlb_id IS NOT NULL AND team_id IS NOT NULL
                ) WHERE rn = 1
            )
            SELECT c.mlb_id, fs.first_mlb_team_raw, c.career_war, c.first_year
            FROM career c
            LEFT JOIN first_stint fs ON fs.mlb_id = c.mlb_id
            """
        ).df()

        drafted = conn.execute(
            """
            SELECT mlb_player_id, MIN(draft_year) AS first_draft_year,
                   ARG_MAX(team_name, draft_year) AS drafting_team_name
            FROM draft_picks
            WHERE mlb_player_id IS NOT NULL
            GROUP BY mlb_player_id
            """
        ).df()

    df["first_mlb_team"] = df["first_mlb_team_raw"].apply(_alias)
    drafted["drafting_team_bref"] = cast(pd.Series, drafted["drafting_team_name"]).map(
        DRAFT_NAME_TO_BREF
    )
    drafted["drafting_team_bref"] = drafted["drafting_team_bref"].apply(_alias)
    df = df.merge(
        drafted[["mlb_player_id", "drafting_team_bref"]],
        left_on="mlb_id",
        right_on="mlb_player_id",
        how="left",
    )
    return df


def _dev_credit(df: pd.DataFrame, since_year: int = 1990) -> pd.DataFrame:
    keep = df.dropna(subset=["first_mlb_team", "career_war"]).copy()
    keep = cast(pd.DataFrame, keep[keep["first_year"] >= since_year])
    keep = cast(
        pd.DataFrame, keep[cast(pd.Series, keep["first_mlb_team"]).isin(CURRENT_30_FRANCHISES)]
    )
    grouped = cast(
        pd.DataFrame,
        keep.groupby("first_mlb_team").agg(
            n_mlb_debutees=("mlb_id", "count"), dev_war=("career_war", "sum")
        ),
    )
    return grouped.sort_values("dev_war", ascending=False)


def _intl_credit(df: pd.DataFrame) -> pd.DataFrame:
    intl = df[
        df["drafting_team_bref"].isna()
        & (df["first_year"] >= 1995)
        & df["first_mlb_team"].notna()
        & df["career_war"].notna()
        & cast(pd.Series, df["first_mlb_team"]).isin(CURRENT_30_FRANCHISES)
    ]
    grouped = cast(
        pd.DataFrame,
        intl.groupby("first_mlb_team").agg(
            n_intl=("mlb_id", "count"), intl_war=("career_war", "sum")
        ),
    )
    return grouped.sort_values("intl_war", ascending=False)


def _draft_yield(player_facts: pd.DataFrame, since_year: int = 1990) -> pd.DataFrame:
    """What each club got from everyone it drafted, including those who never debuted.

    A player counts once, for the last club to draft him, and classes from the last ten
    years are left out because their players are still arriving. Draftees who did not sign
    count as misses here; ``_entry_yield`` leaves them out for the classes where signing is on file.
    """
    with db.connect(read_only=True) as conn:
        picks = conn.execute(
            """
            SELECT mlb_player_id, ARG_MAX(team_name, draft_year) AS team_name
            FROM draft_picks
            WHERE mlb_player_id IS NOT NULL
            GROUP BY mlb_player_id
            HAVING MAX(draft_year) BETWEEN ? AND (SELECT MAX(year_id) FROM bwar_player_seasons) - 10
            """,
            [since_year],
        ).df()
    picks["team"] = cast(pd.Series, picks["team_name"]).map(DRAFT_NAME_TO_BREF)
    career = cast(pd.Series, player_facts.set_index("mlb_id")["career_war"])
    picks["career_war"] = cast(pd.Series, picks["mlb_player_id"]).map(career)
    out = cast(
        pd.DataFrame,
        picks.groupby("team").agg(
            n_drafted=("mlb_player_id", "count"),
            n_drafted_debuted=("career_war", "count"),
            drafted_war=("career_war", "sum"),
        ),
    )
    out["debut_rate"] = out["n_drafted_debuted"] / out["n_drafted"]
    out["war_per_100_drafted"] = 100 * out["drafted_war"] / out["n_drafted"]
    return out


# The first year both routes in are on file: minor-league rows start in 2010, so a player first seen
# in 2010 may have signed years before.
ENTRY_FROM = 2011


def _entries(player_facts: pd.DataFrame) -> pd.DataFrame:
    """One row per player who came in from ``ENTRY_FROM`` on: his club, route and career WAR.

    Each player has one route in: the first club that signed or fielded him. A draftee first seen
    with another club did not sign, and counts there as undrafted. A draftee never seen again
    either did not sign or signed and never left rookie ball: his route is ``unknown``.
    """
    with db.connect(read_only=True) as conn:
        seen = conn.execute(
            """
            WITH org AS (
                SELECT season, team_id, parent_id FROM affiliate_parents
                UNION SELECT s.season, t.mlb_team_id, t.mlb_team_id
                FROM teams t, (SELECT DISTINCT season FROM transactions) s
            ),
            trace AS (
                SELECT player_id AS id, tx.season AS y, '0' || tx.date AS step, o.parent_id
                FROM transactions tx
                LEFT JOIN org o ON o.season = tx.season AND o.team_id = tx.to_team_id
                WHERE type_code IN ('SGN', 'SFA') AND player_id IS NOT NULL
                UNION ALL
                SELECT m.mlb_player_id, m.season, '1', o.parent_id
                FROM milb_player_seasons m
                LEFT JOIN org o ON o.season = m.season AND o.team_id = m.team_id
                UNION ALL
                SELECT b.mlb_id, b.year_id, '2' || b.stint_id, t.mlb_team_id
                FROM bwar_player_seasons b LEFT JOIN teams t ON t.bref_code = b.team_id
                WHERE b.mlb_id IS NOT NULL
            )
            SELECT id, MIN(y) AS first_seen,
                   ARG_MIN(t.bref_code, y || step || t.bref_code) FILTER (parent_id IS NOT NULL)
                       AS club
            FROM trace LEFT JOIN teams t ON t.mlb_team_id = parent_id
            GROUP BY id
            """
        ).df()
        picks = conn.execute(
            """
            SELECT mlb_player_id AS id, MAX(draft_year) AS drafted,
                   ARG_MAX(team_name, draft_year) AS team_name
            FROM draft_picks WHERE mlb_player_id IS NOT NULL GROUP BY mlb_player_id
            """
        ).df()
        last = conn.execute("SELECT MAX(year_id) - 10 FROM bwar_player_seasons").fetchall()[0][0]
    df = picks.merge(seen, on="id", how="outer")
    df["drafter"] = cast(pd.Series, df["team_name"]).map(DRAFT_NAME_TO_BREF)
    df["war"] = cast(pd.Series, df["id"]).map(
        cast(pd.Series, player_facts.set_index("mlb_id")["career_war"])
    )
    drafted = df["drafted"].notna()
    elsewhere = df["club"].notna() & (df["club"] != df["drafter"])
    signed = drafted & df["first_seen"].notna() & ~elsewhere
    unknown = drafted & df["first_seen"].isna()
    undrafted = df["club"].notna() & (~drafted | elsewhere)
    in_class = df["drafted"].between(ENTRY_FROM, last)
    arrived = df["first_seen"].between(ENTRY_FROM, last)
    df["route"] = None
    df.loc[signed & in_class, "route"] = "signed"
    df.loc[unknown & in_class, "route"] = "unknown"
    df.loc[undrafted & arrived, "route"] = "undrafted"
    df["org"] = cast(pd.Series, df["club"]).where(df["route"] == "undrafted", df["drafter"])
    return cast(pd.DataFrame, df.loc[df["route"].notna(), ["id", "org", "route", "war"]])


def _entry_yield(entries: pd.DataFrame) -> pd.DataFrame:
    """What each club got from the players it signed, drafted or not, with a range for the gaps.

    ``_low`` counts every ``unknown`` draftee as signed and ``_high`` none of them. Undrafted
    players who never left rookie ball are mostly missing, so ``undrafted_debut_rate_max`` is a
    ceiling. That range covers missing players only; ``rank_signed_best`` and ``_worst`` cover luck.

    This rates what a club signed, not what it developed. ``undrafted`` includes professionals
    bought ready-made (Darvish, Abreu, Tanaka): in the 2011 to 2016 classes the 44 who reached the
    majors within a year of first signing hold 270 of 5,212 WAR (5.2%). Leaving them out moves no
    club more than 3 places.
    """
    org, route = cast(pd.Series, entries["org"]), cast(pd.Series, entries["route"])
    war = cast(pd.Series, entries["war"])

    def tally(rows: pd.Series) -> pd.DataFrame:
        table = pd.DataFrame({r: rows & (route == r) for r in ("signed", "unknown", "undrafted")})
        return cast(pd.DataFrame, table.groupby(org).sum())

    n, debuts = tally(org.notna()), tally(war.notna())
    per_100 = 100 * cast(pd.Series, war.groupby(org).sum())
    out = pd.DataFrame(
        {
            "n_draftees_signed": n["signed"].astype(int),
            "n_draftees_unknown": n["unknown"].astype(int),
            "n_undrafted_signed": n["undrafted"].astype(int),
            "signed_debut_rate_low": debuts["signed"] / (n["signed"] + n["unknown"]),
            "signed_debut_rate_high": debuts["signed"] / n["signed"],
            "undrafted_debut_rate_max": debuts["undrafted"] / n["undrafted"],
        }
    )
    ends = pd.DataFrame(
        {
            "all": per_100 / n.sum(axis=1),
            "seen": per_100 / (n["signed"] + n["undrafted"]),
        }
    )
    out["war_per_100_signed_low"] = ends.min(axis=1)
    out["war_per_100_signed_high"] = ends.max(axis=1)
    return out.join(_signed_rank_range(entries))


def _signed_rank_range(entries: pd.DataFrame) -> pd.DataFrame:
    """The 90% range of each club's rank in WAR per player signed, redrawing its players.

    A few stars make most of the WAR, so most of the distance between clubs is luck: where two
    clubs' ranges overlap, the record does not say which one signs better players.
    """
    rng = np.random.default_rng(0)
    war = cast(pd.Series, entries["war"]).fillna(0.0)
    means = {
        org: rng.choice(club.to_numpy(), (1000, len(club))).mean(axis=1)
        for org, club in war.groupby(entries["org"])
        if org in CURRENT_30_FRANCHISES
    }
    ranks = pd.DataFrame(means).rank(axis=1, ascending=False, method="average")
    return pd.DataFrame(
        {"rank_signed_best": ranks.quantile(0.05), "rank_signed_worst": ranks.quantile(0.95)}
    )


def _trade_delta() -> pd.DataFrame:
    """Change in WAR of the players each club traded away, season before to season after.

    ``mean_delta_war`` covers players with both seasons; ``n_no_next_season`` counts the rest.
    The two parts split the hitters' change into turns at bat and WAR per turn.
    """
    with db.connect(read_only=True) as conn:
        df = conn.execute(
            """
            SELECT from_team_bref AS team,
                   COUNT(war_t_plus_1) AS n_trades,
                   COUNT(*) - COUNT(war_t_plus_1) AS n_no_next_season,
                   AVG(war_t_plus_1 - war_t_minus_1) AS mean_delta_war,
                   AVG(war_change_from_turns) AS delta_from_turns,
                   AVG(war_change_from_play) AS delta_from_play
            FROM trade_player_war_window
            WHERE war_t_minus_1 IS NOT NULL
              AND from_team_bref IS NOT NULL
              AND trade_season >= 1990
            GROUP BY from_team_bref
            """
        ).df()
    df["team_bref"] = df["team"].apply(_alias)
    df = cast(pd.DataFrame, df[cast(pd.Series, df["team_bref"]).isin(CURRENT_30_FRANCHISES)])
    return cast(
        pd.DataFrame,
        df.groupby("team_bref").agg(
            n_trades=("n_trades", "sum"),
            n_no_next_season=("n_no_next_season", "sum"),
            mean_delta_war=("mean_delta_war", "mean"),
            delta_from_turns=("delta_from_turns", "mean"),
            delta_from_play=("delta_from_play", "mean"),
        ),
    )


def org_quality_map() -> pd.DataFrame:
    """Return one row per franchise with dev WAR, trade Δ, and quadrant label.

    ``dev_war`` and ``total_dev_war`` are volume: career WAR of everyone who debuted here,
    each player once. ``intl_war`` is the undrafted part of it, not an addition. For how well
    a club did per player, read ``war_per_100_drafted`` and ``debut_rate``, which count the
    draftees who never debuted. For players who came in from ``ENTRY_FROM`` on,
    ``war_per_100_signed_low`` and ``_high`` count only those the club signed, drafted or not.

    Columns: franchise, full_name, dev_war, intl_war, total_dev_war, trade_delta,
             n_mlb_debutees, n_intl, n_drafted, n_drafted_debuted, drafted_war, debut_rate,
             war_per_100_drafted, the ``_entry_yield`` columns, n_trades, n_no_next_season,
             trade_delta_from_turns, trade_delta_from_play, quadrant, rank_dev, rank_dev_rate,
             rank_trade
    """
    df = _load_player_facts()
    dev = _dev_credit(df)
    intl = _intl_credit(df)
    trade = _trade_delta()

    combined = cast(pd.DataFrame, dev[["dev_war", "n_mlb_debutees"]]).copy()
    combined["intl_war"] = intl["intl_war"].reindex(combined.index, fill_value=0.0)
    combined["n_intl"] = intl["n_intl"].reindex(combined.index, fill_value=0)
    combined["total_dev_war"] = combined["dev_war"]  # already holds intl_war
    combined = combined.join(_draft_yield(df)).join(_entry_yield(_entries(df)))
    combined["trade_delta"] = trade["mean_delta_war"].reindex(combined.index, fill_value=0.0)
    combined["n_trades"] = trade["n_trades"].reindex(combined.index, fill_value=0)
    combined["n_no_next_season"] = trade["n_no_next_season"].reindex(combined.index, fill_value=0)
    combined["trade_delta_from_turns"] = trade["delta_from_turns"].reindex(combined.index)
    combined["trade_delta_from_play"] = trade["delta_from_play"].reindex(combined.index)

    median_dev = combined["total_dev_war"].median()
    median_trade = combined["trade_delta"].median()

    def _quadrant(row: pd.Series) -> str:
        high_dev = row["total_dev_war"] > median_dev
        pos_trade = row["trade_delta"] > median_trade
        if high_dev and pos_trade:
            return "HIGH-DEV / POS-TRADE"
        if high_dev and not pos_trade:
            return "HIGH-DEV / NEG-TRADE"
        if not high_dev and pos_trade:
            return "LOW-DEV / POS-TRADE"
        return "LOW-DEV / NEG-TRADE"

    combined["quadrant"] = combined.apply(_quadrant, axis=1)
    combined["franchise"] = combined.index
    franchise = cast(pd.Series, combined["franchise"])
    combined["full_name"] = franchise.map(FULL_NAMES).fillna(franchise)
    total_dev = cast(pd.Series, combined["total_dev_war"])
    trade_delta = cast(pd.Series, combined["trade_delta"])
    combined["rank_dev"] = total_dev.rank(ascending=False).astype(int)
    combined["rank_dev_rate"] = (
        cast(pd.Series, combined["war_per_100_drafted"])
        .rank(ascending=False, method="min")
        .astype("Int64")
    )
    combined["rank_trade"] = trade_delta.rank(ascending=False).astype(int)
    return combined.reset_index(drop=True).sort_values("total_dev_war", ascending=False)
