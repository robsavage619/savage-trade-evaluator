"""Did traded hitters play worse, compared with hitters who looked the same on the trade date?

Exploratory. Reads no season after ``LAST_OUTCOME``. A gap here is an association: clubs choose
whom to trade, and what they knew that the record does not show stays in the number.

The reference point is the trade date, not the calendar year. A December trade comes after its
whole season, so that season is evidence from before the trade.
"""

from __future__ import annotations

from collections.abc import Sequence

import duckdb
import numpy as np
import pandas as pd

LAST_OUTCOME = 2013
MIN_PA = 100
SMALL = 0.10  # WAR per 450 PA; a placebo further from zero than this fails
# A club that changed its name did not trade its whole roster.
RENAMED = {"CAL": "LAA", "ANA": "LAA", "FLA": "MIA", "MON": "WSN", "TBD": "TBR"}
PLACEBO_COLUMNS = [
    *("pa2", "rate2", "age", "age_sq", "year"),
    *("pa3", "rate3", "no3", "pa4", "rate4", "no4", "nl"),
]
PER = 450  # plate appearances a rate is printed over
LADDER: dict[str, list[str]] = {
    "last season": ["pa1", "rate1"],
    "+ age and year": ["age", "age_sq", "year"],
    "+ two earlier seasons": ["pa2", "rate2", "no2", "pa3", "rate3", "no3"],
    "+ batting and fielding apart": ["bat1", "field1", "nl"],
    "+ career position": ["catcher", "outfield"],
}


def panel(conn: duckdb.DuckDBPyConnection, first: int = 1990) -> pd.DataFrame:
    """One row per hitter-window: traded or not, what was known, and what followed.

    A window is an off-season (``in_season`` false, keyed by the season just completed) or the
    season after it (``in_season`` true). ``p1`` is the first full season after the window.
    """
    seasons = conn.execute(
        """
        SELECT mlb_id AS pid, year_id AS y, sum(pa) AS pa, sum(war) AS war,
          sum(runs_above_avg_off) AS bat, sum(runs_above_avg_def) AS field,
          arg_max(lg_id, pa) AS lg, arg_min(team_id, stint_id) AS first_club,
          arg_max(team_id, stint_id) AS last_club
        FROM bwar_batting WHERE mlb_id IS NOT NULL AND year_id BETWEEN ? AND ?
        GROUP BY 1, 2
        HAVING NOT bool_or(coalesce(is_pitcher, FALSE)) AND sum(pa) > 0
        ORDER BY 1, 2
        """,
        [first - 4, LAST_OUTCOME],
    ).df()
    people = conn.execute(
        "SELECT mlb_player_id AS pid, birth_date, primary_position_type AS pos FROM mlb_people"
    ).df()
    trades = conn.execute(
        """
        SELECT DISTINCT player_id AS pid, year(date) - (month(date) < 10)::INT AS y,
          month(date) BETWEEN 4 AND 9 AS in_season
        FROM transactions WHERE type_code = 'TR' AND date < ? AND player_id IS NOT NULL
        """,
        [f"{LAST_OUTCOME}-10-01"],
    ).df()
    for club in ("first_club", "last_club"):
        seasons[club] = seasons[club].replace(RENAMED)
    seasons["rate"] = PER * seasons.war / seasons.pa
    seasons["bat"] *= PER / seasons.pa
    seasons["field"] *= PER / seasons.pa
    first_names = {"pa": "pa1", "rate": "rate1", "bat": "bat1", "field": "field1"}
    base = seasons.loc[(seasons.pa >= MIN_PA) & (seasons.y >= first - 1)].copy()
    base.columns = [first_names.get(c, c) for c in base.columns]
    for back in (2, 3, 4):
        s = seasons[["pid", "y", "pa", "rate"]].copy()
        s["y"] += back - 1
        s.columns = ["pid", "y", f"pa{back}", f"rate{back}"]
        base = base.merge(s, how="left", on=["pid", "y"])
        base[f"no{back}"] = base[f"pa{back}"].isna().astype(float)
        base[[f"pa{back}", f"rate{back}"]] = base[[f"pa{back}", f"rate{back}"]].fillna(0.0)
    base = base.merge(people, how="left", on="pid")
    base["age"] = base.y - pd.to_datetime(base.birth_date).dt.year
    base["age_sq"], base["year"] = (base.age - 28.0) ** 2, base.y.astype(float)
    base["nl"] = (base.lg == "NL").astype(float)
    base["catcher"] = (base.pos == "Catcher").astype(float)
    base["outfield"] = (base.pos == "Outfielder").astype(float)
    out = []
    for in_season in (False, True):
        w = base.copy()
        w["in_season"] = in_season
        moved = trades.loc[trades.in_season == in_season, ["pid", "y"]].assign(traded=True)
        w = w.merge(moved, how="left", on=["pid", "y"])
        w["traded"] = w.traded.notna()
        for ahead in (0, 1, 2, 3):  # p0 is the season an in-season trade falls in
            s = seasons[
                ["pid", "y", "pa", "war", "rate", "bat", "field", "lg", "first_club"]
            ].copy()
            s["y"] -= ahead + in_season
            s.columns = ["pid", "y", *(f"{c}_p{ahead}" for c in s.columns[2:])]
            w = w.merge(s, how="left", on=["pid", "y"])
            seen = w.y + ahead + in_season <= LAST_OUTCOME
            for c in (f"pa_p{ahead}", f"war_p{ahead}"):
                w[c] = w[c].fillna(0.0).where(seen)
            w[f"any_p{ahead}"] = (w[f"pa_p{ahead}"] > 0).astype(float).where(seen)
        later = trades.groupby("pid").y.max()
        w["traded_later"] = w.pid.map(later).fillna(0) > w.y
        out.append(w[w.y + 1 + in_season <= LAST_OUTCOME])
    return pd.concat(out, ignore_index=True).dropna(subset=["age"])


def _design(d: pd.DataFrame, columns: Sequence[str]) -> np.ndarray:
    x = d[list(columns)].to_numpy(float)
    if not np.isfinite(x).all():
        raise ValueError(f"blank covariate among {list(columns)}: every comparison would be wrong")
    sd = x.std(0)
    x = (x - x.mean(0)) / np.where(sd > 0, sd, 1.0)
    return np.column_stack([np.ones(len(x)), x])


def _propensity(x: np.ndarray, t: np.ndarray, w: np.ndarray) -> np.ndarray:
    """Weighted logistic fit with a small ridge, so a rare cell cannot run off to infinity."""
    b, ridge = np.zeros(x.shape[1]), np.eye(x.shape[1])
    for _ in range(12):
        p = 1 / (1 + np.exp(-np.clip(x @ b, -20, 20)))
        step = np.linalg.solve(
            (x * (w * p * (1 - p))[:, None]).T @ x + ridge, x.T @ (w * (t - p)) - b
        )
        b += step
        if np.abs(step).max() < 1e-8:
            break
    return 1 / (1 + np.exp(-np.clip(x @ b, -20, 20)))


def gap_on_traded(
    x: np.ndarray, t: np.ndarray, y: np.ndarray, size: np.ndarray, w: np.ndarray
) -> float:
    """Doubly robust gap for the traded: right if either the outcome or the trade model is.

    Args:
        x: Design matrix with an intercept.
        t: 1 for traded.
        y: Outcome.
        size: Weight of a row in the average, such as plate appearances for a rate.
        w: Bootstrap weight of the row's player.
    """
    c = (t == 0).astype(float)
    p = _propensity(x, t, w)
    odds = np.minimum(p / (1 - p), 10.0) * c
    k = w * size * c
    beta = np.linalg.lstsq(x * np.sqrt(k)[:, None], y * np.sqrt(k), rcond=None)[0]
    left = y - x @ beta
    a, b = w * size * t, w * size * odds
    return float(a @ left / a.sum() - b @ left / b.sum())


def estimate(
    d: pd.DataFrame, columns: Sequence[str], outcome: str, size: str | None, draws: int = 500
) -> dict[str, float]:
    """Gap between traded and comparison hitters, with a bootstrap over players."""
    d = d.loc[d[outcome].notna()]
    x, t, y = _design(d, columns), d.traded.to_numpy(float), d[outcome].to_numpy(float)
    s = np.ones(len(d)) if size is None else d[size].to_numpy(float)
    who, code = np.unique(d.pid, return_inverse=True)

    def fit(w: np.ndarray) -> float:
        return gap_on_traded(x, t, y, s, w)

    rng = np.random.default_rng(1990)
    boot = [fit(rng.exponential(size=len(who))[code]) for _ in range(draws)]
    lo, hi = np.quantile(boot, [0.025, 0.975])
    n = {"traded": int(t.sum()), "comparison": int(len(t) - t.sum()), "players": len(who)}
    return {"gap": fit(np.ones(len(d))), "lo": float(lo), "hi": float(hi), **n}


def placebo(d: pd.DataFrame, draws: int = 500) -> dict[str, float]:
    """The same comparison dated one year early: its outcome is over before the trade.

    A gap here means the traded were already parting from the comparison hitters, so the gap
    after the trade cannot be put down to the trade.
    """
    return estimate(d.loc[d.pa2 > 0], PLACEBO_COLUMNS, "rate1", "pa1", draws)


def reading(gap: dict[str, float], check: dict[str, float]) -> str:
    """What a gap may be called, given its placebo. Never what a club knew.

    Args:
        gap: Result of ``estimate`` on a season after the trade.
        check: Result of ``placebo`` on the same hitters.
    """
    size = f"{gap['gap']:+.2f} [{gap['lo']:+.2f}, {gap['hi']:+.2f}] WAR per {PER} PA"
    early = f"{check['gap']:+.2f} [{check['lo']:+.2f}, {check['hi']:+.2f}]"
    if abs(check["gap"]) > SMALL or check["lo"] > 0 or check["hi"] < 0:
        return (
            f"Exploratory. Difference {size}, which cannot be put down to the trade: "
            f"the same method finds {early} in the season before it."
        )
    return f"Exploratory. Difference {size}. The season before the trade shows {early}."


def balance(d: pd.DataFrame, columns: Sequence[str]) -> pd.DataFrame:
    """Standardized differences before and after weighting, and the overlap in trade odds."""
    x, t = _design(d, columns), d.traded.to_numpy(float)
    p = _propensity(x, t, np.ones(len(d)))
    odds = np.minimum(p / (1 - p), 10.0) * (t == 0)
    raw = x[t == 1].mean(0) - x[t == 0].mean(0)
    after = x[t == 1].mean(0) - odds @ x / odds.sum()
    out = pd.DataFrame({"before": raw[1:], "after": after[1:]}, index=list(columns))
    out.attrs["effective_comparison"] = float(odds.sum() ** 2 / (odds**2).sum())
    out.attrs["traded_past_overlap"] = int((p[t == 1] > p[t == 0].max()).sum())
    return out


def columns_through(step: str) -> list[str]:
    """Every covariate up to and including one step of the ladder."""
    keep: list[str] = []
    for name, cols in LADDER.items():
        keep += cols
        if name == step:
            return keep
    raise KeyError(step)
