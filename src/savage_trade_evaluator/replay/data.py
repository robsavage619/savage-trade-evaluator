"""Pre-cutoff pitching inputs for a replay: rates, workload, the buyer's staff, the schedule.

Every query takes a ``cutoff`` (ISO date, the morning of the deal). Two kinds of evidence from the
season of the deal exist before it: dated appearances with batters faced (every pitcher), and the
runs allowed on a club line that had already closed (``closed_lines``). Pitchers whose line was
still open have no dated runs, so their rate rests on earlier seasons.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import pandas as pd

from savage_trade_evaluator.replay.staff import RUNS_PER_WIN
from savage_trade_evaluator.storage import rights_holder

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    import duckdb

WEIGHTS = (3.0, 2.0, 1.0)  # seasons s-1, s-2, s-3 (same 3-2-1 shape as worker C's prior rate)
IN_SEASON_WEIGHT = 3.0  # innings from the deal season count like the latest full season
SEASON_WEIGHTS = (0.0, 1.5, IN_SEASON_WEIGHT, 6.0)
FIRST_LOG_SEASON = 2010  # first season of dated appearances
IN_ROTATION_DAYS = 12  # a start this recently means he is taking turns now
PRIOR_GAP_GRID = (
    0.0,
    0.25,
    0.5,
    0.75,
    1.0,
)  # share of the replacement gap an unknown arm starts at
PRIOR_IP_GRID = (100.0, 200.0, 400.0, 800.0)  # weighted innings over which that gap fades
K_GRID = (50, 100, 200, 300, 400, 600, 900, 1300, 2000, 3000)
CHEAPER_QUANTILE = 0.4  # hypothetical cheaper arm: better than 60% of last year's starters
MIN_STARTER_GS = 10
SEASON_GAMES = 162
ROTATION = 5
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


def load_history(conn: duckdb.DuckDBPyConnection, season: int) -> pd.DataFrame:
    """Per pitcher-season runs allowed, innings, starts for every season before ``season``."""
    h = conn.execute(_HIST_SQL, [season, season]).df()
    h["ip"] = h["ip_raw"].map(true_ip)
    return cast(pd.DataFrame, h[h["ip"] > 0]).drop(columns="ip_raw")


def closed_lines(
    conn: duckdb.DuckDBPyConnection,
    hist: pd.DataFrame,
    season: int,
    cutoff: str,
    traded: Collection[int] = (),
) -> dict[int, tuple[float, float]]:
    """(runs, innings) on this season's club lines that were complete before ``cutoff``.

    A line is complete when he has already pitched for his next club, or when he is one of the
    ``traded`` players and the deal itself ends it. A pitcher still with his club is left out even
    if he never pitched for it again: nobody knew that on the morning. bWAR has no innings, but
    its replacement credit runs at a steady rate per inning in each league, so last season's rate
    turns credit into innings without reading any later line.
    """
    rows = conn.execute(
        """WITH seen AS (
               SELECT r.mlb_player_id AS mlb_id, COUNT(*) AS n
               FROM retrosheet_game_appearances a
               JOIN chadwick_register r ON r.retro_id = a.pitcher_id
               WHERE a.season = $y AND substr(a.game_id, 4, 8) < $d GROUP BY 1
           ), line AS (
               SELECT mlb_id, lg_id, ra, war_rep,
                      SUM(g) OVER (PARTITION BY mlb_id ORDER BY stint_id) AS g_through
               FROM bwar_pitching WHERE year_id = $y AND mlb_id IS NOT NULL
           )
           SELECT mlb_id, lg_id, ra, war_rep FROM line JOIN seen USING (mlb_id)
           WHERE war_rep > 0
             AND (g_through < n OR (g_through = n AND list_contains($traded, mlb_id)))""",
        {"y": season, "d": cutoff.replace("-", ""), "traded": [int(i) for i in traded]},
    ).fetchall()
    one_league = conn.execute(
        """SELECT mlb_id, any_value(lg_id) AS lg, SUM(war_rep) AS rep FROM bwar_pitching
           WHERE year_id = ? GROUP BY 1 HAVING COUNT(DISTINCT lg_id) = 1""",
        [season - 1],
    ).df()
    prior = cast(
        pd.DataFrame, hist[(hist["year_id"] == season - 1) & (hist["gs"] >= MIN_STARTER_GS)]
    )
    rate = cast(
        pd.DataFrame, prior.merge(one_league, on="mlb_id").groupby("lg")[["ip", "rep"]].sum()
    )
    per_win = cast(pd.Series, rate["ip"] / rate["rep"]).to_dict()
    out: dict[int, tuple[float, float]] = {}
    for i, lg, ra, rep in rows:
        r0, ip0 = out.get(int(i), (0.0, 0.0))
        out[int(i)] = (r0 + float(ra), ip0 + float(rep) * float(per_win[lg]))
    return out


def league_starter_ra9(hist: pd.DataFrame, year: int) -> float:
    """Pooled RA9 of pitchers with at least MIN_STARTER_GS starts in ``year``."""
    s = hist[(hist["year_id"] == year) & (hist["gs"] >= MIN_STARTER_GS)]
    return float(9 * s["ra"].sum() / s["ip"].sum())


def replacement_gap(conn: duckdb.DuckDBPyConnection, hist: pd.DataFrame, year: int) -> float:
    """Runs per nine a replacement starter allows above the league starter mean, from bWAR.

    The surrendered rights are counted in wins above this level, so the innings a trade fills are
    measured from it too.
    """
    s = hist[(hist["year_id"] == year) & (hist["gs"] >= MIN_STARTER_GS)]
    rep = conn.execute(
        "SELECT mlb_id, SUM(war_rep) AS rep FROM bwar_pitching WHERE year_id = ? GROUP BY 1", [year]
    ).df()
    s = s.merge(rep, on="mlb_id")
    return float(9 * RUNS_PER_WIN * s["rep"].sum() / s["ip"].sum())


def _weighted(hist: pd.DataFrame, mlb_id: int, season: int) -> tuple[float, float]:
    """Runs and innings over the prior three seasons, weighted 3-2-1."""
    p = hist[hist["mlb_id"] == mlb_id].set_index("year_id")
    r = i = 0.0
    for lag, w in enumerate(WEIGHTS, start=1):
        y = season - lag
        if y in p.index:
            r += w * float(p.loc[y, "ra"])
            i += w * float(p.loc[y, "ip"])
    return r, i


@dataclass(frozen=True)
class Rate:
    """A forecast RA9, the weighted innings behind it, and how it moves with the replacement gap."""

    ra9: float
    ip: float
    per_gap: float


def regressed_ra9(
    hist: pd.DataFrame,
    mlb_id: int,
    season: int,
    fit: Mapping[str, Any],
    lg_ra9: float,
    gap: float,
    now: tuple[float, float] = (0.0, 0.0),
    now_weight: float = IN_SEASON_WEIGHT,
) -> Rate:
    """Weighted RA9 shrunk toward what pitchers with as little history go on to allow.

    The prior sits above the league mean by a share of the replacement gap that fades as innings
    accumulate; a pitcher with no innings gets the prior itself.

    Args:
        hist: ``load_history`` output.
        mlb_id: Pitcher.
        season: Season being forecast.
        fit: ``fit_shrinkage`` output (``k_ip``, ``prior_gap``, ``prior_ip``).
        lg_ra9: League starter mean.
        gap: ``replacement_gap``.
        now: Runs and innings from this season's closed lines.
        now_weight: How many times those innings count.
    """
    r, i = _weighted(hist, mlb_id, season)
    r, i = r + now_weight * now[0], i + now_weight * now[1]
    k = fit["k_ip"]
    lift = fit["prior_gap"] * math.exp(-i / fit["prior_ip"])
    ra9 = 9 * (r + k * (lg_ra9 + lift * gap) / 9) / (i + k)
    return Rate(ra9, i, k * lift / (i + k))


def fit_shrinkage(hist: pd.DataFrame, season: int, gap: float) -> dict[str, Any]:
    """Pseudo-innings and prior that best predict next-season starter RA9, past data only.

    Targets are seasons 2013 through ``season - 1``, every pitcher who started at least half his
    games, weighted by innings. Pitchers with no history are kept: they are the arms a club turns
    to when a starter is missing.
    """
    rows = []
    for y in range(2013, season):
        lg = league_starter_ra9(hist, y - 1)
        tgt = hist[(hist["year_id"] == y) & (hist["gs"] >= 1) & (hist["gs"] >= 0.5 * hist["g"])]
        for i, ip, ra in zip(tgt["mlb_id"], tgt["ip"], tgt["ra"], strict=True):
            rows.append((ip, 9 * ra / ip, lg, *_weighted(hist, int(i), y)))
    if not rows:
        return {
            "k_ip": 900.0, "prior_gap": 0.5, "prior_ip": 400.0, "n": 0, "rmse": None,
            "flag": "not_fit_defaults",
        }  # fmt: skip
    w, y, lg, r, i = np.array(rows, dtype=float).T
    best: tuple[float, float, float, float] | None = None
    for a in PRIOR_GAP_GRID:
        for c in PRIOR_IP_GRID if a else PRIOR_IP_GRID[:1]:
            prior = lg + a * gap * np.exp(-i / c)
            for k in K_GRID:
                p = 9 * (r + k * prior / 9) / (i + k)
                e = float(np.sqrt(np.average((p - y) ** 2, weights=w)))
                if best is None or e < best[0]:
                    best = (e, float(k), a, c)
    assert best is not None
    return {
        "k_ip": best[1], "prior_gap": best[2], "prior_ip": best[3], "n": len(rows),
        "rmse": round(best[0], 4), "flag": None,
    }  # fmt: skip


def _season_days(conn: duckdb.DuckDBPyConnection, season: int) -> tuple[date, date]:
    """First and last scheduled day through September."""
    row = conn.execute(
        "SELECT MIN(game_date), MAX(game_date) FROM game_logs WHERE season = ? AND game_date < ?",
        [season, f"{season}-10-05"],
    ).fetchone()
    assert row and row[0], f"no schedule for {season}"
    return row[0], row[1]


def starts_log(conn: duckdb.DuckDBPyConnection, first: int, last: int, cutoff: str) -> pd.DataFrame:
    """Every start dated before ``cutoff`` in seasons ``first``..``last``: pitcher, day, batters."""
    s = conn.execute(
        """SELECT r.mlb_player_id AS mlb_id, r.name_first || ' ' || r.name_last AS name,
                  a.season, CAST(strptime(substr(a.game_id, 4, 8), '%Y%m%d') AS DATE) AS day,
                  a.n_batters_faced AS bf
           FROM retrosheet_game_appearances a
           JOIN chadwick_register r ON r.retro_id = a.pitcher_id
           WHERE a.season BETWEEN ? AND ? AND NOT a.is_reliever AND substr(a.game_id, 4, 8) < ?""",
        [first, last, cutoff.replace("-", "")],
    ).df()
    s["day"] = pd.to_datetime(s["day"])
    return s


def league_ip_per_batter(hist: pd.DataFrame, starts: pd.DataFrame, year: int) -> float:
    """Innings per batter faced, from pitchers who did nothing but start in ``year``."""
    h = hist[(hist["year_id"] == year) & (hist["gs"] >= MIN_STARTER_GS) & (hist["gs"] == hist["g"])]
    bf = cast(pd.Series, starts[starts["season"] == year].groupby("mlb_id")["bf"].sum())
    h = cast(pd.DataFrame, h[cast(pd.Series, h["mlb_id"]).isin(bf.index)])
    return float(h["ip"].sum() / bf.reindex(h["mlb_id"]).sum())


def turns(
    starts: pd.DataFrame, season: int, day: pd.Timestamp, days: tuple[date, date]
) -> pd.DataFrame:
    """Share of rotation turns taken before ``day`` and whether each pitcher takes turns now.

    The share is the mean of the season to date and the last 30 days, each capped at one. Rotations
    are measured on the league calendar, so a change of club costs nothing.
    """
    first, last = (pd.Timestamp(d) for d in days)
    per_day = SEASON_GAMES / ((last - first).days + 1) / ROTATION
    s = cast(pd.DataFrame, starts[(starts["season"] == season) & (starts["day"] < day)])
    g = s.groupby("mlb_id")["day"]
    recent = cast(pd.DataFrame, s[s["day"] >= day - pd.Timedelta(days=30)])
    recent = recent.groupby("mlb_id").size()
    out = pd.DataFrame({"starts": g.size(), "last": g.max()})
    span = max((day - first).days, 1)
    now = recent.reindex(out.index).fillna(0) / (min(span, 30) * per_day)
    out["share"] = ((out["starts"] / (span * per_day)).clip(upper=1) + now.clip(upper=1)) / 2
    out["in_rotation"] = (day - out["last"]).dt.days <= IN_ROTATION_DAYS
    return out


def fit_workload(
    conn: duckdb.DuckDBPyConnection, starts: pd.DataFrame, season: int, cutoff: str
) -> dict[str, Any]:
    """What pitchers taking turns on this calendar day went on to do, over earlier seasons.

    ``bands`` holds, per third of the share taken so far, the 20th and 80th percentile of the share
    of remaining turns made; ``mean_share`` is the average over all of them.
    """
    seen = []
    for y in sorted(set(starts["season"]) - {season, 2020}):
        days = _season_days(conn, y)
        cut = cast(pd.Timestamp, pd.Timestamp(f"{y}{cutoff[4:]}"))
        t = turns(starts, y, cut, days)
        t = t[t["in_rotation"]]
        after = starts[(starts["season"] == y) & (starts["day"] >= cut)].groupby("mlb_id").size()
        length = (days[1] - days[0]).days + 1
        left = (pd.Timestamp(days[1]) - cut).days * SEASON_GAMES / length / ROTATION
        made = (after.reindex(t.index).fillna(0) / left).clip(upper=1)
        seen.append(pd.DataFrame({"share": t["share"], "made": made}))
    d = pd.concat(seen)
    made = cast(pd.Series, d["made"])
    edges = cast(pd.Series, d["share"].quantile([1 / 3, 2 / 3])).tolist()
    third = np.searchsorted(edges, d["share"])
    bands = [
        tuple(cast(pd.Series, cast(pd.Series, made[third == b]).quantile([0.2, 0.8])).round(4))
        for b in range(3)
    ]
    return {"edges": edges, "bands": bands, "mean_share": float(made.mean()), "n": len(d)}


def workload(
    starts: pd.DataFrame,
    taken: pd.DataFrame,
    fit: Mapping[str, Any],
    mlb_id: int,
    season: int,
    ip_per_batter: float,
) -> dict[str, Any]:
    """Innings per start and the share of remaining turns he can be expected to make.

    Innings count batters faced as a starter only, over this season to date and the three before.
    Someone not taking turns now (a depth arm) gets the average share of pitchers who were.
    """
    mine = starts[(starts["mlb_id"] == mlb_id) & (starts["season"] >= season - 3)]
    ips = None if mine.empty else float(mine["bf"].mean() * ip_per_batter)
    if mlb_id in taken.index and bool(taken.loc[mlb_id, "in_rotation"]):
        mid = float(cast(float, taken.loc[mlb_id, "share"]))
        lo, hi = fit["bands"][int(np.searchsorted(fit["edges"], mid))]
        basis = "turns taken this season"
    else:
        mid = fit["mean_share"]
        lo, hi = fit["bands"][0][0], fit["bands"][2][1]
        basis = "not taking turns now: average share of pitchers who were"
    return {
        "ip_per_start": ips,
        "avail_low": min(lo, mid),
        "avail_mid": mid,
        "avail_high": max(hi, mid),
        "workload_basis": basis,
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
    conn: duckdb.DuckDBPyConnection, starts: pd.DataFrame, club_id: int, season: int, cutoff: str
) -> tuple[pd.DataFrame, list[str]]:
    """Pitchers the buyer holds on the cutoff morning, with their starts so far this season.

    Who holds each pitcher comes from transactions dated before the cutoff, so a later move cannot
    change the answer. Starts for an earlier club count: they are his turns.

    Returns:
        (frame sorted by starts then batters faced, starters left out because only last season's
        club, not a transaction, ties them to the buyer).
    """
    s = starts[starts["season"] == season]
    out = s.groupby(["mlb_id", "name"])["bf"].agg(starts="size", bf_as_starter="sum").reset_index()
    when = date.fromisoformat(cutoff)
    held = rights_holder.holders(conn, [int(i) for i in out["mlb_id"]], when)
    held = rights_holder.last_season_club(conn, held, when)
    maybe = [i for i, h in held.items() if h.state == "inferred" and h.team_id == club_id]
    unsure = sorted(out.loc[out["mlb_id"].isin(maybe), "name"])
    mine = [i for i, h in held.items() if h.state == "held" and h.team_id == club_id]
    out = cast(pd.DataFrame, out[out["mlb_id"].isin(mine)]).sort_values(
        ["starts", "bf_as_starter", "mlb_id"], ascending=[False, False, True]
    )
    return out.reset_index(drop=True), unsure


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


def forecast_quantile(
    hist: pd.DataFrame, season: int, fit: Mapping[str, Any], gap: float, q: float
) -> tuple[float, int]:
    """Quantile of regressed RA9 forecasts over the prior season's starters (lower is better)."""
    lg = league_starter_ra9(hist, season - 1)
    ids = hist[(hist["year_id"] == season - 1) & (hist["gs"] >= MIN_STARTER_GS)]["mlb_id"]
    f = [
        regressed_ra9(hist, int(i), season, fit, lg, gap).ra9 for i in cast(pd.Series, ids).unique()
    ]
    return float(np.quantile(f, q)), len(f)


@dataclass(frozen=True)
class Season:
    """Everything a replay knows about pitchers on the cutoff morning."""

    season: int
    cutoff: str
    hist: pd.DataFrame
    lg_ra9: float
    gap: float
    fit: dict[str, Any]
    closed: dict[int, tuple[float, float]]
    starts: pd.DataFrame
    taken: pd.DataFrame
    wl_fit: dict[str, Any]
    ip_per_batter: float

    @property
    def ip_per_start(self) -> float:
        """Innings an average start lasted last season."""
        s = self.starts[self.starts["season"] == self.season - 1]
        return float(s["bf"].mean() * self.ip_per_batter)

    def arm(self, mlb_id: int, name: str) -> dict[str, Any]:
        """One pitcher's rate and workload, with how his rate moves under each assumption."""

        def rate(weight: float) -> Rate:
            now = self.closed.get(mlb_id, (0.0, 0.0))
            return regressed_ra9(
                self.hist, mlb_id, self.season, self.fit, self.lg_ra9, self.gap, now, weight
            )

        head = rate(IN_SEASON_WEIGHT)
        line = self.closed.get(mlb_id)
        wl = workload(self.starts, self.taken, self.wl_fit, mlb_id, self.season, self.ip_per_batter)
        return {
            "player_id": mlb_id,
            "name": name,
            "ra9_forecast": round(head.ra9, 4),
            "weighted_ip": round(head.ip, 1),
            "ra9_per_gap": round(head.per_gap, 4),
            "ra9_by_season_weight": {w: round(rate(w).ra9, 4) for w in SEASON_WEIGHTS},
            "season_line": None if line is None else {"ra": line[0], "ip": round(line[1], 1)},
            **{k: round(v, 4) if isinstance(v, float) else v for k, v in wl.items()},
        }


def load_season(
    conn: duckdb.DuckDBPyConnection, season: int, cutoff: str, traded: Collection[int]
) -> Season:
    """Fit and gather every pitching input dated before ``cutoff``."""
    hist = load_history(conn, season)
    gap = replacement_gap(conn, hist, season - 1)
    starts = starts_log(conn, FIRST_LOG_SEASON, season, cutoff)
    return Season(
        season=season,
        cutoff=cutoff,
        hist=hist,
        lg_ra9=league_starter_ra9(hist, season - 1),
        gap=gap,
        fit=fit_shrinkage(hist, season, gap),
        closed=closed_lines(conn, hist, season, cutoff, traded),
        starts=starts,
        taken=turns(
            starts, season, cast(pd.Timestamp, pd.Timestamp(cutoff)), _season_days(conn, season)
        ),
        wl_fit=fit_workload(conn, starts, season, cutoff),
        ip_per_batter=league_ip_per_batter(hist, starts, season - 1),
    )
