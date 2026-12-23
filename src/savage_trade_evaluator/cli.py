"""Typer-based CLI: ``ste ingest transactions --season 2018`` etc."""

from __future__ import annotations

import json
import logging
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING, cast

import duckdb
import typer

if TYPE_CHECKING:
    import pandas as pd

from savage_trade_evaluator.analysis import (
    backtest,
    decline_drift,
    dev_system,
    roster_mechanics,
    trade_cycles,
    trade_summary,
)
from savage_trade_evaluator.config import (
    BACKTESTER_END_SEASON,
    BACKTESTER_START_SEASON,
    CURRENT_SEASON,
    configure_logging,
)
from savage_trade_evaluator.ingest import (
    bref_contracts,
    catalog,
    coaches,
    draft,
    fangraphs_board,
    fangraphs_leaders,
    fangraphs_projections,
    fielding,
    fortification,
    front_office,
    milb_stats,
    mlb_free_agents,
    mlb_pipeline,
    mlbtr,
    prospects,
    retrosheet_gamelogs,
    retrosheet_transactions,
    spotrac,
    spotrac_bonuses,
    standings,
    statcast_extended,
    stats,
    tjstats,
    transactions,
)
from savage_trade_evaluator.modeling import (
    bayesian,
    context_aware,
    features,
    gm_acceptance,
    naive_baseline,
)
from savage_trade_evaluator.modeling import v3 as v3_module
from savage_trade_evaluator.modeling.v2 import backtest as v2_backtest
from savage_trade_evaluator.modeling.v2.outcomes import LAST_OPEN_SEASON
from savage_trade_evaluator.storage import db, outcome_views, schemas, teams, trade_views

app = typer.Typer(no_args_is_help=True, help="Savage Trade Evaluator CLI.")
ingest_app = typer.Typer(no_args_is_help=True, help="Ingestion commands.")
analyze_app = typer.Typer(no_args_is_help=True, help="Read-only analysis helpers.")
backtest_app = typer.Typer(
    no_args_is_help=True, help="Backtest harness — run models over historical trades."
)
v2_app = typer.Typer(
    no_args_is_help=True, help="V2 multilevel-model commands (deprecated — see R-33/34/35)."
)
v3_app = typer.Typer(no_args_is_help=True, help="V3 single-level Bayesian regression (current).")
report_app = typer.Typer(no_args_is_help=True, help="Generate HTML research reports.")
brief_app = typer.Typer(no_args_is_help=True, help="War Room AI brief persistence + export.")
research_app = typer.Typer(
    no_args_is_help=True, help="RAG over the research corpus (vector retrieval + grounded answers)."
)
lab_app = typer.Typer(
    no_args_is_help=True,
    help="Research lab: the only commands daily lab agents may run (docs/lab/CHARTER.md).",
)
app.add_typer(ingest_app, name="ingest")
app.add_typer(analyze_app, name="analyze")
app.add_typer(backtest_app, name="backtest")
app.add_typer(v2_app, name="v2")
app.add_typer(v3_app, name="v3")
app.add_typer(report_app, name="report")
app.add_typer(brief_app, name="brief")
app.add_typer(research_app, name="research")
app.add_typer(lab_app, name="lab")

V2_OUTCOMES: tuple[str, ...] = ("xwoba_delta", "kpct_delta", "war_delta", "dollar_surplus")

logger = logging.getLogger(__name__)


@app.command()
def init() -> None:
    """Initialize the DuckDB schema, teams mapping, and trade-event views."""
    configure_logging()
    with db.connect() as conn:
        schemas.initialize(conn)
        teams.initialize(conn)
        trade_views.create_all(conn)
        outcome_views.create_all(conn)
    typer.echo("schema initialized")


@brief_app.command("ingest")
def brief_ingest(
    team: str = typer.Argument(..., help="Team code, e.g. NYM."),
    file: Path = typer.Option(..., "--file", "-f", help="Path to the brief JSON."),
    model: str | None = typer.Option(None, "--model", help="Model that generated it."),
    source: str = typer.Option("skill", "--source", help="Origin: skill | app | manual."),
) -> None:
    """Persist a generated brief into DuckDB and write the frontend inbox file."""
    configure_logging()
    from savage_trade_evaluator.warroom import briefs

    brief = json.loads(file.read_text())
    out = briefs.save_brief(team, brief, model=model, source=source)
    typer.echo(f"brief ingested for {team.upper()} -> DuckDB war_room_briefs + {out}")


@brief_app.command("export")
def brief_export(
    team: str | None = typer.Option(None, "--team", help="Team code to export."),
    all_teams: bool = typer.Option(False, "--all", help="Export the latest brief for every team."),
) -> None:
    """Re-emit stored brief(s) from DuckDB to the frontend inbox."""
    configure_logging()
    from savage_trade_evaluator.warroom import briefs

    if all_teams:
        count = briefs.export_all()
        typer.echo(f"exported {count} brief(s)")
    elif team:
        ok = briefs.export_brief(team)
        typer.echo("exported" if ok else f"no stored brief for {team.upper()}")
    else:
        raise typer.BadParameter("provide --team CODE or --all")


@app.command(name="catalog")
def catalog_(
    status: str = typer.Option(
        "all",
        help="Filter: 'all', 'ingested', 'available', 'blocked'.",
    ),
    source: str | None = typer.Option(None, help="Filter by source (e.g. 'baseball-savant')."),
    search: str | None = typer.Option(None, help="Substring search across name/notes/columns."),
) -> None:
    """List available stat sources from the catalog.

    Browse what we can pull in. The catalog lives in
    ``src/savage_trade_evaluator/ingest/catalog.py``; this command is a
    convenience for exploring it from the shell.
    """
    if status == "ingested":
        entries = catalog.ingested()
    elif status == "available":
        entries = catalog.available_not_yet_ingested()
    elif status == "blocked":
        entries = catalog.blocked()
    else:
        entries = list(catalog.CATALOG)

    if source:
        entries = [e for e in entries if e.source == source]
    if search:
        needle = search.lower()
        entries = [
            e
            for e in entries
            if needle in (e.name + " " + e.notes + " " + " ".join(e.primary_columns)).lower()
        ]

    if not entries:
        typer.echo("(no matching catalog entries)")
        return
    for e in entries:
        flag = "✅" if e.ingested else ("⛔" if e.blocked else "☐ ")
        era_end = e.era_end if e.era_end else "now"
        typer.echo(
            f"{flag} {e.name:<40} {e.source:<18} {e.granularity:<22} {e.era_start}-{era_end}"
        )
        if e.notes:
            typer.echo(f"    {e.notes}")


@ingest_app.command("milb")
def ingest_milb(
    season: int | None = typer.Option(None, help="Single season to ingest."),
    start: int = typer.Option(2010, help="First season (inclusive)."),
    end: int = typer.Option(CURRENT_SEASON, help="Last season (inclusive)."),
    sport_ids: str = typer.Option(
        "11,12,13,14",
        help="Comma-separated MLB sportIds (11=AAA, 12=AA, 13=Hi-A, 14=Lo-A).",
    ),
) -> None:
    """Pull MiLB hitting + pitching seasonal stats from the MLB Stats API.

    Defaults to all four full-season minor leagues, 2010 → current backtester end.
    """
    configure_logging()
    sports = tuple(int(s) for s in sport_ids.split(",") if s.strip())
    seasons = [season] if season else list(range(start, end + 1))
    total = 0
    for s in seasons:
        total += milb_stats.ingest_season(s, sport_ids=sports)
    typer.echo(f"ingested {total} milb rows across {len(seasons)} season(s)")


@ingest_app.command("transactions")
def ingest_transactions(
    season: int | None = typer.Option(None, help="Single season to ingest."),
    start: int = typer.Option(BACKTESTER_START_SEASON, help="First season (inclusive)."),
    end: int = typer.Option(CURRENT_SEASON, help="Last season (inclusive)."),
) -> None:
    """Pull MLB transactions from the Stats API and store them in DuckDB.

    Use ``--season YYYY`` for one year, or ``--start YYYY --end YYYY`` for a range.
    """
    configure_logging()
    seasons = [season] if season else list(range(start, end + 1))
    total = 0
    for s in seasons:
        total += transactions.ingest_season(s)
    typer.echo(f"ingested {total} transactions across {len(seasons)} season(s)")


@ingest_app.command("bwar")
def ingest_bwar() -> None:
    """Pull bWAR batting + pitching tables (1871-present) from Baseball Reference."""
    configure_logging()
    batting = stats.ingest_bwar_batting()
    pitching = stats.ingest_bwar_pitching()
    typer.echo(f"ingested bWAR: {batting} batting rows + {pitching} pitching rows")


@ingest_app.command("coaches")
def ingest_coaches(
    season: int | None = typer.Option(None, help="Single season to ingest."),
    start: int = typer.Option(2010, help="First season (coaches endpoint coverage starts ~2010)."),
    end: int = typer.Option(CURRENT_SEASON, help="Last season."),
) -> None:
    """Pull team coaching staff (manager + assistants) per team-season from MLB Stats API."""
    configure_logging()
    seasons = [season] if season else list(range(start, end + 1))
    total = 0
    for s in seasons:
        total += coaches.ingest_season(s)
    typer.echo(f"ingested {total} coach rows across {len(seasons)} season(s)")


@ingest_app.command("front-office")
def ingest_front_office(
    season: int | None = typer.Option(None, help="Single season to ingest."),
    start: int = typer.Option(2010, help="First season."),
    end: int = typer.Option(CURRENT_SEASON, help="Last season."),
) -> None:
    """Scrape front-office personnel (GM, POBO, Farm/Scouting Director) from Baseball Reference.

    Rate-limited per BR guidelines; expect ~25 minutes for a full 2010-2024 ingest.
    """
    configure_logging()
    seasons = [season] if season else list(range(start, end + 1))
    total = 0
    for s in seasons:
        total += front_office.ingest_season_all_teams(s)
    typer.echo(f"ingested {total} front-office rows across {len(seasons)} season(s)")


@ingest_app.command("prospects")
def ingest_prospects(
    year: int | None = typer.Option(None, help="Single year to ingest."),
    start: int = typer.Option(2017, help="First year of FanGraphs The Board cache."),
    end: int = typer.Option(2026, help="Last year."),
) -> None:
    """Load FanGraphs The Board FV grades from data/prospect_fv_cache/ CSVs."""
    configure_logging()
    if year is not None:
        n = prospects.ingest_year(year)
        typer.echo(f"ingested {n} prospect FV rows for {year}")
    else:
        n = prospects.ingest_range(start, end)
        typer.echo(f"ingested {n} prospect FV rows across {end - start + 1} year(s)")


@ingest_app.command("fangraphs")
def ingest_fangraphs(
    stats: str = typer.Option("both", help="'bat', 'pit', or 'both'."),
    year: int | None = typer.Option(None, help="Single season to ingest."),
    start: int = typer.Option(2010, help="First season."),
    end: int = typer.Option(2024, help="Last season."),
    from_cache: bool = typer.Option(
        False,
        "--from-cache",
        help="Read cached Firecrawl responses from data/fangraphs_cache/ "
        "instead of fetching via the REST API (no FIRECRAWL_API_KEY needed).",
    ),
) -> None:
    """Load FanGraphs batting/pitching leaderboards.

    Two paths: live REST fetch via the Firecrawl stealth proxy (needs
    FIRECRAWL_API_KEY), or --from-cache to parse responses already saved to
    data/fangraphs_cache/{stats}_{season}.json (fetched via the Firecrawl MCP).
    """
    configure_logging()
    types = ("bat", "pit") if stats == "both" else (stats,)
    if year is not None:
        for s in types:
            n = (
                fangraphs_leaders.ingest_from_cache(s, year)
                if from_cache
                else fangraphs_leaders.ingest_year(s, year)
            )
            typer.echo(f"fangraphs {s} {year}: {n} rows")
    else:
        results = (
            fangraphs_leaders.ingest_range_from_cache(types, start, end)
            if from_cache
            else fangraphs_leaders.ingest_range(types, start, end)
        )
        for k, v in results.items():
            typer.echo(f"fangraphs {k}: {v} rows")


@ingest_app.command("mlb-pipeline")
def ingest_mlb_pipeline(
    no_grades: bool = typer.Option(
        False, "--no-grades", help="Skip per-player scouting-report fetches (faster)."
    ),
) -> None:
    """Fetch MLB Pipeline current top-100 + 20-80 scouting grades (mlb.com, public)."""
    configure_logging()
    n = mlb_pipeline.ingest(with_grades=not no_grades)
    typer.echo(f"mlb-pipeline: {n} prospect rows ingested")


@ingest_app.command("tjstats")
def ingest_tjstats() -> None:
    """Fetch TJStats rankings + scouting grades (live WP JSON API)."""
    configure_logging()
    totals = tjstats.ingest_all()
    for endpoint, n in totals.items():
        typer.echo(f"tjstats/{endpoint}: {n} rows ingested")


@ingest_app.command("game-logs")
def ingest_game_logs(
    year: int | None = typer.Option(None, help="Single year."),
    start: int = typer.Option(1990, help="First year."),
    end: int = typer.Option(BACKTESTER_END_SEASON, help="Last year."),
) -> None:
    """Ingest Retrosheet per-game logs (date, teams, scores, attendance, park, etc.)."""
    configure_logging()
    if year is not None:
        n = retrosheet_gamelogs.ingest_year(year)
        typer.echo(f"ingested {n} games for {year}")
    else:
        n = retrosheet_gamelogs.ingest_range(start=start, end=end)
        typer.echo(f"ingested {n} games across {end - start + 1} seasons")


@ingest_app.command("retrosheet-transactions")
def ingest_retrosheet_transactions(
    end_year: int = typer.Option(2009, help="Last season to ingest (default pre-2010 only)."),
) -> None:
    """Ingest pre-2010 trades from Retrosheet to fill the MLB Stats API gap."""
    configure_logging()
    n = retrosheet_transactions.ingest(end_year=end_year)
    typer.echo(f"ingested {n} retrosheet trade-leg rows through {end_year}")


@ingest_app.command("spotrac")
def ingest_spotrac(
    year: int | None = typer.Option(None, help="Single season."),
    start: int = typer.Option(2011, help="First season (Spotrac coverage)."),
    end: int = typer.Option(CURRENT_SEASON, help="Last season."),
    team: str | None = typer.Option(None, help="Single team bref_code (e.g. LAD)."),
) -> None:
    """Ingest MLB player contracts + team payrolls from Spotrac."""
    configure_logging()
    teams = (team,) if team else None
    if year is not None:
        n = spotrac.ingest_year(year, team_filter=teams)
    else:
        n = spotrac.ingest_range(start=start, end=end)
    typer.echo(f"ingested {n} spotrac contract rows")


@ingest_app.command("spotrac-terms")
def ingest_spotrac_terms(
    year: int = typer.Option(CURRENT_SEASON, help="Reference season of veterans to scrape."),
    min_cap: int = typer.Option(0, help="Skip veterans below this current cap hit."),
) -> None:
    """Scrape per-player contract terms (guaranteed window) for the season's veterans."""
    configure_logging()
    n = spotrac.ingest_contract_terms(year, min_cap_hit=min_cap)
    typer.echo(f"ingested {n} spotrac contract-terms rows")


@ingest_app.command("bref-contracts")
def ingest_bref_contracts(
    conflicts: bool = typer.Option(False, help="Also list players whose Spotrac window conflicts."),
) -> None:
    """Snapshot every club's contracts, options and service time from Baseball Reference.

    Rate-limited to BR's guidelines; about two minutes for 30 clubs. Re-running a day
    reuses the on-disk cache under data/bref_contracts_cache/.
    """
    configure_logging()
    n = bref_contracts.ingest_all()
    typer.echo(f"ingested {n} baseball-reference contract rows")
    if conflicts:
        with db.connect(read_only=True) as conn:
            flagged = bref_contracts.spotrac_conflicts(conn)
        typer.echo(flagged.to_string(index=False) if len(flagged) else "no conflicts")


@ingest_app.command("mlb-free-agents")
def ingest_mlb_free_agents(
    start: int = typer.Option(2010, help="First offseason."),
    end: int = typer.Option(CURRENT_SEASON, help="Last offseason."),
) -> None:
    """Pull MLB's official free-agent lists: who left, where they signed, contract notes."""
    configure_logging()
    n = mlb_free_agents.ingest_range(start, end)
    typer.echo(f"ingested {n} free-agent rows for {start}-{end}")


@ingest_app.command("mlb-fielding")
def ingest_mlb_fielding(
    start: int = typer.Option(2010, help="First season."),
    end: int = typer.Option(CURRENT_SEASON, help="Last season."),
) -> None:
    """Pull games and innings by position per player, club and season."""
    configure_logging()
    n = fielding.ingest_range(start, end)
    typer.echo(f"ingested {n} fielding rows for {start}-{end}")


@ingest_app.command("spotrac-bonuses")
def ingest_spotrac_bonuses(
    kind: str = typer.Option("draft", help="'draft' or 'intl'."),
    start: int = typer.Option(2010, help="First year."),
    end: int = typer.Option(CURRENT_SEASON - 1, help="Last year."),
) -> None:
    """Pull draft or international amateur signing bonuses from Spotrac."""
    configure_logging()
    n = spotrac_bonuses.ingest_range(kind, start, end)
    typer.echo(f"ingested {n} spotrac {kind} bonus rows for {start}-{end}")


@ingest_app.command("fangraphs-board")
def ingest_fangraphs_board(
    start: int = typer.Option(2017, help="First Board year."),
    end: int = typer.Option(CURRENT_SEASON, help="Last Board year."),
) -> None:
    """Load the cached FanGraphs Board (fetch with scripts/fetch-fg-board.sh) and bridge ids."""
    configure_logging()
    n = fangraphs_board.load_cached(start, end)
    typer.echo(f"loaded {n} Board rows for {start}-{end}")


@ingest_app.command("fangraphs-projections")
def ingest_fangraphs_projections() -> None:
    """Snapshot FanGraphs Steamer projections (hitters and pitchers) under today's date."""
    configure_logging()
    n = fangraphs_projections.ingest_all()
    typer.echo(f"ingested {n} projection rows")


@ingest_app.command("team-season-stats")
def ingest_team_season_stats(
    start: int = typer.Option(1990, help="First season."),
    end: int = typer.Option(CURRENT_SEASON, help="Last season."),
) -> None:
    """Ingest per-team per-season hitting/pitching/fielding aggregates."""
    configure_logging()
    n = fortification.ingest_team_season_stats_range(start=start, end=end)
    typer.echo(f"ingested {n} team-season-stat rows")


@ingest_app.command("venues")
def ingest_venues() -> None:
    """Ingest MLB Stats API venues (capacity, dimensions, turf, roof)."""
    configure_logging()
    n = fortification.ingest_mlb_venues()
    typer.echo(f"ingested {n} venue rows")


@ingest_app.command("parks")
def ingest_parks() -> None:
    """Ingest Retrosheet parkcode.txt — historical park metadata."""
    configure_logging()
    n = fortification.ingest_retrosheet_parks()
    typer.echo(f"ingested {n} park rows")


@ingest_app.command("pitch-movement")
def ingest_pitch_movement(
    start: int = typer.Option(2015, help="First year."),
    end: int = typer.Option(CURRENT_SEASON, help="Last year."),
) -> None:
    """Ingest Statcast pitch-movement leaderboard across all pitch types."""
    configure_logging()
    n = fortification.ingest_pitch_movement_range(start=start, end=end)
    typer.echo(f"ingested {n} pitch-movement rows")


@ingest_app.command("rosters")
def ingest_rosters(
    start: int = typer.Option(2010, help="First season."),
    end: int = typer.Option(CURRENT_SEASON, help="Last season."),
) -> None:
    """Ingest team 40-man rosters from MLB Stats API."""
    configure_logging()
    n = fortification.ingest_rosters_range(start=start, end=end)
    typer.echo(f"ingested {n} roster rows")


@ingest_app.command("mlb-people")
def ingest_mlb_people() -> None:
    """Pull MLB Stats API /people for every player in our bWAR table.

    Provides birth country, bat side, pitch hand, height, weight, position,
    MLB debut date. The cleaner replacement for our 'post-1995 non-drafted'
    international-signing proxy.
    """
    configure_logging()
    n = fortification.ingest_people_for_all_bwar_players()
    typer.echo(f"ingested {n} mlb_people rows")


@ingest_app.command("chadwick")
def ingest_chadwick() -> None:
    """Ingest the Chadwick player register (birth dates + ID cross-walks)."""
    configure_logging()
    n = fortification.ingest_chadwick_register()
    typer.echo(f"ingested {n} chadwick register rows")


@ingest_app.command("catcher-framing")
def ingest_catcher_framing(
    year: int | None = typer.Option(None, help="Single year."),
    start: int = typer.Option(2015, help="First year."),
    end: int = typer.Option(CURRENT_SEASON, help="Last year."),
) -> None:
    """Ingest Statcast catcher framing leaderboard from Baseball Savant."""
    configure_logging()
    if year is not None:
        n = fortification.ingest_catcher_framing_range(start=year, end=year)
    else:
        n = fortification.ingest_catcher_framing_range(start=start, end=end)
    typer.echo(f"ingested {n} catcher framing rows")


@ingest_app.command("awards")
def ingest_awards(
    start: int = typer.Option(1990, help="First season."),
    end: int = typer.Option(CURRENT_SEASON, help="Last season."),
) -> None:
    """Ingest MVP/Cy Young/ROY/Gold Glove/Silver Slugger recipients from MLB Stats API."""
    configure_logging()
    n = fortification.ingest_awards_range(start=start, end=end)
    typer.echo(f"ingested {n} award-recipient rows")


@ingest_app.command("statcast-extended")
def ingest_statcast_extended(
    year: int | None = typer.Option(None, help="Single year to ingest."),
    start: int = typer.Option(2015, help="First year (Statcast era begins)."),
    end: int = typer.Option(CURRENT_SEASON, help="Last year."),
) -> None:
    """Ingest batter percentile ranks + pitcher arsenal stats + OAA from Savant."""
    configure_logging()
    if year is not None:
        totals = statcast_extended.ingest_all_for_year(year)
    else:
        totals = statcast_extended.ingest_range(start, end)
    for k, v in totals.items():
        typer.echo(f"  {k}: {v} rows")


@ingest_app.command("statcast-sprint-speed")
def ingest_statcast_sprint_speed(
    year: int | None = typer.Option(None, help="Single year to ingest."),
    start: int = typer.Option(2015, help="First year (Statcast era begins)."),
    end: int = typer.Option(CURRENT_SEASON, help="Last year."),
) -> None:
    """Ingest Statcast sprint-speed leaderboard (Baseball Savant) for 2015-present."""
    configure_logging()
    if year is not None:
        n = statcast_extended.ingest_sprint_speed_year(year)
        typer.echo(f"sprint_speed: {n} rows for {year}")
    else:
        total = 0
        for y in range(start, end + 1):
            total += statcast_extended.ingest_sprint_speed_year(y)
        typer.echo(f"sprint_speed: {total} rows across {end - start + 1} year(s)")


@ingest_app.command("statcast-exit-velo")
def ingest_statcast_exit_velo(
    year: int | None = typer.Option(None, help="Single year to ingest."),
    start: int = typer.Option(2015, help="First year (Statcast era begins)."),
    end: int = typer.Option(CURRENT_SEASON, help="Last year."),
) -> None:
    """Ingest Statcast batter exit-velocity + barrels leaderboard (Baseball Savant)."""
    configure_logging()
    if year is not None:
        n = statcast_extended.ingest_batter_exitvelo_year(year)
        typer.echo(f"batter_exitvelo: {n} rows for {year}")
    else:
        total = 0
        for y in range(start, end + 1):
            total += statcast_extended.ingest_batter_exitvelo_year(y)
        typer.echo(f"batter_exitvelo: {total} rows across {end - start + 1} year(s)")


@ingest_app.command("draft")
def ingest_draft(
    year: int | None = typer.Option(None, help="Single draft year to ingest."),
    start: int = typer.Option(1990, help="First draft year (MLB Stats API coverage)."),
    end: int = typer.Option(CURRENT_SEASON, help="Last draft year."),
) -> None:
    """Ingest MLB Draft picks per year from the MLB Stats API."""
    configure_logging()
    if year is not None:
        n = draft.ingest_year(year)
        typer.echo(f"ingested {n} draft picks for {year}")
    else:
        n = draft.ingest_range(start, end)
        typer.echo(f"ingested {n} draft picks across {end - start + 1} year(s)")


@ingest_app.command("standings")
def ingest_standings(
    season: int | None = typer.Option(None, help="Single season to ingest."),
    start: int = typer.Option(BACKTESTER_START_SEASON, help="First season."),
    end: int = typer.Option(CURRENT_SEASON, help="Last season."),
) -> None:
    """Pull final-standings per season via pybaseball.standings()."""
    configure_logging()
    seasons = [season] if season else list(range(start, end + 1))
    total = 0
    for s in seasons:
        total += standings.ingest_season(s)
    typer.echo(f"ingested {total} standings rows across {len(seasons)} season(s)")


@ingest_app.command("statcast")
def ingest_statcast(
    season: int | None = typer.Option(None, help="Single season to ingest."),
    start: int = typer.Option(2015, help="First season (Statcast era starts 2015)."),
    end: int = typer.Option(BACKTESTER_END_SEASON, help="Last season (inclusive)."),
    skip_percentiles: bool = typer.Option(
        False, help="Skip pitcher percentile ranks (arsenal data)."
    ),
) -> None:
    """Pull Baseball Savant Statcast expected stats + pitcher percentile ranks."""
    configure_logging()
    seasons = [season] if season else list(range(start, end + 1))
    bat_total = 0
    pit_total = 0
    pct_total = 0
    for s in seasons:
        bat_total += stats.ingest_statcast_batting_expected(s)
        pit_total += stats.ingest_statcast_pitching_expected(s)
        if not skip_percentiles:
            pct_total += stats.ingest_statcast_pitcher_percentile_ranks(s)
    typer.echo(
        f"ingested Statcast: {bat_total} bat-expected, "
        f"{pit_total} pit-expected, {pct_total} percentile-ranks "
        f"across {len(seasons)} season(s)"
    )


@analyze_app.command("scope")
def analyze_scope(min_war: float = typer.Option(2.0, help="Minimum prior-season WAR")) -> None:
    """Count of trade events per season for various Q-01 scope cutoffs.

    Helps answer Q-01 (what counts as a 'meaningful' trade for the backtester).
    """
    configure_logging()
    all_trades = trade_summary.trades_per_season()
    war_trades = trade_summary.trades_with_war_player(min_war)
    typer.echo(f"{all_trades.label}: total = {all_trades.total()}")
    typer.echo(f"{war_trades.label}: total = {war_trades.total()}")
    typer.echo()
    typer.echo(f"{'season':>8s}  {'all':>5s}  {'≥' + str(min_war) + ' WAR':>10s}")
    for s in sorted(all_trades.counts_by_season):
        typer.echo(
            f"{s:>8d}  {all_trades.counts_by_season.get(s, 0):>5d}  "
            f"{war_trades.counts_by_season.get(s, 0):>10d}"
        )


@analyze_app.command("dev-fit-jumps")
def analyze_dev_fit_jumps(
    season: int = typer.Option(2018, help="Season of trades to analyze."),
    top: int = typer.Option(10, help="Number of biggest jumps to show."),
) -> None:
    """Pitchers traded in `season` ranked by post-trade K-percentile jump."""
    configure_logging()
    df = trade_summary.biggest_dev_fit_jumps(season=season, top_n=top)
    if df.empty:
        typer.echo("(no matching trades)")
        return
    typer.echo(df.to_string(index=False))


@analyze_app.command("personnel")
def analyze_personnel(trade_event_id: int = typer.Argument(...)) -> None:
    """Show both-sides personnel snapshot for one trade event."""
    configure_logging()
    snapshot = trade_summary.personnel_for_trade(trade_event_id)
    if not snapshot:
        typer.echo(f"no trade event with id {trade_event_id}")
        return
    for side, df in snapshot.items():
        typer.echo(f"--- {side} ---")
        typer.echo(df.to_string(index=False))
        typer.echo()


@app.command(name="features")
def compute_features() -> None:
    """Compute team-season context features for the V2 model.

    Aggregates bWAR by (team, season) into hitting and pitching dev-fit
    proxies plus a prior-year-war column. Persists to ``team_season_features``.
    """
    configure_logging()
    n = features.compute_all()
    typer.echo(f"computed {n} team-season feature rows")


@backtest_app.command("naive")
def backtest_naive(
    start: int = typer.Option(BACKTESTER_START_SEASON, help="First trade season (inclusive)."),
    end: int = typer.Option(BACKTESTER_END_SEASON, help="Last trade season (inclusive)."),
    window: int = typer.Option(3, help="Outcome-window length in years (T+1..T+N)."),
) -> None:
    """Run the naïve WAR-surplus baseline over historical trades.

    Stores per-(trade_event, team) results in ``naive_baseline_results``.
    """
    configure_logging()
    n = backtest.run_naive_baseline(start_season=start, end_season=end, outcome_window_years=window)
    typer.echo(f"naïve baseline: {n} rows written (window={window}y)")


@backtest_app.command("show")
def backtest_show(
    season: int | None = typer.Option(None, help="Filter to one season."),
    top: int = typer.Option(10, help="Top/bottom N to show."),
    side: str = typer.Option("both", help="'top', 'bottom', or 'both'."),
) -> None:
    """Show biggest WAR wins / losses from the latest backtest."""
    configure_logging()
    if side in ("top", "both"):
        typer.echo(f"=== top {top} naïve-baseline WAR-surplus rows ===")
        df = backtest.top_surpluses(season=season, top_n=top)
        if df.empty:
            typer.echo("(no rows — run `ste backtest naive` first)")
            return
        typer.echo(df.to_string(index=False, max_colwidth=60))
        typer.echo()
    if side in ("bottom", "both"):
        typer.echo(f"=== bottom {top} naïve-baseline WAR-surplus rows ===")
        df = backtest.bottom_surpluses(season=season, top_n=top)
        typer.echo(df.to_string(index=False, max_colwidth=60))


@backtest_app.command("dist")
def backtest_dist() -> None:
    """Per-season distribution summary of naïve-baseline surpluses."""
    configure_logging()
    df = backtest.surplus_distribution()
    typer.echo(df.to_string(index=False))


@backtest_app.command("context")
def backtest_context(
    test_start: int = typer.Option(2021, help="First test season (out-of-time split)."),
) -> None:
    """Fit + evaluate the V0 context-aware OLS model.

    Reports test-set MAE vs the predict-zero baseline.
    """
    configure_logging()
    result = context_aware.fit(test_start_season=test_start)
    typer.echo(f"OLS fit on {result.n_train} train rows, {result.n_test} test rows")
    typer.echo(f"intercept: {result.intercept:+.4f}")
    for col, coef in zip(result.feature_columns, result.coefficients, strict=True):
        typer.echo(f"  coef {col:30s}: {coef:+.5f}")
    typer.echo()
    typer.echo(f"train MAE:                   {result.train_mae:.4f}")
    typer.echo(f"test MAE (context-aware):    {result.test_mae:.4f}")
    typer.echo(f"test MAE (predict-zero):     {result.naive_zero_mae_test:.4f}")
    delta = result.naive_zero_mae_test - result.test_mae
    pct = 100.0 * delta / result.naive_zero_mae_test if result.naive_zero_mae_test else 0.0
    typer.echo(f"improvement over predict-0:  {delta:+.4f} WAR  ({pct:+.2f}%)")


@backtest_app.command("bayesian")
def backtest_bayesian(
    test_start: int = typer.Option(2021, help="First test season (out-of-time split)."),
    samples: int = typer.Option(1000, help="MCMC posterior samples per chain."),
    tune: int = typer.Option(1000, help="MCMC tuning steps per chain."),
    chains: int = typer.Option(2, help="MCMC chains."),
) -> None:
    """Fit the multilevel varying-intercepts Bayesian model and score on test set.

    Compares MAE + CRPS against the predict-zero benchmark.
    """
    configure_logging()
    result = bayesian.fit_multilevel(
        test_start_season=test_start,
        n_samples=samples,
        n_tune=tune,
        n_chains=chains,
    )
    typer.echo(
        f"multilevel Bayesian: train n={result.n_train}, test n={result.n_test}, "
        f"teams={result.n_teams}"
    )
    typer.echo(f"posterior sigma (mean):    {result.posterior_sigma_mean:.4f}")
    typer.echo(f"posterior tau_team (mean): {result.posterior_tau_team_mean:.4f}")
    typer.echo()
    typer.echo(f"train MAE:                   {result.train_mae:.4f}")
    typer.echo(f"test MAE (Bayesian):         {result.test_mae:.4f}")
    typer.echo(f"test MAE (predict-zero):     {result.naive_zero_test_mae:.4f}")
    mae_delta = result.naive_zero_test_mae - result.test_mae
    mae_pct = 100.0 * mae_delta / result.naive_zero_test_mae if result.naive_zero_test_mae else 0.0
    typer.echo(f"MAE improvement over zero:   {mae_delta:+.4f} ({mae_pct:+.2f}%)")
    typer.echo()
    typer.echo(f"test CRPS (Bayesian):        {result.test_crps:.4f}")
    typer.echo(f"test CRPS (predict-zero):    {result.test_crps_naive_zero:.4f}")
    crps_delta = result.test_crps_naive_zero - result.test_crps
    crps_pct = (
        100.0 * crps_delta / result.test_crps_naive_zero if result.test_crps_naive_zero else 0.0
    )
    typer.echo(f"CRPS improvement over zero:  {crps_delta:+.4f} ({crps_pct:+.2f}%)")


@backtest_app.command("trade")
def backtest_trade(
    trade_event_id: int = typer.Argument(...),
    window: int = typer.Option(3, help="Outcome window years."),
) -> None:
    """Evaluate one trade live (without writing to DB)."""
    configure_logging()
    result = naive_baseline.evaluate(trade_event_id, outcome_window_years=window)
    if result is None:
        typer.echo(f"no MLB-affiliated legs for trade {trade_event_id}")
        return
    typer.echo(
        f"trade {result.trade_event_id} ({result.trade_season}, "
        f"{result.outcome_window_years}y window):"
    )
    for ledger in result.team_ledgers:
        typer.echo(
            f"  {ledger.team_bref}  recv={ledger.war_received:+6.2f}  "
            f"gave={ledger.war_given_up:+6.2f}  surplus={ledger.surplus:+6.2f}"
        )
        typer.echo(f"    received: {', '.join(ledger.players_received) or '(none)'}")
        typer.echo(f"    gave:     {', '.join(ledger.players_given_up) or '(none)'}")
    win = result.winning_team
    if win:
        typer.echo(f"  winner by WAR: {win}")


@app.command()
def status() -> None:
    """Print a summary of what's in the DuckDB store."""
    configure_logging()
    if not db.DUCKDB_PATH.exists():
        typer.echo(f"no database found at {db.DUCKDB_PATH}. Run: ste init")
        raise typer.Exit(code=1)
    try:
        _status_body()
    except duckdb.Error:
        typer.echo("database exists but schema is not initialized. Run: ste init")
        raise typer.Exit(code=1) from None


def _status_body() -> None:
    with db.connect(read_only=True) as conn:
        count = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()
        if count is None:
            typer.echo("no transactions table")
            return
        seasons = conn.execute(
            "SELECT season, COUNT(*) FROM transactions GROUP BY season ORDER BY season"
        ).fetchall()
        trade_events = conn.execute("SELECT COUNT(*) FROM trade_events").fetchone()
        affiliated = conn.execute("SELECT COUNT(*) FROM trade_events_affiliated").fetchone()
    with db.connect(read_only=True) as conn:
        bwar_bat = conn.execute("SELECT COUNT(*) FROM bwar_batting").fetchone()
        bwar_pit = conn.execute("SELECT COUNT(*) FROM bwar_pitching").fetchone()
        statcast_bat = conn.execute("SELECT COUNT(*) FROM statcast_batting_expected").fetchone()
        statcast_pit = conn.execute("SELECT COUNT(*) FROM statcast_pitching_expected").fetchone()
        statcast_pct = conn.execute(
            "SELECT COUNT(*) FROM statcast_pitcher_percentile_ranks"
        ).fetchone()

    typer.echo(f"total transactions:                {count[0]}")
    typer.echo(f"trade events (all):                {trade_events[0] if trade_events else 0}")
    typer.echo(f"trade events (MLB-only):           {affiliated[0] if affiliated else 0}")
    typer.echo(f"bwar batting rows:                 {bwar_bat[0] if bwar_bat else 0}")
    typer.echo(f"bwar pitching rows:                {bwar_pit[0] if bwar_pit else 0}")
    typer.echo(f"statcast batting expected:         {statcast_bat[0] if statcast_bat else 0}")
    typer.echo(f"statcast pitching expected:        {statcast_pit[0] if statcast_pit else 0}")
    typer.echo(f"statcast pitcher percentile ranks: {statcast_pct[0] if statcast_pct else 0}")
    typer.echo("per-season transactions:")
    for s, n in seasons:
        typer.echo(f"  {s}: {n}")


@app.command()
def check(
    seed: bool = typer.Option(
        False,
        "--seed",
        help="Write current DB actuals as the baseline (run once after a major ingest).",
    ),
) -> None:
    """Validate data quality against a seeded baseline; exit non-zero on failure."""
    configure_logging()
    from savage_trade_evaluator.checks import check_and_report

    raise typer.Exit(check_and_report(seed=seed))


def _v2_validate_outcome(outcome: str) -> None:
    if outcome not in V2_OUTCOMES:
        msg = f"unknown outcome '{outcome}'; choose from {', '.join(V2_OUTCOMES)}"
        raise typer.BadParameter(msg)


@v2_app.command("fit")
def v2_fit(
    outcome: str = typer.Option(..., help=f"One of: {', '.join(V2_OUTCOMES)}."),
    train_end: int = typer.Option(2020, help="Last season included in training."),
    test_end: int = typer.Option(LAST_OPEN_SEASON, help="Last test season."),
    minimum_features_present: int = typer.Option(5, help="Min non-null features per row."),
) -> None:
    """Fit + backtest a single V2 outcome and print the report."""
    configure_logging()
    _v2_validate_outcome(outcome)
    result = v2_backtest.backtest_outcome(
        outcome=outcome,
        train_end_season=train_end,
        test_end_season=test_end,
        minimum_features_present=minimum_features_present,
    )
    v2_backtest.print_backtest_report(result)


@v2_app.command("backtest")
def v2_backtest_all(
    outcome: str = typer.Option("all", help="'all' or a specific outcome name."),
    train_end: int = typer.Option(2020, help="Last season included in training."),
    test_end: int = typer.Option(LAST_OPEN_SEASON, help="Last test season."),
    minimum_features_present: int = typer.Option(5, help="Min non-null features per row."),
) -> None:
    """Run the V2 backtest across one or all outcomes; print summary table."""
    configure_logging()
    if outcome == "all":
        outcomes: tuple[str, ...] = V2_OUTCOMES
    else:
        _v2_validate_outcome(outcome)
        outcomes = (outcome,)

    results = {}
    for o in outcomes:
        typer.echo("")
        typer.echo("#" * 88)
        typer.echo(f"# {o.upper()}")
        typer.echo("#" * 88)
        try:
            result = v2_backtest.backtest_outcome(
                outcome=o,
                train_end_season=train_end,
                test_end_season=test_end,
                minimum_features_present=minimum_features_present,
            )
        except ValueError as e:
            typer.echo(f"  SKIPPED: {e}")
            continue
        v2_backtest.print_backtest_report(result)
        results[o] = result

    typer.echo("")
    typer.echo("=" * 88)
    typer.echo("SUMMARY")
    typer.echo("=" * 88)
    for o, r in results.items():
        ncred = int(r.credible_features["credible"].sum())
        typer.echo(
            f"  {o:<16} train={r.train_n:>4} test={r.test_n:>4}  "
            f"MAE={r.test_mae:.4f}  CRPS={r.test_crps:.4f}  "
            f"cov90={r.coverage_90:.1%}  credible_features={ncred}"
        )


@v2_app.command("predict")
def v2_predict(
    trade_id: int = typer.Option(..., help="trade_event_id to predict for."),
    receiver: str = typer.Option(..., help="Receiver team bref code (e.g. 'HOU')."),
    outcome: str = typer.Option(..., help=f"One of: {', '.join(V2_OUTCOMES)}."),
    train_end: int = typer.Option(LAST_OPEN_SEASON, help="Last season included in the fit."),
    minimum_features_present: int = typer.Option(5, help="Min non-null features per row."),
) -> None:
    """Posterior prediction for one (trade_event_id, receiver) under a fitted V2 model."""
    import numpy as np

    configure_logging()
    _v2_validate_outcome(outcome)
    # Fit on full history through train_end (test set used internally is ignored
    # — we just need the posterior).
    result = v2_backtest.backtest_outcome(
        outcome=outcome,
        train_end_season=train_end,
        test_end_season=train_end,
        minimum_features_present=minimum_features_present,
    )
    fit = result.fit

    combined = v2_backtest.assemble_combined()
    combined = cast("pd.DataFrame", combined[combined[outcome].notna()]).copy()
    cols = list(fit.feature_cols)
    for c in cols:
        combined[c] = combined[c].astype("float64")
        combined[c] = combined[c].fillna(combined[c].mean())
    row = cast(
        "pd.DataFrame",
        combined[
            (combined["trade_event_id"] == trade_id) & (combined["receiver_bref"] == receiver)
        ],
    )
    if row.empty:
        typer.echo(f"no row found for trade_id={trade_id} receiver={receiver} outcome={outcome}")
        raise typer.Exit(code=1)

    r = row.iloc[0]
    x_row = ((row[cols] - fit.feature_means) / fit.feature_stds).to_numpy(dtype=float)[0]
    post = fit.trace.posterior  # type: ignore[attr-defined]
    n = post["alpha0"].shape[0] * post["alpha0"].shape[1]
    alpha0_s = post["alpha0"].values.reshape(n)
    beta_s = post["beta"].values.reshape(n, len(cols))
    alpha_regime_s = post["alpha_regime"].values.reshape(n, len(fit.regimes))
    regime_idx = {rg: i for i, rg in enumerate(fit.regimes)}.get(r["regime_id"], -1)
    team_alpha = alpha_regime_s[:, regime_idx] if regime_idx >= 0 else 0.0
    mu_z = alpha0_s + team_alpha + beta_s @ x_row
    samples = mu_z * fit.y_std + fit.y_mean
    typer.echo(f"trade_id={trade_id}  receiver={receiver}  outcome={outcome}")
    typer.echo(f"  true:            {r[outcome]:+.4f}")
    typer.echo(f"  posterior mean:  {float(samples.mean()):+.4f}")
    typer.echo(
        f"  90% CI:          "
        f"[{float(np.percentile(samples, 5)):+.4f}, "
        f"{float(np.percentile(samples, 95)):+.4f}]"
    )
    typer.echo(f"  regime:          {r['regime_id']}")


@v3_app.command("fit")
def v3_fit(
    outcome: str = typer.Option(..., help=f"One of: {', '.join(V2_OUTCOMES)}."),
    train_end: int = typer.Option(2020, help="Last training season."),
    test_end: int = typer.Option(LAST_OPEN_SEASON, help="Last test season."),
) -> None:
    """Fit + backtest one V3 outcome and print the report."""
    configure_logging()
    _v2_validate_outcome(outcome)
    result = v3_module.backtest_outcome_v3(
        outcome=outcome,
        train_end_season=train_end,
        test_end_season=test_end,
    )
    v3_module.print_backtest_report(result)


@v3_app.command("backtest")
def v3_backtest_all(
    outcome: str = typer.Option("all", help="'all' or a specific outcome name."),
    train_end: int = typer.Option(2020, help="Last training season."),
    test_end: int = typer.Option(LAST_OPEN_SEASON, help="Last test season."),
) -> None:
    """Run V3 backtest across one or all outcomes; print summary table."""
    configure_logging()
    if outcome == "all":
        outcomes: tuple[str, ...] = V2_OUTCOMES
    else:
        _v2_validate_outcome(outcome)
        outcomes = (outcome,)

    results = {}
    for o in outcomes:
        typer.echo("")
        typer.echo("#" * 88)
        typer.echo(f"# {o.upper()}")
        typer.echo("#" * 88)
        try:
            result = v3_module.backtest_outcome_v3(
                outcome=o,
                train_end_season=train_end,
                test_end_season=test_end,
            )
        except ValueError as e:
            typer.echo(f"  SKIPPED: {e}")
            continue
        v3_module.print_backtest_report(result)
        results[o] = result

    typer.echo("")
    typer.echo("=" * 88)
    typer.echo("SUMMARY")
    typer.echo("=" * 88)
    for o, r in results.items():
        ncred = int(r.credible_features["credible"].sum())
        nfeat = len(r.fit.feature_cols)
        typer.echo(
            f"  {o:<16} train={r.train_n:>4} test={r.test_n:>4}  "
            f"feats={nfeat:>2}  MAE={r.test_mae:.4f}  CRPS={r.test_crps:.4f}  "
            f"cov90={r.coverage_90:.1%}  credible={ncred}"
        )


# ── Report commands ──────────────────────────────────────────────────────────


@report_app.command("findings")
def report_findings(
    out: Path = typer.Option(Path("trade-eval-findings.html"), "--out", help="Output HTML path."),
    open_browser: bool = typer.Option(
        True, "--open/--no-open", help="Open in browser after generating."
    ),
) -> None:
    """Generate the research findings HTML report (org quality map + sell-high + methodology)."""
    configure_logging()
    from savage_trade_evaluator.reports import builder

    typer.echo("building findings report…")
    path = builder.build_findings_report(out)
    typer.echo(f"wrote {path}")
    if open_browser:
        webbrowser.open(path.resolve().as_uri())


@report_app.command("backtest")
def report_backtest(
    outcome: str = typer.Option("all", "--outcome", help="'all' or a specific outcome name."),
    out: Path = typer.Option(Path("trade-eval-backtest.html"), "--out", help="Output HTML path."),
    open_browser: bool = typer.Option(
        True, "--open/--no-open", help="Open in browser after generating."
    ),
    train_end: int = typer.Option(2020, "--train-end", help="Last training season."),
    test_end: int = typer.Option(LAST_OPEN_SEASON, "--test-end", help="Last test season."),
) -> None:
    """Fit V3 across outcomes; emit a calibration + feature-credibility report (slow — MCMC)."""
    configure_logging()
    if outcome == "all":
        outcomes: list[str] = list(V2_OUTCOMES)
    else:
        _v2_validate_outcome(outcome)
        outcomes = [outcome]
    from savage_trade_evaluator.reports import builder

    typer.echo(f"building backtest report for {outcomes}…")
    path = builder.build_backtest_report(
        outcomes=outcomes, out_path=out, train_end=train_end, test_end=test_end
    )
    typer.echo(f"wrote {path}")
    if open_browser:
        webbrowser.open(path.resolve().as_uri())


@research_app.command(name="index")
def research_index() -> None:
    """Build the vector index over the research corpus (docs/research + docs)."""
    configure_logging()
    from savage_trade_evaluator.rag import store
    from savage_trade_evaluator.rag.embed import Model2VecEmbedder

    typer.echo("loading embedder…")
    embedder = Model2VecEmbedder()
    typer.echo("chunking + embedding corpus…")
    n = store.build_index(embedder)
    typer.echo(f"indexed {n} chunks → {store.RAG_DB_PATH}")


@research_app.command(name="ask")
def research_ask(
    question: str = typer.Argument(..., help="Natural-language question about the project."),
    k: int = typer.Option(5, "--k", help="Number of passages to retrieve."),
) -> None:
    """Retrieve the most relevant passages and synthesise a grounded, cited answer.

    Retrieval always runs first. If ANTHROPIC_API_KEY is set, Claude synthesises
    a cited answer from the retrieved passages; otherwise the ranked passages are
    printed directly. The model never answers without retrieved context.
    """
    configure_logging()
    from savage_trade_evaluator.rag import answer, store
    from savage_trade_evaluator.rag.embed import Model2VecEmbedder

    embedder = Model2VecEmbedder()
    hits = store.search(embedder, question, k=k)
    result = answer.synthesise(question, hits)
    typer.echo(result.text)
    if result.generated:
        typer.echo("\nsources:")
        for i, h in enumerate(hits, start=1):
            typer.echo(f"  [{i}] {h.source} > {h.heading}  ({h.score:.3f})")


# ── Phase 4: product surface ──────────────────────────────────────────────────


def _validate_bref_codes(conn: duckdb.DuckDBPyConnection, codes: list[str]) -> None:
    """Exit 1 if any code in ``codes`` is not a known Baseball Reference team code.

    Queries the union of standings + team_season_features as the authority.
    Skips validation gracefully when the DB has no rows in either table (fresh init).
    Codes are expected to already be uppercased by the caller.
    """
    known_rows = conn.execute(
        """
        SELECT DISTINCT bref_code FROM standings
        UNION
        SELECT DISTINCT bref_code FROM team_season_features
        """
    ).fetchall()
    if not known_rows:
        return  # DB not yet populated — skip validation
    known = {r[0].upper() for r in known_rows}
    unknown = [c for c in codes if c.upper() not in known]
    if unknown:
        sample = sorted(known)[:20]
        typer.echo(
            f"unknown team code(s): {', '.join(unknown)}\n"
            f"known codes (sample): {', '.join(sample)}{'…' if len(known) > 20 else ''}",
            err=True,
        )
        raise typer.Exit(code=1)


@app.command(name="score-trade")
def score_trade(
    receiver: str = typer.Option(..., "--receiver", "-r", help="Acquiring team bref code."),
    sender: str = typer.Option(..., "--sender", "-s", help="Sending team bref code."),
    players: str = typer.Option(..., "--players", "-p", help="Comma-separated MLBAM player IDs."),
    season: int = typer.Option(2025, "--season", help="Trade season."),
    trade_date: str | None = typer.Option(
        None, "--date", help="Trade date, YYYY-MM-DD. Sets how much of the season is left."
    ),
    contract_end: str | None = typer.Option(
        None, "--contract-end", help="Last contract season per player: ID:YEAR, comma-separated."
    ),
    hypothetical: bool = typer.Option(
        False, "--hypothetical", help="Value an offer the record contradicts, assumptions printed."
    ),
) -> None:
    """Score one side of a trade: captured WAR (structural model) plus V3 context rows.

    Refused, with reasons and exit code 2: an unknown player, the same club twice, a player the
    sender does not hold, or a date when the deal was barred.

    Example:
        ste score-trade --receiver HOU --sender MIN --players 519151 --season 2018 --date 2018-07-27
    """
    from datetime import date

    configure_logging()
    try:
        when = date.fromisoformat(trade_date) if trade_date else None
    except ValueError:
        typer.echo("--date must be YYYY-MM-DD", err=True)
        raise typer.Exit(code=1) from None
    receiver = receiver.upper()
    sender = sender.upper()

    try:
        player_ids = [int(x.strip()) for x in players.split(",") if x.strip()]
    except ValueError:
        typer.echo("--players must be comma-separated integers", err=True)
        raise typer.Exit(code=1) from None

    if not player_ids:
        typer.echo("--players must not be empty", err=True)
        raise typer.Exit(code=1)
    try:
        ends = {
            int(p): int(y) for p, y in (x.split(":") for x in (contract_end or "").split(",") if x)
        }
    except ValueError:
        typer.echo("--contract-end must be ID:YEAR, comma-separated", err=True)
        raise typer.Exit(code=1) from None
    if when is not None and when.year != season:
        typer.echo(f"--date {when} is not in --season {season}", err=True)
        raise typer.Exit(code=1)

    from savage_trade_evaluator.modeling.feature_assembler import assemble_hypothetical
    from savage_trade_evaluator.modeling.scenario_engine import score_hypothetical
    from savage_trade_evaluator.rules.trade_validity import InvalidTradeError

    with db.connect(read_only=True) as conn:
        _validate_bref_codes(conn, [receiver, sender])

        tsf_row = conn.execute(
            "SELECT 1 FROM team_season_features WHERE bref_code = ? AND season = ? LIMIT 1",
            [receiver, season],
        ).fetchone()
        if tsf_row is None:
            typer.echo(
                f"⚠ no org context for {receiver}/{season} — scored as league average",
                err=False,
            )

        name_map: dict[int, str] = dict(
            conn.execute(
                "SELECT mlb_player_id, full_name FROM mlb_people WHERE mlb_player_id IN ("
                + ",".join(["?"] * len(player_ids))
                + ")",
                player_ids,
            ).fetchall()
        )
        gm_rcv = conn.execute(
            """
            SELECT gbp.decision_maker, ga.archetype, gbp.war_buyer_bias,
                   gbp.avg_age_received, gbp.deadline_pct, gbp.trades_per_season
            FROM gm_behavioral_profiles gbp
            LEFT JOIN gm_archetypes ga USING (regime_id)
            WHERE gbp.bref_code = ? AND gbp.regime_end >= 2022
            ORDER BY gbp.regime_end DESC LIMIT 1
            """,
            [receiver],
        ).fetchone()
        gm_snd = conn.execute(
            """
            SELECT gbp.decision_maker, ga.archetype
            FROM gm_behavioral_profiles gbp
            LEFT JOIN gm_archetypes ga USING (regime_id)
            WHERE gbp.bref_code = ? AND gbp.regime_end >= 2022
            ORDER BY gbp.regime_end DESC LIMIT 1
            """,
            [sender],
        ).fetchone()

    typer.echo(f"assembling features for {receiver} ← {sender}…")
    features = assemble_hypothetical(receiver, sender, player_ids, season)

    typer.echo("scoring…")
    try:
        result = score_hypothetical(
            features,
            receiver_bref=receiver,
            sender_bref=sender,
            trade_season=season,
            player_mlb_ids=player_ids,
            trade_date=when,
            contract_ends=ends,
            hypothetical=hypothetical,
        )
    except InvalidTradeError as exc:
        typer.echo("refused: this trade contradicts the record", err=True)
        for reason in exc.reasons:
            typer.echo(f"  - {reason}", err=True)
        raise typer.Exit(code=2) from None

    player_strs = [f"{name_map.get(pid, f'#{pid}')} ({pid})" for pid in player_ids]

    sep = "━" * 72
    typer.echo("")
    typer.echo(sep)
    typer.echo(f"  {receiver} ← {sender}  |  {season}")
    typer.echo(f"  Players: {', '.join(player_strs)}")
    if gm_rcv:
        typer.echo(f"  Receiver GM: {gm_rcv[0]} — {gm_rcv[1] or 'Unknown'}")
    else:
        typer.echo(f"  Receiver GM: no GM profile for {receiver}")
    if gm_snd:
        typer.echo(f"  Sender GM:   {gm_snd[0]} — {gm_snd[1] or 'Unknown'}")
    else:
        typer.echo(f"  Sender GM:   no GM profile for {sender}")
    typer.echo(sep)
    typer.echo("")

    validity = result["validity"]
    conditional = bool(validity["assumptions"])
    if conditional:
        typer.echo(
            "  CONDITIONAL: the record does not confirm this trade. Captured WAR holds only if"
        )
        for a in validity["assumptions"]:
            typer.echo(f"    - {a}")
    for pid, c in validity["control"].items():
        span = " or ".join(str(y) for y in c["ends"])
        typer.echo(f"  Control of {name_map.get(pid, pid)} ends: {span} ({c['basis']})")
    typer.echo("")
    by_end = result["captured_war"].get("by_control_end")

    candidate = ""
    header = f"  {'Outcome':<17}  {'Mean':>8}  {'P5':>9}  {'P95':>9}  {'P(+)':>6}"
    typer.echo(header)
    typer.echo("  " + "─" * 58)

    for key, label in [
        ("captured_war", "Captured WAR [if]" if conditional else "Captured WAR"),
        ("war_delta", "WAR Delta"),
        ("dollar_surplus", "Dollar Surplus"),
        ("surplus_wins", "Surplus Wins"),
        *((end, f"  WAR if ends {end}") for end in by_end or ()),
    ]:
        o = by_end[key] if by_end and key in by_end else result.get(str(key))
        if o is None or "mean" not in o:
            continue
        mean_v, p5_v, p95_v = o["mean"], o["p5"], o["p95"]
        p_pos = o["p_positive"]

        if key == "dollar_surplus":

            def _fmt_d(v: float) -> str:
                return f"${v / 1e6:+.1f}M"

            mean_s, p5_s, p95_s = _fmt_d(mean_v), _fmt_d(p5_v), _fmt_d(p95_v)
        else:
            mean_s = f"{mean_v:+.2f}"
            p5_s = f"{p5_v:+.2f}"
            p95_s = f"{p95_v:+.2f}"

        typer.echo(f"  {label:<17}  {mean_s:>8}  {p5_s:>9}  {p95_s:>9}  {p_pos:>5.0%}")
        if o.get("known_bias"):
            typer.echo(f"    ^ {o['known_bias']}")
        c = o.get("under_control")
        if c and "mean" not in c:
            typer.echo(f"    candidate *: {c['note']}")
        elif c:
            candidate = c["note"]
            low, high = c["p5"], c["p95"]
            typer.echo(
                f"  {'  candidate *':<17}  {c['mean']:>+8.2f}  {low:>+9.2f}  {high:>+9.2f}  "
                f"{c['p_positive']:>5.0%}"
            )

    typer.echo("")
    if candidate:
        typer.echo(f"  * WAR under control, one fit per length of control. {candidate}.")
    typer.echo(
        f"  Captured WAR = WAR for {receiver} until control ends, at most through T+5 "
        "(structural model)."
    )
    withheld = result.get("war_delta", {}).get("withheld")
    if withheld:
        typer.echo(f"  WAR delta, dollar surplus and surplus wins withheld: {withheld}.")
    else:
        typer.echo("  Other rows = V3 context model, not validated out-of-sample.")
    captured_note = result.get("captured_war", {}).get("note")
    if captured_note:
        typer.echo(f"  ⚠ {captured_note}")
    typer.echo("")

    if gm_rcv:
        typer.echo(f"  Receiver GM context ({receiver}):")
        typer.echo(f"    Archetype:          {gm_rcv[1] or 'Unknown'}")
        typer.echo(f"    War-buyer bias:     {gm_rcv[2]:+.2f}")
        typer.echo(f"    Avg age acquired:   {gm_rcv[3]:.1f}")
        typer.echo(f"    Deadline pct:       {gm_rcv[4]:.0%}")
        typer.echo(f"    Trades/season:      {gm_rcv[5]:.1f}")
        typer.echo("")

    # WHY THIS SCORE block — derived from model attribution + coverage.
    wd = result.get("war_delta", {})
    cov = wd.get("coverage") or result.get("data_coverage", {})
    attr = wd.get("attribution", {})

    if cov:
        grade = cov.get("grade", "?")
        n_obs = cov.get("n_observed", "?")
        n_tot = cov.get("n_total", "?")
        typer.echo(
            f"  Data coverage (war_delta): {n_obs}/{n_tot} features observed — grade {grade}"
        )
        if grade in ("C", "D"):
            typer.echo("  ⚠ extrapolating from training means — treat intervals as optimistic")
        typer.echo("")

    if attr:
        typer.echo("  WHY THIS SCORE (war_delta):")
        baseline = attr.get("baseline")
        if baseline is not None:
            typer.echo(f"    Baseline (training mean):        {baseline:+.2f}")
        for contrib in attr.get("top_contributors", []):
            feat_name = contrib["feature"]
            c_val = contrib["contribution"]
            obs_flag = "" if contrib["observed"] else " [imputed]"
            cred_flag = " *" if contrib["credible"] else ""
            typer.echo(f"    {feat_name:<32}  {c_val:+.3f}{obs_flag}{cred_flag}")
        reconstructed = attr.get("reconstructed_mean")
        if reconstructed is not None:
            typer.echo(f"    {'─' * 40}")
            typer.echo(f"    Reconstructed mean:              {reconstructed:+.2f}")
        typer.echo("    (* = 90% CI excludes zero, directional mass ≥ 95%)")
        typer.echo("")

    mv = result.get("model_version", "V3.2")
    if not withheld:
        typer.echo(f"  Model: {mv}  |  Trained through {result['train_end_season']}")
    typer.echo("")


@app.command(name="build-value-matrix")
def build_value_matrix_cmd(
    season: int = typer.Option(2025, "--season", help="Trade season."),
    min_war: float = typer.Option(2.0, "--min-war", help="Minimum prior-season WAR."),
    pool_size: int = typer.Option(100, "--pool-size", help="Max candidates (sorted by WAR desc)."),
) -> None:
    """Score every candidate player against all 29-30 clubs and cache the result.

    Builds the N-player x 30-club value matrix used by ``suggest-cycles``.
    Logs progress every 10 players. Writes to data/trade_value_matrix/.

    Example:
        ste build-value-matrix --season 2025 --pool-size 100
    """
    import time

    configure_logging()

    typer.echo(f"Building value matrix for {season}  (min_war={min_war}, pool_size={pool_size}) …")
    t0 = time.perf_counter()
    df = trade_cycles.build_value_matrix(season=season, min_war=min_war, pool_size=pool_size)
    elapsed = time.perf_counter() - t0

    if df.empty:
        typer.echo("no rows — check DB has bwar data for the prior season")
        raise typer.Exit(code=1)

    path = trade_cycles.save_matrix(df, season=season)
    n_players = df["mlb_id"].nunique()
    n_clubs = df["receiver_bref"].nunique()
    typer.echo(
        f"Done: {len(df)} rows  ({n_players} players x {n_clubs} clubs)  "
        f"in {elapsed / 60:.1f} min  →  {path}"
    )


@app.command(name="suggest-cycles")
def suggest_cycles_cmd(
    season: int = typer.Option(2025, "--season", help="Season of the cached value matrix."),
    max_teams: int = typer.Option(3, "--max-teams", help="Max clubs per cycle (2 or 3)."),
    min_gain: float = typer.Option(0.25, "--min-gain", help="Minimum WAR gain per club."),
    top_n: int = typer.Option(10, "--top-n", help="Cycles to display."),
    weight_acceptance: bool = typer.Option(
        False,
        "--weight-acceptance",
        help="Re-rank by WAR gain * min P(accept) across legs (requires trade_rumors populated).",
    ),
) -> None:
    """Find positive-sum trade loops from the cached value matrix.

    Requires ``ste build-value-matrix --season {season}`` to have run first.
    Ranked by total WAR gained across all clubs. With --weight-acceptance,
    cycles are re-ranked by WAR * min_GM_acceptance so deals no GM would
    accept float to the bottom.

    Example:
        ste suggest-cycles --season 2025 --max-teams 3 --min-gain 0.25 --top-n 10
        ste suggest-cycles --season 2025 --weight-acceptance
    """
    configure_logging()

    try:
        matrix = trade_cycles.load_matrix(season)
    except FileNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    cycles = trade_cycles.find_cycles(matrix, max_len=max_teams, min_gain=min_gain)

    # Build acceptance-probability cache if requested
    accept_cache: dict[str, float] = {}
    if weight_acceptance:
        try:
            gm_acceptance.fit()
            for club in {c for cyc in cycles for c in cyc.clubs}:
                p = gm_acceptance.predict_proba_from_profile(club)
                accept_cache[club] = p if p is not None else 0.5
        except RuntimeError as exc:
            typer.echo(f"  Warning: acceptance model unavailable ({exc}) — ignoring.", err=True)
            weight_acceptance = False

    def _sort_key(cyc: trade_cycles.Cycle) -> float:
        if not weight_acceptance:
            return cyc.total_gain
        min_p = min(accept_cache.get(c, 0.5) for c in cyc.clubs)
        return cyc.total_gain * min_p

    cycles = sorted(cycles, key=_sort_key, reverse=True)

    sep = "━" * 80
    typer.echo("")
    typer.echo(sep)
    rank_label = "WAR x P(accept)" if weight_acceptance else "WAR gain"
    typer.echo(f"  POSITIVE-SUM TRADE CYCLES  |  season {season}  |  ranked by {rank_label}")
    typer.echo(sep)

    if not cycles:
        typer.echo(f"  No cycles found (min_gain={min_gain}, max_teams={max_teams})")
        typer.echo(sep)
        return

    for rank, cyc in enumerate(cycles[:top_n], start=1):
        legs = "  ->  ".join(
            f"{cyc.clubs[i]} sends {cyc.players[i][1]}" for i in range(len(cyc.clubs))
        )
        gains_str = "  ".join(f"{club}:+{gain:.2f}W" for club, gain in sorted(cyc.gains.items()))
        typer.echo(f"\n  {rank}. {legs}")
        if weight_acceptance:
            accept_str = "  ".join(f"{c}:{accept_cache.get(c, 0.5):.0%}" for c in sorted(cyc.clubs))
            weighted = _sort_key(cyc)
            typer.echo(f"     Gains:  {gains_str}  |  Total: +{cyc.total_gain:.2f}W")
            typer.echo(f"     Accept: {accept_str}  |  Weighted: {weighted:.3f}")
        else:
            typer.echo(f"     Gains:  {gains_str}  |  Total: +{cyc.total_gain:.2f}W")

    typer.echo("")
    typer.echo(f"  {len(cycles)} cycles found  |  showing top {min(top_n, len(cycles))}")
    typer.echo(sep)
    typer.echo("")


@analyze_app.command("forty-man")
def analyze_forty_man(
    team: str = typer.Option(..., "--team", "-t", help="Team bref code (e.g. SEA)."),
    season: int = typer.Option(2025, "--season", help="Season for 40-man snapshot."),
) -> None:
    """40-man crunch report: flags roster players at risk by end of season.

    Flags:
      out_of_options  — 3+ option seasons used (2010+ transactions)
      rule5_risk      — draft-year heuristic says exposed + low prior-WAR
      il_burden       — 3+ IL stints on record + low prior-WAR

    Example:
        ste analyze forty-man --team SEA --season 2025
    """
    configure_logging()

    df = roster_mechanics.forty_man_report(team=team, season=season)
    if df.empty:
        typer.echo(f"No 40-man data for {team}/{season}")
        raise typer.Exit(code=1)

    sep = "━" * 80
    typer.echo("")
    typer.echo(sep)
    typer.echo(f"  40-MAN CRUNCH REPORT: {team.upper()}  |  season {season}")
    typer.echo(sep)
    typer.echo(
        f"  {'Flag':<18}  {'Player':<24}  {'Pos':>4}  {'WAR(pr)':>7}  {'Opts':>4}  {'IL':>3}"
    )
    typer.echo("  " + "─" * 68)

    for r in df.to_dict("records"):
        flag_display = r["crunch_flag"].replace("_", " ").upper()
        flag_color = flag_display if r["crunch_flag"] == "ok" else f"⚠ {flag_display}"
        name_trunc = str(r["player_name"])[:23]
        pos = str(r["position"] or "?")[:4]
        typer.echo(
            f"  {flag_color:<18}  {name_trunc:<24}  {pos:>4}  "
            f"{r['surplus_war']:>7.1f}  "
            f"{int(r['options_used']):>4}  "
            f"{int(r['il_stints_career']):>3}"
        )

    n_flagged = int((df["crunch_flag"] != "ok").sum())
    typer.echo("")
    typer.echo(f"  {len(df)} players  |  {n_flagged} flagged")
    typer.echo(sep)
    typer.echo("")


@app.command(name="suggest-trades")
def suggest_trades(
    receiver: str = typer.Option(..., "--receiver", "-r", help="Target acquiring team bref code."),
    season: int = typer.Option(2025, "--season", help="Trade season."),
    min_war: float = typer.Option(1.0, "--min-war", help="Min prior-season bWAR to consider."),
    pool_size: int = typer.Option(50, "--pool-size", help="Max candidates to evaluate."),
    top_n: int = typer.Option(10, "--top-n", help="Number of recommendations to display."),
) -> None:
    """Rank players on other clubs by the WAR they would bring before control ends.

    Uses captured WAR from the structural model. Where the record does not settle a player's
    last season of control, he is ranked on the shortest plausible one. The model has no
    club-fit or cost term, so this is a list of valuable players, not of good deals.

    Example:
        ste suggest-trades --receiver HOU --season 2025 --top-n 10
    """
    configure_logging()

    receiver = receiver.upper()

    from savage_trade_evaluator.modeling import structural
    from savage_trade_evaluator.rules import trade_validity
    from savage_trade_evaluator.storage import affiliate_parent

    when = trade_validity.default_date(season)
    lookup_season = season - 1

    with db.connect(read_only=True) as conn:
        _validate_bref_codes(conn, [receiver])

        candidates_raw = conn.execute(
            """
            SELECT
                COALESCE(b.mlb_id, p.mlb_id)                    AS mlb_id,
                COALESCE(mp.full_name, b.name_common, p.name_common) AS full_name,
                COALESCE(b.team_id, p.team_id)                   AS team_id,
                COALESCE(b.war, 0.0) + COALESCE(p.war, 0.0)     AS total_war
            FROM (
                SELECT mlb_id, name_common, team_id, SUM(war) AS war
                FROM bwar_batting
                WHERE year_id = ? AND mlb_id IS NOT NULL
                GROUP BY mlb_id, name_common, team_id
            ) b
            FULL OUTER JOIN (
                SELECT mlb_id, name_common, team_id, SUM(war) AS war
                FROM bwar_pitching
                WHERE year_id = ? AND mlb_id IS NOT NULL
                GROUP BY mlb_id, name_common, team_id
            ) p ON p.mlb_id = b.mlb_id
            LEFT JOIN mlb_people mp ON mp.mlb_player_id = COALESCE(b.mlb_id, p.mlb_id)
            WHERE COALESCE(b.war, 0.0) + COALESCE(p.war, 0.0) >= ?
              AND COALESCE(b.team_id, p.team_id) != ?
            ORDER BY total_war DESC
            LIMIT ?
            """,
            [lookup_season, lookup_season, min_war, receiver, pool_size],
        ).fetchdf()
        candidates_raw = candidates_raw.drop_duplicates("mlb_id")
        clubs = trade_validity.current_clubs(
            conn,
            {
                int(p): t
                for p, t in zip(candidates_raw["mlb_id"], candidates_raw["team_id"], strict=True)
            },
            when,
        )

    n_before = len(candidates_raw)
    candidates = candidates_raw.assign(team_id=candidates_raw["mlb_id"].map(lambda p: clubs.get(p)))
    candidates = candidates[candidates["team_id"].notna() & (candidates["team_id"] != receiver)]
    n_excluded = n_before - len(candidates)
    if n_excluded:
        typer.echo(f"excluded {n_excluded} candidate(s) with no other club to trade them")

    if candidates.empty:
        typer.echo(
            f"no candidates found for {receiver} (season={lookup_season}, min_war={min_war})"
        )
        raise typer.Exit(code=1)

    typer.echo(f"scoring {len(candidates)} candidates for {receiver} ← * (as of {when})…")

    rows: list[dict] = []
    left_out: list[str] = []
    notes: set[str] = set()
    with db.connect(read_only=True) as conn:
        parent_map = affiliate_parent.learn_parent_map(conn)
        checks = {
            pid: trade_validity.check_trade(
                conn,
                receiver=receiver,
                sender=str(club),
                player_ids=[pid],
                when=when,
                parent_map=parent_map,
            )
            for pid, club in zip(
                candidates["mlb_id"].astype(int), candidates["team_id"], strict=True
            )
        }
    for _, cand in candidates.iterrows():
        pid = int(cast("int", cand["mlb_id"]))
        name = str(cand["full_name"] or f"#{pid}")
        check = checks[pid]
        if check.refusals:
            left_out.append(f"{name}: {'; '.join(check.refusals)}")
            continue
        ends = trade_validity.control_scenarios(check.control)
        try:
            by_end = [structural.score_players([pid], when, control) for _, control in ends]
        except ValueError as exc:
            left_out.append(f"{name}: {exc}")
            continue
        notes |= {str(o["note"]) for o in by_end if o["note"]}
        rows.append(
            {
                "name": name,
                "sender": str(cand["team_id"]),
                "prior_war": float(cast("float", cand["total_war"])),
                "ends": (ends[0][0], ends[-1][0]),
                "short": by_end[0],
                "long": by_end[-1]["mean"],
                "assumed": set(check.assumptions),
                "rental_note": by_end[0].get("known_bias"),
            }
        )

    if left_out:
        typer.echo(f"left out {len(left_out)} candidate(s):")
        for reason in left_out:
            typer.echo(f"  - {reason}")
    if not rows:
        typer.echo("no results: no candidate could be scored")
        raise typer.Exit(code=1)

    rows.sort(key=lambda r: r["short"]["mean"], reverse=True)

    sep = "━" * 88
    typer.echo("")
    typer.echo(sep)
    typer.echo(f"  MOST CAPTURED WAR AVAILABLE TO {receiver}  |  as of {when}")
    typer.echo(sep)
    typer.echo(
        f"  {'#':<3}  {'Player':<24}  {'From':>4}  {'WAR(pr)':>7}  {'Control':>9}  "
        f"{'Mean':>6}  {'P5':>6}  {'P95':>6}  {'If longest':>10}"
    )
    typer.echo("  " + "─" * 84)

    shown = rows[:top_n]
    shared = set.intersection(*(r["assumed"] for r in rows))
    for rank, r in enumerate(shown, start=1):
        first, last = r["ends"]
        control = str(first) if first == last else f"{first}-{last % 100:02d}"
        longest = "" if first == last else f"{r['long']:+.2f}"
        marks = ("?" if r["assumed"] - shared else "") + ("^" if r["rental_note"] else "")
        typer.echo(
            f"  {rank:<3}  {r['name'][:23]:<24}  {r['sender']:>4}  {r['prior_war']:>7.1f}  "
            f"{control:>9}  {r['short']['mean']:>+6.2f}  {r['short']['p5']:>+6.2f}  "
            f"{r['short']['p95']:>+6.2f}  {longest:>10} {marks}".rstrip()
        )

    typer.echo("")
    typer.echo(
        "  Ranked on captured WAR (structural model) with the shortest control the record allows."
    )
    typer.echo(
        "  Salary, asking price and club fit are not in it, so apart from a club's own players"
    )
    typer.echo("  the order is the same for every club.")
    typer.echo(
        "  An extension signed before free agency is not on record, so its player may rank too low."
    )
    for assumption in sorted(shared):
        typer.echo(f"  Assumed for everyone: {assumption}")
    if any(r["assumed"] - shared for r in shown):
        typer.echo("  ? = something about this player is assumed too; see ste score-trade.")
    for note in sorted({r["rental_note"] for r in shown if r["rental_note"]}):
        typer.echo(f"  ^ = {note}")
    for note in sorted(notes):
        typer.echo(f"  ⚠ {note}")
    typer.echo(f"  Scored {len(rows)}/{len(candidates)} candidates  |  min_war={min_war}")
    typer.echo(sep)
    typer.echo("")


@ingest_app.command("mlbtr")
def ingest_mlbtr(
    start: int = typer.Option(1, "--start", help="First sitemap index (1-52)."),
    end: int = typer.Option(mlbtr.N_SITEMAPS, "--end", help="Last sitemap index (inclusive)."),
    reload: bool = typer.Option(False, "--reload", help="Delete existing rows and re-load."),
) -> None:
    """Ingest MLBTR post archive via WordPress XML sitemaps.

    Scrapes up to 52 sitemap XML files (~1000 posts each) from
    mlbtraderumors.com, classifies post type by slug keywords, and loads
    into the ``trade_rumors`` table.

    Example:
        ste ingest mlbtr
        ste ingest mlbtr --start 1 --end 10   # first ~10k posts (test run)
        ste ingest mlbtr --reload              # wipe and re-load all
    """
    configure_logging()
    typer.echo(f"  Fetching sitemaps {start}-{end}  (upsert={not reload}) ...")
    n = mlbtr.ingest(start_sitemap=start, end_sitemap=end, upsert=not reload)
    typer.echo(f"  Done — {n} rows inserted into trade_rumors.")


@analyze_app.command("acceptance")
def analyze_acceptance(
    team: str = typer.Option(..., "--team", "-t", help="Team bref code to score (e.g. HOU)."),
) -> None:
    """Fit GM acceptance model and score one team's current decision maker.

    Trains a logistic regression on MLBTR rumor weak labels, then outputs
    P(accept) for the given team's active GM profile.

    Requires: trade_rumors populated (run 'ste ingest mlbtr' first).

    Example:
        ste analyze acceptance --team HOU
        ste analyze acceptance --team SEA
    """
    configure_logging()

    try:
        model = gm_acceptance.fit()
    except RuntimeError as exc:
        typer.echo(f"  Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    p = gm_acceptance.predict_proba_from_profile(team.upper())

    sep = "━" * 60
    typer.echo("")
    typer.echo(sep)
    typer.echo(f"  GM ACCEPTANCE MODEL  |  team {team.upper()}")
    typer.echo(sep)
    typer.echo(f"  Training: {model.n_pos} accepted / {model.n_neg} rejected rumors")
    typer.echo(f"  Train AUC: {model.train_auc:.3f}")
    typer.echo("")
    if p is None:
        typer.echo(f"  No GM profile found for {team.upper()} — cannot score.")
    else:
        bar_len = 40
        filled = round(p * bar_len)
        bar = "█" * filled + "░" * (bar_len - filled)
        typer.echo(f"  P(accept)  [{bar}]  {p:.1%}")
    typer.echo(sep)
    typer.echo("")


@analyze_app.command("drift")
def analyze_drift(
    season: int = typer.Option(2025, "--season", help="Season to evaluate."),
    min_pitches: int = typer.Option(150, "--min-pitches", help="Min pitches in current season."),
    top_n: int = typer.Option(20, "--top-n", help="Pitchers to display."),
) -> None:
    """Identify pitchers showing early decline signals (velo/movement drift).

    Sources from statcast_pitch_movement (already populated 2015-2026).
    Computes YoY velo and movement deltas per pitch type, z-scored within
    pitch-type cohorts. Ranks by composite drift signal.

    Example:
        ste analyze drift --season 2025
        ste analyze drift --season 2024 --min-pitches 200 --top-n 30
    """
    configure_logging()

    df = decline_drift.flag_drift_pitchers(
        season=season,
        min_pitches=min_pitches,
        top_n=top_n,
    )

    if df.empty:
        typer.echo(f"  No data for season {season} in statcast_pitch_movement.")
        raise typer.Exit(code=1)

    sep = "━" * 90
    typer.echo("")
    typer.echo(sep)
    typer.echo(f"  DECLINE-DRIFT DETECTOR  |  season {season}  |  min_pitches={min_pitches}")
    typer.echo(sep)
    typer.echo(
        f"  {'#':<3}  {'Pitcher':<24}  {'Type':>4}  {'N':>5}  "
        f"{'Velo':>6}  {'VeloYoY':>8}  {'HMvYoY':>8}  {'DriftZ':>7}"
    )
    typer.echo("  " + "-" * 72)

    for rank, (_, r) in enumerate(df.iterrows(), start=1):
        velo_str = f"{r['avg_speed_cur']:>5.1f}" if r["avg_speed_cur"] is not None else "  N/A"
        yoy_str = f"{r['velo_delta_yoy']:>+.2f}" if r["velo_delta_yoy"] is not None else "   N/A"
        hmov_str = f"{r['hmove_delta_yoy']:>+.2f}" if r["hmove_delta_yoy"] is not None else "   N/A"
        drift_z = float(r["drift_z"]) if r["drift_z"] is not None else 0.0  # type: ignore[arg-type]
        name_trunc = str(r["player_name"])[:23]
        typer.echo(
            f"  {rank:<3}  {name_trunc:<24}  {r['pitch_type']:>4}  {int(r['n_pitches']):>5}  "  # type: ignore[arg-type]
            f"{velo_str:>6}  {yoy_str:>8}  {hmov_str:>8}  {drift_z:>+7.2f}"
        )

    typer.echo("")
    typer.echo(f"  {len(df)} flagged  |  drift_z = z-score within pitch-type cohort")
    typer.echo(sep)
    typer.echo("")


@analyze_app.command("dev-system")
def analyze_dev_system(
    team: str | None = typer.Option(
        None, "--team", help="Show fingerprint for this team (bref code, e.g. TBR)."
    ),
    season: int = typer.Option(2025, "--season", help="Season to pull current pitcher stats from."),
    k_rank_max: float = typer.Option(
        40.0, "--k-rank-max", help="Max K% percentile rank for low-K candidates."
    ),
    top_orgs: int = typer.Option(5, "--top-orgs", help="Number of top K-lifting orgs to show."),
    top_pitchers: int = typer.Option(15, "--top-pitchers", help="Low-K candidates to show."),
) -> None:
    """Dev-system fingerprints: which orgs improve pitcher K%, and who should target them.

    Aggregates post-trade K-trajectory deltas from trade_acquired_pitcher_arsenal_features.
    Inverts: find current low-K pitchers whose deficiency matches high-K-lift orgs.

    Examples:
        ste analyze dev-system
        ste analyze dev-system --team TBR
        ste analyze dev-system --season 2025 --k-rank-max 35 --top-orgs 8
    """
    configure_logging()

    sep = "━" * 90

    # --- Org fingerprints ---
    fingerprints = dev_system.org_fingerprints()

    if fingerprints.empty:
        typer.echo(
            "  No org fingerprint data — run ste ingest statcast to populate"
            " trade_acquired_pitcher_arsenal_features."
        )
        raise typer.Exit(code=1)

    typer.echo("")
    typer.echo(sep)
    typer.echo("  DEV-SYSTEM FINGERPRINTS  |  avg K% lift for acquired pitchers by receiving org")
    typer.echo(sep)
    typer.echo(
        f"  {'Org':>5}  {'Trades':>6}  {'AvgKLift':>9}  {'StdK':>7}  {'Z':>6}  {'VolLift':>8}"
    )
    typer.echo("  " + "-" * 52)

    if team:
        team_row = fingerprints[fingerprints["receiver_bref"] == team.upper()]
        if team_row.empty:
            typer.echo(f"  No fingerprint data for team: {team.upper()} (need >= 3 trades in DB)")
        else:
            typer.echo(f"\n  [{team.upper()} fingerprint]")
            for _, r in team_row.iterrows():
                std_str = (
                    f"{float(r['std_k_lift']):>+.2f}"  # type: ignore[arg-type]
                    if r["std_k_lift"] is not None
                    else "  N/A"
                )
                vol_str = (
                    f"{float(r['avg_vol_lift']):>+.3f}"  # type: ignore[arg-type]
                    if r["avg_vol_lift"] is not None
                    else "   N/A"
                )
                typer.echo(
                    f"  {r['receiver_bref']!s:>5}  {int(r['n_trades']):>6}  "  # type: ignore[arg-type]
                    f"{float(r['avg_k_lift']):>+9.2f}  {std_str:>7}  "  # type: ignore[arg-type]
                    f"{float(r['z_k_lift']):>+6.2f}  {vol_str:>8}"  # type: ignore[arg-type]
                )
        typer.echo("")

    typer.echo(f"\n  Top {top_orgs} K-developing orgs:")
    for _, r in fingerprints.head(top_orgs).iterrows():
        std_str = (
            f"{float(r['std_k_lift']):>+.2f}" if r["std_k_lift"] is not None else "  N/A"  # type: ignore[arg-type]
        )
        vol_str = (
            f"{float(r['avg_vol_lift']):>+.3f}" if r["avg_vol_lift"] is not None else "   N/A"  # type: ignore[arg-type]
        )
        typer.echo(
            f"  {r['receiver_bref']!s:>5}  {int(r['n_trades']):>6}  "  # type: ignore[arg-type]
            f"{float(r['avg_k_lift']):>+9.2f}  {std_str:>7}  "  # type: ignore[arg-type]
            f"{float(r['z_k_lift']):>+6.2f}  {vol_str:>8}"  # type: ignore[arg-type]
        )

    typer.echo("\n  Bottom 3 (K-suppressing):")
    for _, r in fingerprints.tail(3).iterrows():
        std_str = (
            f"{float(r['std_k_lift']):>+.2f}" if r["std_k_lift"] is not None else "  N/A"  # type: ignore[arg-type]
        )
        typer.echo(
            f"  {r['receiver_bref']!s:>5}  {int(r['n_trades']):>6}  "  # type: ignore[arg-type]
            f"{float(r['avg_k_lift']):>+9.2f}  {std_str:>7}  "  # type: ignore[arg-type]
            f"{float(r['z_k_lift']):>+6.2f}"  # type: ignore[arg-type]
        )

    # --- Low-K pitcher candidates ---
    typer.echo("")
    typer.echo(sep)
    typer.echo(f"  LOW-K CANDIDATES  |  season {season}  |  K% rank <= {k_rank_max}")
    typer.echo(sep)

    candidates = dev_system.low_k_candidates(season=season, k_pct_rank_max=k_rank_max)

    if candidates.empty:
        typer.echo(f"  No pitcher data for season {season} in statcast_pitcher_percentile_ranks.")
        typer.echo("")
        return

    typer.echo(f"  {'Pitcher':<26}  {'K%Rnk':>6}  {'Whiff':>6}  {'BB%':>5}  {'FBVelo':>7}")
    typer.echo("  " + "-" * 56)

    for _, r in candidates.head(top_pitchers).iterrows():
        whiff = (
            f"{int(r['whiff_percent']):>6}"  # type: ignore[arg-type]
            if r.get("whiff_percent") is not None
            else "   N/A"
        )
        bb = f"{int(r['bb_percent']):>5}" if r.get("bb_percent") is not None else "  N/A"  # type: ignore[arg-type]
        fb = f"{float(r['fb_velocity']):>7.1f}" if r.get("fb_velocity") is not None else "    N/A"  # type: ignore[arg-type]
        typer.echo(
            f"  {str(r['player_name'])[:25]:<26}  {int(r['k_percent']):>6}  "  # type: ignore[arg-type]
            f"{whiff}  {bb}  {fb}"
        )

    typer.echo("")
    typer.echo(f"  {len(candidates)} total low-K pitchers in season {season}")
    typer.echo(sep)
    typer.echo("")


def _registry() -> duckdb.DuckDBPyConnection:
    from savage_trade_evaluator.modeling import registry

    conn = duckdb.connect(str(registry.REGISTRY_PATH))
    registry.initialize(conn)
    return conn


@lab_app.command(name="snapshot")
def lab_snapshot() -> None:
    """Rebuild lab.db from trades.db: open-zone outcomes, nothing sealed."""
    from savage_trade_evaluator import lab

    sid = lab.build_snapshot()
    typer.echo(f"lab.db snapshot {sid} -> {lab.LAB_PATH}")


@lab_app.command(name="brief")
def lab_brief() -> None:
    """Everything a lab agent needs to start: rules, budget, scoreboard, leads, lessons."""
    from datetime import UTC, datetime

    from savage_trade_evaluator import lab
    from savage_trade_evaluator.modeling import registry

    with _registry() as conn:
        typer.echo(f"snapshot: {lab.snapshot_id()} (outcomes through {lab.OPEN_ZONE_LAST})")
        typer.echo("read first: docs/lab/CHARTER.md, docs/EXPERIMENT_PROTOCOL.md")
        year = datetime.now(UTC).year
        typer.echo(f"scored-test budget left in {year}: {registry.budget_left(conn, year)}")
        typer.echo("\nscoreboard:")
        for row in registry.scoreboard(conn):
            typer.echo(f"  {row}")
        typer.echo("\npending proposals (methodologist):")
        for p in registry.pending_proposals(conn):
            typer.echo(f"  lead {p['lead_id']} by {p['author']}: {p['proposal']}")
        typer.echo("\nopen leads, least-tested area first:")
        for lead in registry.next_leads(conn, limit=1000):
            typer.echo(f"  [{lead['lead_id']}] {lead['area']} ({lead['source']}): {lead['idea']}")
        typer.echo("\nclosed leads (dead ends: do not repeat or refile):")
        for lead_id, idea in registry.closed_leads(conn):
            typer.echo(f"  [{lead_id}] {idea[:200]}")
        typer.echo("\nlessons:")
        for qid, verdict, cause, lesson in conn.execute(
            "SELECT question_id, verdict, cause, lesson FROM questions "
            "WHERE verdict IS NOT NULL ORDER BY concluded_at DESC LIMIT 5"
        ).fetchall():
            typer.echo(f"  {qid} {verdict}{f' ({cause})' if cause else ''}: {lesson}")


@lab_app.command(name="query")
def lab_query(sql: str = typer.Argument(..., help="One SELECT against lab.db.")) -> None:
    """Read-only SQL against lab.db; at most 200 rows."""
    from savage_trade_evaluator import lab

    try:
        typer.echo(lab.render(lab.query(sql)))
    except (ValueError, duckdb.Error) as exc:
        typer.echo(f"query failed: {exc}", err=True)
        raise typer.Exit(1) from exc


@lab_app.command(name="lead")
def lab_lead(
    area: str = typer.Argument(..., help="talent_aging, club_context or contracts_prospects"),
    idea: str = typer.Argument(..., help="Mechanism, decision it changes, size, data."),
    source: str = typer.Option("exploration", help="exploration, lesson or rob"),
) -> None:
    """Add a lead to the backlog."""
    from savage_trade_evaluator.modeling import registry

    with _registry() as conn:
        typer.echo(f"lead {registry.add_lead(conn, area, idea, source)}")


@lab_app.command(name="propose")
def lab_propose(
    lead_id: int = typer.Argument(...),
    body: str = typer.Argument(..., help="Hypothesis, direction, expected effect, test design."),
    author: str = typer.Option(..., help="Which specialist."),
) -> None:
    """Ask for a scored test of a lead. The methodologist rules; Rob runs the test."""
    from savage_trade_evaluator.modeling import registry

    with _registry() as conn:
        registry.propose(conn, lead_id, author, body)
    typer.echo(f"proposal on lead {lead_id} filed")


@lab_app.command(name="rule")
def lab_rule(
    lead_id: int = typer.Argument(...),
    verdict: str = typer.Argument(..., help="approve, revise or reject"),
    body: str = typer.Argument(..., help="Reason, and the revision if any."),
    author: str = typer.Option("methodologist"),
) -> None:
    """The methodologist's ruling on a pending proposal."""
    from savage_trade_evaluator.modeling import registry

    with _registry() as conn:
        registry.rule(conn, lead_id, author, verdict, body)
    typer.echo(f"lead {lead_id}: {verdict}")


@lab_app.command(name="note")
def lab_note(
    lead_id: int = typer.Argument(...),
    note: str = typer.Argument(..., help="Shown first in the lead from now on."),
) -> None:
    """Prefix a note to a lead (for the owner; lab agents cannot run this)."""
    from savage_trade_evaluator.modeling import registry

    with _registry() as conn:
        registry.annotate_lead(conn, lead_id, note)
    typer.echo(f"lead {lead_id} annotated")
