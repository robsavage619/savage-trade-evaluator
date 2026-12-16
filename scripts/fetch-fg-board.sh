#!/usr/bin/env bash
# Fetch FanGraphs' full prospect Board (2017 to this year) through Firecrawl.
# Asks for the Firecrawl API key without echoing it; the key lives only in this
# process and is never written to disk. Raw JSON lands in data/fangraphs_cache/board/,
# and everything printed (never the key) goes to data/fangraphs_cache/board/fetch.log.
set -uo pipefail
cd "$(dirname "$0")/.."
# Stop before asking for a key: decision D8 forbids this fetch.
uv run python -c 'from savage_trade_evaluator.ingest.terms import refuse_scripted_fetch
refuse_scripted_fetch("FanGraphs")' || exit 1
mkdir -p data/fangraphs_cache/board
log=data/fangraphs_cache/board/fetch.log

read -r -s -p "Firecrawl API key: " key
echo
if [ -z "$key" ]; then
  echo "No key entered; nothing fetched." | tee "$log"
  exit 1
fi

FIRECRAWL_API_KEY="$key" uv run python -c '
from datetime import date
from savage_trade_evaluator.ingest.fangraphs_board import fetch_year
for year in range(2017, date.today().year + 1):
    print(year, fetch_year(year), flush=True)
' 2>&1 | tee "$log"
status=${PIPESTATUS[0]}
if [ "$status" -eq 0 ]; then
  echo "Done. Tell Claude the Board is fetched." | tee -a "$log"
else
  echo "Failed (exit $status). Tell Claude; the log is saved." | tee -a "$log"
fi
