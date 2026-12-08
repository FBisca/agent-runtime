"""One idle watchdog over every agent kind: a worker and a reviewer whose turn ended."""

import json
import unittest
from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_orchestrator.driver.watch import Attention
from fixtures import assignment, envelope, report_wait, resume_id, spawn_id, wait_result
from test_gates import GateFixture

pytestmark = pytest.mark.integration

REVIEWER = "demo-t1-review"


class SilentWorker(GateFixture, unittest.TestCase):
    def silent_worker(self, runtime_state="idle", nth=0):
        entry = assignment(
            "demo-t1", "working", runtime_state, id=resume_id("demo-t1", nth) if nth else None
        )
        return wait_result([entry])

    def progress(self, text):
        entry = assignment("demo-t1", "working", "working")
        return wait_result([entry], [envelope(entry, "progress", text)])

    @pytest.mark.spec("An agent whose turn ends without a hand-in is answered")
    def test_a_worker_whose_turn_ends_is_resumed_once_and_no_request_is_written(self):
        for runtime_state in ("idle", "done"):
            with self.subTest(runtime_state=runtime_state):
                self.setUp()
                finished = self.worker_done(tests=True)
                finished["assignments"][0]["assignment_id"] = resume_id("demo-t1")
                finished["messages"][0]["assignment_id"] = resume_id("demo-t1")
                self.waits([self.silent_worker(runtime_state), finished])
                self.run_driver("--idle-minutes", "0")
                (call,) = self.calls("resume")
                self.assertIn(
                    "You ended without a report; finish the task, then hand it in",
                    call["args"]["task"],
                )
                self.assertFalse((self.run_dir / "t1" / "request.json").exists())

    @pytest.mark.spec("An agent whose turn ends without a hand-in is answered")
    def test_a_resumed_worker_that_ends_again_asks_the_lead_once_with_its_last_progress(self):
        self.waits(
            [
                self.progress("PARTIAL: schema done, tests left"),
                self.silent_worker(),
                self.silent_worker(nth=1),
                self.silent_worker(nth=1),
                self.skipped(),
            ]
        )
        self.run_driver("--idle-minutes", "0")
        self.assertEqual(len(self.calls("resume")), 1)
        reason = self.request()["reason"]
        self.assertIn("demo-t1", reason)
        self.assertIn("PARTIAL: schema done, tests left", reason)
        self.assertEqual(len(self.wakes()), 1)


class LateReviewerComplete(GateFixture, unittest.TestCase):
    """An escalated reviewer's `complete` while its idle request is open (supersedes orchestrator-silent-idle/S13)."""

    def silent(self):
        return wait_result([assignment(REVIEWER, "working")])

    def gates(self):
        return [e["gate"][1] for e in self.run_events("state") if e["task"] == "t1"]

    @pytest.mark.spec("An agent whose turn ends without a hand-in is answered")
    def test_S10_a_complete_before_the_lead_decides_finishes_the_review_and_closes_the_request(
        self,
    ):
        """orchestrator-audit-fixes/S10"""
        self.waits([self.worker_done(tests=True)] + [self.silent()] * 4 + [self.reviewer_done()])
        self.run_driver("--idle-minutes", "0")
        self.assertEqual(self.run_events("escalation")[0]["cause"], "idle")
        self.assertIn("reviewed", self.gates())
        task = self.task()
        self.assertIn("reviewed_commit", task)
        self.assertEqual((task["status"], task["gate"]), ("COMPLETE", "done"))
        request = self.request()
        self.assertEqual(request["status"], "resolved")
        decision = json.loads((self.run_dir / "t1" / "decision.json").read_text(encoding="utf-8"))
        self.assertIn("worker", decision["reason"])
        self.assertEqual(len(self.wake_lines("decision")), 1)

    @pytest.mark.spec("An agent whose turn ends without a hand-in is answered")
    def test_S10_a_complete_after_the_lead_decided_is_ignored(self):
        """orchestrator-audit-fixes/S10 — the decision and the complete reach the driver in
        one wait, the decision first: the request is no longer undecided."""
        entry = assignment(REVIEWER, "complete")
        late = self.decide_step(
            "t1", "mark blocked", messages=[envelope(entry, "complete", text=self.review())]
        )
        late["write"] = [[str(self.run_dir / "t1" / "review.json"), self.review()]]
        self.waits([self.worker_done(tests=True)] + [self.silent()] * 4 + [late])
        self.run_driver("--idle-minutes", "0")
        task = self.task()
        self.assertEqual(task["gate"], "blocked")
        self.assertNotIn("reviewed_commit", task)
        self.assertNotIn("reviewed", self.gates())


class ReviewerAnswer(GateFixture, unittest.TestCase):
    """A request raised while the reviewer owed its review is answered to the reviewer, not the implementer."""

    ANSWER = "the cache is cleared on logout, so K1 is not a defect"

    def silent(self):
        return wait_result([assignment(REVIEWER, "working")])

    def answered(self, then, lost=False):
        """Waits up to the Lead's `answer` on the reviewer's idle request, then `then`; with `lost`, the reviewer's pane
        is gone by the time the answer is applied."""
        decision = self.decide_step("t1", "answer", "carry on", answer=self.ANSWER)
        if lost:
            decision["write"] = self.goes(REVIEWER)
        return [self.worker_done(tests=True)] + [self.silent()] * 4 + [decision] + then

    def resumed(self, name):
        return [c for c in self.calls("resume") if c["args"].get("name") == name]

    @pytest.mark.spec("A decision reaches its worker")
    def test_S9_an_answer_to_an_idle_reviewer_resumes_the_reviewer_not_the_implementer(self):
        """engine-gaps/S9"""
        finished = self.reviewer_done()
        finished["assignments"] = [assignment(REVIEWER, "complete", id=resume_id(REVIEWER))]
        finished["messages"] = [
            envelope(finished["assignments"][0], "complete", text=self.review())
        ]
        self.waits(self.answered([finished]))
        self.run_driver("--idle-minutes", "0")
        self.assertEqual(self.request()["event"], "idle")
        self.assertEqual(self.resumed("demo-t1"), [], "the implementer was not the one answered")
        (call,) = self.resumed(REVIEWER)
        self.assertIn(self.ANSWER, call["args"]["task"] + self.brief_text())
        task = self.task()
        self.assertEqual(task["review"]["assignment_id"], resume_id(REVIEWER))
        self.assertIn("reviewed_commit", task)
        self.assertEqual((task["status"], task["gate"]), ("COMPLETE", "done"))

    def brief_text(self):
        """What the answered reviewer is told: the messages the runtime was given for it, and its brief."""
        folder = Path(self.task()["review"]["dir"])
        sent = "".join(
            c["args"].get("task", "") for c in self.calls() if c["args"].get("name") == REVIEWER
        )
        return sent + "".join(p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.md")))

    @pytest.mark.spec("A decision reaches its worker")
    def test_S9_a_reviewer_whose_pane_is_gone_is_replaced_by_one_whose_brief_carries_the_answer(
        self,
    ):
        """engine-gaps/S9"""
        late = self.reviewer_done()
        late["assignments"] = [assignment(REVIEWER, "complete", id=spawn_id(REVIEWER, 2))]
        late["messages"] = [envelope(late["assignments"][0], "complete", text=self.review())]
        self.waits(self.answered([late], lost=True))
        self.run_driver("--idle-minutes", "0")
        self.assertEqual(self.resumed("demo-t1"), [])
        self.assertEqual(self.spawned().count(REVIEWER), 2, "a fresh reviewer replaced it")
        self.assertIn(self.ANSWER, self.brief_text())
        self.assertEqual(self.task()["review"]["assignment_id"], spawn_id(REVIEWER, 2))

    @pytest.mark.spec("A decision reaches its worker")
    def test_S9_a_refused_reviewer_resume_asks_again_and_the_next_answer_still_reaches_the_reviewer(
        self,
    ):
        """engine-gaps/S9"""
        (self.home / "refuse_resume.json").write_text(
            json.dumps({REVIEWER: "the pane is blocked on a login"}), encoding="utf-8"
        )
        again = self.decide_step("t1", "answer", "the pane is back", answer=self.ANSWER)
        again["write"] = [[str(self.home / "refuse_resume.json"), "{}"]]
        finished = self.reviewer_done()
        finished["assignments"] = [assignment(REVIEWER, "complete", id=resume_id(REVIEWER, 2))]
        finished["messages"] = [
            envelope(finished["assignments"][0], "complete", text=self.review())
        ]
        self.waits(self.answered([again, finished]))
        self.run_driver("--idle-minutes", "0")
        second = self.request_file(2)
        self.assertEqual((second["event"], second["status"]), ("handover", "resolved"))
        self.assertIn("reach demo-t1-review", second["reason"])
        self.assertIn("answer again once the pane works, or mark blocked or skip", second["reason"])
        self.assertEqual([o["action"] for o in second["menu"]], ["answer", "mark blocked", "skip"])
        self.assertEqual(self.resumed("demo-t1"), [], "the implementer was never answered")
        self.assertEqual(len(self.resumed(REVIEWER)), 2, "the refused resume and the retry")
        self.assertEqual((self.task()["status"], self.task()["gate"]), ("COMPLETE", "done"))

    def request_file(self, nth):
        path = self.run_dir / "t1" / ("request.json" if nth == 1 else "request.%d.json" % nth)
        return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.spec("An idle unit waiting on CI says so")
def test_S28_an_idle_unit_waiting_for_ci_with_no_checks_says_so_and_names_the_ways_out():
    from types import SimpleNamespace

    from agent_orchestrator.driver.watch import Attention

    task = {"gate": "ready-for-ci", "ci_state": "none"}
    reason = Attention.idle_reason(SimpleNamespace(plan_path="p.yaml"), task, "t1", 20, None, None)  # ty: ignore[invalid-argument-type]
    assert "no checks were reported on its pull request" in reason
    assert "--local-ci" in reason
    assert "skip" in reason


class PromptBlocked(GateFixture, unittest.TestCase):
    @pytest.mark.spec("A worker waiting on a prompt is named as such")
    def test_S27_a_terminal_blocked_worker_with_no_report_reads_as_waiting_on_a_prompt(self):
        self.waits(
            [
                wait_result([assignment("demo-t1", "blocked", "blocked")]),
                self.skipped(),
            ]
        )
        self.run_driver()
        reason = self.request()["reason"]
        self.assertIn("prompt", reason)
        self.assertIn("hc read", reason)

    @pytest.mark.spec("A worker waiting on a prompt is named as such")
    def test_S27_a_workers_own_blocked_report_keeps_its_own_wording(self):
        self.waits([report_wait("demo-t1", "blocked", "cannot reach the database"), self.skipped()])
        self.run_driver()
        reason = self.request()["reason"]
        self.assertIn("cannot reach the database", reason)
        self.assertNotIn("hc read", reason)


class PromptSettled(GateFixture, unittest.TestCase):
    def prompt(self):
        return wait_result([assignment("demo-t1", "blocked", "blocked")])

    @pytest.mark.spec("A worker waiting on a prompt is named as such")
    def test_a_prompt_request_expires_once_the_dialog_is_gone(self):
        working = wait_result([assignment("demo-t1", "working", "working")])
        self.waits([self.prompt(), working, working, self.worker_done(tests=True)])
        self.run_driver()
        self.assertEqual(self.request()["status"], "resolved")
        (wake,) = self.wake_lines("expired")
        self.assertIn("send no keys", str(wake))
        self.assertEqual(self.calls("resume"), [])

    @pytest.mark.spec("A worker waiting on a prompt is named as such")
    def test_a_complete_releases_its_own_prompt_request(self):
        self.waits([self.prompt(), self.worker_done(tests=True), self.reviewer_done()])
        self.run_driver()
        self.assertEqual(self.request()["status"], "resolved")
        self.assertEqual(self.wake_lines("held"), [])
        self.assertEqual(self.task()["gate"], "done")


class WatchedRun(Attention):
    """The idle watchdog over one unit, on an injected clock: what it asks the Lead and what it remembers."""

    def __init__(self, gate=None):
        self.args = SimpleNamespace(idle_minutes=20, working_minutes=30)
        self.ticks, self.working_since, self.requests = {}, {}, []
        self.now = 0
        self.task_record = {
            "status": "ACTIVE",
            "gate": gate,
            "packet": {"task_id": "t1", "worker": "demo-t1"},
        }
        self.plan_path = "p.yaml"

    def clock(self):
        return self.now

    def units(self):
        return {"t1": self.task_record}

    def unit_assignments(self, unit):
        return {spawn_id("demo-t1")}

    def log(self, *args, **kwargs):
        pass

    def request(self, task_id, kind, reason):
        self.requests.append(reason)

    def tick(self, minutes, runtime_state):
        self.now = minutes * 60
        self.idle_ticks([assignment("demo-t1", "working", runtime_state)])


@pytest.mark.spec("One idle watchdog")
def test_a_unit_quiet_for_idle_minutes_asks_the_lead_and_a_change_restarts_the_quiet_time():
    run = WatchedRun()
    run.tick(0, "idle")
    run.tick(19, "idle")
    assert run.requests == []
    run.tick(20, "idle")
    assert len(run.requests) == 1
    run.tick(25, "done")  # a change restarts the quiet time
    run.tick(44, "done")
    assert len(run.requests) == 1
    run.tick(45, "done")
    assert len(run.requests) == 2


@pytest.mark.spec("One idle watchdog")
def test_a_working_agent_is_not_counted_until_it_has_worked_for_working_minutes():
    run = WatchedRun()
    run.tick(0, "working")
    run.tick(29, "working")
    run.tick(40, "working")
    assert run.requests == []
    run.tick(61, "working")
    assert len(run.requests) == 1
    assert "working for 61 minutes" in run.requests[0]


@pytest.mark.spec("One idle watchdog")
def test_a_skipped_unit_loses_its_working_window_and_quiet_time():
    run = WatchedRun()
    run.tick(0, "working")
    run.tick(40, "working")
    assert run.working_since and run.ticks
    run.task_record["gate"] = "requested"
    run.tick(50, "working")
    assert run.working_since == {} and run.ticks == {}
    run.task_record["gate"] = None
    run.tick(60, "working")  # back at work: a fresh window, not the one it left
    run.tick(85, "working")
    assert run.requests == []
