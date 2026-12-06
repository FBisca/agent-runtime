"""The pull request and CI loop: a draft PR polled during review, `gh pr ready` after the last pass, checks and merge
polled without blocking, slots freed while a PR waits for merge, branch updates and conflicts, early merges, idle ticks."""

import argparse
import contextlib
import itertools
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import fake_gh
import pytest
from agent_orchestrator import ci_log
from agent_orchestrator.driver.pull import Pull
from fixtures import (
    assignment,
    load_script,
    report_wait,
    resume_id,
    spawn_id,
    wait_result,
)
from test_gates import MAJOR, GateFixture

pytestmark = pytest.mark.integration

PR = "https://github.com/o/r/pull/7"
PR9 = "https://github.com/o/r/pull/9"


class PrFixture(GateFixture):
    def flip(self, step, name, content):
        """The Lead's world changes during this wait step: a fake gh file is rewritten."""
        step.setdefault("write", []).append([str(self.home / name), json.dumps(content)])
        return step

    def working(self, name="demo-t1", runtime_state=None, id=None):
        return wait_result([assignment(name, "working", runtime_state, id=id)])

    def rounds_of(self, source):
        return [e for e in self.run_events("round") if e.get("source") == source]

    def unit_spawned(self):
        """The agents of this unit: the archive is another unit's business."""
        return [name for name in self.spawned() if name.startswith("demo-t1")]


class DraftTests(PrFixture, unittest.TestCase):
    def test_S20_the_first_report_leaves_a_draft_pr_and_its_checks_are_polled_during_review(self):
        """orchestrate-lean-loop/S20"""
        self.born_ready()  # the worker opened it ready for review: the driver turns it back into a draft
        self.prs(["OPEN", "OPEN", "MERGED"])
        self.waits(
            [
                self.worker_done(tests=True),
                self.working("demo-t1-review", id=spawn_id("demo-t1-review")),
                self.reviewer_done(),
            ]
        )
        self.run_driver()
        self.assertEqual(self.gh_calls("pr", "ready")[0], ["pr", "ready", PR, "--undo"])
        self.assertIn("draft", (self.run_dir / "t1" / "task.md").read_text(encoding="utf-8"))
        during = [e for e in self.run_events("ci") if e["gate"] == "reviewing"]
        self.assertTrue(during, "no checks were polled while the reviewer worked")
        self.assertEqual(self.task()["status"], "COMPLETE")

    def test_S20_a_pr_that_is_already_a_draft_is_left_alone(self):
        """orchestrate-lean-loop/S20"""
        self.waits([self.worker_done(tests=True), self.reviewer_done()])
        self.run_driver()
        self.assertNotIn(["pr", "ready", PR, "--undo"], self.gh_calls("pr", "ready"))

    def test_S20_gh_pr_ready_runs_after_the_last_review_passes_with_green_checks(self):
        """orchestrate-lean-loop/S20"""
        self.waits(
            [
                self.worker_done(tests=True),
                self.reviewer_done(self.review(verdict="block", major=[MAJOR])),
                self.worker_done("t1r1"),
                self.reviewer_done_again(self.review2()),
            ]
        )
        self.run_driver()
        ready = [c for c in self.gh_log() if c["argv"][:2] == ["pr", "ready"]]
        self.assertEqual([c["argv"] for c in ready], [["pr", "ready", PR]])
        states = [
            json.loads(line) for line in ready[0]["events"] if json.loads(line)["kind"] == "state"
        ]
        self.assertEqual(
            states[-1]["gate"][1], "ready-for-ci"
        )  # the review passed and the checks were green
        self.assertEqual([e["source"] for e in self.run_events("round")], ["review"])
        self.assertEqual(self.task("t1r1")["status"], "COMPLETE")

    def test_S20_a_unit_that_never_passes_review_is_never_marked_ready(self):
        """orchestrate-lean-loop/S20"""
        block = self.review(verdict="block", major=[MAJOR])
        self.waits(
            [
                self.worker_done(tests=True),
                self.reviewer_done(block),
                self.worker_done("t1r1"),
                self.reviewer_done_again(block),
                self.worker_done("t1r2"),
                self.reviewer_done_again(block, 3),
                self.skipped(),
            ]
        )
        self.run_driver("--max-fix-rounds", "2")
        self.assertEqual(self.gh_calls("pr", "ready"), [])

    def reviewer_done_again(self, review=None, nth=2):
        """The same reviewer, resumed for a delta re-review; its file is the next review.json."""
        name = "demo-t1-review"
        step = report_wait(name, "complete", id=resume_id(name, nth - 1))
        path = "review.json" if nth == 1 else "review.%d.json" % nth
        step["write"] = [[str(self.run_dir / "t1" / path), review or self.review()]]
        return step


class ChecksTests(PrFixture, unittest.TestCase):
    def test_S21_no_checks_yet_and_running_checks_are_polled_again_without_a_fix_round(self):
        """orchestrate-lean-loop/S21"""
        self.checks(["none", "pending", "none", "pending", "green"])
        self.waits(
            [self.worker_done(tests=True), self.reviewer_done(), self.working(), self.working()]
        )
        self.run_driver()
        polls = self.gh_calls("pr", "checks")
        self.assertGreaterEqual(len(polls), 5)
        self.assertTrue(all(p[3:] == ["--json", "name,bucket,link,description"] for p in polls))
        self.assertEqual(self.run_events("round"), [])
        self.assertEqual(self.calls("resume"), [])
        self.assertEqual(
            [e["state"] for e in self.run_events("ci")][:3], ["none", "pending", "none"]
        )
        self.assertEqual(self.task()["status"], "COMPLETE")

    def test_S21_a_failed_check_after_the_review_is_a_ci_fix_round_with_the_failed_log(self):
        """orchestrate-lean-loop/S21"""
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
        item = findings["items"][0]
        self.assertEqual((item["check"], item["kind"], item["exit"]), ("unit tests", "blocking", 1))
        self.assertIn("FAILED STEP LOG TAIL for run 77", item["excerpt"])
        self.assertEqual(self.gh_calls("run", "view")[0], ["run", "view", "77", "--log-failed"])

    @pytest.mark.spec("A pending CI log is not a finding")
    def test_S4_a_failing_check_whose_run_is_in_progress_stays_pending_until_its_log_is_readable(
        self,
    ):
        """driver-invariants/S4"""
        placeholder = "run 77 is still in progress; logs will be available when it is complete"
        real = "unit tests\tRun pytest\t2026-11-10T10:00:00Z assert 1 == 2"
        self.checks([("fail", "unit tests"), ("fail", "unit tests")])
        self.checks_after_fix(["green"])
        (self.home / "run-view.json").write_text(
            json.dumps([[0, placeholder, ""]] * ci_log.ATTEMPTS + [[0, real, ""]]),
            encoding="utf-8",
        )
        again = report_wait("demo-t1-review", "complete", id=resume_id("demo-t1-review"))
        again["write"] = [[str(self.run_dir / "t1" / "review.2.json"), self.review()]]
        self.waits(
            [
                self.worker_done(tests=True),
                self.reviewer_done(),
                self.working(),
                self.worker_done("t1r1"),
                again,
            ]
        )
        self.run_driver()
        self.assertEqual(
            [e["state"] for e in self.run_events("ci")][:2],
            ["pending", "failed"],
            "a failing check whose log is still a placeholder is not a verdict",
        )
        self.assertIn("demo-t1", [c["args"]["name"] for c in self.calls("resume")])
        self.assertEqual(
            self.gh_calls("run", "view"),
            [["run", "view", "77", "--log-failed"]] * (ci_log.ATTEMPTS + 1),
            "the placeholder is re-read within the poll round, then the findings reuse that read",
        )
        findings = json.loads((self.run_dir / "t1r1" / "findings.json").read_text(encoding="utf-8"))
        excerpt = findings["items"][0]["excerpt"]
        self.assertIn("assert 1 == 2", excerpt)
        self.assertNotIn("still in progress", excerpt)
        self.assertNotIn("still in progress", json.dumps(findings))

    @pytest.mark.spec("A pending CI log is not a finding")
    def test_S4_a_readable_failed_log_that_quotes_the_placeholder_is_not_a_placeholder(self):
        """driver-invariants/S4"""
        # A readable log that merely mentions the sentence must escalate: only the answer itself is the placeholder.
        real = (
            "unit tests\tRun pytest\t2026-11-10T10:00:00Z assert 1 == 2\n"
            "unit tests\tRun pytest\t2026-11-10T10:00:00Z run 77 is still in progress; logs will be available when it is complete"
        )
        self.checks([("fail", "unit tests")])
        self.checks_after_fix(["green"])
        (self.home / "run-view.json").write_text(json.dumps([[0, real, ""]]), encoding="utf-8")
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
        self.assertEqual([e["state"] for e in self.run_events("ci")][:1], ["failed"])
        self.assertIn("demo-t1", [c["args"]["name"] for c in self.calls("resume")])
        findings = json.loads((self.run_dir / "t1r1" / "findings.json").read_text(encoding="utf-8"))
        self.assertIn("assert 1 == 2", findings["items"][0]["excerpt"])

    @pytest.mark.spec("CI findings are capped per job")
    def test_S10_several_failing_checks_with_long_logs_carry_only_their_own_capped_excerpt(self):
        def job(name, marker):
            return "\n".join(
                "%s\tRun step\t2026-11-10T10:00:00Z %s line %d" % (name, marker, number)
                for number in range(4000)
            )

        run_log = job("unit tests", "UNIT") + "\n" + job("lint", "LINT")
        real = fake_gh.process

        def answer(argv, timeout=None):
            if argv[:2] == ["run", "view"]:
                return fake_gh.Completed(argv, 0, run_log)
            return real(argv, timeout=timeout)

        self.checks([("fail", "unit tests", "lint")])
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
        with mock.patch.object(fake_gh, "process", side_effect=answer):
            self.run_driver()
        findings_path = self.run_dir / "t1r1" / "findings.json"
        self.assertLess(findings_path.stat().st_size, 64 * 1024)
        items = {
            item["check"]: item
            for item in json.loads(findings_path.read_text(encoding="utf-8"))["items"]
        }
        self.assertEqual(set(items), {"unit tests", "lint"})
        self.assertNotEqual(items["unit tests"]["log_path"], items["lint"]["log_path"])
        for check, marker, other in (("unit tests", "UNIT", "LINT"), ("lint", "LINT", "UNIT")):
            item = items[check]
            self.assertIn(marker + " line 3999", item["excerpt"])
            self.assertNotIn(other, item["excerpt"])
            self.assertLess(len(item["excerpt"]), 4096)
            with open(item["log_path"], encoding="utf-8") as log:
                full = log.read()
            self.assertIn(marker + " line 0\n", full)
            self.assertIn(marker + " line 3999", full)
            self.assertNotIn(other, full)

    def test_S21_a_second_unit_goes_on_while_the_first_waits_for_its_checks(self):
        """orchestrate-lean-loop/S21"""
        self.set_plan(("T1", "T3"))
        self.checks(["pending"], pr=7)
        self.checks(["green"], pr=9)
        first = self.worker_done(tests=True)
        third = self.worker_done(
            "t3",
            name="demo-t3",
            report=self.report("t3", pr=PR9, covers={"S3": ["src/c/test_c.py::test_c"]}),
        )
        third["write"].append(
            [
                str(self.root / "repo.worktrees" / "demo-t3" / "src" / "c" / "test_c.py"),
                'def test_c():\n    """S3"""\n',
            ]
        )
        review3 = report_wait("demo-t3-review", "complete")
        review3["write"] = [[str(self.run_dir / "t3" / "review.json"), self.review()]]
        release = self.flip(self.working(), "checks-7.json", [[0, json.dumps(self.GREEN), ""]])
        self.waits([first, third, self.reviewer_done(), review3, release])
        self.run_driver()
        ready = self.wake_lines("pr-ready")
        self.assertEqual([line.split(":")[0] for line in ready], ["pr-ready t3", "pr-ready t1"])
        self.assertEqual(self.run_events("round"), [])


class SlotTests(PrFixture, unittest.TestCase):
    def test_S22_a_unit_waiting_for_merge_does_not_count_toward_max_workers(self):
        """orchestrate-lean-loop/S22"""
        self.set_plan(("T1", "T3"))
        self.prs(["OPEN"])
        blocked = report_wait("demo-t3", "blocked", text="stop here")
        self.flip(blocked, "prs.json", ["MERGED"])
        self.waits(
            [
                self.worker_done(tests=True),
                self.reviewer_done(),
                blocked,
                self.decide_step("t3", "skip"),
            ]
        )
        self.run_driver("--max-workers", "1")
        self.assertEqual(self.spawned(), ["demo-t1", "demo-t1-review", "demo-t3"])
        third = next(c for c in self.calls("spawn") if c["args"]["name"] == "demo-t3")
        trail = [json.loads(line) for line in third["events"]]
        awaiting = [
            e
            for e in trail
            if e["kind"] == "state" and e["task"] == "t1" and e["gate"][1] == "awaiting-merge"
        ]
        done = [
            e
            for e in trail
            if e["kind"] == "state" and e["task"] == "t1" and e["gate"][1] in ("cleanup", "done")
        ]
        self.assertTrue(
            awaiting and not done,
            "t3 was dispatched before t1 waited for its merge, or after it merged",
        )

    def test_S22_a_unit_still_in_review_holds_its_slot(self):
        """orchestrate-lean-loop/S22"""
        self.set_plan(("T1", "T3"))
        self.waits(
            [
                self.worker_done(tests=True),
                self.working("demo-t1-review", id=spawn_id("demo-t1-review")),
            ]
        )
        self.run_driver("--max-workers", "1")
        self.assertEqual(self.spawned(), ["demo-t1", "demo-t1-review"])


class BranchTests(PrFixture, unittest.TestCase):
    BEHIND = {"state": "OPEN", "mergeStateStatus": "BEHIND", "mergeable": "MERGEABLE"}
    DIRTY = {"state": "OPEN", "mergeStateStatus": "DIRTY", "mergeable": "CONFLICTING"}

    @pytest.mark.spec("A pull request that is behind is updated")
    def test_S23_a_pr_behind_base_is_updated_and_needs_no_review(self):
        """orchestrate-lean-loop/S23"""
        self.prs([self.BEHIND, "OPEN", "MERGED"])
        self.waits([self.worker_done(tests=True), self.reviewer_done()])
        self.run_driver()
        self.assertEqual(self.gh_calls("pr", "update-branch"), [["pr", "update-branch", PR]])
        self.assertEqual(self.unit_spawned(), ["demo-t1", "demo-t1-review"])
        self.assertEqual(self.calls("resume"), [])
        self.assertEqual(self.run_events("round"), [])
        self.assertEqual([e["outcome"] for e in self.run_events("update-branch")], ["updated"])
        self.assertEqual(self.task()["status"], "COMPLETE")

    @pytest.mark.spec("A conflicting pull request is rebased")
    def test_S23_a_conflict_gives_a_fresh_worker_a_rebase_task_then_a_delta_re_review(self):
        """orchestrate-lean-loop/S23"""
        self.updates(
            [[1, "GraphQL: Cannot update PR branch due to conflicts (updatePullRequestBranch)"]]
        )
        self.prs([self.BEHIND, self.DIRTY, "OPEN", "MERGED"])
        rebased = report_wait("demo-t1", "complete", id=spawn_id("demo-t1", 2))
        rebased["write"] = [[str(self.run_dir / "t1r1" / "report.json"), self.report("t1r1")]]
        rebased["run"] = self.fix_commit()  # the rebase moved the head
        again = report_wait("demo-t1-review", "complete", id=resume_id("demo-t1-review"))
        again["write"] = [[str(self.run_dir / "t1" / "review.2.json"), self.review()]]
        self.waits([self.worker_done(tests=True), self.reviewer_done(), rebased, again])
        self.run_driver()
        self.assertEqual(
            self.unit_spawned(), ["demo-t1", "demo-t1-review", "demo-t1"]
        )  # the rebase worker is fresh
        self.assertEqual(
            [r["args"]["name"] for r in self.calls("resume")], ["demo-t1-review"]
        )  # the reviewer is the same one
        findings = json.loads((self.run_dir / "t1r1" / "findings.json").read_text(encoding="utf-8"))
        self.assertEqual(findings["source"], "conflict")
        self.assertIn("conflicts", findings["items"][0]["excerpt"])
        brief = (self.run_dir / "t1r1" / "task.md").read_text(encoding="utf-8")
        self.assertIn("rebase", brief)
        self.assertEqual(
            [e["source"] for e in self.run_events("round")], ["conflict"]
        )  # the conflict counts as a round
        self.assertEqual(self.ledger()["rounds"]["t1"], 1)
        (resumed,) = [c for c in self.calls("resume") if c["args"]["name"] == "demo-t1-review"]
        self.assertIn("Re-review T1", resumed["args"]["task"])
        self.assertEqual(self.task("t1r1")["status"], "COMPLETE")

    @pytest.mark.spec("A conflicting pull request is rebased")
    def test_S23_a_conflict_past_the_fix_round_cap_goes_to_the_lead(self):
        """orchestrate-lean-loop/S23"""
        self.updates([[1, "Cannot update PR branch due to conflicts"]])
        self.prs([self.BEHIND, self.DIRTY])
        self.waits([self.worker_done(tests=True), self.reviewer_done(), self.skipped()])
        self.run_driver("--max-fix-rounds", "0")
        self.assertEqual(self.request()["event"], "gate")
        self.assertEqual(self.calls("resume"), [])
        self.assertEqual(self.spawned(), ["demo-t1", "demo-t1-review"])
        self.assertEqual(self.gh_calls("pr", "ready")[-1], ["pr", "ready", PR, "--undo"])


class MergeStateTests(PrFixture, unittest.TestCase):
    """The driver watches the pull request's merge state and checks from ready-for-ci until the merge."""

    OPEN = {"state": "OPEN", "mergeStateStatus": "CLEAN", "mergeable": "MERGEABLE"}
    DIRTY = {"state": "OPEN", "mergeStateStatus": "DIRTY", "mergeable": "CONFLICTING"}
    BEHIND = {"state": "OPEN", "mergeStateStatus": "BEHIND", "mergeable": "MERGEABLE"}
    UNKNOWN = {"state": "OPEN", "mergeStateStatus": "UNKNOWN", "mergeable": "UNKNOWN"}

    def at(self, state, head):
        return dict(state, headRefOid=head * 40)

    def rebased(self):
        """The fresh rebase worker reports, then the same reviewer passes the delta re-review."""
        rebased = report_wait("demo-t1", "complete", id=spawn_id("demo-t1", 2))
        rebased["write"] = [[str(self.run_dir / "t1r1" / "report.json"), self.report("t1r1")]]
        rebased["run"] = self.fix_commit()  # the rebase moved the head
        again = report_wait("demo-t1-review", "complete", id=resume_id("demo-t1-review"))
        again["write"] = [[str(self.run_dir / "t1" / "review.2.json"), self.review()]]
        return [rebased, again]

    def quiet(self):
        """A wait in which nothing reports: a round passes while the unit waits on GitHub."""
        return wait_result([])

    def ready_calls(self):
        return [argv[3:] for argv in self.gh_calls("pr", "ready")]

    @pytest.mark.spec("A conflicting pull request is rebased")
    def test_S1_a_pr_that_conflicts_while_it_waits_for_its_merge_goes_back_to_draft_and_is_rebased(
        self,
    ):
        """orchestrator-pr-merge-state/S1"""
        self.prs([self.DIRTY, "MERGED"])  # main moved once the PR was ready
        self.waits([self.worker_done(tests=True), self.reviewer_done(), *self.rebased()])
        self.run_driver()
        self.assertEqual(
            self.ready_calls(), [[], ["--undo"], []]
        )  # ready, draft for the fix, ready again
        self.assertEqual(self.gh_calls("pr", "update-branch"), [])
        findings = json.loads((self.run_dir / "t1r1" / "findings.json").read_text(encoding="utf-8"))
        self.assertEqual(
            (findings["source"], findings["items"][0]["check"]), ("conflict", "merge-state")
        )
        self.assertIn("DIRTY", findings["items"][0]["excerpt"])
        brief = (self.run_dir / "t1r1" / "task.md").read_text(encoding="utf-8")
        self.assertIn("conflicts with its base", brief)
        self.assertNotIn("update-branch", brief)
        self.assertEqual(self.unit_spawned(), ["demo-t1", "demo-t1-review", "demo-t1"])
        self.assertEqual([r["args"]["name"] for r in self.calls("resume")], ["demo-t1-review"])
        (resumed,) = [c for c in self.calls("resume") if c["args"]["name"] == "demo-t1-review"]
        self.assertIn("Re-review T1", resumed["args"]["task"])
        self.assertEqual([e["source"] for e in self.run_events("round")], ["conflict"])
        self.assertEqual(self.task("t1r1")["status"], "COMPLETE")

    @pytest.mark.spec("A rebase round carries the open review findings")
    def test_a_rebase_round_lists_the_blocking_findings_of_the_verdict_on_the_rebased_head(self):
        self.checks(["none"])  # GitHub starts no checks on a conflicting pull request
        self.prs(["MERGED"])
        rebased, again = self.rebased()
        self.flip(rebased, "view-draft.json", ["OPEN"])  # the rebase cleared the conflict
        self.flip(rebased, "checks.json", self.check_rows(["green"]))
        blocked = self.reviewer_done(self.review(major=[MAJOR]))
        self.waits(
            [
                self.worker_done(tests=True),
                self.flip(blocked, "view-draft.json", [self.DIRTY]),
                rebased,
                again,
            ]
        )
        self.run_driver()
        findings = json.loads((self.run_dir / "t1r1" / "findings.json").read_text(encoding="utf-8"))
        self.assertEqual([i["id"] for i in findings["items"]], ["BR1", "R1"])
        brief = (self.run_dir / "t1r1" / "task.md").read_text(encoding="utf-8")
        self.assertIn("conflicts with its base", brief)
        self.assertIn("R1: src/a/x.py:7", brief)
        self.assertIn("drops the last row", brief)

    @pytest.mark.spec("A conflicting pull request is rebased")
    def test_S2_a_conflicting_draft_at_ready_for_ci_is_never_readied_before_its_rebase(self):
        """orchestrator-pr-merge-state/S2"""
        self.prs(["MERGED"])
        rebased, again = self.rebased()
        self.flip(rebased, "view-draft.json", ["OPEN"])  # the rebase cleared the conflict
        self.waits(
            [
                self.worker_done(tests=True),
                self.flip(self.reviewer_done(), "view-draft.json", [self.DIRTY]),
                rebased,
                again,
            ]
        )
        self.run_driver()
        self.assertEqual(self.ready_calls(), [[]])  # readied once, after the rebase; never undone
        self.assertEqual(self.gh_calls("pr", "update-branch"), [])
        ready_at = [c for c in self.gh_log() if c["argv"][:2] == ["pr", "ready"]][0]
        self.assertTrue(any('"round"' in line for line in ready_at["events"]))
        self.assertEqual([e["source"] for e in self.run_events("round")], ["conflict"])
        self.assertEqual(self.task("t1r1")["status"], "COMPLETE")

    @pytest.mark.spec("A conflicting pull request is rebased")
    def test_a_pr_that_conflicts_before_its_checks_run_is_rebased_instead_of_waiting_for_ci(self):
        self.checks(["none"])  # GitHub starts no checks on a conflicting pull request
        self.prs(["MERGED"])
        rebased, again = self.rebased()
        self.flip(rebased, "view-draft.json", ["OPEN"])  # the rebase cleared the conflict
        self.flip(rebased, "checks.json", self.check_rows(["green"]))
        self.waits(
            [
                self.worker_done(tests=True),
                self.flip(self.reviewer_done(), "view-draft.json", [self.DIRTY]),
                rebased,
                again,
            ]
        )
        self.run_driver()
        self.assertEqual([e["source"] for e in self.run_events("round")], ["conflict"])
        self.assertEqual(self.task("t1r1")["status"], "COMPLETE")

    @pytest.mark.spec("A pull request that is behind is updated")
    def test_S3_a_pr_behind_while_it_waits_is_updated_stays_ready_and_wakes_again_on_its_new_head(
        self,
    ):
        """orchestrator-pr-merge-state/S3"""
        self.prs(
            [
                self.at(self.OPEN, "a"),
                self.at(self.BEHIND, "a"),
                self.at(
                    self.OPEN, "a"
                ),  # GitHub has not moved the head yet: its green is the old head's
                self.at(self.OPEN, "b"),
                "MERGED",
            ]
        )
        self.waits([self.worker_done(tests=True), self.reviewer_done()])
        self.run_driver()
        self.assertEqual(self.gh_calls("pr", "update-branch"), [["pr", "update-branch", PR]])
        self.assertEqual(self.ready_calls(), [[]])  # no draft undo: nobody wrote code
        self.assertEqual(self.run_events("round"), [])
        keys = [w["key"] for w in self.wakes() if w["kind"] == "pr-ready"]
        self.assertEqual([k[:3] for k in keys], ["t1:", "t1:"])
        self.assertEqual(keys[1], "t1:" + "b" * 40)
        self.assertEqual(self.task()["status"], "COMPLETE")

    @pytest.mark.spec("A pull request that is behind is updated")
    def test_S4_an_unknown_merge_state_is_polled_again_with_no_action(self):
        """orchestrator-pr-merge-state/S4"""
        self.prs([self.UNKNOWN, self.UNKNOWN, "MERGED"])
        self.waits(
            [
                self.worker_done(tests=True),
                self.flip(self.reviewer_done(), "view-draft.json", [self.UNKNOWN, "OPEN"]),
            ]
        )
        self.run_driver()
        self.assertEqual(self.ready_calls(), [[]])
        self.assertEqual(self.gh_calls("pr", "update-branch"), [])
        self.assertEqual(self.run_events("round"), [])
        self.assertEqual(len([w for w in self.wakes() if w["kind"] == "pr-ready"]), 1)
        self.assertEqual(self.task()["status"], "COMPLETE")

    @pytest.mark.spec("Red checks while waiting for the merge")
    def test_S5_red_checks_while_it_waits_are_a_ci_fix_round_on_a_draft(self):
        """orchestrator-pr-merge-state/S5"""
        self.prs([self.OPEN])  # the last repeats: the merge waits for the second readiness below
        self.checks([("fail", "unit tests"), "green"], ready=True)
        fixed = self.worker_done("t1r1")
        merged = self.flip(
            report_wait("demo-t1-review", "complete", id=resume_id("demo-t1-review")),
            "prs.json",
            ["MERGED"],
        )
        merged["write"].append([str(self.run_dir / "t1" / "review.2.json"), self.review()])
        self.waits(
            [self.worker_done(tests=True), self.reviewer_done(), self.quiet(), fixed, merged]
        )
        self.run_driver()
        self.assertEqual(self.ready_calls(), [[], ["--undo"], []])
        rounds = self.run_events("round")
        self.assertEqual([e["source"] for e in rounds], ["ci"])
        findings = json.loads((self.run_dir / "t1r1" / "findings.json").read_text(encoding="utf-8"))
        self.assertEqual(findings["items"][0]["check"], "unit tests")
        self.assertEqual(self.task("t1r1")["status"], "COMPLETE")

    @pytest.mark.spec("Red checks while waiting for the merge")
    def test_S6_a_blocked_unstable_or_hooked_pr_keeps_waiting_with_no_gh_change(self):
        """orchestrator-pr-merge-state/S6"""
        waiting = [
            dict(self.OPEN, mergeStateStatus=s) for s in ("BLOCKED", "UNSTABLE", "HAS_HOOKS")
        ]
        self.prs([*waiting, "MERGED"])
        self.checks(["pending", "green"], ready=True)
        self.waits([self.worker_done(tests=True), self.reviewer_done()])
        self.run_driver()
        self.assertEqual(self.ready_calls(), [[]])
        self.assertEqual(self.gh_calls("pr", "update-branch"), [])
        self.assertEqual(self.run_events("round"), [])
        self.assertEqual([e for e in self.run_events("idle") if e.get("unit") == "t1"], [])
        self.assertEqual(self.task()["status"], "COMPLETE")

    @pytest.mark.spec("Red checks while waiting for the merge")
    def test_S7_a_merge_wins_over_a_conflict_and_red_checks(self):
        """orchestrator-pr-merge-state/S7"""
        self.prs([dict(self.DIRTY, state="MERGED", mergeCommit={"oid": "f" * 40})])
        self.checks(["fail"], ready=True)
        self.waits([self.worker_done(tests=True), self.reviewer_done()])
        self.run_driver()
        self.assertEqual(self.run_events("round"), [])
        self.assertEqual(self.ready_calls(), [[]])
        self.assertEqual(self.task()["status"], "COMPLETE")

    @pytest.mark.spec("A conflicting pull request is rebased")
    def test_S9_a_failed_draft_undo_holds_the_fix_worker_until_it_succeeds(self):
        """orchestrator-pr-merge-state/S9"""
        self.prs([self.DIRTY])  # merged only after the re-review below
        self.undos([[1, "HTTP 502"], [1, "HTTP 502"], [0, ""]])
        rebased, again = self.rebased()
        self.flip(again, "prs.json", ["MERGED"])
        self.waits(
            [self.worker_done(tests=True), self.reviewer_done(), self.quiet(), rebased, again]
        )
        self.run_driver()
        self.assertEqual(
            [e["outcome"] for e in self.run_events("draft")], ["failed", "failed", "draft"]
        )
        undone = [i for i, c in enumerate(self.gh_log()) if c["argv"][3:] == ["--undo"]][-1]
        spawned_after = self.gh_log()[undone]["events"]
        self.assertFalse(any('"agent"' in line and "spawn" in line for line in spawned_after[-3:]))
        self.assertEqual(self.unit_spawned(), ["demo-t1", "demo-t1-review", "demo-t1"])
        self.assertEqual(self.task("t1r1")["status"], "COMPLETE")

    @pytest.mark.spec("A conflicting pull request is rebased")
    def test_S10_an_update_branch_failure_that_is_no_conflict_goes_to_the_lead(self):
        """orchestrator-pr-merge-state/S10"""
        self.updates([[1, "HTTP 403: Resource not accessible by integration"]])
        self.prs([self.BEHIND, self.OPEN])
        self.waits([self.worker_done(tests=True), self.reviewer_done(), self.skipped()])
        self.run_driver()
        request = self.request()
        self.assertEqual(request["event"], "ci")
        self.assertIn("does not conflict", request["reason"])
        self.assertIn("HTTP 403", request["reason"])
        self.assertEqual(self.run_events("round"), [])
        self.assertEqual([e["outcome"] for e in self.run_events("update-branch")], ["failed"])

    @pytest.mark.spec("A conflicting pull request is rebased")
    def test_S11_a_conflict_past_the_cap_goes_to_the_lead_and_leaves_the_pr_a_draft(self):
        """orchestrator-pr-merge-state/S11"""
        self.prs([self.DIRTY])
        self.waits([self.worker_done(tests=True), self.reviewer_done(), self.skipped()])
        self.run_driver("--max-fix-rounds", "0")
        self.assertEqual(self.request()["event"], "gate")
        self.assertEqual(self.ready_calls(), [[], ["--undo"]])
        self.assertEqual(self.spawned(), ["demo-t1", "demo-t1-review"])


class RebaseItemsTests(unittest.TestCase):
    """What a conflict round lists: the rebase, and the open findings only when they judged the rebased head."""

    BLOCK = {
        "verdict": "block",
        "findings": [{"file": "a.py", "line": 1, "quote": "x", "claim": "bad"}],
    }

    def conflict_items(self, reviewed_commit):
        """The items `conflict` hands the fix round of a unit whose newest verdict judged `reviewed_commit` and whose
        report names head h2."""
        data = {
            "tasks": {
                "t1": {
                    "packet": {"unit": "t1", "task_id": "t1"},
                    "report": {"head": "h2"},
                    "verdict": self.BLOCK,
                    "reviewed_commit": reviewed_commit,
                }
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "t1").mkdir()
            failed = []
            driver = SimpleNamespace(
                run_dir=Path(tmp),
                unit_of=lambda task_id: "t1",
                gh=lambda argv, **_: (1, "", ""),  # no files to compare: no other ticket to wait on
                log=lambda *a, **k: None,
                task=lambda task_id: data["tasks"][task_id],
                book=lambda: contextlib.nullcontext(data),
                fail_gate=lambda task_id, report, source, items, **fix: failed.append(items),
                pr_of=lambda task_id: "pr",
                units=lambda: {},
            )
            lane = Pull(driver)
            for name in driver.__dict__:  # the lane resolves these through its driver
                setattr(lane, name, getattr(driver, name))
            lane.conflict("t1", "pr", {"mergeStateStatus": "DIRTY", "mergeable": "CONFLICTING"})
        (items,) = failed
        return [item["id"] for item in items]

    @pytest.mark.spec("A rebase round carries the open review findings")
    def test_a_verdict_on_an_older_head_than_the_reported_one_adds_no_findings(self):
        self.assertEqual(self.conflict_items("h1"), ["BR1"])

    @pytest.mark.spec("A rebase round carries the open review findings")
    def test_a_verdict_on_the_reported_head_adds_its_blocking_findings_after_the_rebase_item(self):
        self.assertEqual(self.conflict_items("h2"), ["BR1", "R1"])


class ConflictWaitEventTests(unittest.TestCase):
    @pytest.mark.spec("A conflicting pull request is rebased")
    def test_a_conflict_that_waits_on_another_ticket_logs_one_event_naming_it(self):
        files = {"pr-t1": ["a.py"], "pr-t2": ["a.py"]}
        events, failed = [], []
        driver = SimpleNamespace(
            run_dir=Path("."),
            unit_of=lambda task_id: task_id,
            gh=lambda argv, **_: (
                0,
                json.dumps({"files": [{"path": p} for p in files[argv[2]]]}),
                "",
            ),
            log=lambda kind, **fields: events.append((kind, fields)),
            fail_gate=lambda *a, **k: failed.append(a),
            pr_of=lambda task_id: "pr-" + task_id,
            units=lambda: {u: {"packet": {"task_id": u}} for u in ("t1", "t2")},
            model=SimpleNamespace(tickets=[SimpleNamespace(id="T2"), SimpleNamespace(id="T1")]),
        )
        lane = Pull(driver)
        for name in driver.__dict__:  # the lane resolves these through its driver
            setattr(lane, name, getattr(driver, name))
        view = {"mergeStateStatus": "DIRTY", "mergeable": "CONFLICTING"}
        for _ in range(3):  # three polls, one event
            self.assertFalse(lane.conflict("t1", "pr-t1", view))
        self.assertEqual(failed, [])
        self.assertEqual(
            events,
            [("conflict-wait", {"unit": "t1", "task": "t1", "pr": "pr-t1", "waits_for": "t2"})],
        )


class EarlyMergeTests(PrFixture, unittest.TestCase):
    @pytest.mark.spec("A merged unit completes")
    def test_S7a_a_merged_early_ledger_task_keeps_the_checks_of_the_stored_report(self):
        check = {"command": "pytest", "outcome": "passed"}
        merged = self.flip(self.working(id=resume_id("demo-t1")), "view-early.json", ["MERGED"])
        self.waits(
            [
                self.worker_done(
                    tests=True, report=self.report("t1", checks=[check], review_rounds=0)
                ),
                self.reviewer_done(self.review(verdict="block", major=[MAJOR])),
                merged,
            ]
        )
        self.run_driver()
        self.assertEqual(self.task("t1r1")["status"], "COMPLETE")
        self.assertEqual(self.task("t1r1")["report"]["checks"], [check])

    def test_S24_a_merge_during_a_fix_round_completes_the_unit_and_defers_its_open_findings(self):
        """orchestrate-lean-loop/S24"""
        merged = self.flip(self.working(id=resume_id("demo-t1")), "view-early.json", ["MERGED"])
        self.waits(
            [
                self.worker_done(tests=True),
                self.reviewer_done(self.review(verdict="block", major=[MAJOR])),
                merged,
            ]
        )
        self.run_driver()
        self.assertEqual(self.task("t1r1")["status"], "COMPLETE")
        self.assertIn("COMPLETE", self.ticket_status("T1"))
        deferred = (self.run_dir / "deferred.md").read_text(encoding="utf-8")
        self.assertIn("merged-early", deferred)
        self.assertIn("drops the last row", deferred)
        self.assertEqual([e["unit"] for e in self.run_events("merged-early")], ["t1"])
        self.assertEqual(
            sorted(c["args"]["name"] for c in self.calls("stop")), ["demo-t1", "demo-t1-review"]
        )
        self.assertEqual(self.gh_calls("pr", "ready"), [])

    def test_S24_a_merge_while_the_reviewer_works_completes_the_unit_and_stops_both_panes(self):
        """orchestrate-lean-loop/S24"""
        merged = self.flip(
            self.working("demo-t1-review", id=spawn_id("demo-t1-review")),
            "view-early.json",
            ["MERGED"],
        )
        self.waits([self.worker_done(tests=True), merged])
        self.run_driver()
        self.assertEqual(self.task()["status"], "COMPLETE")
        self.assertEqual(
            sorted(c["args"]["name"] for c in self.calls("stop")), ["demo-t1", "demo-t1-review"]
        )
        self.assertFalse((self.run_dir / "deferred.md").exists())  # nothing was open
        self.assertEqual(self.gh_calls("pr", "update-branch"), [])

    def test_S24_a_merge_while_a_request_is_open_resolves_it_and_completes_the_unit(self):
        """orchestrate-lean-loop/S24"""
        merged = self.flip(self.working(), "view-early.json", ["MERGED"])
        self.waits(
            [
                self.worker_done(tests=True),
                self.reviewer_done(self.review(verdict="block", major=[MAJOR])),
                self.worker_done("t1r1"),
                merged,
            ]
        )
        self.run_driver("--max-fix-rounds", "0")
        self.assertEqual(self.task("t1")["status"], "COMPLETE")
        self.assertEqual(
            json.loads((self.run_dir / "t1" / "request.json").read_text(encoding="utf-8"))[
                "status"
            ],
            "resolved",
        )
        self.assertIn("merged-early", (self.run_dir / "deferred.md").read_text(encoding="utf-8"))


class IdleTests(PrFixture, unittest.TestCase):
    def idle_events(self):
        return [e for e in self.run_events("idle") if e.get("unit")]

    @pytest.mark.spec("One idle watchdog")
    def test_a_unit_whose_agent_shows_nothing_new_for_idle_minutes_asks_the_lead(self):
        self.waits([self.working(), self.working(), self.decide_step("t1", "skip")])
        self.run_driver("--idle-minutes", "0")
        rows = self.idle_events()
        self.assertEqual([(e["unit"], e["waiting"]) for e in rows], [("t1", "agent")])
        lines = self.wake_lines("decision")
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("decision t1: "), lines[0])
        self.assertEqual(self.request()["event"], "idle")

    @pytest.mark.spec("One idle watchdog")
    def test_a_quiet_agent_is_left_alone_until_idle_minutes_have_passed(self):
        self.waits([self.working()] * 4)
        self.run_driver("--idle-minutes", "60")
        self.assertEqual(self.idle_events(), [])
        self.assertEqual(self.wake_lines("decision"), [])

    @pytest.mark.spec("One idle watchdog")
    def test_S8_a_unit_whose_agent_the_runtime_reports_working_is_left_alone(self):
        self.waits([self.working(runtime_state="working")] * 5)
        self.run_driver("--idle-minutes", "0")
        self.assertEqual(self.idle_events(), [])
        self.assertEqual(self.wake_lines("decision"), [])

    @pytest.mark.spec("One idle watchdog")
    def test_S8_a_unit_working_past_working_minutes_is_asked_with_how_long(self):
        self.waits([self.working(runtime_state="working")] * 4 + [self.decide_step("t1", "skip")])
        self.run_driver("--idle-minutes", "0", "--working-minutes", "0")
        self.assertEqual(self.request()["event"], "idle")
        self.assertIn("working for", self.wake_lines("decision")[0])

    @pytest.mark.spec("One idle watchdog")
    def test_S8_a_working_agent_is_left_alone_until_working_minutes_have_passed(self):
        spec = load_script()
        moments = itertools.count(0, 600)  # the init reading, then ten minutes per tick
        self.waits([self.working(runtime_state="working")] * 6 + [self.decide_step("t1", "skip")])
        with mock.patch.object(spec.Driver, "clock", staticmethod(lambda: next(moments))):
            self.run_driver("--idle-minutes", "10", "--working-minutes", "30")
        text = self.wake_lines("decision")[0]
        self.assertRegex(text, r"working for (3\d|4\d|5\d) minutes")
        self.assertEqual(len(self.idle_events()), 1)

    @pytest.mark.spec("One idle watchdog")
    def test_S13_a_unit_the_idle_tick_skipped_while_requested_starts_a_fresh_working_window(self):
        ""","""
        spec = load_script()
        moments = itertools.count(0, 600)  # the init reading, then ten minutes per tick
        self.waits(
            [self.working(runtime_state="working")] * 6
            + [self.decide_step("t1", "answer", answer="carry on")]
            + [self.working(runtime_state="working", id=resume_id("demo-t1", 1))] * 4
            + [
                report_wait(
                    "demo-t1", "blocked", "cannot reach the database", id=resume_id("demo-t1", 1)
                )
            ]
            + [self.decide_step("t1", "skip")]
        )
        with mock.patch.object(spec.Driver, "clock", staticmethod(lambda: next(moments))):
            self.run_driver("--idle-minutes", "10", "--working-minutes", "30")
        # The unit came back to `working` after the Lead's answer: its window starts at that tick, so four
        # ten-minute ticks (under the thirty-minute window) raise no second idle request. The blocked report
        # that follows is a request of its own, which the Lead then skips to end the run.
        idle = [w for w in self.wake_lines("decision") if "idle:" in w]
        self.assertEqual(len(idle), 1, idle)
        self.assertRegex(idle[0], r"working for (3\d|4\d|5\d) minutes")

    @pytest.mark.spec("One idle watchdog")
    def test_S13a_a_drive_starts_with_an_empty_working_window_and_a_restart_resets_it(self):
        ""","""
        spec = load_script()
        args = argparse.Namespace(
            plan=str(self.plan),
            repo=str(self.repo),
            state_dir=str(self.state_dir),
            base="origin/main",
        )
        first = spec.Driver(args)
        self.assertEqual(first.working_since, {})
        first.working_since["t1"] = 0.0  # a window the first drive has been measuring
        restarted = spec.Driver(args)
        self.assertEqual(restarted.working_since, {}, "a restarted drive kept the old window")

    @pytest.mark.spec("One idle watchdog")
    def test_S8a_an_agent_not_reported_working_is_asked_once_it_has_been_quiet_idle_minutes(self):
        self.waits([self.working()] * 3 + [self.decide_step("t1", "skip")])
        self.run_driver("--idle-minutes", "0")
        self.assertEqual(len(self.idle_events()), 1)
        self.assertEqual(self.request()["event"], "idle")

    @pytest.mark.spec("One idle watchdog")
    def test_a_new_state_between_looks_restarts_the_quiet_time(self):
        self.waits(
            [
                self.working(),
                self.working(runtime_state="busy"),
                self.working(runtime_state="thinking"),
                self.working(runtime_state="tool"),
            ]
        )
        self.run_driver("--idle-minutes", "0")
        self.assertEqual(self.idle_events(), [])
        self.assertEqual(self.wake_lines("decision"), [])

    @pytest.mark.spec("One idle watchdog")
    def test_ci_that_shows_no_progress_for_idle_minutes_wakes_the_lead(self):
        self.checks(["pending"])
        self.waits(
            [
                self.worker_done(tests=True),
                self.reviewer_done(),
                self.working(),
                self.working(),
                self.working(),
                self.decide_step("t1", "skip"),
            ]
        )
        self.run_driver("--idle-minutes", "0")
        rows = self.idle_events()
        self.assertEqual([e["waiting"] for e in rows], ["ci"])
        self.assertEqual(len(self.wake_lines("decision")), 1)

    @pytest.mark.spec("One idle watchdog")
    def test_S14_a_unit_waiting_for_its_merge_is_never_idle(self):
        """orchestrator-lead-alerts/S8 — and One idle watchdog: orchestrator-silent-idle/S14"""
        self.prs(["OPEN"])
        self.waits(
            [
                self.worker_done(tests=True),
                self.reviewer_done(),
                self.working(),
                self.working(),
                self.working(),
                self.flip(self.working(), "prs.json", ["MERGED"]),
            ]
        )
        self.run_driver("--idle-minutes", "0")
        gates = [e["gate"][1] for e in self.run_events("state") if e["task"] == "t1"]
        self.assertIn("awaiting-merge", gates)
        self.assertEqual(self.idle_events(), [])
        self.assertEqual(self.wake_lines("decision"), [])
        self.assertEqual(self.task("t1")["status"], "COMPLETE")

    @pytest.mark.spec("One idle watchdog")
    def test_the_default_is_sixty_minutes_of_quiet(self):
        self.waits([self.working(), self.working(), self.working()])
        self.run_driver()
        self.assertEqual(self.idle_events(), [])


if __name__ == "__main__":
    unittest.main()
