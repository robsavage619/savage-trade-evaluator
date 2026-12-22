"""Ingest MLB transactions (trades, releases, free-agent signings, etc.) from the MLB Stats API.

The MLB Stats API exposes a ``/transactions`` endpoint that returns every recorded
transaction in a date range. We hit it one season at a time for politeness and
straightforward provenance.

See https://statsapi.mlb.com/api/v1/transactions?startDate=YYYY-MM-DD&endDate=YYYY-MM-DD
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

import httpx
import pandas as pd

from savage_trade_evaluator.config import MLB_STATS_API_BASE
from savage_trade_evaluator.storage import db, schemas

if TYPE_CHECKING:
    import duckdb

logger = logging.getLogger(__name__)

SOURCE = "mlb-stats-api"
KEEP_SHARE = 0.90  # a season reply with fewer of its stored legs than this is short, not news
HTTP_TIMEOUT_SECONDS = 30.0


def fetch_season(season: int, client: httpx.Client | None = None) -> list[dict[str, Any]]:
    """Pull every recorded transaction for one MLB regular-season year.

    The MLB transactions feed is sparse outside the season window, but we use
    Jan 1 - Dec 31 to capture offseason FA signings and trades that occur after
    the World Series.

    Args:
        season: 4-digit year (e.g., ``2018``).
        client: Optional pre-constructed ``httpx.Client``. A new one is created
            and closed if not provided.

    Returns:
        Raw transaction dicts as returned by the API. Empty list if none.
    """
    start = date(season, 1, 1).isoformat()
    end = date(season, 12, 31).isoformat()
    params = {"startDate": start, "endDate": end}

    owns_client = client is None
    client = client or httpx.Client(timeout=HTTP_TIMEOUT_SECONDS)
    try:
        response = client.get(f"{MLB_STATS_API_BASE}/transactions", params=params)
        response.raise_for_status()
        payload = response.json()
    finally:
        if owns_client:
            client.close()

    transactions: list[dict[str, Any]] = payload.get("transactions", [])
    logger.info("fetched %d transactions for season %d", len(transactions), season)
    return transactions


def _parse_iso_date(raw: str | None) -> date | None:
    """Parse an ISO date string, tolerating ``None`` and partial values.

    The MLB API sometimes returns ``"2018-07-27T00:00:00Z"`` or just
    ``"2018-07-27"``. We accept either.
    """
    if not raw:
        return None
    iso_part = raw.split("T", 1)[0]
    try:
        return date.fromisoformat(iso_part)
    except ValueError:
        logger.warning("could not parse date %r", raw)
        return None


def _normalize(raw: dict[str, Any], season: int, leg_index: int) -> dict[str, Any]:
    """Flatten one nested API record into a row matching the ``transactions`` table.

    Args:
        raw: One transaction object from the MLB Stats API.
        season: 4-digit year the ingestion run is targeting.
        leg_index: 0-based ordinal among rows sharing the same ``transaction_id``.
            For multi-player trades (e.g., 3-team or A-for-B-and-C deals), the
            API emits one row per player movement; ``leg_index`` distinguishes
            them within the trade event.
    """
    from_team = raw.get("fromTeam") or {}
    to_team = raw.get("toTeam") or {}
    person = raw.get("person") or {}

    return {
        "transaction_id": raw["id"],
        "leg_index": leg_index,
        "date": _parse_iso_date(raw.get("date")),
        "effective_date": _parse_iso_date(raw.get("effectiveDate")),
        "resolution_date": _parse_iso_date(raw.get("resolutionDate")),
        "type_code": raw.get("typeCode") or "",
        "type_desc": raw.get("typeDesc"),
        "description": raw.get("description"),
        "from_team_id": from_team.get("id"),
        "from_team_name": from_team.get("name"),
        "to_team_id": to_team.get("id"),
        "to_team_name": to_team.get("name"),
        "player_id": person.get("id"),
        "player_name": person.get("fullName"),
        "season": season,
        "source": SOURCE,
    }


def _normalize_all(raw_rows: list[dict[str, Any]], season: int) -> list[dict[str, Any]]:
    """Normalize a season's worth of raw rows, assigning leg indices per trade event.

    Args:
        raw_rows: Raw transaction objects in the order returned by the API.
        season: 4-digit year.

    Returns:
        Normalized rows ready for ``upsert``.
    """
    counters: dict[int, int] = defaultdict(int)
    normalized: list[dict[str, Any]] = []
    for raw in raw_rows:
        tid = raw["id"]
        normalized.append(_normalize(raw, season, leg_index=counters[tid]))
        counters[tid] += 1
    return normalized


_ID = ("transaction_id", "leg_index")
_CONTENT = (
    "date",
    "effective_date",
    "resolution_date",
    "type_code",
    "type_desc",
    "description",
    "from_team_id",
    "from_team_name",
    "to_team_id",
    "to_team_name",
    "player_id",
    "player_name",
)
_COLUMNS = (*_ID, *_CONTENT, "season", "source")


def _content(row: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(row[c] for c in _CONTENT)


def _pair(
    held: list[dict[str, Any]], got: list[dict[str, Any]], season: int
) -> tuple[list[tuple[dict[str, Any], dict[str, Any]]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Match one event's stored legs to the reply's: (changed pairs, stored only, reply only).

    The feed returns an event's legs in no fixed order, so position proves nothing. Identical legs
    pair first, then the same player, then what is left in order. An id can span New Year, and a
    season's reply says nothing about the other season's legs, so those never change or go.
    """
    held, got = list(held), list(got)
    changed: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for new in list(got):
        old = next((h for h in held if _content(h) == _content(new)), None)
        if old is not None:
            held.remove(old)
            got.remove(new)
    held = [h for h in held if h["season"] == season]
    for new in list(got):
        old = next(
            (h for h in held if new["player_id"] and h["player_id"] == new["player_id"]), None
        )
        if old is not None:
            changed.append((old, new))
            held.remove(old)
            got.remove(new)
    n = min(len(held), len(got))
    changed.extend(zip(held[:n], got[:n], strict=True))
    return changed, held[n:], got[n:]


def upsert(
    conn: duckdb.DuckDBPyConnection,
    rows: list[dict[str, Any]],
    *,
    seen_at: datetime | None = None,
) -> dict[str, int]:
    """Make ``transactions`` match one whole season's reply, keeping every earlier wording.

    A changed or dropped leg is copied to ``transaction_history`` before it is touched, so the
    trade ledger can still say what the feed said before.

    Args:
        conn: Open DuckDB connection (schema already initialized).
        rows: Every normalized row of one season's reply, from ``_normalize_all``.
        seen_at: When the reply was read. Defaults to now.

    Returns:
        Legs ``added``, ``corrected`` and ``withdrawn``.

    Raises:
        ValueError: If the rows are not from one season.
        RuntimeError: If the reply holds under 90 percent of the season's stored legs. That is a
            short reply, not a mass withdrawal, and nothing is written.
    """
    done = {"added": 0, "corrected": 0, "withdrawn": 0}
    if not rows:
        return done
    if len({r["season"] for r in rows}) != 1:
        raise ValueError("upsert takes one season's whole reply at a time")
    season = rows[0]["season"]
    now = seen_at or datetime.now()
    cur = conn.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM transactions WHERE source = ? AND (season = ? "
        "OR transaction_id IN (SELECT unnest(?::BIGINT[]))) ORDER BY transaction_id, leg_index",
        [SOURCE, season, sorted({r["transaction_id"] for r in rows})],
    )
    stored: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for tup in cur.fetchall():
        row: dict[str, Any] = dict(zip(_COLUMNS, tup, strict=True))
        stored[row["transaction_id"]].append(row)
    before = sum(h["season"] == season for legs in stored.values() for h in legs)
    if len(rows) < KEEP_SHARE * before:
        raise RuntimeError(f"season {season}: reply of {len(rows)} legs over {before} stored, kept")
    reply: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        reply[r["transaction_id"]].append(r)

    corrected: list[tuple[dict[str, Any], dict[str, Any]]] = []
    withdrawn: list[dict[str, Any]] = []
    added: list[dict[str, Any]] = []
    for tid in stored.keys() | reply.keys():
        held = stored.get(tid, [])
        changed, gone, new = _pair(held, reply.get(tid, []), season)
        corrected += changed
        withdrawn += gone
        used = (
            conn.execute(
                "SELECT max(leg_index) FROM transaction_history WHERE transaction_id = ?", [tid]
            ).fetchone()
            if new and held
            else None
        )
        top = max([h["leg_index"] for h in held] + [(used and used[0]) or -1], default=-1)
        added += [{**r, "leg_index": top + 1 + i} for i, r in enumerate(new)]

    conn.execute("BEGIN")
    try:
        for old in [o for o, _ in corrected] + withdrawn:
            conn.execute(
                f"INSERT INTO transaction_history ({', '.join(_COLUMNS)}, ingested_at, "
                f"superseded_at) SELECT {', '.join(_COLUMNS)}, ingested_at, ? FROM transactions "
                "WHERE transaction_id = ? AND leg_index = ?",
                [now, old["transaction_id"], old["leg_index"]],
            )
        for old, new in corrected:
            conn.execute(
                f"UPDATE transactions SET {', '.join(f'{c} = ?' for c in _CONTENT)}, "
                "ingested_at = ? WHERE transaction_id = ? AND leg_index = ?",
                [*_content(new), now, old["transaction_id"], old["leg_index"]],
            )
        for old in withdrawn:
            conn.execute(
                "DELETE FROM transactions WHERE transaction_id = ? AND leg_index = ?",
                [old["transaction_id"], old["leg_index"]],
            )
        if added:
            df = pd.DataFrame([{**r, "ingested_at": now} for r in added])
            names = ", ".join((*_COLUMNS, "ingested_at"))
            conn.register("_staging_transactions", df)
            conn.execute(
                f"INSERT INTO transactions ({names}) SELECT {names} FROM _staging_transactions"
            )
            conn.unregister("_staging_transactions")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"added": len(added), "corrected": len(corrected), "withdrawn": len(withdrawn)}


def ingest_season(season: int) -> int:
    """End-to-end: fetch one season's transactions and write them to DuckDB.

    Args:
        season: 4-digit year.

    Returns:
        Number of transaction rows written (new + already-present treated alike).
    """
    raw = fetch_season(season)
    rows = _normalize_all(raw, season)
    with db.connect() as conn:
        schemas.initialize(conn)
        done = upsert(conn, rows)
    logger.info("ingested season %d → %d transactions (%s)", season, len(rows), done)
    return len(rows)
