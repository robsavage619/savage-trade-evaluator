"""The daily lab agents' only way into the lab: a fixed set of safe commands.

deploy/run-lab.sh allows each agent run a subset of these, by exact command prefix:
the specialist gets brief, query, lead and propose; the methodologist gets brief,
query and rule. Leads are always filed as exploration, and nothing here rebuilds the
snapshot, opens trades.db or scores a test.

Usage:
  uv run --project <repo> python <repo>/scripts/lab_agent.py brief
  ... query "<one SELECT against lab.db>"
  ... lead <area> "<idea>"
  ... propose <lead_id> "<hypothesis, direction, expected effect, design>" <author>
  ... pending            exit 0 if a proposal waits for a ruling, 1 if none
  ... rule <lead_id> approve|revise|reject "<reason>"
"""

from __future__ import annotations

import argparse
import sys

import duckdb

from savage_trade_evaluator import lab
from savage_trade_evaluator.modeling import registry


def _registry() -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(str(registry.REGISTRY_PATH))
    registry.initialize(conn)
    return conn


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="lab_agent")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("brief")
    sub.add_parser("pending")
    q = sub.add_parser("query")
    q.add_argument("sql")
    ld = sub.add_parser("lead")
    ld.add_argument("area", choices=registry.AREAS)
    ld.add_argument("idea")
    pr = sub.add_parser("propose")
    pr.add_argument("lead_id", type=int)
    pr.add_argument("body")
    pr.add_argument("author")
    ru = sub.add_parser("rule")
    ru.add_argument("lead_id", type=int)
    ru.add_argument("verdict", choices=registry.RULINGS)
    ru.add_argument("body")
    args = parser.parse_args(argv)

    if args.cmd == "brief":
        from savage_trade_evaluator.cli import lab_brief

        lab_brief()
        return 0
    if args.cmd == "query":
        try:
            sys.stdout.write(lab.query(args.sql).to_string(max_colwidth=60) + "\n")
        except (ValueError, duckdb.Error) as exc:
            sys.stderr.write(f"query failed: {exc}\n")
            return 1
        return 0
    with _registry() as conn:
        try:
            if args.cmd == "pending":
                n = len(registry.pending_proposals(conn))
                sys.stdout.write(f"{n} pending proposal(s)\n")
                return 0 if n else 1
            if args.cmd == "lead":
                lead_id = registry.add_lead(conn, args.area, args.idea, "exploration")
                sys.stdout.write(f"lead {lead_id}\n")
            elif args.cmd == "propose":
                registry.propose(conn, args.lead_id, args.author, args.body)
                sys.stdout.write(f"proposal on lead {args.lead_id} filed\n")
            elif args.cmd == "rule":
                registry.rule(conn, args.lead_id, "methodologist", args.verdict, args.body)
                sys.stdout.write(f"lead {args.lead_id}: {args.verdict}\n")
        except registry.RegistryError as exc:
            sys.stderr.write(f"refused: {exc}\n")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
