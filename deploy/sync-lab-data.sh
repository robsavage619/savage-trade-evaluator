#!/bin/zsh
# One-time (or occasional) sync of the data the lab needs from this laptop to the iMac.
# The iMac's trades.db is a hand copy from 2026-11-12; tables ingested here later never
# reach it (imac.sh never copies the DB, and the daily refresh does not fetch them).
# Usage: deploy/sync-lab-data.sh user@host [--registry]
#   --registry  also replace the iMac's data/duckdb/registry.db with this laptop's.
#               Refused if the iMac has a registry.db.wal (unflushed writes) or the lab
#               job is loaded there; the iMac copy is backed up first either way.
# Ends by building lab.db on the iMac and checking every table's row count against the
# laptop's; a mismatch exits non-zero and names the table.
set -eu
HOST="${1:?usage: deploy/sync-lab-data.sh user@host [--registry]}"
DIR=Projects/savage-trade-evaluator
cd "$(dirname "$0")/.."
REMOTE='export PATH=$HOME/.local/node/bin:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH'

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
uv run python scripts/sync_lab_tables.py export "$STAGE/sync"
rsync -a --delete "$STAGE/sync/" "$HOST:$DIR/data/lab/sync/"
# Fails cleanly (and changes nothing) if the refresh holds trades.db's lock; rerun later.
ssh "$HOST" "cd '$DIR' && $REMOTE && uv run python scripts/sync_lab_tables.py import data/lab/sync"

if [ "${2:-}" = "--registry" ]; then
  ssh "$HOST" "cd '$DIR/data/duckdb' && \
    if [ -e registry.db.wal ]; then echo 'refused: registry.db.wal exists on the iMac (unflushed writes)'; exit 1; fi && \
    if launchctl print system/com.savage.ste-lab >/dev/null 2>&1; then echo 'refused: com.savage.ste-lab is loaded; its registry may hold its own rows'; exit 1; fi && \
    if [ -e registry.db ]; then cp registry.db registry.db.bak-\$(date +%Y%m%d-%H%M%S) && echo 'backed up the iMac registry.db'; fi"
  scp data/duckdb/registry.db "$HOST:$DIR/data/duckdb/registry.db"
  echo "registry.db replaced on $HOST; from now on the iMac copy is the record."
fi

ssh "$HOST" "cd '$DIR' && $REMOTE && uv run ste lab snapshot && uv run python scripts/sync_lab_tables.py parity data/lab/sync"
