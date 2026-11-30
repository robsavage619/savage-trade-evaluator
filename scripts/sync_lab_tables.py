"""Copy the tables the lab needs from one trades.db to another (laptop to iMac).

The iMac's trades.db was copied by hand once, on 2026-11-12. Three tables lab.db
needs were ingested later on the laptop, and Spotrac 2011-2025 was restored there
after that, so the iMac lacks both. The daily refresh fetches none of them.

  export <dir>   write each table to <dir>/<table>.parquet (read-only on trades.db)
  import <dir>   load them: whole tables are replaced; season-scoped tables are
                 replaced only for seasons up to LAST_SEASON, so the iMac keeps the
                 current-season rows its own refresh writes

Prints row counts before and after, and refuses to import a file that is missing.

Run:
  uv run python scripts/sync_lab_tables.py export <dir>
  uv run python scripts/sync_lab_tables.py import <dir>
"""

from __future__ import annotations

import sys
from pathlib import Path

import duckdb

from savage_trade_evaluator.config import DUCKDB_PATH

WHOLE = ("mlb_fielding_positions", "spotrac_draft_bonuses", "spotrac_intl_bonuses")
BY_SEASON = {"spotrac_player_contracts": "season", "spotrac_team_payroll": "season"}
LAST_SEASON = 2025


def _count(conn: duckdb.DuckDBPyConnection, table: str) -> int | None:
    exists = conn.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = ?", [table]
    ).fetchone()
    if not exists:
        return None
    row = conn.execute(f"SELECT count(*) FROM {table}").fetchone()
    return int(row[0]) if row else 0


def export(dst: Path, db: Path = DUCKDB_PATH) -> None:
    """Write every table to parquet; season-scoped ones only up to LAST_SEASON."""
    dst.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(db), read_only=True) as conn:
        for table in WHOLE:
            conn.execute(f"COPY (SELECT * FROM {table}) TO '{dst / table}.parquet'")
        for table, col in BY_SEASON.items():
            conn.execute(
                f"COPY (SELECT * FROM {table} WHERE {col} <= {LAST_SEASON}) "
                f"TO '{dst / table}.parquet'"
            )
        for table in (*WHOLE, *BY_SEASON):
            n = conn.execute(f"SELECT count(*) FROM '{dst / table}.parquet'").fetchone()
            print(f"exported {table}: {n[0] if n else 0:,} rows")


def import_(src: Path, db: Path = DUCKDB_PATH) -> None:
    """Load the parquet files into ``db``.

    Raises:
        FileNotFoundError: If any expected parquet file is missing; nothing is changed.
    """
    files = {t: src / f"{t}.parquet" for t in (*WHOLE, *BY_SEASON)}
    missing = [str(f) for f in files.values() if not f.exists()]
    if missing:
        raise FileNotFoundError(f"missing, nothing imported: {missing}")
    with duckdb.connect(str(db)) as conn:
        conn.execute("BEGIN")
        before = {t: _count(conn, t) for t in files}
        for table in WHOLE:
            conn.execute(f"CREATE OR REPLACE TABLE {table} AS SELECT * FROM '{files[table]}'")
        for table, col in BY_SEASON.items():
            conn.execute(f"DELETE FROM {table} WHERE {col} <= {LAST_SEASON}")
            conn.execute(f"INSERT INTO {table} BY NAME SELECT * FROM '{files[table]}'")
        after = {t: _count(conn, t) for t in files}
        conn.execute("COMMIT")
    for t in files:
        print(f"{t}: {before[t] if before[t] is not None else 'absent'} -> {after[t]:,}")


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("export", "import"):
        raise SystemExit(__doc__)
    (export if sys.argv[1] == "export" else import_)(Path(sys.argv[2]))
