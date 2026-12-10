"""A resume the runtime saw produce nothing: the drive reads the runtime's verdict, not its own screen reading.

`receive_events` answers a resumed attempt that produced no progress, no report and no turn advance with
`attention: "not_started"` and the way out in `next`, once its 60-second grace is past. The idle tick asks the
same question from screen freshness and answers it two ticks (20 minutes) later, so a worker whose pty write was
accepted and whose turn never moved was logged `waiting: agent` and then never escalated. The drive acts on the
verdict `receive_events` delivers, on the tick it arrives, and never logs such a worker as waiting on nothing.
"""

import itertools
import unittest
from unittest import mock

import pytest
from fixtures import assignment, load_script, report_wait, resume_id, spawn_id, wait_result
from test_gates import GateFixture

pytestmark = pytest.mark.integration

NOT_STARTED_NEXT = (
    "resume has not started: collect the worker's screen or stop it if no longer needed; "
    "the runtime never resends the task"
)


class NotStartedTests(GateFixture, unittest.TestCase):
    def resumed(self, verdict=True):
        """A wait step for the fix round's worker: it was resumed, its terminal is still live, its turn never
        advanced and it wrote nothing. With `verdict`, the runtime says what it decided about that."""
        entry = assignment("demo-t1", "working", "idle", id=resume_id("demo-t1", 1))
        if verdict:
            entry = dict(entry, attention="not_started", next=NOT_STARTED_NEXT)
        return wait_result([entry], reason="attention")

    def unit_ticks(self):
        return [e for e in self.run_events("idle") if e.get("unit") == "t1"]

    @pytest.mark.spec("Not-started attempts reach the Lead")
    def test_a_resumed_worker_that_never_started_is_named_on_the_tick_its_verdict_arrives(self):
        spec = load_script()
        moments = itertools.count(0, 600)  # the init reading, then ten minutes per tick
        self.waits([self.worker_done(), *(self.resumed() for _ in range(3)), self.skipped()])
        with mock.patch.object(spec.Driver, "clock", staticmethod(lambda: next(moments))):
            self.run_driver("--idle-minutes", "10")
        self.assertEqual(
            self.unit_ticks(),
            [],
            "the drive logged a worker the runtime had already decided about as waiting: %s"
            % (self.unit_ticks(),),
        )
        request = self.request("t1")
        self.assertEqual(request["event"], "not_started", request["reason"])
        self.assertIn("demo-t1", request["reason"])
        self.assertIn("not started", request["reason"])
        # the runtime's own sentence reaches the Lead, and so does the way out the driver owns
        self.assertIn("the runtime never resends the task", request["reason"])
        self.assertIn("look at its terminal", request["reason"])
        self.assertIn("fresh worker", request["reason"])
        self.assertEqual(len(self.wake_lines("decision")), 1, self.wake_lines())

    @pytest.mark.spec("Not-started attempts reach the Lead")
    def test_a_resumed_worker_that_reports_is_not_woken(self):
        spec = load_script()
        moments = itertools.count(0, 600)
        self.waits([self.worker_done(), self.worker_done("t1r1", tests=True)])
        with mock.patch.object(spec.Driver, "clock", staticmethod(lambda: next(moments))):
            self.run_driver("--idle-minutes", "10")
        self.assertEqual(self.unit_ticks(), [])
        self.assertFalse(
            (self.run_dir / "t1" / "request.json").exists(),
            "a resumed worker that advanced its turn and reported was asked about",
        )
        self.assertEqual(self.wake_lines("decision"), [])
        self.assertEqual(self.task("t1r1")["gate"], "reviewing")

    def reviewer_stuck(self, nth=1):
        """A wait step in which the runtime says the reviewer's nth start produced nothing."""
        entry = assignment("demo-t1-review", "working", "idle", id=spawn_id("demo-t1-review", nth))
        entry = dict(entry, attention="not_started", next=NOT_STARTED_NEXT)
        return wait_result([entry], reason="attention")

    def reviewer_spawns(self):
        return [c for c in self.calls("spawn") if c["args"]["name"] == "demo-t1-review"]

    @pytest.mark.spec("Not-started attempts reach the Lead")
    def test_a_reviewer_that_never_started_is_replaced_by_a_fresh_one_and_the_lead_is_not_asked(
        self,
    ):
        self.waits(
            [
                self.worker_done(tests=True),
                self.reviewer_stuck(),
                self.report_of_replacement(),
            ]
        )
        self.run_driver()
        spawns = self.reviewer_spawns()
        self.assertEqual(len(spawns), 2, "the stuck reviewer was not replaced by a fresh spawn")
        self.assertEqual(self.calls("stop")[0]["args"]["name"], "demo-t1-review")
        self.assertEqual(
            spawns[1]["args"]["task"], spawns[0]["args"]["task"]
        )  # the first-review brief
        self.assertFalse((self.run_dir / "t1" / "request.json").exists(), "the Lead was asked")
        self.assertEqual(self.wake_lines("decision"), [])
        self.assertEqual(self.unit_ticks(), [])

    def report_of_replacement(self):
        return report_wait(
            "demo-t1-review", "complete", text=self.review(), id=spawn_id("demo-t1-review", 2)
        )

    @pytest.mark.spec("Not-started attempts reach the Lead")
    def test_a_reviewer_already_replaced_that_never_started_again_reaches_the_lead(self):
        self.waits(
            [
                self.worker_done(tests=True),
                self.reviewer_stuck(1),
                self.reviewer_stuck(2),
                self.skipped(),
            ]
        )
        self.run_driver()
        self.assertEqual(len(self.reviewer_spawns()), 2, "a second replacement was started")
        request = self.request("t1")
        self.assertEqual(request["event"], "not_started", request["reason"])
        self.assertIn("demo-t1-review", request["reason"])
        self.assertIn(spawn_id("demo-t1-review", 2), request["reason"])
        self.assertIn("the runtime never resends the task", request["reason"])
        self.assertIn("look at its terminal", request["reason"])
        self.assertEqual(self.unit_ticks(), [])

    @pytest.mark.spec("Not-started attempts reach the Lead")
    def test_a_verdict_on_an_assignment_no_step_owns_ends_nothing(self):
        stray = dict(
            assignment("demo-t9", "working", "idle", id=spawn_id("demo-t9")),
            attention="not_started",
            next=NOT_STARTED_NEXT,
        )
        self.waits(
            [
                self.worker_done(tests=True),
                wait_result([stray], reason="attention"),
                self.reviewer_done(),
            ]
        )
        self.run_driver()
        self.assertNotIn("demo-t9", [c["args"]["name"] for c in self.calls("stop")])
        self.assertFalse((self.run_dir / "t1" / "request.json").exists())
        self.assertEqual(
            [c["args"]["name"] for c in self.calls("spawn")], ["demo-t1", "demo-t1-review"]
        )
