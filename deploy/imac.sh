#!/bin/zsh
# Ship a committed tree (git archive, HEAD by default) to the iMac, install deps, build, and print
# the sudo steps for you to run. Usage: deploy/imac.sh user@host [remote_dir] [commit]
# To go back, pass the old commit: this script's own rules still apply, whatever that commit holds.
# Never copies the database, .env, or node_modules: the DB is copied by hand once (see docs/imac-cutover.md).
set -eu
HOST="${1:?usage: deploy/imac.sh user@host [remote_dir]}"
DIR="${2:-Projects/savage-trade-evaluator}"
REF="${3:-HEAD}"
cd "$(dirname "$0")/.."

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
git archive "$REF" | tar -x -C "$STAGE"
# The iMac copy has no git folder; the registry checks scored scripts against this.
{ git rev-parse --short "$REF"; git ls-tree -r "$REF" | awk '{blob=$3; sub(/^[^\t]*\t/, ""); print blob " " $0}'; } > "$STAGE/.deployed-manifest"
# The daily refresh writes these on the iMac. The committed copies are months older, so they ship
# only where a file is missing; otherwise the build below would publish old rosters.
D=/frontend/src/data
LIVE=("$D/seed/current_players.json" "$D/model/structural_model.json" "$D/model/structural_golden.json"
  "$D/model/contract_flags.json" "$D/model/contract_dollars.json" "$D/warroom/")
ssh "$HOST" "mkdir -p '$DIR'"
rsync -a --delete "${LIVE[@]/#/--exclude=}" \
  --exclude '/data/' --exclude '.env*' --exclude '.venv/' \
  --exclude 'frontend/node_modules/' --exclude 'frontend/dist*/' \
  "$STAGE/" "$HOST:$DIR/"
rsync -a --ignore-existing "$STAGE$D/" "$HOST:$DIR$D/"
# Tracked data/ files (prospect FV caches etc.) ship without --delete, so the DB and refresh state stay put.
(cd "$STAGE" && find data -type f -not -name '*.db' -not -name '*.wal') | rsync -a --files-from=- "$STAGE/" "$HOST:$DIR/"

ssh -t "$HOST" "cd '$DIR' && export PATH=\$HOME/.local/node/bin:\$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:\$PATH && uv sync --locked && (cd frontend && npm ci) && mkdir -p data/duckdb data/refresh data/lab"
# The lab registry (questions, runs, test budget) lives on one machine. Copy it once; after
# that the iMac's copy is the record, so never copy over it.
if ! ssh "$HOST" "test -f '$DIR/data/duckdb/registry.db'"; then
  if [ -f data/duckdb/registry.db ]; then
    scp data/duckdb/registry.db "$HOST:$DIR/data/duckdb/registry.db"
    echo "registry.db copied to $HOST (first deploy); the iMac copy is now the record."
  else
    echo "no local registry.db to migrate; the iMac will start an empty registry." >&2
  fi
fi
ssh "$HOST" "test -f '$DIR/data/duckdb/trades.db'" || { echo "trades.db missing on $HOST: copy it first" >&2; exit 1; }
ssh "$HOST" "cd '$DIR' && export PATH=\$HOME/.local/node/bin:\$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:\$PATH && uv run python scripts/refresh_daily.py --build-only"

cat <<EOF

Code is on $HOST:$DIR and the site is built. Remaining steps are yours (sudo):
  ssh -t $HOST
  cd $DIR
  for j in refresh web lab; do
    sed -e "s#__USER__#\$USER#g" -e "s#__APP_DIR__#\$PWD#g" deploy/com.savage.ste-\$j.plist | sudo tee /Library/LaunchDaemons/com.savage.ste-\$j.plist >/dev/null
    sudo chown root:wheel /Library/LaunchDaemons/com.savage.ste-\$j.plist
    sudo launchctl bootout system/com.savage.ste-\$j 2>/dev/null
    while sudo launchctl print system/com.savage.ste-\$j >/dev/null 2>&1; do sleep 0.5; done
    sudo launchctl bootstrap system /Library/LaunchDaemons/com.savage.ste-\$j.plist
  done
  sudo /usr/local/bin/tailscale serve --bg --https=8444 8097
The bootout and wait before each bootstrap matter on a redeploy: bootstrapping a job
that is still loaded fails with error 5 and leaves the old plist running.
EOF
