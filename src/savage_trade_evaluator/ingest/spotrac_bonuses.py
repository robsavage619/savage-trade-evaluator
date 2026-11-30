"""Ingest draft and international amateur signing bonuses from Spotrac.

- Draft:          ``/mlb/draft/_/year/YYYY``: round, pick, club, player, signed and slot
                  bonus. Fills draft-bonus history before 2017, where the Stats API's
                  draft endpoint returns no bonus.
- International:  ``/mlb/international/amateur-signings/_/year/YYYY``: player, club,
                  position, country, bonus.

Coverage (probed 2026-11-29): draft pages carry tables from 2012; 2010 and 2011 parse
to nothing. International pages start in 2012; the 2011 URL serves 2012's list
unchanged, so it must not be ingested.

Rows keep Spotrac's player id; ``spotrac_player_contracts`` maps it to an MLBAM id for
players who reached the majors, and draft rows also match ``draft_picks`` on year and
overall pick. Spotrac blocks the sandbox: run from a normal terminal. Tables are created
here, as mlb_free_agents is.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx
import pandas as pd

from savage_trade_evaluator.ingest.spotrac import BROWSER_HEADERS, RATE_LIMIT_SECONDS
from savage_trade_evaluator.storage import db

logger = logging.getLogger(__name__)

SOURCE = "spotrac"
DRAFT_URL = "https://www.spotrac.com/mlb/draft/_/year/{year}"
INTL_URL = "https://www.spotrac.com/mlb/international/amateur-signings/_/year/{year}"

DDL = """
CREATE TABLE IF NOT EXISTS spotrac_draft_bonuses (
    draft_year INTEGER NOT NULL,
    pick_number INTEGER NOT NULL,
    pick_round VARCHAR,
    team VARCHAR,
    player_name VARCHAR,
    spotrac_id INTEGER,
    signed_bonus BIGINT,
    slot_bonus BIGINT,
    source VARCHAR NOT NULL,
    ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (draft_year, pick_number)
);
CREATE TABLE IF NOT EXISTS spotrac_intl_bonuses (
    signing_year INTEGER NOT NULL,
    player_name VARCHAR NOT NULL,
    spotrac_id INTEGER,
    team VARCHAR,
    position VARCHAR,
    country VARCHAR,
    bonus BIGINT,
    source VARCHAR NOT NULL,
    ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (signing_year, player_name, team)
);
"""

_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_TAG = re.compile(r"<[^>]+>")
_PLAYER_ID = re.compile(r"/mlb/player/_/id/(\d+)/")
_NAME = re.compile(r"<a[^>]*/mlb/player/[^>]*>(.*?)</a>", re.S)


def _text(html: str) -> str:
    return " ".join(_TAG.sub(" ", html).split())


def _money(s: str) -> int | None:
    digits = re.sub(r"[^\d]", "", s)
    return int(digits) if digits else None


def _bodies(html: str) -> list[str]:
    return re.findall(r"<tbody[^>]*>(.*?)</tbody>", html, re.S)


def parse_draft(year: int, html: str) -> list[dict[str, Any]]:
    """Rows from a draft page: one per pick with a numeric overall pick."""
    rows: dict[int, dict[str, Any]] = {}
    for body in _bodies(html):
        for tr in _ROW.findall(body):
            cells = _CELL.findall(tr)
            if len(cells) < 11:
                continue
            text = [_text(c) for c in cells]
            if not text[1].isdigit():
                continue
            pid = _PLAYER_ID.search(tr)
            rows[int(text[1])] = {
                "draft_year": year,
                "pick_number": int(text[1]),
                "pick_round": text[0],
                "team": text[2],
                "player_name": text[3],
                "spotrac_id": int(pid.group(1)) if pid else None,
                "signed_bonus": _money(text[8]),
                "slot_bonus": _money(text[9]),
                "source": SOURCE,
            }
    return list(rows.values())


def parse_intl(year: int, html: str) -> list[dict[str, Any]]:
    """Rows from an international signings page: name, club, position, country, bonus."""
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for body in _bodies(html):
        for tr in _ROW.findall(body):
            cells = _CELL.findall(tr)
            if len(cells) < 3:
                continue
            name_m = _NAME.search(cells[0])
            name = _text(name_m.group(1)) if name_m else ""
            if not name:
                continue
            rest = _text(cells[0])[len(name) :].strip()
            team, _, pos = (part.strip() for part in rest.partition("·"))
            pid = _PLAYER_ID.search(cells[0])
            rows[(name, team)] = {
                "signing_year": year,
                "player_name": name,
                "spotrac_id": int(pid.group(1)) if pid else None,
                "team": team or None,
                "position": pos or None,
                "country": _text(cells[1]) or None,
                "bonus": _money(_text(cells[2])),
                "source": SOURCE,
            }
    return list(rows.values())


def _store(table: str, keys: str, rows: list[dict[str, Any]]) -> None:
    frame = pd.DataFrame(rows)
    cols = ", ".join(frame.columns)
    with db.connect() as conn:
        conn.execute(DDL)
        conn.register("_staging_bonus", frame)
        try:
            db.execute_refreshing(
                conn,
                f"INSERT INTO {table} ({cols}) SELECT {cols} FROM _staging_bonus "
                f"ON CONFLICT ({keys}) DO NOTHING",
            )
        finally:
            conn.unregister("_staging_bonus")


def ingest_range(kind: str, start: int, end: int) -> int:
    """Fetch and store each year of ``kind`` ('draft' or 'intl'); stops on the first failure.

    Raises:
        RuntimeError: When a year's page parses to no rows, so a layout change or a
            block is never reported as an empty year.
    """
    url, parse, table, keys = {
        "draft": (DRAFT_URL, parse_draft, "spotrac_draft_bonuses", "draft_year, pick_number"),
        "intl": (
            INTL_URL,
            parse_intl,
            "spotrac_intl_bonuses",
            "signing_year, player_name, team",
        ),
    }[kind]
    total = 0
    with httpx.Client(headers=BROWSER_HEADERS, follow_redirects=True, timeout=60) as client:
        for year in range(start, end + 1):
            resp = client.get(url.format(year=year))
            resp.raise_for_status()
            rows = parse(year, resp.text)
            if not rows:
                raise RuntimeError(f"spotrac {kind} {year}: page parsed to no rows")
            _store(table, keys, rows)
            logger.info("spotrac %s %d: %d rows", kind, year, len(rows))
            total += len(rows)
            time.sleep(RATE_LIMIT_SECONDS)
    return total
