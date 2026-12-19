"""Pre-cutoff pitching inputs for a replay: prior-season rates, workload, buyer staff, schedule.

Every query takes a ``cutoff`` (ISO date, the morning of the deal) and reads only seasons before
the cutoff season for performance, and games dated before the cutoff for workload. The snapshot
holds no per-pitcher runs or innings for the cutoff season, so in-season rates are unknown.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    import duckdb

WEIGHTS = (3.0, 2.0, 1.0)  # seasons s-1, s-2, s-3 (same 3-2-1 shape as worker C's prior rate)
K_GRID = (50, 100, 200, 300, 400, 600, 900, 1300, 2000, 3000)
CHEAPER_QUANTILE = 0.4  # hypothetical cheaper arm: better than 60% of last year's starters
MIN_STARTER_GS = 10
SEASON_GAMES = 162
ROTATION = 5
RETRO = {
    "LAA": "ANA", "CHW": "CHA", "CHC": "CHN", "KCR": "KCA", "LAD": "LAN", "NYM": "NYN",
    "SDP": "SDN", "SFG": "SFN", "STL": "SLN", "TBR": "TBA", "WSN": "WAS", "NYY": "NYA",
}  # fmt: skip

_HIST_SQL = """
WITH b AS (
    SELECT mlb_id, year_id, SUM(ra) AS ra, SUM(gs) AS gs, SUM(g) AS g FROM bwar_pitching
    WHERE mlb_id IS NOT NULL AND year_id < ? GROUP BY 1, 2
), f AS (
    SELECT mlbam_id AS mlb_id, season AS year_id, SUM(ip) AS ip_raw FROM fangraphs_pitching_leaders
    WHERE mlbam_id IS NOT NULL AND season < ? GROUP BY 1, 2
)
SELECT b.mlb_id, b.year_id, b.ra, b.gs, b.g, f.ip_raw FROM b JOIN f USING (mlb_id, year_id)
"""


def true_ip(raw: float) -> float:
    """Convert baseball innings notation (145.1 means 145 and 1/3) to decimal innings."""
    whole = math.floor(raw + 1e-9)
    return whole + round((raw - whole) * 10) / 3


def retro_code(bref: str) -> str:
    """Retrosheet club code for a Baseball-Reference code."""
    return RETRO.get(bref, bref)


def load_history(conn: duckdb.DuckDBPyConnection, season: int) -> pd.DataFrame:
    """Per pitcher-season runs allowed, innings, starts for every season before ``season``."""
    h = conn.execute(_HIST_SQL, [season, season]).df()
    h["ip"] = h["ip_raw"].map(true_ip)
    return h[h["ip"] > 0].drop(columns="ip_raw")


def league_starter_ra9(hist: pd.DataFrame, year: int) -> float:
    """Pooled RA9 of pitchers with at least MIN_STARTER_GS starts in ``year``."""
    s = hist[(hist["year_id"] == year) & (hist["gs"] >= MIN_STARTER_GS)]
    return float(9 * s["ra"].sum() / s["ip"].sum())


def league_ip_per_start(hist: pd.DataFrame, year: int) -> float:
    """Innings per start for the same starter pool."""
    s = hist[(hist["year_id"] == year) & (hist["gs"] >= MIN_STARTER_GS)]
    return float(s["ip"].sum() / s["gs"].sum())


def regressed_ra9(
    hist: pd.DataFrame, mlb_id: int, season: int, k_ip: float, lg_ra9: float
) -> tuple[float, float]:
    """3-2-1 weighted prior RA9 shrunk toward ``lg_ra9`` with ``k_ip`` pseudo-innings.

    Returns:
        (forecast RA9, weighted innings behind it). Weighted innings 0 means no history.
    """
    p = hist[hist["mlb_id"] == mlb_id].set_index("year_id")
    r = i = 0.0
    for lag, w in enumerate(WEIGHTS, start=1):
        y = season - lag
        if y in p.index:
            r += w * float(p.loc[y, "ra"])
            i += w * float(p.loc[y, "ip"])
    l_ip = lg_ra9 / 9
    return 9 * (r + k_ip * l_ip) / (i + k_ip), i


def fit_shrinkage(hist: pd.DataFrame, season: int) -> dict[str, object]:
    """Choose the pseudo-innings K that best predicts next-season starter RA9, past data only.

    Targets are seasons 2013 through ``season - 1`` (every season fully in the past at the
    cutoff); features use only the three seasons before each target.
    """
    rows = []
    for y in range(2013, season):
        lg = league_starter_ra9(hist, y - 1)
        tgt = hist[(hist["year_id"] == y) & (hist["gs"] >= MIN_STARTER_GS)]
        for _, t in tgt.iterrows():
            f = {k: regressed_ra9(hist, int(t["mlb_id"]), y, k, lg) for k in K_GRID}
            if f[K_GRID[0]][1] == 0:
                continue
            rows.append((float(t["ip"]), 9 * float(t["ra"]) / float(t["ip"]), f))
    if not rows:
        return {"k_ip": 150.0, "n": 0, "table": {}, "flag": "k_not_fit_default_150"}
    w = np.array([r[0] for r in rows])
    y = np.array([r[1] for r in rows])
    table = {}
    for k in K_GRID:
        p = np.array([r[2][k][0] for r in rows])
        table[k] = float(np.sqrt(np.average((p - y) ** 2, weights=w)))
    best = min(table, key=lambda k: table[k])
    return {"k_ip": float(best), "n": len(rows), "table": table, "flag": None}


def workload(hist: pd.DataFrame, mlb_id: int, season: int) -> dict[str, float | None]:
    """Innings per start and the share of a full 32.4-start year made, over the prior 3 seasons."""
    p = hist[(hist["mlb_id"] == mlb_id) & (hist["year_id"] >= season - 3)]
    p = p[p["gs"] > 0]
    if p.empty:
        return {"ip_per_start": None, "avail_low": None, "avail_mid": None, "avail_high": None}
    share = (p["gs"] / (SEASON_GAMES / ROTATION)).clip(upper=1.0).to_numpy()
    return {
        "ip_per_start": float(p["ip"].sum() / p["gs"].sum()),
        "avail_low": float(share.min()),
        "avail_mid": float(np.median(share)),
        "avail_high": float(share.max()),
    }


@dataclass(frozen=True)
class Schedule:
    """Games played before the cutoff and games left, for one club and season."""

    played: int
    remaining: int
    wins: int
    losses: int
    first_day: str
    last_day: str


def schedule(conn: duckdb.DuckDBPyConnection, bref: str, season: int, cutoff: str) -> Schedule:
    """Record before the cutoff and the schedule left (scores after the cutoff are not read)."""
    g = conn.execute(
        """SELECT CAST(game_date AS VARCHAR) AS d, visitor_team_bref v, home_team_bref h,
                  visitor_score vs, home_score hs
           FROM game_logs WHERE season = ? AND (visitor_team_bref = ? OR home_team_bref = ?)
             AND game_date < ?""",
        [season, bref, bref, f"{season}-10-01"],
    ).df()
    pre = g[g["d"] < cutoff]
    mine = np.where(pre["h"] == bref, pre["hs"], pre["vs"])
    theirs = np.where(pre["h"] == bref, pre["vs"], pre["hs"])
    return Schedule(
        played=len(pre),
        remaining=SEASON_GAMES - len(pre),
        wins=int((mine > theirs).sum()),
        losses=int((mine < theirs).sum()),
        first_day=str(g["d"].min()),
        last_day=str(g["d"].max()),
    )


def buyer_starters(
    conn: duckdb.DuckDBPyConnection, bref: str, season: int, cutoff: str
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Starts and batters faced as a starter by each buyer pitcher in games before the cutoff.

    The appearance table keys games by home club and lists both sides, so a pitcher is the
    buyer's when the buyer is among his season clubs and the opponent is not.

    Returns:
        (frame sorted by starts then batters faced, counts of dropped ambiguous appearances).
    """
    games = conn.execute(
        """SELECT CAST(game_date AS VARCHAR) AS d, game_number, visitor_team_bref v,
                  home_team_bref h FROM game_logs
           WHERE season = ? AND (visitor_team_bref = ? OR home_team_bref = ?) AND game_date < ?""",
        [season, bref, bref, cutoff],
    ).df()
    games["game_id"] = (
        games["h"].map(retro_code) + games["d"].str.replace("-", "") + games["game_number"]
    )
    games["opp"] = np.where(games["h"] == bref, games["v"], games["h"])
    teams = conn.execute(
        "SELECT mlb_id, team_id FROM bwar_pitching WHERE year_id = ? AND mlb_id IS NOT NULL",
        [season],
    ).df()
    club_sets = teams.groupby("mlb_id")["team_id"].agg(set).to_dict()
    app = conn.execute(
        """SELECT a.game_id, r.mlb_player_id AS mlb_id, r.name_first || ' ' || r.name_last AS name,
                  a.is_reliever, a.n_batters_faced AS bf
           FROM retrosheet_game_appearances a
           JOIN chadwick_register r ON r.retro_id = a.pitcher_id
           WHERE a.season = ?""",
        [season],
    ).df()
    app = app.merge(games[["game_id", "opp"]], on="game_id")
    mine, amb = [], 0
    for _, r in app.iterrows():
        cs = club_sets.get(int(r["mlb_id"]), set())
        if bref in cs and r["opp"] not in cs:
            mine.append(r)
        elif bref in cs and r["opp"] in cs:
            amb += 1
    m = pd.DataFrame(mine)
    out = (
        m.assign(start=~m["is_reliever"].astype(bool))
        .groupby(["mlb_id", "name"])
        .apply(
            lambda x: pd.Series(
                {
                    "starts": int(x["start"].sum()),
                    "bf_as_starter": int(x.loc[x["start"], "bf"].sum()),
                    "appearances": len(x),
                }
            ),
            include_groups=False,
        )
        .reset_index()
        .sort_values(["starts", "bf_as_starter"], ascending=False)
        .reset_index(drop=True)
    )
    return out, {"ambiguous_appearances_dropped": amb}


IL_PLAUSIBLE_DAYS = 365


def open_il(rows: list[tuple[int, str, str | None]], cutoff: str) -> tuple[set[int], set[int]]:
    """Stints open on the cutoff morning from (player, placement, activation) rows.

    A stint with activation more than a year after placement still counts as open (a season-ending
    injury looks like that), but its player is also returned as unreliable because the table is
    positionally matched. A row whose activation precedes its placement carries no information.

    Returns:
        (players with an open stint, the subset whose open stint has an implausible activation).
    """
    opened: set[int] = set()
    plausible: set[int] = set()
    for pid, placed, activated in rows:
        if placed >= cutoff or (activated is not None and activated < placed):
            continue
        if activated is None or activated >= cutoff:
            opened.add(int(pid))
            span = (
                0
                if activated is None
                else (date.fromisoformat(activated) - date.fromisoformat(placed)).days
            )
            if span <= IL_PLAUSIBLE_DAYS:
                plausible.add(int(pid))
    return opened, opened - plausible


def on_il(
    conn: duckdb.DuckDBPyConnection, ids: list[int], cutoff: str
) -> tuple[set[int], set[int]]:
    """Players with an injured-list stint open on the cutoff morning, and the unreliable subset."""
    if not ids:
        return set(), set()
    q = ",".join(str(int(i)) for i in ids)
    rows = conn.execute(
        f"""SELECT player_id, CAST(placement_date AS VARCHAR), CAST(activation_date AS VARCHAR)
            FROM il_stints WHERE player_id IN ({q}) AND season = {int(cutoff[:4])}"""
    ).fetchall()
    return open_il([(int(a), b, c) for a, b, c in rows], cutoff)


def league_calendar(conn: duckdb.DuckDBPyConnection, season: int) -> tuple[str, str]:
    """Pay-season bounds approximated by the median club's first and last regular-season game.

    A club's own first game can be an overseas opener (San Diego, Seoul, 2024-03-20) that does not
    move the league's pay calendar, so the median over clubs is used.
    """
    rows = conn.execute(
        """WITH g AS (
               SELECT visitor_team_bref AS club, game_date FROM game_logs WHERE season = ?
               UNION ALL
               SELECT home_team_bref, game_date FROM game_logs WHERE season = ?)
           SELECT club, CAST(MIN(game_date) AS VARCHAR), CAST(MAX(game_date) AS VARCHAR)
           FROM g GROUP BY club""",
        [season, season],
    ).fetchall()
    firsts = sorted(r[1] for r in rows)
    lasts = sorted(r[2] for r in rows)
    return firsts[len(firsts) // 2], lasts[len(lasts) // 2]


def forecast_quantile(hist: pd.DataFrame, season: int, k_ip: float, q: float) -> tuple[float, int]:
    """Quantile of regressed RA9 forecasts over the prior season's starters (lower is better)."""
    lg = league_starter_ra9(hist, season - 1)
    ids = hist[(hist["year_id"] == season - 1) & (hist["gs"] >= MIN_STARTER_GS)]["mlb_id"]
    f = [regressed_ra9(hist, int(i), season, k_ip, lg)[0] for i in ids.unique()]
    return float(np.quantile(f, q)), len(f)
