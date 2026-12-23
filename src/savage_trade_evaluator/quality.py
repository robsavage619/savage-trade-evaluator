"""Gates that decide whether a daily refresh may be published.

A re-ingest can succeed (exit 0, rows counted) and still leave the data wrong: a
frozen row, a club missing from a fetch, a source that quietly returned less. Each
gate looks at what the database holds after the ingests, not at what a command said.

Severity: ``fail`` blocks publishing and leaves the last good site serving;
``warn`` publishes but marks the refresh degraded (a source that is allowed to lag,
such as Spotrac contracts).
"""

# pyright: reportOptionalSubscript=false, reportGeneralTypeIssues=false

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import duckdb

REGRESSION_FLOOR = 0.9  # a current-season table may not shrink below this share of last good
WAR_FLOOR = 0.99  # WAR only accumulates; allow rounding and small corrections
# Baseball Reference shares out a fixed amount of WAR for every game played, so the league total
# per game is a property of the definition, not of the season: 1990 to 2013 and 2026 all fall in
# .241 to .244 for hitters and .169 for pitchers.
WAR_PER_GAME = {"bwar_batting": 0.2425, "bwar_pitching": 0.169}
WAR_RATE_TOLERANCE = 0.10
# A player who has not played since the last good run cannot have gained or lost WAR, so a move
# means the source changed what it credits, even when the league total holds still. Rounding and
# ordinary corrections come to about .01 a player; a new defense or position scale moves
# regulars by .1 or more.
SAME_GAMES_TOLERANCE = 0.05
MIN_SAME_GAMES_PLAYERS = 100
# The average hides a change to one position, such as framing credit for catchers. So count the
# regulars who moved by more than a correction would. No real correction has set these limits.
REGULAR_GAMES = {"bwar_batting": 50, "bwar_pitching": 20}  # a starter pitches about 30 times
MOVED_WAR = 0.15
MOVED_SHARE = 0.02
MIN_DECIDED_GAMES = 300  # before this, a source one day behind the standings looks like a change
MAX_GAMES = 162
MIN_ROSTER = 25
TRANSACTION_MAX_AGE_DAYS = 7


@dataclass(frozen=True)
class Table:
    """A table holding the current season, and how much of it a refresh must touch.

    Attributes:
        name: Table name.
        season_col: Column holding the season.
        min_refreshed: Share of the season's rows that must carry a fresh ``ingested_at``.
        severity: ``fail`` or ``warn``.
        max_age_days: When set, the check is "no row older than this" instead of a share
            rewritten this run, for sources that refresh in rotation.
    """

    name: str
    season_col: str
    min_refreshed: float
    severity: str = "fail"
    max_age_days: int | None = None


# Savant leaderboards drop players below a minimum, so not every old row is rewritten.
CURRENT_TABLES: tuple[Table, ...] = (
    Table("bwar_batting", "year_id", 0.95),
    Table("bwar_pitching", "year_id", 0.95),
    Table("statcast_batting_expected", "year", 0.7),
    Table("statcast_pitching_expected", "year", 0.7),
    Table("statcast_pitcher_percentile_ranks", "year", 0.7),
    Table("statcast_batter_percentile_ranks", "year", 0.7),
    Table("statcast_pitcher_arsenal_stats", "year", 0.7),
    Table("statcast_outs_above_average", "year", 0.7),
    Table("statcast_sprint_speed", "year", 0.7),
    Table("statcast_batter_exitvelo_barrels", "year", 0.7),
    Table("statcast_pitch_movement", "year", 0.7),
    Table("standings", "season", 1.0),
    Table("team_season_stats", "season", 1.0),
    Table("spotrac_player_contracts", "season", 0.9, "warn"),
    Table("spotrac_team_payroll", "season", 0.9, "warn"),
    # Spotrac throttles with 403s partway through the per-player scrape, so the scrape
    # rotates (stalest first) and no single run rewrites every row: judge by age instead.
    Table("spotrac_contract_terms", "season", 0.0, "warn", max_age_days=7),
    Table("mlb_free_agents", "season", 0.5, "warn"),
)


@dataclass(frozen=True)
class Gate:
    """One check and its outcome."""

    name: str
    severity: str
    ok: bool
    detail: str


def overall(gates: list[Gate]) -> str:
    """``failed`` if any fail-gate failed, ``degraded`` if only warn-gates did, else ``ok``."""
    if any(not g.ok and g.severity == "fail" for g in gates):
        return "failed"
    return "degraded" if any(not g.ok for g in gates) else "ok"


def check_freshness(conn: duckdb.DuckDBPyConnection, season: int, since: datetime) -> list[Gate]:
    """Gates that the current season's rows were rewritten by this run.

    Args:
        conn: Open connection.
        season: Current season.
        since: When the run started, in the same clock as ``ingested_at``.
    """
    out = []
    for t in CURRENT_TABLES:
        if t.max_age_days is not None:
            total, old = conn.execute(
                f"SELECT COUNT(*), COUNT(*) FILTER (WHERE ingested_at < ?) "
                f"FROM {t.name} WHERE {t.season_col} = ?",
                [since - timedelta(days=t.max_age_days), season],
            ).fetchone()
            out.append(
                Gate(
                    f"fresh:{t.name}",
                    t.severity,
                    total > 0 and old == 0,
                    f"{old}/{total} {season} rows older than {t.max_age_days} days",
                )
            )
            continue
        total, fresh = conn.execute(
            f"SELECT COUNT(*), COUNT(*) FILTER (WHERE ingested_at >= ?) "
            f"FROM {t.name} WHERE {t.season_col} = ?",
            [since, season],
        ).fetchone()
        share = fresh / total if total else 0.0
        out.append(
            Gate(
                f"fresh:{t.name}",
                t.severity,
                total > 0 and share >= t.min_refreshed,
                f"{fresh}/{total} {season} rows rewritten this run (need {t.min_refreshed:.0%})",
            )
        )
    snapshot = conn.execute(
        "SELECT COUNT(*) FROM bref_contract_players WHERE as_of = ?", [since.date()]
    ).fetchone()[0]
    out.append(
        Gate(
            "fresh:bref_contracts",
            "warn",
            snapshot >= 1000,
            f"{snapshot} players in today's snapshot",
        )
    )
    projected = conn.execute(
        "SELECT COUNT(*) FROM fg_projections WHERE as_of = ?", [since.date()]
    ).fetchone()[0]
    out.append(
        Gate("fresh:fg_projections", "warn", projected >= 4000, f"{projected} projections today")
    )
    return out


def check_domain(conn: duckdb.DuckDBPyConnection, season: int, today: date) -> list[Gate]:
    """Gates on what the data must look like regardless of any earlier run."""
    gates: list[Gate] = []
    clubs, impossible = conn.execute(
        "SELECT COUNT(*), COUNT(*) FILTER (WHERE wins + losses > ? OR wins <= 0) "
        "FROM standings WHERE season = ?",
        [MAX_GAMES, season],
    ).fetchone()
    gates.append(Gate("standings:30 clubs", "fail", clubs == 30, f"{clubs} clubs"))
    gates.append(
        Gate("standings:possible records", "fail", impossible == 0, f"{impossible} impossible rows")
    )

    decided = conn.execute(
        "SELECT COALESCE(SUM(wins), 0) FROM standings WHERE season = ?", [season]
    ).fetchone()[0]
    for table, usual in WAR_PER_GAME.items():
        total = conn.execute(
            f"SELECT COALESCE(SUM(war), 0) FROM {table} WHERE year_id = ?", [season]
        ).fetchone()[0]
        rate = float(total) / decided if decided else 0.0
        gates.append(
            Gate(
                f"{table}:war per game",
                "fail",
                decided < MIN_DECIDED_GAMES or abs(rate / usual - 1) <= WAR_RATE_TOLERANCE,
                f"{rate:.3f} WAR a game, usually {usual:.3f}; a shift means the source changed"
                " its definition or its replacement level",
            )
        )

    short = conn.execute(
        "SELECT team_bref, COUNT(*) n FROM team_rosters WHERE season = ? AND ingested_at >= ? "
        "GROUP BY 1 HAVING COUNT(*) < ?",
        [season, datetime.combine(today, datetime.min.time()), MIN_ROSTER],
    ).fetchall()
    rostered = conn.execute(
        "SELECT COUNT(DISTINCT team_bref) FROM team_rosters WHERE season = ? AND ingested_at >= ?",
        [season, datetime.combine(today, datetime.min.time())],
    ).fetchone()[0]
    gates.append(
        Gate(
            "rosters:30 clubs of 25+",
            "fail",
            rostered == 30 and not short,
            f"{rostered} clubs, short: {short}",
        )
    )

    latest = conn.execute("SELECT MAX(date) FROM transactions").fetchone()[0]
    ok = latest is not None and latest >= today - timedelta(days=TRANSACTION_MAX_AGE_DAYS)
    gates.append(Gate("transactions:recent", "fail", ok, f"latest transaction {latest}"))
    return gates


def collect_metrics(conn: duckdb.DuckDBPyConnection, season: int) -> dict[str, Any]:
    """Numbers that must not go backwards between good runs."""
    metrics: dict[str, Any] = {"season": season}
    for t in CURRENT_TABLES:
        metrics[f"rows:{t.name}"] = conn.execute(
            f"SELECT COUNT(*) FROM {t.name} WHERE {t.season_col} = ?", [season]
        ).fetchone()[0]
    war, games = conn.execute(
        "SELECT COALESCE(SUM(war), 0), COALESCE(MAX(g), 0) FROM bwar_batting WHERE year_id = ?",
        [season],
    ).fetchone()
    metrics["bwar_batting_war"] = float(war)
    for table in WAR_PER_GAME:
        metrics[f"war_rate:{table}"] = conn.execute(
            f"SELECT SUM(war) / NULLIF(SUM(g), 0) FROM {table} WHERE year_id = ?", [season]
        ).fetchone()[0]
        metrics[f"war_by_player:{table}"] = {
            key: [g, float(war)]
            for key, g, war in conn.execute(
                f"SELECT concat_ws(':', year_id, bref_id, stint_id), g, war FROM {table} "
                "WHERE year_id IN (?, ?) AND g > 0 AND war IS NOT NULL",
                [season, season - 1],
            ).fetchall()
        }
    metrics["bwar_batting_max_g"] = int(games)
    metrics["standings_wins"] = int(
        conn.execute(
            "SELECT COALESCE(SUM(wins), 0) FROM standings WHERE season = ?", [season]
        ).fetchone()[0]
    )
    return metrics


def _same_games_same_war(metrics: dict[str, Any], baseline: dict[str, Any]) -> list[Gate]:
    """Gates on WAR holding still for players whose games did not change since the last good run."""
    gates = []
    for table in WAR_PER_GAME:
        now = metrics.get(f"war_by_player:{table}", {})
        before = baseline.get(f"war_by_player:{table}", {})
        idle = [
            (g, abs(war - before[key][1]))
            for key, (g, war) in now.items()
            if key in before and before[key][0] == g
        ]
        if len(idle) < MIN_SAME_GAMES_PLAYERS:
            continue
        moved = sum(g * d for g, d in idle) / sum(g for g, _ in idle)
        gates.append(
            Gate(
                f"{table}:same games same war",
                "fail",
                moved <= SAME_GAMES_TOLERANCE,
                f"{moved:.3f} WAR moved per player across {len(idle)} who have not played since "
                f"the last good run (limit {SAME_GAMES_TOLERANCE}); a shift means the source "
                "changed what it credits",
            )
        )
        regulars = [d for g, d in idle if g >= REGULAR_GAMES[table]]
        if len(regulars) < MIN_SAME_GAMES_PLAYERS:
            continue
        share = sum(d > MOVED_WAR for d in regulars) / len(regulars)
        gates.append(
            Gate(
                f"{table}:same games same war for regulars",
                "warn",
                share <= MOVED_SHARE,
                f"{share:.1%} of {len(regulars)} regulars who have not played since the last good "
                f"run moved by more than {MOVED_WAR} WAR (limit {MOVED_SHARE:.0%}); check whether "
                "the source changed what it credits one position",
            )
        )
    return gates


def check_regression(metrics: dict[str, Any], baseline: dict[str, Any] | None) -> list[Gate]:
    """Gates against the last good run. No baseline (first run) or a new season passes.

    WAR for players who have not played since is compared across a season change too: the
    season just finished is in both runs.
    """
    gates = _same_games_same_war(metrics, baseline or {})
    if not baseline or baseline.get("season") != metrics["season"]:
        return [
            *gates,
            Gate("regression", "fail", True, "no baseline for this season; recorded for next run"),
        ]
    for key, value in metrics.items():
        if not key.startswith("rows:"):
            continue
        before = baseline.get(key, 0)
        gates.append(
            Gate(
                f"no-shrink:{key[5:]}",
                "fail",
                value >= REGRESSION_FLOOR * before,
                f"{value} rows vs {before}",
            )
        )
    for table in WAR_PER_GAME:
        now, before = metrics.get(f"war_rate:{table}"), baseline.get(f"war_rate:{table}")
        if now is None or not before:
            continue
        gates.append(
            Gate(
                f"{table}:same yardstick",
                "fail",
                abs(now / before - 1) <= WAR_RATE_TOLERANCE,
                f"{now:.4f} WAR per player-game vs {before:.4f}; more games add WAR but do not"
                " move this",
            )
        )
    gates.append(
        Gate(
            "bwar:war-only-grows",
            "fail",
            metrics["bwar_batting_war"] >= WAR_FLOOR * baseline["bwar_batting_war"],
            f"{metrics['bwar_batting_war']:.1f} WAR vs {baseline['bwar_batting_war']:.1f}",
        )
    )
    gates.append(
        Gate(
            "bwar:games-only-grow",
            "fail",
            metrics["bwar_batting_max_g"] >= baseline["bwar_batting_max_g"],
            f"{metrics['bwar_batting_max_g']} max G vs {baseline['bwar_batting_max_g']}",
        )
    )
    gates.append(
        Gate(
            "standings:wins-only-grow",
            "fail",
            metrics["standings_wins"] >= baseline["standings_wins"],
            f"{metrics['standings_wins']} wins vs {baseline['standings_wins']}",
        )
    )
    return gates


def run_gates(
    conn: duckdb.DuckDBPyConnection,
    *,
    season: int,
    since: datetime,
    today: date,
    baseline: dict[str, Any] | None,
) -> tuple[list[Gate], dict[str, Any]]:
    """All gates, plus the metrics to store if the run is good."""
    metrics = collect_metrics(conn, season)
    gates = [
        *check_freshness(conn, season, since),
        *check_domain(conn, season, today),
        *check_regression(metrics, baseline),
    ]
    return gates, metrics
