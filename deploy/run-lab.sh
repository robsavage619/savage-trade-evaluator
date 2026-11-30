#!/bin/zsh
# launchd entry point (com.savage.ste-lab): the daily research cycle on the iMac.
# 1. waits for the 05:30 refresh to release trades.db, 2. rebuilds lab.db,
# 3. runs deploy/jobs/lab.md headless. Log: data/lab/lab.log.
# Token: the one savage-health-center's jobs use (~/.config/shc/claude-oauth), unless
# STE_CLAUDE_TOKEN_FILE points elsewhere. Modelled on savage-health-center/deploy/run-job.sh.
set -u
cd "$(dirname "$0")/.."
export HOME="$(eval echo ~"$(id -un)")"
# launchd's PATH is bare; ~/.local/bin is where the native installer links `claude`.
export PATH="$HOME/.local/bin:$HOME/.local/node/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
export TMPDIR="$PWD/data/lab/tmp/"
mkdir -p "$TMPDIR"
log="$PWD/data/lab/lab.log"
say() { echo "$*" >> "$log"; }
say "=== $(date '+%F %T') lab"

command -v claude >/dev/null || { say "claude not found on PATH"; say "=== exit 127"; exit 127; }
token_file="${STE_CLAUDE_TOKEN_FILE:-$HOME/.config/shc/claude-oauth}"
[ -f "$token_file" ] || { say "no token at $token_file"; say "=== exit 1"; exit 1; }
export CLAUDE_CODE_OAUTH_TOKEN=$(tr -d '[:space:]' < "$token_file")

# The refresh holds DuckDB's write lock; the snapshot needs a read. Wait up to an hour.
for i in {1..60}; do
  uv run ste lab snapshot >> "$log" 2>&1 && break
  [ "$i" -eq 60 ] && { say "trades.db still locked after an hour, cycle skipped"; say "=== exit 2"; exit 2; }
  sleep 60
done

claude -p "$(cat deploy/jobs/lab.md)" \
  --model sonnet --effort high \
  --allowedTools "Read,Grep,Glob,Agent,Bash(uv run ste lab:*)" \
  --add-dir "$HOME/Vault/savage_vault" \
  --max-turns 150 < /dev/null >> "$log" 2>&1
rc=$?
say "=== exit $rc"
exit $rc
