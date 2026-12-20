"""The hand-in: a report that arrives as the text of the worker's `report` call is validated at once, refused back to
the worker that sent it with the exact errors, and recorded as an event."""

import importlib.util
import json
import shlex
import sys
import unittest
from unittest import mock

import pytest
from agent_orchestrator.driver.handoff import read_hand_in
from fixtures import REPO, report_wait, resume_id, spawn_id
from test_reuse import ReuseFixture

pytestmark = pytest.mark.integration


class HandInTests(ReuseFixture, unittest.TestCase):
    def amended(self, **over):
        return json.dumps(dict(json.loads(self.report("t1")), **over))

    def corrected(self, task_id="t1", nth=1):
        """A wait step: the warned worker hands in a report the driver accepts, under the assignment the refusal resumed."""
        return report_wait(
            "demo-t1", "complete", text=self.report(task_id), id=resume_id("demo-t1", nth)
        )

    def request_files(self):
        return sorted((self.run_dir / "t1").glob("request*.json"))

    def refusals(self):
        return self.run_events("report-refused")

    @pytest.mark.spec("A refused hand-in goes back to its sender")
    def test_a_report_with_an_unknown_field_is_refused_to_its_sender_with_the_exact_error(self):
        bad = self.amended(remaining=["the other ticket's work"])
        self.waits(
            [self.worker_done(tests=True, report=bad), self.corrected(), self.reviewer_done()]
        )
        result = self.run_driver()
        self.assertEqual(json.loads(result.stdout)["errors"], [])
        self.assertEqual(self.run_events("error"), [])
        self.assertEqual(self.request_files(), [], "a refusal never becomes a Lead request")
        (resume,) = self.calls("resume")
        self.assertEqual(resume["args"]["name"], "demo-t1")
        self.assertIn("remaining", resume["args"]["task"])
        self.assertIn("agent-runtime `report` call", resume["args"]["task"])
        (refused,) = self.refusals()
        self.assertIn("remaining", refused["reason"])
        self.assertIn("remaining", refused["payload"])
        self.assertEqual(self.task()["gate"], "done", "the corrected hand-in was gated as usual")
        self.assertEqual([e["report"]["task_id"] for e in self.run_events("report")], ["t1"])

    def found_by_the_permission_hook(self, spawn):
        """Whether the hook that judges a worker's prompts finds this run from the command that started the worker."""
        source = REPO / "hooks" / "permission_request.py"
        spec = importlib.util.spec_from_file_location("permission_request", source)
        assert spec and spec.loader
        hook = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "path", [str(source.parent), *sys.path]):
            spec.loader.exec_module(hook)
            launch = {"argv": ["/bin/zsh", "-lc", "claude %s" % shlex.quote(spawn["task"])]}
            return str(self.run_dir) in hook.run_dirs("demo", launch)

    @pytest.mark.spec("A fresh spawn never lands on a live pane")
    def test_a_fresh_worker_that_gets_a_refusal_is_told_where_its_work_is(self):
        """The refused worker's terminal is gone, so its replacement has read nothing yet."""
        refused = self.fix_report()
        refused["write"][0][1] = "not JSON"
        refused["write"] += self.goes("demo-t1")
        corrected = report_wait(
            "demo-t1", "complete", text=self.report("t1r1"), id=spawn_id("demo-t1", 2)
        )
        blocked = self.reviewer_done(self.review(items=[self.blocking()]))
        self.waits([self.worker_done(tests=True), blocked, refused, corrected, self.re_review()])
        self.run_driver()
        first, fresh = [c["args"] for c in self.calls("spawn") if c["args"]["name"] == "demo-t1"]
        self.assertNotIn("fresh agent", first["task"])
        self.assertIn("Your hand-in was refused", fresh["task"])
        for brief in ("t1/task.md", "t1r1/task.md", "t1r1/findings.json"):
            with self.subTest(brief):
                self.assertIn(" %s/%s" % (self.run_dir, brief), fresh["task"])
        for spawn in (first, fresh):
            with self.subTest("the permission hook", task=spawn["task"][:20]):
                self.assertTrue(self.found_by_the_permission_hook(spawn))
        self.assertEqual(self.task("t1r1")["gate"], "done")

    @pytest.mark.spec("A refused hand-in goes back to its sender")
    def test_text_that_is_not_json_and_another_tasks_report_are_refused_the_same_way(self):
        self.waits(
            [
                self.worker_done(tests=True, report="complete - see run directory"),
                report_wait(
                    "demo-t1", "complete", text=self.report("t9"), id=resume_id("demo-t1", 1)
                ),
                self.corrected(nth=2),
                self.reviewer_done(),
            ]
        )
        self.run_driver()
        reasons = [r["reason"] for r in self.refusals()]
        self.assertIn("not the report JSON", reasons[0])
        self.assertIn("t9", reasons[1])
        self.assertEqual(self.request_files(), [])
        self.assertEqual(self.task()["gate"], "done")

    @pytest.mark.spec("A refused hand-in goes back to its sender")
    def test_a_report_naming_a_commit_other_than_the_branch_head_is_refused(self):
        stale = self.amended(head="1234567")
        self.waits(
            [self.worker_done(tests=True, report=stale), self.corrected(), self.reviewer_done()]
        )
        self.run_driver()
        (refused,) = self.refusals()
        self.assertIn("1234567", refused["reason"])
        self.assertIn("HEAD", refused["reason"])
        self.assertEqual(self.request_files(), [])

    @pytest.mark.spec("A refused hand-in goes back to its sender")
    def test_a_report_with_several_problems_is_refused_naming_each_of_them(self):
        """S25"""
        bad = self.amended(remaining=["x"], summary="", checks=[{"command": "t", "outcome": "ok"}])
        self.waits(
            [self.worker_done(tests=True, report=bad), self.corrected(), self.reviewer_done()]
        )
        self.run_driver()
        (refused,) = self.refusals()
        for named in ("remaining", "summary", "outcome"):
            self.assertIn(named, refused["reason"])

    @pytest.mark.spec("A refused hand-in goes back to its sender")
    def test_the_third_refusal_asks_the_lead(self):
        bad = self.amended(contract=4)
        self.waits([*self.repeated(self.worker_done(report=bad)), self.skipped()])
        self.run_driver()
        self.assertEqual(len(self.calls("resume")), 2, "the sender was warned twice, no more")
        self.assertEqual(len(self.refusals()), 3)
        self.assertEqual(self.request()["event"], "report")
        self.assertIn("contract", self.request()["reason"])

    @pytest.mark.spec("A report is handed in through the runtime")
    def test_a_failed_check_and_notes_are_accepted_and_the_notes_are_recorded(self):
        report = self.amended(
            checks=[{"command": "pytest", "outcome": "failed", "reason": "flaky"}],
            notes=["the cache is never cleared"],
        )
        self.waits([self.worker_done(tests=True, report=report), self.reviewer_done()])
        self.run_driver()
        self.assertEqual(self.refusals(), [])
        self.assertEqual(self.task()["gate"], "done")
        (event,) = self.run_events("report")
        self.assertEqual(event["report"]["notes"], ["the cache is never cleared"])

    @pytest.mark.spec("A report is handed in through the runtime")
    def test_a_blocked_report_goes_to_the_lead_with_its_blocker(self):
        blocked = self.amended(status="BLOCKED", blocker="needs the staging database")
        self.waits([self.worker_done(report=blocked), self.skipped()])
        self.run_driver()
        self.assertEqual(self.request()["event"], "blocked")
        self.assertIn("needs the staging database", self.request()["reason"])
        self.assertEqual(self.refusals(), [])


@pytest.mark.spec("A report is handed in through the runtime")
def test_the_plan_close_lists_the_notes_the_run_recorded(tmp_path):
    from types import SimpleNamespace

    from agent_orchestrator import events
    from agent_orchestrator.driver.archive import Archive

    log = tmp_path / "events.jsonl"
    events.append(log, "report", unit="t1", report={"notes": ["the cache is\nnever cleared"]})
    events.append(log, "report", unit="t2", report={"notes": []})
    events.append(log, "overlap", unit="t2", file="a.json", ticket="T3", text="a.json is listed")
    text = Archive._run_notes(SimpleNamespace(run_dir=tmp_path))  # ty: ignore[invalid-argument-type]
    assert "- t1: the cache is never cleared" in text
    assert "- t2: a.json is listed" in text
    assert (
        Archive._run_notes(SimpleNamespace(run_dir=tmp_path / "none"))  # ty: ignore[invalid-argument-type]
        == ""
    )


class CutShortTests(unittest.TestCase):
    @pytest.mark.spec("A refused hand-in goes back to its sender")
    def test_a_hand_in_that_ends_with_an_object_open_says_so(self):
        report, error = read_hand_in({}, "t1", '{"task_id": "t1", "covers": {"S1": "a::b"}')
        self.assertIsNone(report)
        self.assertIn("ends before", error)
        self.assertIn("still open", error)
