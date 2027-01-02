"""CI, merge and cleanup: wait-checks, the merge poll, COMPLETE and dependents, worker stop and worktree removal."""

import json
import os
import shutil
import sys
import unittest
from unittest import mock

import pytest
from agent_orchestrator import driver
from fixtures import (
    load_script,
    recorded_idles,
    report_wait,
    resume_id,
)
from test_gates import MAJOR, GateFixture

pytestmark = pytest.mark.integration

PR = "https://github.com/o/r/pull/7"


class MergeTests(GateFixture, unittest.TestCase):
    def commit(self, push=True):
        """Wait-step commands: commit the worker's test in its checkout, optionally push the branch."""
        wt = str(self.worktree)
        git = ["git", "-C", wt, "-c", "user.name=T", "-c", "user.email=t@example.invalid"]
        steps = [git + ["add", "."], git + ["commit", "-q", "-m", "work"]]
        return steps + (
            [["git", "-C", wt, "push", "-q", "origin", "HEAD:feat/demo-t1"]] if push else []
        )

    def worker_committed(self, push=True):
        step = self.worker_done(tests=True)
        step["run"] = self.commit(push)
        return step

    def test_S8_a_passing_review_polls_the_reports_pr_checks(self):
        """code-driven-orchestrator/S8"""
        self.waits([self.worker_done(tests=True), self.reviewer_done()])
        self.run_driver()
        self.assertTrue(self.checks_log())
        self.assertEqual(set(self.checks_log()), {PR})
        self.assertEqual(self.calls("resume"), [])

    def test_S8_a_failing_check_sends_the_failed_log_to_the_worker_as_a_fix_round(self):
        """code-driven-orchestrator/S8"""
        self.checks([("fail", "unit tests")])
        self.checks_after_fix(["green"])
        again = report_wait("demo-t1-review", "complete", id=resume_id("demo-t1-review"))
        again["write"] = [[str(self.run_dir / "t1" / "review.2.json"), self.review()]]
        self.waits(
            [
                self.worker_done(tests=True),
                self.reviewer_done(),
                self.worker_done("t1r1"),
                again,
            ]
        )
        self.run_driver()
        findings = json.loads((self.run_dir / "t1r1" / "findings.json").read_text(encoding="utf-8"))
        self.assertEqual((findings["source"], findings["attempt"]), ("ci", 1))
        self.assertEqual(
            [(i["check"], i["kind"]) for i in findings["items"]], [("unit tests", "blocking")]
        )
        self.assertIn(
            "FAILED STEP LOG TAIL", (self.run_dir / "t1r1" / "task.md").read_text(encoding="utf-8")
        )
        self.assertEqual(
            [r["args"]["name"] for r in self.calls("resume")], ["demo-t1", "demo-t1-review"]
        )
        self.assertEqual(self.task("t1")["report"]["review_rounds"], 1)
        # the fix round opened no PR of its own; the gate finds the unit's earlier one, and the reviewer's delta pass gates it
        self.assertEqual(self.task("t1r1")["status"], "COMPLETE")

    def test_S9_the_ticket_reads_awaiting_merge_until_gh_reports_it_merged(self):
        """code-driven-orchestrator/S9"""
        self.prs(["OPEN", "OPEN", "MERGED"])
        self.waits([self.worker_done(tests=True), self.reviewer_done()])
        self.run_driver()
        views = [c for c in self.gh_log() if c["argv"][:2] == ["pr", "view"]]
        self.assertGreaterEqual(len(views), 3)
        self.assertTrue(
            [c for c in views if "awaiting merge (%s)" % PR in c["plan"]],
            "the ticket never read awaiting merge",
        )
        status = self.ticket_status("T1")
        self.assertRegex(status, r"^COMPLETE \d{4}-\d\d-\d\d\b")
        self.assertIn("merged " + PR, status)
        self.assertEqual(self.task()["status"], "COMPLETE")
        self.assertTrue(self.checks_log())

    def test_S9_an_unmerged_pr_backs_off_instead_of_spinning_on_gh(self):
        """code-driven-orchestrator/S9"""
        self.prs(["OPEN"] * 6 + ["MERGED"])
        self.waits([self.worker_done(tests=True), self.reviewer_done()])
        spec = load_script()
        self.alias_state(self.plan)
        env = dict(
            os.environ,
            PATH=str(self.home) + os.pathsep + os.environ["PATH"],
            FAKE_RUNTIME_HOME=str(self.home),
            FAKE_PLAN=str(self.state_dir / "demo.json"),
            FAKE_CHECKOUT=str(self.worktree),
        )
        argv = ["orchestrate", *self.driver_args("--idle-interval", "30")]
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(sys, "argv", argv),
            recorded_idles(spec) as idles,
        ):
            spec.main()
        polls = len([c for c in self.gh_log() if c["argv"][:2] == ["pr", "view"]])
        self.assertEqual(polls, 8)
        # the fake wait returns at once, so every no-progress poll must be followed by the idle sleep
        self.assertGreaterEqual(len(idles), 3)
        self.assertEqual(set(idles), {30})
        self.assertEqual(self.task()["status"], "COMPLETE")

    def test_S9_a_merged_ticket_makes_its_dependents_dispatchable(self):
        """code-driven-orchestrator/S9"""
        self.set_plan(("T1", "T2"))
        self.prs(["OPEN", "MERGED"])
        self.waits([self.worker_done(tests=True), self.reviewer_done()])
        self.run_driver()
        self.assertEqual(self.spawned(), ["demo-t1", "demo-t1-review", "demo-t2"])
        self.assertEqual(self.ticket_status("T2"), "IN PROGRESS")

    def on_merged_view(self, act):
        """Run `act` when the driver first reads the PR as MERGED: the world as it is at the merge, not before."""
        real, fired = self.gh_process, []

        def process(argv, timeout=None, cwd=None):
            result = real(argv, timeout=timeout, cwd=cwd)
            if argv[:2] == ["pr", "view"] and "MERGED" in result.stdout and not fired:
                fired.append(1)
                act()
            return result

        self.gh_process = process

    @pytest.mark.spec("A merged unit completes")
    def test_S8_a_merged_pr_completes_when_the_checkout_is_gone(self):
        gone = str(self.worktree)
        self.prs(["OPEN", "MERGED"])
        self.on_merged_view(lambda: shutil.rmtree(gone))
        self.waits([self.worker_done(tests=True), self.reviewer_done()])
        self.run_driver()
        task = self.task()
        self.assertEqual(task["status"], "COMPLETE")
        self.assertIsNone(task["checkout_at_checkpoint"])
        logged = [
            e for e in self.run_events() if gone in json.dumps(e) and "checkout" in json.dumps(e)
        ]
        self.assertTrue(logged, "no log line names the missing checkout")
        self.assertNotEqual(task["gate"], "awaiting-merge")

    @pytest.mark.spec("A merged unit completes")
    def test_S9_cleanup_keeps_a_worktree_a_sibling_under_another_worker_still_uses(self):
        def edit_ledger(status):
            path = self.state_dir / "demo.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            if "t9" not in data["tasks"]:
                sibling = json.loads(json.dumps(data["tasks"]["t1"]))
                sibling["packet"].update(task_id="t9", worker="demo-other", unit="t9")
                data["tasks"]["t9"] = sibling
            data["tasks"]["t9"]["status"] = status
            path.write_text(json.dumps(data), encoding="utf-8")

        # the sibling exists only while cleanup decides, so the run can still end
        real_stop, real_mark = driver.Driver.stop_unit_agents, driver.Driver.mark

        def stop(this, unit, reason):
            real_stop(this, unit, reason)
            edit_ledger("ACTIVE")

        def mark(this, task_id, **fields):
            real_mark(this, task_id, **fields)
            if fields.get("gate") == "done":
                edit_ledger("RELEASED")

        self.prs(["OPEN", "MERGED"])
        self.waits([self.worker_committed(), self.reviewer_done()])
        with (
            mock.patch.object(driver.Driver, "stop_unit_agents", stop),
            mock.patch.object(driver.Driver, "mark", mark),
        ):
            self.run_driver()
        self.assertTrue(self.worktree.exists())
        self.assertIn("kept", self.task()["cleanup"])

    def test_S10_a_clean_pushed_checkout_is_stopped_and_removed_but_the_branch_stays(self):
        """code-driven-orchestrator/S10"""
        self.waits([self.worker_committed(), self.reviewer_done()])
        self.run_driver()
        self.assertEqual(
            sorted(c["args"]["name"] for c in self.calls("stop")), ["demo-t1", "demo-t1-review"]
        )
        self.assertFalse(self.worktree.exists())
        self.assertIn("feat/demo-t1", self.git(self.repo, "branch", "--list", "feat/demo-t1"))
        self.assertNotIn("demo-t1", self.git(self.repo, "worktree", "list"))
        self.assertEqual(self.task()["gate"], "done")

    def test_S10_a_dirty_checkout_is_left_in_place_with_the_reason_recorded(self):
        """code-driven-orchestrator/S10"""
        self.waits([self.worker_done(tests=True), self.reviewer_done()])
        self.run_driver()
        self.assertEqual(
            sorted(c["args"]["name"] for c in self.calls("stop")), ["demo-t1", "demo-t1-review"]
        )  # the panes stop, the files stay
        self.assertTrue(self.worktree.exists())
        self.assertIn("uncommitted", self.task()["cleanup"])

    def test_S10_unpushed_commits_are_left_in_place_with_the_reason_recorded(self):
        """code-driven-orchestrator/S10"""
        self.waits([self.worker_committed(push=False), self.reviewer_done()])
        self.run_driver()
        self.assertEqual(
            sorted(c["args"]["name"] for c in self.calls("stop")), ["demo-t1", "demo-t1-review"]
        )
        self.assertTrue(self.worktree.exists())
        self.assertIn("neither pushed nor merged", self.task()["cleanup"])

    def failing_removals(self, count):
        """`driver.run` whose first `count` `git worktree remove` calls fail the way a pane still writing makes
        them fail: some tracked files are already gone, then git stops."""
        real = driver.run
        left = [count]

        def run(argv, timeout=15):
            if argv[3:5] == ["worktree", "remove"] and left[0]:
                left[0] -= 1
                for tracked in self.git(self.worktree, "ls-files").split()[:1]:
                    (self.worktree / tracked).unlink(missing_ok=True)
                raise ValueError(
                    "error: failed to delete '%s': Directory not empty" % self.worktree
                )
            return real(argv, timeout=timeout)

        return mock.patch.object(driver, "run", run)

    @pytest.mark.spec("A merged worktree is removed after its panes settle")
    def test_the_worktree_is_removed_only_after_the_panes_settle(self):
        self.at_settle = self.worktree.exists
        self.waits([self.worker_committed(), self.reviewer_done()])
        self.run_driver("--settle-seconds", "10")
        self.assertEqual(self.pauses, [(10, True)])
        self.assertFalse(self.worktree.exists())
        self.assertEqual(self.task()["cleanup"], "panes stopped, worktree removed")

    @pytest.mark.spec("A merged worktree is removed after its panes settle")
    def test_a_failed_removal_is_retried_once_after_30_seconds(self):
        self.waits([self.worker_committed(), self.reviewer_done()])
        with self.failing_removals(1):
            self.run_driver()
        self.assertEqual([seconds for seconds, _ in self.pauses], [0, 30])
        self.assertFalse(self.worktree.exists())
        self.assertNotIn("demo-t1", self.git(self.repo, "worktree", "list"))
        self.assertEqual(self.task()["cleanup"], "panes stopped, worktree removed")

    @pytest.mark.spec("A merged worktree is removed after its panes settle")
    def test_a_removal_that_fails_twice_keeps_the_worktree_and_says_why(self):
        self.waits([self.worker_committed(), self.reviewer_done()])
        with self.failing_removals(2):
            self.run_driver()
        self.assertEqual([seconds for seconds, _ in self.pauses], [0, 30])
        self.assertTrue(self.worktree.exists())
        cleanup = self.task()["cleanup"]
        self.assertTrue(cleanup.startswith("kept: "), cleanup)
        self.assertIn("Directory not empty", cleanup)
        self.assertEqual(self.task()["status"], "COMPLETE")

    def test_D2_review_rounds_comes_from_the_drivers_gate_history_not_the_worker(self):
        """code-driven-orchestrator/S6"""
        self.waits(
            [
                self.worker_done(tests=True, report=self.report("t1", review_rounds=5)),
                self.reviewer_done(),
            ]
        )
        self.run_driver()
        self.assertEqual(self.task()["report"]["review_rounds"], 0)

    def test_a_blocking_review_never_reaches_the_ci_gate(self):
        """code-driven-orchestrator/S8"""
        review = self.review(verdict="block", major=[MAJOR])
        self.waits([self.worker_done(tests=True), self.reviewer_done(review)])
        self.run_driver()
        self.assertEqual(
            [e for e in self.run_events("round") if e.get("source") == "ci"], []
        )  # no CI fix round
        self.assertNotIn("ready-for-ci", [e["gate"][1] for e in self.run_events("state")])


if __name__ == "__main__":
    unittest.main()
