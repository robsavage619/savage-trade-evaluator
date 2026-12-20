#!/bin/zsh
# launchd entry point (com.savage.ste-lab): the daily research cycle on the iMac.
#   1. wait for the 05:30 refresh to release trades.db, 2. rebuild lab.db,
#   3. today's specialist (sonnet, high), 4. the methodologist (opus, high), only if a
#   proposal is pending. Log: data/lab/lab.log.
# Each agent runs with --restricted: user, project and local settings (their allow
# lists and hooks) are ignored, Bash exists only for the exact lab_agent.py commands
# listed, and file reads are confined to a bare work dir (copies of the charter and
# protocol, plus a filtered baseball reading set from the vault). The trade-eval--
# notes hold fold and sealed results and are never copied. Nothing an agent can run
# opens trades.db, data/, or scores.
# Token: savage-health-center's (~/.config/shc/claude-oauth) unless STE_CLAUDE_TOKEN_FILE
# says otherwise; STE_LAB_LOCAL_LOGIN=1 uses this machine's own login (dry runs).
set -u
cd "$(dirname "$0")/.."
REPO=$PWD
export HOME="$(eval echo ~"$(id -un)")"
# launchd's PATH is bare; ~/.local/bin is where the native installer links `claude`.
export PATH="$HOME/.local/bin:$HOME/.local/node/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
export TMPDIR="$REPO/data/lab/tmp/"
export MPLCONFIGDIR="$TMPDIR"
mkdir -p "$TMPDIR"
log="$REPO/data/lab/lab.log"
say() { echo "$*" >> "$log"; }
# A failed cycle posts a notice to the same ntfy topic savage-health-center uses, and
# says so in the log if it cannot. It never carries research content.
notify() {
  [ "$1" -eq 0 ] && return
  local topic="$HOME/.config/shc/ntfy-topic"
  [ -f "$topic" ] || { say "alert: not sent (no $topic)"; return; }
  curl -s -m 10 -o /dev/null -H "Title: STE lab" \
    -d "daily lab cycle failed (exit $1), see data/lab/lab.log" \
    "https://ntfy.sh/$(tr -d '[:space:]' < "$topic")" || say "alert: send failed"
}
trap 'notify $?' EXIT
say "=== $(date '+%F %T') lab"

command -v claude >/dev/null || { say "claude not found on PATH"; say "=== exit 127"; exit 127; }
# Without --restricted the agents would load this repo's and the user's allow lists.
claude --help 2>/dev/null | grep -q -- "--restricted" \
  || { say "claude $(claude --version 2>&1) has no --restricted; update it"; say "=== exit 3"; exit 3; }
if [ "${STE_LAB_LOCAL_LOGIN:-0}" != 1 ]; then
  token_file="${STE_CLAUDE_TOKEN_FILE:-$HOME/.config/shc/claude-oauth}"
  [ -f "$token_file" ] || { say "no token at $token_file"; say "=== exit 1"; exit 1; }
  export CLAUDE_CODE_OAUTH_TOKEN=$(tr -d '[:space:]' < "$token_file")
fi
# An API key in the environment overrides the OAuth login and broke the first dry run.
unset ANTHROPIC_API_KEY

# The refresh holds DuckDB's write lock; the snapshot needs a read. Wait up to an hour,
# but only for a lock: any other failure stops the cycle with its own message.
for i in {1..60}; do
  out=$(uv run ste lab snapshot 2>&1) && { say "$out"; break; }
  if ! print -r -- "$out" | grep -q "Conflicting lock"; then
    say "$out"; say "snapshot failed (not a lock), cycle skipped"; say "=== exit 2"; exit 2
  fi
  [ "$i" -eq 60 ] && { say "trades.db still locked after an hour, cycle skipped"; say "=== exit 2"; exit 2; }
  sleep 60
done

WORK="$REPO/data/lab/work"
rm -rf "$WORK"
mkdir -p "$WORK/docs/lab"
cp docs/lab/CHARTER.md "$WORK/docs/lab/"
cp docs/EXPERIMENT_PROTOCOL.md "$WORK/docs/"
# Baseball reading from the vault, filtered by rule (lab.build_reading): never the
# trade-eval-- results notes, never health, career or investing. The laptop has the
# vault at ~/Vault; on the iMac savage-health-center's deploy syncs it to ~/.config/shc.
wiki="${STE_LAB_VAULT_WIKI:-}"
for c in "$HOME/Vault/savage_vault/wiki" "$HOME/.config/shc/vault/wiki"; do
  [ -z "$wiki" ] && [ -f "$c/retrieval-pack-baseball-trade-eval.md" ] && wiki=$c
done
if [ -n "$wiki" ]; then
  uv run python -c "import sys; from pathlib import Path; from savage_trade_evaluator.lab import build_reading; n = build_reading(Path(sys.argv[1]), Path(sys.argv[2])); print(f'reading: {len(n)} notes from {sys.argv[1]}')" \
    "$wiki" "$WORK/reading" >> "$log" 2>&1 || say "reading copy failed; agents run without it"
else
  say "no vault wiki found; agents run without reading"
fi
AGENT="uv run --project $REPO python $REPO/scripts/lab_agent.py"

doy=$(date +%j | sed 's/^0*//')
days=$(( $(date +%s) / 86400 ))  # running day count, so detour blocks stay 9 days apart across New Year
areas=(talent_aging club_context contracts_prospects)
area=${areas[$(( doy % 3 + 1 ))]}
# Every third day is a detour pass (any area), so about a third of passes chase a long shot.
if (( (days / 3) % 3 == 0 )); then
  detour="Today is a detour pass: spend it on the lowest-odds idea from your three observations, chosen for how much one cheap query could teach, and let it replace your first question. If it fails, file the specific failure and what new evidence would reopen it."
else
  detour="Today is a normal pass; keep the long shot as a HUNCH if it is worth keeping."
fi

run_agent() {  # run_agent <model> <prompt file> <allowed commands...>
  local model=$1 prompt=$2; shift 2
  local allowed="Read"
  for c in "$@"; do allowed="$allowed,Bash($AGENT $c)"; done
  # The charter and protocol go in the prompt itself: the first dry run's specialist
  # looked for them by repo path, outside the sandbox, and worked without them.
  local text="$(sed -e "s#__AREA__#$area#g" -e "s#__AGENT__#$AGENT#g" -e "s#__DETOUR__#$detour#g" "$REPO/deploy/jobs/$prompt")

---- docs/lab/CHARTER.md (already loaded; no need to read it) ----
$(cat "$REPO/docs/lab/CHARTER.md")

---- docs/EXPERIMENT_PROTOCOL.md, scoring contract (already loaded) ----
$(sed -n '1,/^## Motivation/p' "$REPO/docs/EXPERIMENT_PROTOCOL.md")"
  (cd "$WORK" && claude -p "$text" --restricted --strict-mcp-config \
    --model "$model" --effort high --tools "Bash,Read" --allowedTools "$allowed" \
    --max-turns 120 < /dev/null >> "$log" 2>&1)
}

say "--- specialist: $area"
run_agent sonnet lab-specialist.md "brief" "query:*" "lead $area:*" "propose:*"
rc=$?
say "--- specialist exit $rc"

if $=AGENT pending >> "$log" 2>&1; then
  say "--- methodologist"
  run_agent opus lab-methodologist.md "brief" "query:*" "rule:*"
  mrc=$?
  say "--- methodologist exit $mrc"
  [ "$rc" -eq 0 ] && rc=$mrc
fi

say "--- registry after the cycle (checked here, not taken from the agents)"
$=AGENT brief >> "$log" 2>&1
# The registry is the only record of questions, leads and tests spent, and is not in
# git. Keep 30 dated copies. Same disk: this guards against a bad write, not a dead drive.
backups="$REPO/data/lab/registry-backups"
mkdir -p "$backups"
if cp data/duckdb/registry.db "$backups/registry-$(date +%Y%m%d-%H%M%S).db"; then
  ls -1t "$backups"/registry-*.db | tail -n +31 | while read -r old; do rm -f "$old"; done
else
  say "registry backup failed"; [ "$rc" -eq 0 ] && rc=4
fi
say "=== exit $rc"
exit $rc
