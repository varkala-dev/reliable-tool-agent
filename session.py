"""Drive a fictional ticket manually with a separate explicit approval command."""

import argparse
import json
from pathlib import Path
import sqlite3
import time

from agent import Agent, FIXTURE_ACTOR
from run_demo import TICKET, SUBJECT, model_output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("build/manual.sqlite3"))
    cmds = parser.add_subparsers(dest="command", required=True)
    cmds.add_parser("init")
    cmds.add_parser("inspect")
    plan = cmds.add_parser("prepare")
    plan.add_argument("operation_id")
    plan.add_argument("--note", required=True)
    for command in ("approve", "execute"):
        sub = cmds.add_parser(command)
        sub.add_argument("operation_id")
        sub.add_argument("fingerprint")
    args = parser.parse_args()
    if args.command != "init" and not args.db.is_file():
        parser.error("initialize the synthetic ticket with the init command first")
    args.db.parent.mkdir(parents=True, exist_ok=True)
    try:
        agent = Agent(args.db)
        if args.command == "init":
            agent.seed_ticket(TICKET, SUBJECT)
            result = {"status": "initialized", "ticket_id": TICKET}
        elif args.command == "inspect":
            result = agent.snapshot()
        elif args.command == "prepare":
            agent.read_ticket(TICKET)
            result = agent.prepare(args.operation_id, model_output(args.note))
        elif args.command == "approve":
            # This is the operator entry point. Planner output cannot reach or invoke it.
            result = agent.approve(args.operation_id, args.fingerprint, actor=FIXTURE_ACTOR, now=int(time.time()))
        else:
            result = agent.execute(args.operation_id, args.fingerprint, now=int(time.time()))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
    return int(result.get("status") == "refused")


if __name__ == "__main__":
    raise SystemExit(main())
