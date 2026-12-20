"""The research lab's own database: what daily agents may see, and nothing else.

``build_snapshot`` copies an allowlist of tables from ``trades.db`` into ``lab.db``.
Every season-keyed table stops at ``OPEN_ZONE_LAST`` (the charter's open zone; Rob,
2026-11-29), outcomes and exposures alike, because later exposures act as outcome
proxies: whether a traded player stayed and got paid stands in for captured WAR.
Reference tables are clipped to what was knowable at the end of that season, and
every other table is simply absent. The seal is enforced by what is in the file, not
by what an agent is told.

Agents read ``lab.db`` through ``query`` (SELECT only, capped rows) and write only
to the registry, through ``ste lab`` commands. Scored runs stay with Rob.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import duckdb

from savage_trade_evaluator.config import DATA_DIR, DUCKDB_PATH
from savage_trade_evaluator.modeling.bench import SEALED_FROM

if TYPE_CHECKING:
    from pathlib import Path

    import pandas as pd

LAB_PATH = DATA_DIR / "duckdb" / "lab.db"
OPEN_ZONE_LAST = 2013
QUERY_ROW_CAP = 200

# (source, season column), all cut at OPEN_ZONE_LAST. bwar_player_seasons is a view
# in trades.db; it lands here as a table.
SEASON_TABLES = {
    "bwar_player_seasons": "year_id",
    "standings": "season",
    "fangraphs_batting_leaders": "season",
    "fangraphs_pitching_leaders": "season",
    "milb_player_seasons": "season",
    "transactions": "season",
    "trade_player_unified": "trade_season",
    "spotrac_player_contracts": "season",
    "spotrac_team_payroll": "season",
    "mlb_free_agents": "season",
    "draft_picks": "draft_year",
    "prospect_rankings": "rank_year",
    "team_rosters": "season",
    "front_office": "season",
    "coaches": "season",
    "mlb_fielding_positions": "season",
    "spotrac_draft_bonuses": "draft_year",
    "spotrac_intl_bonuses": "signing_year",
}
# Not here: fangraphs_board starts in 2017, so the open zone would leave it empty.
# Reference tables, clipped to what was knowable at the end of OPEN_ZONE_LAST: a
# career still running then reads as running through it, a later debut is unknown,
# and current status is dropped. {y} is OPEN_ZONE_LAST.
STATIC_TABLES = {
    "teams": "SELECT * FROM src.teams",
    "chadwick_register": (
        "SELECT * REPLACE ("
        "least(pro_played_last, {y}) AS pro_played_last, "
        "least(mlb_played_last, {y}) AS mlb_played_last, "
        "CASE WHEN mlb_played_first <= {y} THEN mlb_played_first END AS mlb_played_first, "
        "CASE WHEN death_year <= {y} THEN death_year END AS death_year"
        ") FROM src.chadwick_register"
    ),
    "mlb_people": (
        "SELECT * EXCLUDE (active) REPLACE ("
        "CASE WHEN mlb_debut_date <= DATE '{y}-12-31' THEN mlb_debut_date END "
        "AS mlb_debut_date, "
        "least(last_played_date, DATE '{y}-12-31') AS last_played_date"
        ") FROM src.mlb_people"
    ),
}


def build_snapshot(src: Path = DUCKDB_PATH, dst: Path = LAB_PATH) -> str:
    """Rebuild ``dst`` from ``src`` and return the snapshot id written inside it.

    The file is built beside ``dst`` and swapped in, so a reader never sees half of it.
    """
    snapshot_id = datetime.now(UTC).strftime("%Y%m%dT%H%MZ")
    tmp = dst.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    with duckdb.connect(str(tmp)) as conn:
        conn.execute(f"ATTACH '{src}' AS src (READ_ONLY)")
        for table, col in SEASON_TABLES.items():
            conn.execute(
                f"CREATE TABLE {table} AS SELECT * FROM src.{table} WHERE {col} <= ?",
                [OPEN_ZONE_LAST],
            )
        for table, select in STATIC_TABLES.items():
            conn.execute(f"CREATE TABLE {table} AS {select.format(y=OPEN_ZONE_LAST)}")
        conn.execute(
            "CREATE TABLE snapshot_meta AS SELECT ? AS snapshot_id, ? AS open_zone_last, "
            "? AS sealed_from, now() AS built_at",
            [snapshot_id, OPEN_ZONE_LAST, SEALED_FROM],
        )
        conn.execute("DETACH src")
    tmp.replace(dst)
    return snapshot_id


READING_PACK = "retrieval-pack-baseball-trade-eval"
# Books the charter names that the pack does not link: MVP Machine, Baseball Between
# the Numbers, Moneyball.
READING_EXTRA_PREFIXES = ("lindbergh-2019-", "click-keri-2006-", "lewis-2003-")
# The lab's own results (fold, holdout, sealed) live in these notes; never copied.
READING_EXCLUDE_PREFIX = "trade-eval--"
_WIKILINK = re.compile(r"\[\[([^\]|#]+)")
_BOOK_PREFIX = re.compile(r"^(.+?-\d{4})-")


def build_reading(wiki: Path, dst: Path) -> list[str]:
    """Copy the agents' baseball reading from the vault wiki into ``dst``.

    The set is chosen by rule, so it holds as the vault grows: the notes the baseball
    retrieval pack links to, every chapter note of the books among them, and the
    charter's other books, minus any ``trade-eval--`` note. Router and other-domain
    packs are left out, and so is everything outside the selection (health, career,
    investing).

    Returns:
        Note names copied, sorted.
    """
    pack = wiki / f"{READING_PACK}.md"
    linked = {n for n in _WIKILINK.findall(pack.read_text()) if (wiki / f"{n}.md").exists()}
    base = {n for n in linked if not n.startswith(("retrieval-pack-", "question-router"))}
    prefixes = {m.group(1) + "-" for n in base if (m := _BOOK_PREFIX.match(n))}
    prefixes |= set(READING_EXTRA_PREFIXES)
    chapters = {p.stem for p in wiki.glob("*.md") if p.stem.startswith(tuple(prefixes))}
    picked = sorted(
        n for n in base | chapters | {READING_PACK} if not n.startswith(READING_EXCLUDE_PREFIX)
    )
    dst.mkdir(parents=True, exist_ok=True)
    for name in picked:
        (dst / f"{name}.md").write_text((wiki / f"{name}.md").read_text())
    return picked


def snapshot_id(path: Path = LAB_PATH) -> str:
    """The id of the snapshot an agent is reading."""
    with duckdb.connect(str(path), read_only=True) as conn:
        row = conn.execute("SELECT snapshot_id FROM snapshot_meta").fetchone()
    assert row is not None
    return str(row[0])


_READ_ONLY = re.compile(r"^\s*(select|with|describe|show|summarize)\b", re.IGNORECASE)


def query(sql: str, path: Path = LAB_PATH) -> pd.DataFrame:
    """Run one read-only statement against ``lab.db``; at most ``QUERY_ROW_CAP`` rows.

    ``attrs["truncated"]`` is True when more rows matched than were returned.

    Raises:
        ValueError: If the statement is not a single SELECT-style query.
    """
    if not _READ_ONLY.match(sql) or ";" in sql.strip().rstrip(";"):
        raise ValueError("lab queries are one SELECT, WITH, DESCRIBE, SHOW or SUMMARIZE")
    # No external access: read_csv/read_text/ATTACH inside a SELECT cannot reach any
    # file but lab.db, so the seal cannot be walked around through trades.db.
    with duckdb.connect(
        str(path), read_only=True, config={"enable_external_access": False}
    ) as conn:
        df = conn.execute(
            f"SELECT * FROM ({sql.strip().rstrip(';')}) LIMIT {QUERY_ROW_CAP + 1}"
        ).df()
    cut = len(df) > QUERY_ROW_CAP
    df = df.head(QUERY_ROW_CAP)
    df.attrs["truncated"] = cut
    return df


def render(df: pd.DataFrame) -> str:
    """Text for an agent, with a line saying so when the result was cut at the row cap."""
    text = df.to_string(max_colwidth=60)
    if df.attrs.get("truncated"):
        text += f"\n[cut at {QUERY_ROW_CAP} rows: more rows matched; aggregate in SQL]"
    return text
