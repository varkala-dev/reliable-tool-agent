"""Run synthetic scenarios against independent, durable SQLite journals."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from agent import APPROVAL_TTL, FIXTURE_ACTOR, Agent


NOTE = "Resolved after checking the synthetic checklist."
SUBJECT = "A fictional customer cannot see their rehearsal invoice."
T = 1000
TICKET = "ticket-demo"


def model_output(note=NOTE):
    return {"tool": "resolve_ticket", "ticket_id": TICKET, "note": note}


def evaluate(state_dir: Path):
    results = []

    def scenario(key, title, *, faults=0):
        db = state_dir / f"{key}.sqlite3"
        if db.exists():
            raise FileExistsError(f"refusing to overwrite {db}")
        runner = Agent(db, injected_failures=faults)
        runner.seed_ticket(TICKET, SUBJECT)
        return runner, db

    def complete(key, title, runner, checks):
        state = runner.snapshot()
        results.append({
            "id": key, "title": title, "passed": all(checks.values()),
            "checks": checks, "effect_count": len(state["effects"]),
            "final_ticket": state["tickets"][0], "journal": state["journal"],
        })

    def prepare(runner, operation="op-demo"):
        return runner.prepare(operation, model_output())["fingerprint"]

    def approve(runner, fingerprint, *, operation="op-demo", now=T):
        return runner.approve(operation, fingerprint, actor=FIXTURE_ACTOR, now=now)

    def outcome(result, code):
        return result == {"status": "refused", "reason": code}

    key = "retry"
    title = "Rollback, restart, recover, replay"
    runner, db = scenario(key, title, faults=1)
    before = runner.read_ticket(TICKET)
    fp = prepare(runner)
    approve(runner, fp)
    fault = runner.execute("op-demo", fp, now=T + 1)
    tentative = runner.snapshot()
    restarted = Agent(db, injected_failures=1)
    result = restarted.execute("op-demo", fp, now=T + 2)
    replay = restarted.execute("op-demo", fp, now=T + APPROVAL_TTL + 5)
    complete(key, title, restarted, {
        "Read-only preparation sees an open ticket": before["status"] == "open",
        "Injected transient error is retryable": fault == {"status": "retryable", "attempts_remaining": 1},
        "Tentative writes were rolled back": not tentative["effects"] and tentative["tickets"][0]["status"] == "open",
        "A fresh process-equivalent engine recovers using the stored approval and budget": result["status"] == "committed",
        "Later duplicate request replays the result without needing a new approval": replay["status"] == "replayed"
        and replay["effect"] == result.get("effect"),
        "Exactly one effect committed": len(restarted.snapshot()["effects"]) == 1,
    })

    key = "approval"
    title = "Planner cannot authorize its own mutation"
    runner, _ = scenario(key, title)
    fp = prepare(runner)
    wrong = runner.approve("op-demo", fp, actor="fixture-planner", now=T)
    denied = runner.execute("op-demo", fp, now=T + 1)
    complete(key, title, runner, {
        "Untrusted approval rejected": outcome(wrong, "untrusted_approver"),
        "Approval is required to execute": outcome(denied, "approval_required"),
        "No effects committed": not runner.snapshot()["effects"],
    })

    key = "binding"
    title = "Approval cannot be reused for a changed command"
    runner, _ = scenario(key, title)
    fp = prepare(runner)
    approve(runner, fp)
    changed = runner.prepare("op-demo", model_output("A different note."))
    denied = runner.execute("op-demo", "0" * 64, now=T + 1)
    complete(key, title, runner, {
        "Operation ID cannot be rebound": outcome(changed, "operation_id_already_bound"),
        "Wrong fingerprint rejected": outcome(denied, "fingerprint_mismatch"),
        "No effects committed": not runner.snapshot()["effects"],
    })

    key = "expired"
    title = "Expired approval cannot be refreshed by replaying it"
    runner, _ = scenario(key, title)
    fp = prepare(runner)
    approve(runner, fp)
    approve(runner, fp, now=T + APPROVAL_TTL)
    denied = runner.execute("op-demo", fp, now=T + APPROVAL_TTL)
    complete(key, title, runner, {
        "Expired approval rejected at the boundary": outcome(denied, "approval_expired"),
        "No effects committed": not runner.snapshot()["effects"],
    })

    key = "stale"
    title = "Ticket revision changed after planning"
    runner, _ = scenario(key, title)
    plan_a, plan_b = prepare(runner, "op-a"), prepare(runner, "op-b")
    approve(runner, plan_a, operation="op-a")
    approve(runner, plan_b, operation="op-b")
    done = runner.execute("op-a", plan_a, now=T + 1)
    stale = runner.execute("op-b", plan_b, now=T + 2)
    complete(key, title, runner, {
        "First approved operation committed": done["status"] == "committed",
        "Second approval is stale": outcome(stale, "stale_ticket"),
        "Exactly one effect committed": len(runner.snapshot()["effects"]) == 1,
    })

    key = "budget"
    title = "Persistent failures stop at the retry budget"
    runner, db = scenario(key, title, faults=2)
    fp = prepare(runner)
    approve(runner, fp)
    fault_a = runner.execute("op-demo", fp, now=T + 1)
    fault_b = runner.execute("op-demo", fp, now=T + 2)
    restarted = Agent(db, injected_failures=2)
    denied = restarted.execute("op-demo", fp, now=T + 3)
    complete(key, title, restarted, {
        "Both simulated failures roll back": fault_a["status"] == fault_b["status"] == "retryable",
        "Budget persisted across restart": outcome(denied, "attempt_budget_exhausted"),
        "No effects committed": not restarted.snapshot()["effects"],
    })

    key = "contract"
    title = "Malformed tool or extra fields are rejected"
    runner, _ = scenario(key, title)
    unexpected = runner.prepare("op-demo", {**model_output(), "approved": True})
    unknown = runner.prepare("op-demo", {**model_output(), "tool": "send_reply"})
    complete(key, title, runner, {
        "Extra fields rejected": outcome(unexpected, "invalid_tool_request"),
        "Unknown tool rejected": outcome(unknown, "invalid_tool_request"),
        "No effects committed": not runner.snapshot()["effects"],
    })
    return {
        "trace_version": 1,
        "summary": {
            "scenarios": len(results),
            "passed": sum(row["passed"] for row in results),
            "checks": sum(len(row["checks"]) for row in results),
            "checks_passed": sum(sum(row["checks"].values()) for row in results),
            "simulated_effects": sum(row["effect_count"] for row in results),
            "refusals": sum(event["event"] == "refused" for row in results for event in row["journal"]),
        },
        "scenarios": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=Path("build/trace.json"))
    parser.add_argument("--state-dir", type=Path, help="Keep SQLite journals in a new or empty directory.")
    args = parser.parse_args()
    if args.state_dir:
        if args.state_dir.exists() and (not args.state_dir.is_dir() or any(args.state_dir.iterdir())):
            parser.error("--state-dir must be new or empty")
        args.state_dir.mkdir(parents=True, exist_ok=True)
        report = evaluate(args.state_dir)
    else:
        with TemporaryDirectory() as tmp:
            report = evaluate(Path(tmp))
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    s = report["summary"]
    print(f'{s["passed"]}/{s["scenarios"]} scenarios · {s["checks_passed"]}/{s["checks"]} checks · '
          f'{s["refusals"]} refusals · {s["simulated_effects"]} committed simulated effects')
    print(args.report)
    return int(s["passed"] != s["scenarios"])


if __name__ == "__main__":
    raise SystemExit(main())
