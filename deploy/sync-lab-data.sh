#!/bin/zsh
# One-time (or occasional) sync of the data the lab needs from this laptop to the iMac.
# The iMac's trades.db is a hand copy from 2026-11-12; tables ingested here later never
# reach it (imac.sh never copies the DB, and the daily refresh does not fetch them).
# Usage: deploy/sync-lab-data.sh user@host [--registry]
#   --registry  also overwrite the iMac's data/duckdb/registry.db with this laptop's.
#               Only safe while nothing on the iMac has written to it (no lab run yet).
# Then it builds lab.db on the iMac, which is the step the 07:30 job would fail at.
set -eu
HOST="${1:?usage: deploy/sync-lab-data.sh user@host [--registry]}"
DIR=Projects/savage-trade-evaluator
cd "$(dirname "$0")/.."
REMOTE_PATH='export PATH=$HOME/.local/node/bin:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH'

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
uv run python scripts/sync_lab_tables.py export "$STAGE/sync"
rsync -a --delete "$STAGE/sync/" "$HOST:$DIR/data/lab/sync/"
# Fails cleanly (and changes nothing) if the refresh holds trades.db's lock; rerun later.
ssh "$HOST" "cd '$DIR' && $REMOTE_PATH && uv run python scripts/sync_lab_tables.py import data/lab/sync"

if [ "${2:-}" = "--registry" ]; then
  scp data/duckdb/registry.db "$HOST:$DIR/data/duckdb/registry.db"
  echo "registry.db overwritten on $HOST; from now on the iMac copy is the record."
fi

ssh "$HOST" "cd '$DIR' && $REMOTE_PATH && uv run ste lab snapshot && uv run python scripts/lab_agent.py query 'SELECT (SELECT count(*) FROM spotrac_player_contracts) AS contracts, (SELECT count(*) FROM mlb_fielding_positions) AS fielding'"
