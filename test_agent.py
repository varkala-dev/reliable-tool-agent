from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

from agent import Agent, APPROVAL_TTL, FIXTURE_ACTOR
from run_demo import NOTE, SUBJECT, TICKET, evaluate, model_output

ROOT = Path(__file__).resolve().parent


class ToolAgent(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.folder = Path(folder)

    def build(self, faults=0):
        path = self.folder / "state.sqlite3"
        app = Agent(path, injected_failures=faults)
        app.seed_ticket(TICKET, SUBJECT)
        return app, path

    def approval(self, app, now=100):
        prepared = app.prepare("one", model_output())
        fp = prepared["fingerprint"]
        self.assertEqual(app.approve("one", fp, actor=FIXTURE_ACTOR, now=now)["status"], "approved")
        return fp

    def test_seeded_scenarios_generate_exact_release_trace(self):
        trace = evaluate(self.folder)
        self.assertEqual(trace["summary"],
                         {"scenarios":7, "passed":7, "checks":23, "checks_passed":23,
                          "simulated_effects":2, "refusals":9})
        self.assertEqual(trace, json.loads((ROOT / "example-trace.json").read_text()))

    def test_calls_that_prepare_and_read_leave_business_state_unchanged(self):
        app, _ = self.build()
        snapshot = app.snapshot()
        self.assertEqual(app.read_ticket(TICKET)["revision"],1)
        first = app.prepare("one", model_output())
        second = app.prepare("one", model_output())
        self.assertEqual(first, second)
        self.assertEqual(first["payload"]["note"], NOTE)
        self.assertEqual(app.snapshot()["tickets"], snapshot["tickets"])
        self.assertEqual(app.snapshot()["effects"], snapshot["effects"])

    def test_distinct_operator_commands_and_idempotency_via_cli(self):
        path = self.folder / "manual.sqlite3"

        def operator(*args, expect=0):
            completed = subprocess.run(
                [sys.executable, "session.py", "--db", str(path), *args], cwd=ROOT,
                capture_output=True, text=True,
            )
            self.assertEqual(completed.returncode, expect, completed.stderr)
            return json.loads(completed.stdout)

        operator("init")
        fp = operator("prepare", "one", "--note", NOTE)["fingerprint"]
        self.assertEqual(operator("execute", "one", fp, expect=1)["reason"], "approval_required")
        operator("approve", "one", fp)
        commit = operator("execute", "one", fp)
        replay = operator("execute", "one", fp)
        self.assertEqual((commit["status"], replay["status"]), ("committed", "replayed"))
        self.assertEqual(commit["effect"], replay["effect"])
        self.assertEqual(len(operator("inspect")["effects"]), 1)

    def test_double_concurrent_execution_commits_once(self):
        app, path = self.build()
        fp = self.approval(app)
        peer = Agent(path)
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(worker.execute, "one", fp, now=101) for worker in (app, peer)]
            results = [call.result() for call in calls]
        self.assertEqual({r["status"] for r in results}, {"committed", "replayed"})
        self.assertEqual(results[0]["effect"], results[1]["effect"])
        self.assertEqual(len(app.snapshot()["effects"]),1)

    def test_recovery_commits_with_one_approval_and_failed_effect_is_not_visible(self):
        app, path = self.build(faults=1)
        fp = self.approval(app)
        self.assertEqual(app.execute("one", fp, now=101)["status"],"retryable")
        self.assertEqual(app.read_ticket(TICKET)["status"],"open")
        self.assertEqual(app.snapshot()["effects"],[])
        restarted = Agent(path, injected_failures=1)
        self.assertEqual(restarted.execute("one", fp, now=102)["status"],"committed")
        errors = [e for e in restarted.snapshot()["journal"] if e["event"] == "transient_failure"]
        self.assertEqual(len(errors),1)
        self.assertIs(errors[0]["detail"]["writes_rolled_back"],True)

    def test_denied_commands_never_start_an_attempt_and_cannot_extend_approval(self):
        app, _ = self.build()
        fp = self.approval(app)
        self.assertEqual(app.execute("one", "not-it", now=101)["reason"],"fingerprint_mismatch")
        self.assertEqual(app.prepare("one", model_output("changed"))["reason"],"operation_id_already_bound")
        app.approve("one", fp, actor=FIXTURE_ACTOR, now=100+APPROVAL_TTL)
        self.assertEqual(app.execute("one", fp, now=100+APPROVAL_TTL)["reason"],"approval_expired")
        self.assertNotIn("attempt",[row["event"] for row in app.snapshot()["journal"]])

    def test_user_entry_point_and_offline_replay_reproduce_checked_in_outputs(self):
        trace, replay = self.folder / "out.json", self.folder / "out.html"
        first = subprocess.run([sys.executable,"run_demo.py","--report",str(trace)],cwd=ROOT,
                               check=True,capture_output=True,text=True)
        self.assertIn("7/7 scenarios",first.stdout)
        self.assertEqual(trace.read_bytes(), (ROOT / "example-trace.json").read_bytes())
        subprocess.run([sys.executable,"export_replay.py","--trace",str(trace),"--output",str(replay)],
                       cwd=ROOT,check=True,capture_output=True,text=True)
        self.assertEqual(replay.read_bytes(),(ROOT / "index.html").read_bytes())
