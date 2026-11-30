"""Copy the tables the lab needs from one trades.db to another (laptop to iMac).

The iMac's trades.db was copied by hand once, on 2026-11-12. Three tables lab.db
needs were ingested later on the laptop, and Spotrac 2011-2025 was restored there
after that, so the iMac lacks both. The daily refresh fetches none of them.

  export <dir>   write each table to <dir>/<table>.parquet (read-only on trades.db),
                 plus <dir>/lab_counts.json: the row count of every lab.db table
                 built from this trades.db, for the parity check
  import <dir>   load them in one transaction. Tables are created from their own DDL
                 when absent (keeping primary keys), then their rows are replaced;
                 season-scoped tables only for seasons up to LAST_SEASON, so the
                 iMac keeps the current-season rows its own refresh writes
  parity <dir>   compare this machine's lab.db with lab_counts.json; exit 1 on any
                 difference, naming each table

Run:
  uv run python scripts/sync_lab_tables.py export <dir>
  uv run python scripts/sync_lab_tables.py import <dir>
  uv run python scripts/sync_lab_tables.py parity <dir>
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import duckdb

from savage_trade_evaluator import lab
from savage_trade_evaluator.config import DUCKDB_PATH
from savage_trade_evaluator.ingest import fielding, spotrac_bonuses

WHOLE = ("mlb_fielding_positions", "spotrac_draft_bonuses", "spotrac_intl_bonuses")
BY_SEASON = {"spotrac_player_contracts": "season", "spotrac_team_payroll": "season"}
LAST_SEASON = 2025
COUNTS = "lab_counts.json"


def _count(conn: duckdb.DuckDBPyConnection, table: str) -> int | None:
    exists = conn.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = ?", [table]
    ).fetchone()
    if not exists:
        return None
    row = conn.execute(f"SELECT count(*) FROM {table}").fetchone()
    return int(row[0]) if row else 0


def _has_primary_key(conn: duckdb.DuckDBPyConnection, table: str) -> bool:
    row = conn.execute(
        "SELECT count(*) FROM duckdb_constraints() "
        "WHERE table_name = ? AND constraint_type = 'PRIMARY KEY'",
        [table],
    ).fetchone()
    return bool(row and row[0])


def lab_counts(lab_db: Path) -> dict[str, int]:
    """Row count of every table in a lab.db except its metadata."""
    with duckdb.connect(str(lab_db), read_only=True) as conn:
        tables = [r[0] for r in conn.execute("SHOW TABLES").fetchall()]
        return {
            t: int(conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0])  # type: ignore[index]
            for t in tables
            if t != "snapshot_meta"
        }


def export(dst: Path, db: Path = DUCKDB_PATH) -> None:
    """Write every table to parquet (season-scoped ones up to LAST_SEASON) and counts."""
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
    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / "lab.db"
        lab.build_snapshot(db, snap)
        (dst / COUNTS).write_text(json.dumps(lab_counts(snap), indent=2, sort_keys=True))
    print(f"wrote {dst / COUNTS}")


def import_(src: Path, db: Path = DUCKDB_PATH) -> None:
    """Load the parquet files into ``db`` in one transaction.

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
        # A table left without its primary key (the first sync did that) is dropped so
        # the DDL below can recreate it; its rows are reloaded in this transaction.
        for table in WHOLE:
            if before[table] is not None and not _has_primary_key(conn, table):
                conn.execute(f"DROP TABLE {table}")
        # Their own DDL, so primary keys survive and later ingests can upsert.
        conn.execute(fielding.DDL)
        conn.execute(spotrac_bonuses.DDL)
        for table in WHOLE:
            conn.execute(f"DELETE FROM {table}")
            conn.execute(f"INSERT INTO {table} BY NAME SELECT * FROM '{files[table]}'")
        for table, col in BY_SEASON.items():
            conn.execute(f"DELETE FROM {table} WHERE {col} <= {LAST_SEASON}")
            conn.execute(f"INSERT INTO {table} BY NAME SELECT * FROM '{files[table]}'")
        after = {t: _count(conn, t) for t in files}
        conn.execute("COMMIT")
    for t in files:
        print(f"{t}: {before[t] if before[t] is not None else 'absent'} -> {after[t]:,}")


def parity(src: Path, lab_db: Path = lab.LAB_PATH) -> int:
    """Compare this machine's lab.db with the exporter's counts. Returns an exit code."""
    want = json.loads((src / COUNTS).read_text())
    have = lab_counts(lab_db)
    diffs = {
        t: (want.get(t), have.get(t))
        for t in sorted(set(want) | set(have))
        if want.get(t) != have.get(t)
    }
    # Season tables are cut at 2013 and must match. Reference tables are whole, and the
    # iMac's own refresh adds players, so a difference there is reported, not failed.
    failed = [t for t in diffs if t not in lab.STATIC_TABLES]
    for t, (w, h) in diffs.items():
        label = "PARITY MISMATCH" if t in failed else "note (reference table)"
        print(f"{label} {t}: laptop {w}, here {h}")
    print(f"parity: {len(want) - len(diffs)} of {len(want)} tables match")
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("export", "import", "parity"):
        raise SystemExit(__doc__)
    cmd, path = sys.argv[1], Path(sys.argv[2])
    if cmd == "export":
        export(path)
    elif cmd == "import":
        import_(path)
    else:
        raise SystemExit(parity(path))
