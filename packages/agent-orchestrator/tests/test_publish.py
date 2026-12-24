"""`run --publish`: the workers only commit, and the driver pushes their branches and opens the pull requests."""

import json
import unittest

import pytest
from agent_orchestrator import driver
from fixtures import report_wait, resume_id
from test_gates import MAJOR, GateFixture

pytestmark = [pytest.mark.integration, pytest.mark.spec("The driver publishes for its workers")]

BRANCH = "feat/demo-t1"
URL = "https://github.com/o/r/pull/9"


class PublishFixture(GateFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.use_yaml_plan()

    def unpublished(self, task_id="t1"):
        """The hand-in of a worker that has no login: it names no pull request."""
        return json.dumps(dict(json.loads(self.report(task_id)), pr=None))

    def done(self, task_id="t1", **changes):
        step = self.worker_done(task_id, report=self.unpublished(task_id), **changes)
        if task_id == "t1":
            step["run"] = self.fix_commit()
        return step

    def again(self):
        """The reviewer, resumed for the fix, passes it."""
        name = "demo-t1-review"
        return report_wait(name, "complete", text=self.review(), id=resume_id(name))

    def published(self):
        return self.git(self.origin, "rev-parse", BRANCH)

    def moved(self):
        """Somebody else's commit on the branch at GitHub, which no worker here has seen."""
        tree = self.git(self.origin, "rev-parse", "main^{tree}")
        other = self.git(self.origin, "commit-tree", tree, "-p", "main", "-m", "theirs")
        return [["git", "-C", str(self.origin), "update-ref", "refs/heads/" + BRANCH, other]]


class Publishes(PublishFixture):
    def test_the_driver_pushes_the_branch_and_opens_one_draft(self):
        self.waits([self.done(tests=True), self.reviewer_done()])
        self.run_driver("--publish")
        self.assertEqual(self.published(), self.git(self.repo, "rev-parse", BRANCH))
        (call,) = self.gh_calls("pr", "create")
        said = dict(zip(call[3::2], call[4::2], strict=False))
        self.assertIn("--draft", call)
        self.assertEqual((said["--base"], said["--head"]), ("main", BRANCH))
        self.assertEqual(said["--title"], "fix")
        self.assertIn(URL, self.checks_log())
        self.assertEqual(self.task()["gate"], "done")

    def test_a_fix_round_is_pushed_to_the_same_pull_request(self):
        self.waits(
            [
                self.done(tests=True),
                self.reviewer_done(self.review(major=[MAJOR])),
                self.done("t1r1"),
                self.again(),
            ]
        )
        self.run_driver("--publish")
        self.assertEqual(len(self.gh_calls("pr", "create")), 1)
        self.assertEqual(self.published(), self.git(self.repo, "rev-parse", BRANCH))

    def test_a_rebased_branch_replaces_only_what_the_driver_itself_published(self):
        amend = [*self.fix_commit()[0][:-3], "--amend", "--allow-empty", "-m", "fix: again"]
        rebased = self.done("t1r1", commit=False)
        rebased["run"] = [amend]
        self.waits(
            [
                self.done(tests=True),
                self.reviewer_done(self.review(major=[MAJOR])),
                rebased,
                self.again(),
            ]
        )
        self.run_driver("--publish")
        self.assertEqual(self.git(self.origin, "log", "-1", "--format=%s", BRANCH), "fix: again")

    def test_what_somebody_else_pushed_is_never_overwritten(self):
        step = self.done(tests=True)
        step["run"] += self.moved()
        self.waits([step, self.decide_step("t1", "skip")])
        self.run_driver("--publish")
        self.assertEqual(self.git(self.origin, "log", "-1", "--format=%s", BRANCH), "theirs")
        self.assertIn("could not be published", self.request()["reason"])
        self.assertEqual(self.gh_calls("pr", "create"), [])

    def test_a_round_starts_from_what_github_added_to_the_branch(self):
        """GitHub merged the base into the branch when the driver asked for it; the worker cannot fetch."""
        git = ["git", "-C", str(self.origin)]
        update = f"""new=$({" ".join(git)} -c user.name=T -c user.email=t@example.invalid commit-tree
            {BRANCH}^{{tree}} -p {BRANCH} -m update) && {" ".join(git)} update-ref refs/heads/{BRANCH} $new"""
        blocked = self.reviewer_done(self.review(major=[MAJOR]))
        blocked["run"] = [["sh", "-c", " ".join(update.split())]]
        self.waits([self.done(tests=True), blocked, self.done("t1r1"), self.again()])
        self.run_driver("--publish")
        self.assertEqual(
            self.git(self.origin, "log", "--format=%s", "-3", BRANCH).split(),
            ["fix", "update", "fix"],
        )

    def test_without_the_option_nothing_is_pushed_or_opened(self):
        self.waits([self.worker_done(tests=True), self.reviewer_done()])
        self.run_driver()
        self.assertEqual(self.gh_calls("pr", "create"), [])
        self.assertEqual(self.git(self.origin, "branch", "--list", BRANCH), "")


class Told(PublishFixture):
    def test_the_workers_are_told_to_commit_and_never_to_push(self):
        self.waits(
            [
                self.done(tests=True),
                self.reviewer_done(self.review(major=[MAJOR])),
                self.done("t1r1"),
                self.again(),
            ]
        )
        self.run_driver("--publish")
        contract = (self.run_dir / "contract.md").read_text(encoding="utf-8")
        self.assertIn("never push, fetch or call `gh`", contract)
        self.assertNotIn("push the branch", contract)
        self.assertNotIn("refuses a push", contract)
        for task in ("t1", "t1r1"):
            brief = (self.run_dir / task / "task.md").read_text(encoding="utf-8")
            self.assertNotIn("Commit and push", brief)
            self.assertNotIn("open a draft", brief)

    def test_the_usual_contract_is_unchanged(self):
        self.assertIn("push the branch", driver.CONTRACT)
