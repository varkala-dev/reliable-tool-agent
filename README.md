# Reliable Tool Agent

A local orchestration layer for a **fictional** support queue. It assumes a model's tool request can be wrong. The planner can propose a typed ticket resolution, but it cannot authorize or apply it. The application performs an approved action once, even after a rolled-back attempt or a lost acknowledgment.

There is no live language model, customer data, account access, message sending, or external API. The seeded planner and approver are fixtures. A separate operator command demonstrates explicit approval.

## Run it

Only Python 3.11+ is needed. From the repository root:

```bash
python3 run_demo.py
python3 -m unittest -v
```

The evaluator writes `build/trace.json` and exits nonzero if a scenario fails. To keep the SQLite files, use a new or empty directory:

```bash
python3 run_demo.py --state-dir build/demo-journals
```

Open [`index.html`](index.html) locally to inspect a **prerecorded replay** of a real evaluator run. No server or network access required. To rebuild it after changing the fixtures:

```bash
python3 run_demo.py --report example-trace.json
python3 export_replay.py
```

### Try the operator approval boundary

Use a fresh database path. First plan an action and inspect the ticket, note, revision, and fingerprint in the JSON output:

```bash
python3 session.py --db build/manual.sqlite3 init
python3 session.py --db build/manual.sqlite3 prepare resolution-demo --note "Reviewed the synthetic checklist."
```

Copy the fingerprint from the plan and replace `YOUR_FINGERPRINT` below. The first execution should refuse because there is no approval. Then explicitly approve exactly that plan and execute within five minutes:

```bash
FP=YOUR_FINGERPRINT
python3 session.py --db build/manual.sqlite3 execute resolution-demo "$FP"
python3 session.py --db build/manual.sqlite3 approve resolution-demo "$FP"
python3 session.py --db build/manual.sqlite3 execute resolution-demo "$FP"
python3 session.py --db build/manual.sqlite3 execute resolution-demo "$FP"
python3 session.py --db build/manual.sqlite3 inspect
```

The final execution returns the stored result, not a second mutation. `approve` is a trusted **local operator command**, not model-selectable and not an identity system.

## What happens before a write

1. **Prepare without modifying the ticket.** Validate against a small typed tool contract. Reject unknown tools, unexpected fields (including fake approval claims), and invalid arguments. Record the proposed tool, ticket ID, revision, and exact note in SQLite. The business state is unchanged; planning and reads may still append audit data.
2. **Approve one exact operation.** A separate entry point binds the operator's approval to a SHA-256 digest of the operation ID and proposed side effect. The approval expires after five minutes, and replaying approval does not extend it. Changing the arguments requires a new operation and approval.
3. **Check before each execution.** Compare the fingerprint, require current approval, verify the ticket revision, and enforce a durable limit of two attempts per operation. A stale ticket or failed precondition does not start an attempt.
4. **Apply and record atomically.** SQLite serializes writers. The ticket update, unique effect row, and stored result commit together. The seeded transient error occurs after tentative writes; a savepoint rolls them back while retaining the attempt count and failure event. After reopening the database, an approved retry can succeed. A later duplicate returns the prior result.

## What the included run measured

| Seeded run | Result |
|---|---:|
| Scenarios passed | 7 / 7 |
| Specific behavior checks passed | 23 / 23 |
| Expected refusals recorded | 9 |
| Simulated committed effects | 2 |

The seven scenarios cover rollback and recovery, missing approval, mismatched fingerprints, approval expiry, stale revisions, attempt exhaustion, and invalid tool contracts. A separate concurrency test verifies that two concurrent callers to the same SQLite database receive one commit and one replay. [Raw trace](example-trace.json) includes the journal and final ticket state for every scenario.

## Scope and limits

Atomicity applies to a single local SQLite database. It does **not** make third-party API calls exactly once. For real services you'd need authenticated operators, an outbox or reconciliation, provider idempotency keys when available, timeouts, data-handling controls, and monitoring. A fingerprint is a way to bind approval to a payload, not a signature or an authentication token. The fixture actor and time in the harness are controlled by the test; direct database writes are out of scope. There is one write tool and no model evaluation, real support decisions, or hosted agent.

**Code:** `agent.py` policy, data types and journal · `session.py` operator CLI · `run_demo.py` scenario runner · `test_agent.py` tests · `export_replay.py` offline replay generator.
