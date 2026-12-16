"""Ingest FanGraphs' full prospect Board (The Board), 2017 to now.

``/api/prospects/board/prospects-list?statType=player&draft=YYYYprospect`` returns
every graded prospect for a year (736 in 2018, 1,290 in 2026), against the top 50 a
year held in ``prospect_rankings``. FanGraphs blocks direct requests, so this goes
through Firecrawl's stealth proxy (``FIRECRAWL_API_KEY`` in the environment), as the
leaderboard ingest does. Raw JSON is cached under ``data/fangraphs_cache/board/``.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from savage_trade_evaluator.config import DATA_DIR
from savage_trade_evaluator.ingest.fangraphs_leaders import _firecrawl_scrape
from savage_trade_evaluator.ingest.terms import refuse_scripted_fetch
from savage_trade_evaluator.storage import db

logger = logging.getLogger(__name__)

URL = "https://www.fangraphs.com/api/prospects/board/prospects-list?statType=player&draft={year}prospect"
CACHE_DIR = DATA_DIR / "fangraphs_cache" / "board"


def _unwrap(raw: str) -> list[dict[str, Any]]:
    """The Board's JSON list, whether Firecrawl returned it bare or inside <pre> tags."""
    text = raw.strip()
    if not text.startswith("["):
        start, end = text.find("["), text.rfind("]")
        if start < 0 or end < start:
            raise ValueError("no JSON list in the Board response")
        text = text[start : end + 1]
    rows = json.loads(text)
    if not isinstance(rows, list):
        raise ValueError("Board response is not a list")
    return rows


def fetch_year(year: int, *, refresh: bool = False) -> Path:
    """Fetch one year's Board into the cache and return the cached path.

    Raises:
        RuntimeError: If FIRECRAWL_API_KEY is unset or the year comes back empty.
    """
    path = CACHE_DIR / f"board_{year}.json"
    if path.exists() and not refresh:
        return path
    refuse_scripted_fetch("FanGraphs")
    key = os.environ.get("FIRECRAWL_API_KEY")
    if not key:
        raise RuntimeError("FIRECRAWL_API_KEY not set in environment")
    rows = _unwrap(_firecrawl_scrape(URL.format(year=year), key))
    if not rows:
        raise RuntimeError(f"Board {year} came back empty")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows))
    logger.info("Board %d: %d prospects cached", year, len(rows))
    return path


DDL = """
CREATE TABLE IF NOT EXISTS fangraphs_board (
    season INTEGER NOT NULL,
    fg_player_id VARCHAR NOT NULL,
    minor_master_id VARCHAR,
    mlbam_id INTEGER,
    player_name VARCHAR,
    birth_date DATE,
    org VARCHAR,
    position VARCHAR,
    level VARCHAR,
    age DOUBLE,
    fv INTEGER,
    eta INTEGER,
    risk VARCHAR,
    ovr_rank INTEGER,
    org_rank INTEGER,
    signed_year INTEGER,
    signed_market VARCHAR,
    draft_round INTEGER,
    sign_bonus BIGINT,
    raw_json VARCHAR NOT NULL,
    source VARCHAR NOT NULL,
    ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (season, fg_player_id)
)
"""

# Excel serial dates count from 1899-12-30.
_EXCEL_EPOCH = date(1899, 12, 30)


def _int(v: Any) -> int | None:
    try:
        return int(float(v)) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _float(v: Any) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def parse_board(season: int, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flatten one year's Board; every field is also kept in ``raw_json``."""
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        pid = str(r.get("PlayerId") or r.get("minorMasterId") or "").strip()
        if not pid:
            continue
        serial = _int(r.get("BirthDate"))
        out[pid] = {
            "season": season,
            "fg_player_id": pid,
            "minor_master_id": r.get("minorMasterId") or None,
            "mlbam_id": None,
            "player_name": r.get("playerName"),
            "birth_date": _EXCEL_EPOCH + timedelta(days=serial) if serial else None,
            "org": r.get("Team") or None,
            "position": r.get("Position") or None,
            "level": r.get("llevel") or None,
            "age": _float(r.get("Age")),
            "fv": _int(r.get("FV_Current")),
            "eta": _int(r.get("ETA_Current")),
            "risk": r.get("Variance") or r.get("cRisk") or None,
            "ovr_rank": _int(r.get("Ovr_Rank")),
            "org_rank": _int(r.get("Org_Rank")),
            "signed_year": _int(r.get("Signed_Yr")),
            "signed_market": r.get("Signed_Mkt") or None,
            "draft_round": _int(r.get("Draft_Rnd")),
            "sign_bonus": _int(r.get("Sign_Bonus")),
            "raw_json": json.dumps(r, sort_keys=True),
            "source": "fangraphs-board",
        }
    return list(out.values())


# MLBAM id: Chadwick's FanGraphs id first, then exact name and birth date.
_BRIDGE_SQL = """
UPDATE fangraphs_board b SET mlbam_id = m.mlb_player_id
FROM (
    SELECT b2.season, b2.fg_player_id,
        coalesce(
            (SELECT any_value(c.mlb_player_id) FROM chadwick_register c
             WHERE c.fangraphs_id = b2.fg_player_id AND c.mlb_player_id IS NOT NULL),
            (SELECT CASE WHEN count(*) = 1 THEN any_value(c.mlb_player_id) END
             FROM chadwick_register c
             WHERE c.mlb_player_id IS NOT NULL
               AND lower(c.name_first || ' ' || c.name_last) = lower(b2.player_name)
               AND make_date(c.birth_year, c.birth_month, c.birth_day) = b2.birth_date)
        ) AS mlb_player_id
    FROM fangraphs_board b2
) m
WHERE b.season = m.season AND b.fg_player_id = m.fg_player_id AND m.mlb_player_id IS NOT NULL
"""


def load_cached(start: int = 2017, end: int | None = None) -> int:
    """Load every cached Board year into ``fangraphs_board`` and bridge MLBAM ids.

    Raises:
        FileNotFoundError: If a year in the range has no cached file.
    """
    last = end or date.today().year
    total = 0
    with db.connect() as conn:
        conn.execute(DDL)
        for season in range(start, last + 1):
            path = CACHE_DIR / f"board_{season}.json"
            rows = parse_board(season, json.loads(path.read_text()))
            frame = pd.DataFrame(rows)
            cols = ", ".join(frame.columns)
            conn.register("_staging_board", frame)
            try:
                db.execute_refreshing(
                    conn,
                    f"INSERT INTO fangraphs_board ({cols}) SELECT {cols} FROM _staging_board "
                    "ON CONFLICT (season, fg_player_id) DO NOTHING",
                )
            finally:
                conn.unregister("_staging_board")
            total += len(rows)
        conn.execute(_BRIDGE_SQL)
    return total
