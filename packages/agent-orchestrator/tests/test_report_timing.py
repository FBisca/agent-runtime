"""The report timing: a worker whose turn ends without a report is resumed once; only its complete or, when it
ends again, the Lead's request moves it (An agent whose turn ends without a hand-in is answered)."""

import shlex
import unittest
from unittest import mock

import pytest
from fixtures import assignment, load_script, resume_id, wait_result
from test_gates import GateFixture

# Every test here runs the driver: these are integration tests.
pytestmark = pytest.mark.integration


class ReportTimingTests(GateFixture, unittest.TestCase):
    """One ticket, a worker whose turn ends; the report is on disk or it is not."""

    def turn_ended(self, resumed=False):
        """A wait step: the worker's turn ended without a message; `resumed` is the attempt the driver resumed."""
        name = "demo-t1"
        return wait_result(
            [assignment(name, "working", "idle", id=resume_id(name) if resumed else None)]
        )

    def worker_done(self, task_id="t1", tests=False, report=None, name="demo-t1", commit=None):
        """A wait step: the runtime delivers the worker's completion message."""
        del task_id, tests, report, commit  # this step carries no report and no test file
        return wait_result([assignment(name, "complete")])

    def answer(self):
        """A wait step: the Lead answers the open request. There is none when the driver did not ask, so the
        answer is allowed to fail: the run must end either way."""
        argv = self.decide_argv("t1", "skip", reason="because")
        return wait_result(
            run=[["sh", "-c", " ".join(shlex.quote(part) for part in argv) + " || true"]]
        )

    def asked(self):
        """The unit's request, or None: the driver asked nobody anything."""
        return (self.run_dir / "t1" / "request.json").exists()

    @pytest.mark.spec("An agent whose turn ends without a hand-in is answered")
    def test_S5_a_worker_whose_turn_ended_is_resumed_once_and_its_complete_moves_the_unit(self):
        """orchestrator-silent-idle/S5 — the first end is resumed, not asked about."""
        spec = load_script()
        done = GateFixture.worker_done(self, tests=True)
        done["assignments"][0]["assignment_id"] = resume_id("demo-t1")
        done["messages"][0]["assignment_id"] = resume_id("demo-t1")
        self.waits([self.turn_ended(), done, self.reviewer_done()])
        with mock.patch.object(spec.Driver, "clock", staticmethod(lambda: 0)):
            self.run_driver("--idle-minutes", "10")
        self.assertEqual(len(self.calls("resume")), 1)
        self.assertFalse(self.asked(), "a worker that ended once was asked about at once")
        self.assertEqual(self.run_events("escalation"), [])
        self.assertEqual(self.task()["gate"], "done")

    @pytest.mark.spec("An agent whose turn ends without a hand-in is answered")
    def test_S5_a_worker_that_ends_again_is_asked_about_by_the_driver(self):
        """orchestrator-silent-idle/S5"""
        self.waits(
            [self.turn_ended(), self.turn_ended(resumed=True), self.turn_ended(resumed=True)]
            + [self.skipped()]
        )
        self.run_driver("--idle-minutes", "0")
        request = self.request()
        self.assertEqual(request["event"], "exited")
        self.assertIn("demo-t1", request["reason"])
        self.assertEqual(len(self.wake_lines("decision")), 1)
        self.assertEqual(self.task().get("gate"), "skipped", self.task())


if __name__ == "__main__":
    unittest.main()
