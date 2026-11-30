"""The research lab's own database: what daily agents may see, and nothing else.

``build_snapshot`` copies an allowlist of tables from ``trades.db`` into ``lab.db``.
Outcome tables stop at ``OPEN_ZONE_LAST`` (the charter's open zone), exposure tables
stop before the sealed seasons, and every other table is simply absent. The seal is
enforced by what is in the file, not by what an agent is told.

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

# (source, season column). bwar_player_seasons is a view in trades.db; it lands here
# as a table.
OUTCOME_TABLES = {
    "bwar_player_seasons": "year_id",
    "standings": "season",
    "fangraphs_batting_leaders": "season",
    "fangraphs_pitching_leaders": "season",
    "milb_player_seasons": "season",
}
EXPOSURE_TABLES = {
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
}
STATIC_TABLES = ("teams", "chadwick_register", "mlb_people")


def build_snapshot(src: Path = DUCKDB_PATH, dst: Path = LAB_PATH) -> str:
    """Rebuild ``dst`` from ``src`` and return the snapshot id written inside it.

    The file is built beside ``dst`` and swapped in, so a reader never sees half of it.
    """
    snapshot_id = datetime.now(UTC).strftime("%Y%m%dT%H%MZ")
    tmp = dst.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    with duckdb.connect(str(tmp)) as conn:
        conn.execute(f"ATTACH '{src}' AS src (READ_ONLY)")
        for table, col in OUTCOME_TABLES.items():
            conn.execute(
                f"CREATE TABLE {table} AS SELECT * FROM src.{table} WHERE {col} <= ?",
                [OPEN_ZONE_LAST],
            )
        for table, col in EXPOSURE_TABLES.items():
            conn.execute(
                f"CREATE TABLE {table} AS SELECT * FROM src.{table} WHERE {col} < ?",
                [SEALED_FROM],
            )
        for table in STATIC_TABLES:
            conn.execute(f"CREATE TABLE {table} AS SELECT * FROM src.{table}")
        conn.execute(
            "CREATE TABLE snapshot_meta AS SELECT ? AS snapshot_id, ? AS open_zone_last, "
            "? AS sealed_from, now() AS built_at",
            [snapshot_id, OPEN_ZONE_LAST, SEALED_FROM],
        )
        conn.execute("DETACH src")
    tmp.replace(dst)
    return snapshot_id


def snapshot_id(path: Path = LAB_PATH) -> str:
    """The id of the snapshot an agent is reading."""
    with duckdb.connect(str(path), read_only=True) as conn:
        row = conn.execute("SELECT snapshot_id FROM snapshot_meta").fetchone()
    assert row is not None
    return str(row[0])


_READ_ONLY = re.compile(r"^\s*(select|with|describe|show|summarize)\b", re.IGNORECASE)


def query(sql: str, path: Path = LAB_PATH) -> pd.DataFrame:
    """Run one read-only statement against ``lab.db``; at most ``QUERY_ROW_CAP`` rows.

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
        return conn.execute(f"SELECT * FROM ({sql.strip().rstrip(';')}) LIMIT {QUERY_ROW_CAP}").df()
