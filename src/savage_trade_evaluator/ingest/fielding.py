"""Ingest games and innings by position per player-season-club, 2010 to now.

``/api/v1/stats?stats=season&group=fielding`` returns every MLB player-position-club
row for a season in one request (about 2,600 a season). A player who changed clubs
gets one row per club. Innings arrive as "16.2" (16 and 2/3) and are stored as outs.

This is the playing-time-by-position record the displacement lead (lead 4) needs in
place of a career primary position. The table is created here, as mlb_free_agents is.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pandas as pd

from savage_trade_evaluator.ingest.fetch import get_json, make_client
from savage_trade_evaluator.storage import db

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

SOURCE = "mlb-stats-api"
URL = (
    "https://statsapi.mlb.com/api/v1/stats?stats=season&group=fielding&season={season}"
    "&sportId=1&playerPool=ALL&limit=10000"
)
FIRST_SEASON = 2010
REQUEST_PAUSE_SECONDS = 0.5

DDL = """
CREATE TABLE IF NOT EXISTS mlb_fielding_positions (
    season INTEGER NOT NULL,
    mlb_player_id INTEGER NOT NULL,
    team_id INTEGER NOT NULL,
    position VARCHAR NOT NULL,
    games INTEGER,
    games_started INTEGER,
    outs INTEGER,
    chances INTEGER,
    errors INTEGER,
    source VARCHAR NOT NULL,
    ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (season, mlb_player_id, team_id, position)
)
"""


def innings_to_outs(innings: str | None) -> int | None:
    """Convert MLB's "123.2" innings notation to outs (123 * 3 + 2)."""
    if not innings:
        return None
    whole, _, frac = innings.partition(".")
    return int(whole) * 3 + int(frac or 0)


def parse_fielding(season: int, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten one season's fielding splits into rows; rows without a club are skipped."""
    rows: dict[tuple[int, int, str], dict[str, Any]] = {}
    for stats in payload.get("stats", []):
        for split in stats.get("splits", []):
            player, team = split.get("player") or {}, split.get("team") or {}
            pos = (split.get("position") or {}).get("abbreviation")
            if not player.get("id") or not team.get("id") or not pos:
                continue
            s = split.get("stat") or {}
            key = (int(player["id"]), int(team["id"]), pos)
            rows[key] = {
                "season": season,
                "mlb_player_id": key[0],
                "team_id": key[1],
                "position": pos,
                "games": s.get("games"),
                "games_started": s.get("gamesStarted"),
                "outs": innings_to_outs(s.get("innings")),
                "chances": s.get("chances"),
                "errors": s.get("errors"),
                "source": SOURCE,
            }
    return list(rows.values())


def ingest_season(client: httpx.Client, season: int) -> int:
    """Fetch and store one season. Returns rows written.

    Raises:
        RuntimeError: If the season comes back empty or short of its stated total.
    """
    payload = get_json(client, URL.format(season=season))
    rows = parse_fielding(season, payload)
    total = sum(s.get("totalSplits", 0) for s in payload.get("stats", []))
    if not rows or (total and len(rows) < 0.95 * total):
        raise RuntimeError(f"fielding {season}: {len(rows)} rows against {total} stated")
    frame = pd.DataFrame(rows)
    cols = ", ".join(frame.columns)
    with db.connect() as conn:
        conn.execute(DDL)
        conn.register("_staging_fld", frame)
        try:
            db.execute_refreshing(
                conn,
                f"INSERT INTO mlb_fielding_positions ({cols}) SELECT {cols} FROM _staging_fld "
                "ON CONFLICT (season, mlb_player_id, team_id, position) DO NOTHING",
            )
        finally:
            conn.unregister("_staging_fld")
    return len(rows)


def ingest_range(start: int = FIRST_SEASON, end: int | None = None) -> int:
    """Ingest each season in turn; stops on the first failure so nothing is quietly skipped."""
    last = end or datetime.now(UTC).year
    total = 0
    with make_client() as client:
        for season in range(start, last + 1):
            n = ingest_season(client, season)
            logger.info("fielding %d: %d rows", season, n)
            total += n
            time.sleep(REQUEST_PAUSE_SECONDS)
    return total
