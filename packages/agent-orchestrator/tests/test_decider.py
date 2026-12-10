"""Applying the Lead's decisions, the request pause, person-owned tickets, and a loop that never spins on a waiting unit."""

import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import pytest
from agent_orchestrator import events
from agent_orchestrator.driver import watch
from fixtures import (
    RunFixture,
    assignment,
    load_script,
    recorded_idles,
    report_wait,
    resume_id,
    spawn_id,
    wait_result,
)
from test_gates import GateFixture

pytestmark = pytest.mark.integration


@pytest.fixture
def message_driver(tmp_path, monkeypatch):
    plan = tmp_path / "plan.yaml"
    plan.touch()
    driver = load_script().Driver(
        SimpleNamespace(plan=plan, repo=tmp_path, idle_minutes=1, working_minutes=120)
    )
    driver.slug, driver.run_dir, driver.ledger_path = "demo", tmp_path, tmp_path / "demo.json"
    driver.lead = "orchestrate:demo"
    monkeypatch.setattr(watch, "runtime_call", lambda *_: {})  # a runtime with no progress
    with driver.book() as data:
        data["tasks"]["t1r1"] = {
            "assignment_id": spawn_id("demo-t1"),
            "packet": {"task_id": "t1r1", "worker": "demo-t1", "unit": "t1"},
            "status": "ACTIVE",
        }
        data["agents"] = {"demo-t1": {"assignment_id": spawn_id("demo-t1"), "unit": "t1"}}
        data["ticket_status"] = {"T1": "IN PROGRESS"}
    return driver


@pytest.mark.spec("A worker's message reaches the Lead")
def test_worker_progress_is_visible_without_asking_the_lead(message_driver, capsys, monkeypatch):
    driver = message_driver
    before = driver.ledger_path.read_text(encoding="utf-8")
    text = "Running full verification now."
    # A quiet agent the runtime does not call `working`: an idle one would be resumed, not left to the watchdog.
    worker = assignment("demo-t1")
    moment = 0
    monkeypatch.setattr(driver, "clock", lambda: moment)
    driver.idle_ticks([worker])

    # `receive_events` carries no progress report: the drive reads it from `status`.
    reports = [{"message_id": "m-1", "assignment_id": worker["assignment_id"], "text": text}]
    monkeypatch.setattr(
        watch,
        "runtime_call",
        lambda lead, tool, arguments: {"name": arguments["name"], "progress": reports},
    )
    # The report lands just as the unchanged runtime state would have triggered the watchdog.
    moment = 60
    driver.receive(wait_result([worker]))
    driver.receive(wait_result([worker]))  # `status` lists it again: it is recorded once
    driver.idle_ticks([worker])
    driver.refresh_attention()

    wakes = driver.run_dir / "wakes.jsonl"
    assert not wakes.exists(), "fresh progress must stop the watchdog from waking the Lead"
    assert driver.ledger_path.read_text(encoding="utf-8") == before
    assert not list(driver.run_dir.rglob("request*.json"))
    assert text not in (driver.run_dir / "attention.md").read_text(encoding="utf-8")
    assert text in capsys.readouterr().err
    (progress,) = [
        row
        for row in events.read(driver.run_dir / "events.jsonl")
        if row["kind"] == "worker-progress"
    ]
    assert (progress["assignment_id"], progress["unit"], progress["text"]) == (
        spawn_id("demo-t1"),
        "t1",
        text,
    )

    moment = 119
    driver.idle_ticks([worker])
    assert not wakes.exists()
    moment = 120
    driver.idle_ticks([worker])
    assert [row["kind"] for row in events.read(wakes)] == ["decision"]
    request = json.loads((driver.run_dir / "t1" / "request.json").read_text(encoding="utf-8"))
    assert request["event"] == "idle"


@pytest.mark.spec("A worker's message reaches the Lead")
@pytest.mark.parametrize("kind", ["message", "progress"])
@pytest.mark.parametrize("assignment_id", ["a-superseded", None], ids=["unowned", "missing"])
def test_unmatched_worker_messages_warn_without_changing_the_step(
    message_driver, capsys, kind, assignment_id
):
    driver = message_driver
    before = driver.ledger_path.read_text(encoding="utf-8")
    text = "This message has no current assignment."
    result = report_wait("demo-t1", kind, text, id=assignment_id)
    if assignment_id is None:
        result["messages"][0].pop("assignment_id")
    driver.receive(result)

    rows = events.read(driver.run_dir / "events.jsonl")
    (unmatched,) = [row for row in rows if row["kind"] == "message-unmatched"]
    assert (unmatched.get("assignment_id"), unmatched["message_kind"], unmatched["text"]) == (
        assignment_id,
        kind,
        text,
    )
    assert (
        "! a %s message from assignment %s matches no open step" % (kind, assignment_id or "(none)")
        in capsys.readouterr().err
    )
    assert driver.ledger_path.read_text(encoding="utf-8") == before
    assert not list(driver.run_dir.rglob("request*.json"))
    assert not (driver.run_dir / "wakes.jsonl").exists()


class DeciderFixture(RunFixture):
    def setUp(self):
        super().setUp()
        self.set_plan(("T1",))
        self.run_dir = self.state_dir / load_script().repo_key(self.repo) / "demo"
        self.worktree = self.root / "repo.worktrees" / "demo-t1"

    def report(self, task_id, **over):
        return json.dumps(
            dict(
                {
                    "contract": 1,
                    "task_id": task_id,
                    "status": "COMPLETE",
                    "summary": "done",
                    "acceptance_met": True,
                    "files": [],
                    "decisions": [],
                    "interfaces": [],
                    "checks": [],
                    "review_rounds": 0,
                    "usage": "unknown",
                    "head": "@HEAD",
                    "pr": None,
                },
                **over,
            )
        )

    def failing_report(self, task_id):
        """The worker says complete with no test: converge fails on the scenario coverage."""
        fix_round = int(task_id.split("r")[1]) if "r" in task_id else 0
        step = report_wait(
            "demo-t1",
            "complete",
            id=resume_id("demo-t1", fix_round) if fix_round else spawn_id("demo-t1"),
        )
        step["write"] = [[str(self.run_dir / task_id / "report.json"), self.report(task_id)]]
        return step

    def blocked(self, kind="blocked", text="cannot reach the database", id=None):
        return report_wait("demo-t1", kind, text, id=id)

    def decided(self, action, unit="t1", reason="because", answer=None):
        """A wait step during which the Lead decides the unit's open request."""
        return self.decide_step(unit, action, reason, answer)

    def task(self, task_id="t1"):
        return self.ledger()["tasks"][task_id]

    def spawned(self):
        return [c["args"]["name"] for c in self.calls("spawn")]

    def plan_status(self, row="T1"):
        return self.ticket_status(row)

    def attention_md(self):
        path = self.run_dir / "attention.md"
        return path.read_text(encoding="utf-8") if path.exists() else ""


class DeciderTests(DeciderFixture, unittest.TestCase):
    @pytest.mark.spec("One idle watchdog")
    def test_S11_a_working_assignment_without_an_ended_turn_is_not_an_event(self):
        """code-driven-orchestrator/S11"""
        self.waits([wait_result([assignment("demo-t1", "working")], reason="timeout")])
        self.run_driver()
        self.assertEqual(self.spawned(), ["demo-t1"])
        self.assertEqual(self.task().get("gate"), None)
        self.assertEqual(self.wakes(), [])

    def test_S11_a_superseded_assignment_reported_failed_is_not_an_event(self):
        """code-driven-orchestrator/S11"""
        self.waits([self.failing_report("t1"), wait_result([assignment("demo-t1", "failed")])])
        self.run_driver()
        self.assertEqual(self.spawned(), ["demo-t1"])
        self.assertEqual(self.task("t1r1")["assignment_id"], resume_id("demo-t1", 1))
        self.assertEqual(self.task("t1r1").get("gate"), None)

    @pytest.mark.spec("A worker that ends without a report is resumed once")
    def test_S11_a_worker_the_runtime_reports_unreported_or_error_is_one_request_at_once(self):
        """code-driven-orchestrator/S11 — One idle watchdog: only idle and done wait for the watchdog."""
        for runtime_state in ("unreported", "error"):
            with self.subTest(runtime_state=runtime_state):
                self.setUp()
                again = assignment("demo-t1", "working", runtime_state, id=resume_id("demo-t1", 1))
                self.waits(
                    [
                        wait_result([assignment("demo-t1", "working", runtime_state)]),
                        wait_result([again]),
                        self.decided("skip"),
                    ]
                )
                self.run_driver()
                self.assertEqual(self.spawned(), ["demo-t1"])
                self.assertEqual(len(self.calls("resume")), 1, "the first end is resumed once")
                self.assertIn("You ended without a report", self.calls("resume")[0]["args"]["task"])
                self.assertIn("runtime state " + runtime_state, self.wake_lines()[0])
                self.assertEqual(len(self.wakes()), 1, "only the second end asks the Lead")

    @pytest.mark.spec("One idle watchdog")
    def test_S5_a_worker_whose_turn_ended_idle_or_done_is_one_idle_request_from_the_watchdog(self):
        """orchestrator-silent-idle/S5"""
        for runtime_state in ("idle", "done"):
            with self.subTest(runtime_state=runtime_state):
                self.setUp()
                self.waits(
                    [wait_result([assignment("demo-t1", "working", runtime_state)])] * 4
                    + [self.decided("skip")]
                )
                self.run_driver("--idle-minutes", "0")
                self.assertEqual(self.spawned(), ["demo-t1"])
                self.assertEqual(len(self.wakes()), 1)
                self.assertIn("demo-t1", self.wake_lines()[0])
                request = json.loads((self.run_dir / "t1" / "request.json").read_text())
                self.assertEqual(request["event"], "idle")

    @pytest.mark.spec("One idle watchdog")
    def test_S11_blocked_and_decision_reports_are_handled_at_once(self):
        """orchestrator-silent-idle/S11"""
        for kind in ("blocked", "decision"):
            with self.subTest(kind=kind):
                self.setUp()
                self.waits([self.blocked(kind), self.decided("skip")])
                self.run_driver()  # the default idle watchdog could not have fired
                self.assertEqual(len(self.wakes()), 1)
                self.assertIn("cannot reach the database", self.wake_lines()[0])

    @pytest.mark.spec("A worker's message reaches the Lead")
    def test_plain_and_typed_questions_open_a_request_the_lead_can_answer(self):
        question = "Which database should I use?"
        answer = "Use the local database."
        for kind in ("message", "decision"):
            with self.subTest(kind=kind):
                self.setUp()
                open_state = self.root / "while-open.json"
                probe = wait_result(
                    run=[
                        [
                            sys.executable,
                            "-c",
                            "import shutil,sys;shutil.copy(*sys.argv[1:])",
                            str(self.state_dir / "demo.json"),
                            str(open_state),
                        ]
                    ],
                )
                self.waits(
                    [self.blocked(kind, question), probe, self.decided("answer", answer=answer)]
                )
                result = self.run_driver()

                (request_path,) = (self.run_dir / "t1").glob("request*.json")
                request = json.loads(request_path.read_text(encoding="utf-8"))
                self.assertEqual((request["unit"], request["event"]), ("t1", "decision"))
                self.assertEqual(request["reason"], "demo-t1 asked for a decision: " + question)
                self.assertEqual(request["status"], "resolved")
                (wake,) = self.wake_lines("decision")
                self.assertIn("demo-t1", wake)
                self.assertIn(question, wake)
                status = json.loads(open_state.read_text(encoding="utf-8"))["ticket_status"]["T1"]
                self.assertIn("decision pending: demo-t1", status)
                self.assertIn("Lead decision needed", result.stderr)
                self.assertIn(question, result.stderr)

                (resume,) = self.calls("resume")
                self.assertEqual(resume["args"]["name"], "demo-t1")
                brief = self.run_dir / "t1" / "answer.md"
                self.assertIn(str(brief), resume["args"]["task"])
                self.assertIn(answer, brief.read_text(encoding="utf-8"))
                self.assertEqual(self.spawned(), ["demo-t1"])

    @pytest.mark.spec("A worker that ends without a report is resumed once")
    def test_S11_a_failed_worker_is_one_request_by_state_and_message(self):
        """code-driven-orchestrator/S11"""
        self.waits(
            [
                report_wait("demo-t1", "failed", "worker terminal exited before completion"),
                report_wait(
                    "demo-t1",
                    "failed",
                    "worker terminal exited again",
                    id=resume_id("demo-t1", 1),
                ),
                self.decided("skip"),
            ]
        )
        self.run_driver()
        self.assertEqual(len(self.wakes()), 1, "the first end is resumed, the second asks the Lead")
        self.assertIn("terminal exited again", self.wake_lines()[0])

    def test_S11_retry_after_a_failed_gate_runs_one_more_fix_round(self):
        """code-driven-orchestrator/S11"""
        self.waits(
            [
                self.failing_report("t1"),
                self.failing_report("t1r1"),
                self.failing_report("t1r2"),
                self.decided("retry", unit="t1"),
            ]
        )
        self.run_driver()
        self.assertEqual(len(self.calls("resume")), 3)
        self.assertEqual(
            self.calls("resume")[2]["args"]["task"],
            "Read %s and follow it." % (self.run_dir / "t1r3" / "task.md"),
        )
        findings = json.loads((self.run_dir / "t1r3" / "findings.json").read_text(encoding="utf-8"))
        self.assertEqual((findings["source"], findings["attempt"]), ("verify", 3))
        self.assertEqual(
            (self.task("t1r3")["status"], self.task("t1r2")["status"]), ("ACTIVE", "RELEASED")
        )

    def test_S11_retry_resumes_a_live_worker_in_a_new_task_directory(self):
        """code-driven-orchestrator/S11"""
        self.waits([self.blocked(), self.decided("retry", reason="the database is back")])
        self.run_driver()
        resumes = self.calls("resume")
        self.assertEqual([r["args"]["name"] for r in resumes], ["demo-t1"])
        self.assertEqual(
            resumes[0]["args"]["task"],
            "Read %s and follow it." % (self.run_dir / "t1d1" / "task.md"),
        )
        text = (self.run_dir / "t1d1" / "task.md").read_text(encoding="utf-8")
        for needle in (
            "cannot reach the database",
            "the database is back",
            str(self.run_dir / "t1" / "task.md"),
            "t1d1",
        ):
            self.assertIn(needle, text)
        self.assertEqual(
            (self.task("t1d1")["status"], self.task("t1")["status"]), ("ACTIVE", "RELEASED")
        )
        self.assertEqual(self.spawned(), ["demo-t1"])

    def test_S11_retry_for_an_exited_worker_spawns_a_fresh_one(self):
        """code-driven-orchestrator/S11"""
        self.states({"demo-t1": "exited"})
        self.waits([self.blocked(), self.decided("retry")])
        self.run_driver()
        self.assertEqual(self.calls("resume"), [])
        self.assertEqual(self.spawned(), ["demo-t1", "demo-t1"])

    def test_S11_fresh_worker_replaces_a_live_pane_with_the_same_class(self):
        """code-driven-orchestrator/S11"""
        self.waits([self.blocked(), self.decided("fresh worker")])
        self.run_driver()
        self.assertEqual(self.calls("resume"), [])
        self.assertEqual([c["args"]["name"] for c in self.calls("stop")], ["demo-t1"])
        first, fresh = self.calls("spawn")[0]["args"], self.calls("spawn")[1]["args"]
        self.assertEqual(
            (fresh["name"], fresh["model"], fresh["effort"]),
            ("demo-t1", first["model"], first["effort"]),
        )
        self.assertIn(str(self.run_dir / "t1d1" / "task.md"), fresh["task"])
        self.assertEqual(self.task("t1d1")["status"], "ACTIVE")

    def test_S11_retry_one_class_up_spawns_a_fresh_worker_on_the_next_class(self):
        """code-driven-orchestrator/S11"""
        self.waits([self.blocked(), self.decided("retry one class up")])
        self.run_driver()
        first, fresh = self.calls("spawn")[0]["args"], self.calls("spawn")[1]["args"]
        self.assertEqual((first["model"], fresh["model"]), ("haiku", "sonnet"))
        self.assertEqual(self.task("t1d1")["packet"]["class"], "medium")
        self.assertEqual(self.task("t1d1")["packet"]["model"], "sonnet")

    def test_S11_mark_blocked_and_skip_close_the_unit_in_ledger_and_plan(self):
        """code-driven-orchestrator/S11"""
        for action, status in (("mark blocked", "BLOCKED"), ("skip", "SKIPPED")):
            with self.subTest(action=action):
                self.setUp()
                self.waits([self.blocked(), self.decided(action, reason="not needed")])
                self.run_driver()
                self.assertTrue(self.plan_status().startswith(status + " · "), self.plan_status())
                self.assertIn("not needed", self.plan_status())
                self.assertEqual(self.calls("resume"), [])
                self.assertEqual(self.spawned(), ["demo-t1"])
                self.assertEqual(self.task()["gate"], status.lower())

    def test_S11_the_lead_may_decide_one_unit_as_often_as_it_needs(self):
        """code-driven-orchestrator/S11"""
        self.waits(
            [
                self.blocked(),
                self.decided("retry"),
                self.blocked(text="still stuck", id=resume_id("demo-t1", 1)),
                self.decided("retry"),
                self.blocked(text="again", id=resume_id("demo-t1", 2)),
                self.decided("skip"),
            ]
        )
        self.run_driver()
        self.assertEqual(len(self.wake_lines("decision")), 3)
        self.assertEqual(self.spawned(), ["demo-t1"])
        self.assertEqual(self.task("t1d2")["gate"], "skipped")


class RequestPauseTests(DeciderFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.set_plan(("T1", "T3"))

    def assert_requested(self, needle):
        self.assertEqual(len(self.wake_lines("decision")), 1)
        self.assertIn(needle, self.wake_lines("decision")[0])

    def test_S12_a_waiting_unit_reads_decision_pending_while_the_others_keep_running(self):
        """code-driven-orchestrator/S12"""
        probe = wait_result(
            run=[
                [
                    sys.executable,
                    "-c",
                    "import sys,shutil;shutil.copy(sys.argv[1], sys.argv[2])",
                    str(self.state_dir / "demo.json"),
                    str(self.root / "open.json"),
                ]
            ]
        )
        self.waits([self.blocked(), probe, self.decided("skip")])
        self.run_driver()
        rows = json.loads((self.root / "open.json").read_text(encoding="utf-8"))["ticket_status"]
        self.assertTrue(rows["T1"].startswith("IN PROGRESS · decision pending: "), rows["T1"])
        self.assertEqual(rows["T3"], "IN PROGRESS")
        self.assertEqual(self.task("t3")["status"], "ACTIVE")

    def test_S12_a_decision_that_breaks_its_contract_raises_a_new_request(self):
        """code-driven-orchestrator/S12"""
        bad = self.run_dir / "t1" / "decision.json"
        resolve = wait_result(
            write=[
                [
                    str(bad),
                    json.dumps({"contract": 1, "action": "delete everything", "reason": "x"}),
                ]
            ]
        )
        resolve["run"] = [
            [
                sys.executable,
                "-c",
                "import json,sys;p=sys.argv[1];r=json.load(open(p));r.update(status='resolved',decision=sys.argv[2]);"
                "json.dump(r,open(p,'w'))",
                str(self.run_dir / "t1" / "request.json"),
                str(bad),
            ]
        ]
        self.waits([self.blocked(), resolve, self.decided("skip")])
        self.run_driver()
        self.assertEqual(len(self.wake_lines("decision")), 2)
        self.assertIn("decision.json", self.wake_lines("decision")[1])

    @pytest.mark.spec("Decisions match the request's contract")
    def test_S3_a_decision_the_driver_cannot_read_asks_the_lead_again_with_the_way_out(self):
        """A decision in a contract version this driver does not read: the Lead is asked again, naming the reason
        and the way out (restart the driver on the current code), and no decision is applied."""
        bad = self.run_dir / "t1" / "decision.json"
        resolve = wait_result(
            write=[[str(bad), json.dumps({"contract": 4, "action": "skip", "reason": "x"})]]
        )
        resolve["run"] = [
            [
                sys.executable,
                "-c",
                "import json,sys;p=sys.argv[1];r=json.load(open(p));r.update(status='resolved',decision=sys.argv[2]);"
                "json.dump(r,open(p,'w'))",
                str(self.run_dir / "t1" / "request.json"),
                str(bad),
            ]
        ]
        self.waits([self.blocked(), resolve, self.decided("skip")])
        self.run_driver()
        asked = json.loads((self.run_dir / "t1" / "request.2.json").read_text(encoding="utf-8"))
        self.assertIn("contract", asked["reason"])
        self.assertIn("restart", asked["reason"])
        self.assertEqual(len(self.wake_lines("decision")), 2)

    def test_S12_a_contract_error_raises_a_request_too(self):
        """code-driven-orchestrator/S12

        A hand-in that is not a report is refused to its sender twice before the Lead is asked."""
        self.waits(
            [
                *self.repeated(report_wait("demo-t1", "complete")),
                self.decided("skip"),
            ]
        )
        self.run_driver()
        self.assert_requested("refused 3 times")

    def test_S12_a_request_status_stays_one_line(self):
        """code-driven-orchestrator/S12"""
        self.waits([self.blocked(text="a | b\nc " + "x" * 400), self.decided("skip")])
        self.run_driver()
        self.assertEqual(len(self.wake_lines("decision")), 1)
        self.assertNotIn("\n", self.wake_lines("decision")[0])
        self.assertNotIn("\n", self.ticket_status("T1"))

    def test_S12_a_waiting_unit_neither_spins_the_loop_nor_gets_a_second_request(self):
        """code-driven-orchestrator/S12"""
        parked = wait_result([assignment("demo-t1", "blocked")])
        again = report_wait("demo-t1", "blocked", "still blocked")
        self.set_plan(("T1",))
        self.waits([self.blocked(), parked, again, parked, parked, self.decided("skip")])
        self.run_driver()
        self.assertEqual(len(self.wake_lines("decision")), 1)
        self.assertEqual(self.spawned(), ["demo-t1"])
        self.assertEqual(self.task()["gate"], "skipped")

    def test_S12_a_waiting_unit_counts_as_no_progress_so_the_loop_backs_off(self):
        """code-driven-orchestrator/S12"""
        spec = load_script()
        busy = wait_result(
            [assignment("demo-t1", "blocked"), assignment("demo-t3")], reason="timeout"
        )
        self.waits(
            [self.blocked()]
            + [busy] * 4
            + [self.decided("skip"), wait_result([assignment("demo-t3", "complete")])]
        )
        env = self.env()
        argv = ["orchestrate", *self.driver_args("--idle-interval", "30")]
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(sys, "argv", argv),
            recorded_idles(spec) as idles,
        ):
            spec.main()
        self.assertGreaterEqual(len(idles), 4)
        self.assertEqual(set(idles), {30})
        self.assertEqual(self.spawned(), ["demo-t1", "demo-t3"])


class PersonOwnedTests(DeciderFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.set_plan(("T1", "T4"))

    def test_S13_a_ready_person_owned_ticket_reads_needs_you_and_is_logged(self):
        """code-driven-orchestrator/S13"""
        self.run_driver()
        self.assertEqual(self.plan_status("T4"), "needs you: sign-off")
        self.assertIn("T4", self.attention_md())
        self.assertIn("sign-off", self.attention_md())
        self.assertEqual(self.spawned(), ["demo-t1"])
        self.assertEqual(self.plan_status("T1"), "IN PROGRESS")

    def test_S13_a_ready_person_owned_ticket_wakes_the_lead_once(self):
        """code-driven-orchestrator/S13"""
        # exit 1 on the restart: T1's worker was left idle with no report, so the drive strands that unit
        self.run_driver()
        self.run_driver(expect=1)
        person = [w for w in self.wakes() if w.get("kind") == "person"]
        self.assertEqual([w["unit"] for w in person], ["T4"], "one wake, not one per drive")
        self.assertIn("sign-off", person[0]["text"])

    def test_S13_it_waits_until_the_user_sets_it_complete(self):
        """code-driven-orchestrator/S13"""
        # exit 1 on every restart: T1's worker was left idle with no report, so each drive strands that unit; the
        # point here is T4, which waits for the person
        self.run_driver()
        self.run_driver(expect=1)
        self.assertEqual(self.plan_status("T4"), "needs you: sign-off")
        self.assertEqual(self.attention_md().count("sign-off"), 1)
        self.set_ticket_status("T4", "COMPLETE 2026-11-07")
        self.run_driver(expect=1)
        self.assertEqual(self.plan_status("T4"), "COMPLETE 2026-11-07")
        self.assertEqual(self.attention_md().count("sign-off"), 0)

    @pytest.mark.spec("Person tickets")
    def test_S4_attention_md_is_rebuilt_from_the_ledger_on_every_tick(self):
        """yaml-eec-gaps/S4"""
        self.run_driver()
        self.run_driver(expect=1)
        self.assertEqual(self.attention_md().count("T4"), 1)
        self.set_ticket_status("T4", "COMPLETE 2026-11-07")
        self.run_driver(expect=1)
        text = self.attention_md()
        self.assertNotIn("T4", text)
        self.assertTrue(text.startswith("# Needs you:"))
        self.assertEqual([x for x in text.splitlines() if x.startswith("- ")], [])

    def test_S13_a_person_ticket_with_open_blockers_stays_to_do(self):
        """code-driven-orchestrator/S13"""
        self.set_plan(
            ("T1", "T4"), mutate=lambda data: data["tickets"][1].update(blocked_by=["T1"])
        )
        self.run_driver()
        self.assertEqual(self.plan_status("T4"), "TO-DO")
        self.assertNotIn("- ", self.attention_md())


if __name__ == "__main__":
    unittest.main()


class ReviewerDecisionTests(GateFixture, unittest.TestCase):
    @pytest.mark.spec("A plan gap found in review goes to the Lead")
    def test_a_reviewer_decision_report_asks_the_lead_and_raises_no_fix_round(self):
        question = "What does an empty list return?"
        self.waits(
            [
                self.worker_done(tests=True),
                report_wait("demo-t1-review", "decision", text=question),
                self.skipped(),
            ]
        )
        self.run_driver()
        request = self.request("t1")
        self.assertIn(question, request["reason"])
        self.assertIn("demo-t1-review", request["reason"])
        self.assertNotIn("t1r1", self.ledger()["tasks"])
        self.assertEqual(self.calls("resume"), [])
        (wake,) = self.wake_lines("decision")
        self.assertIn(question, wake)
