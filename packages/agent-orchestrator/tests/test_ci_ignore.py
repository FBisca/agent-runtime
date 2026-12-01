"""`ci.ignore`: the pull request checks a repository names never decide the CI verdict."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from agent_orchestrator import config
from agent_orchestrator.driver import pull as pull_module
from agent_orchestrator.driver.pull import Pull

pytestmark = pytest.mark.integration

QUEUE = ("merge-queue-runner", "merge-queue")


class CiIgnoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def write(self, text):
        path = self.root / ".orchestrate" / "config.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def ignore(self, *names):
        self.write("ci:\n  ignore: [%s]\n" % ", ".join(names))

    def checks(self, code, rows):
        """`pr_checks` on one `gh pr checks` answer; a failed row's logs read as written."""
        lane = Pull(SimpleNamespace(repo=self.root))
        answer = (code, json.dumps(rows), "")
        with (
            mock.patch.object(Pull, "gh", return_value=answer),
            mock.patch.object(pull_module, "logs_readable", return_value=True),
        ):
            return lane.pr_checks("https://example.test/pull/1")

    @pytest.mark.spec("A repository names the CI checks the verdict ignores")
    def test_the_key_is_read_as_a_list_of_names(self):
        self.ignore(*QUEUE)
        self.assertEqual(config.load(self.root).ci_ignore, QUEUE)

    @pytest.mark.spec("A repository names the CI checks the verdict ignores")
    def test_a_bad_value_is_refused_naming_ci_ignore(self):
        for value in ("merge-queue", "[]", "['']", "[3]"):
            self.write("ci:\n  ignore: %s\n" % value)
            with self.assertRaises(config.ConfigError) as caught:
                config.load(self.root)
            self.assertIn("ci.ignore", str(caught.exception))

    @pytest.mark.spec("A repository names the CI checks the verdict ignores")
    def test_an_ignored_cancelled_check_leaves_the_verdict_green_and_out_of_the_evidence(self):
        self.ignore(*QUEUE)
        state, rows = self.checks(
            1,
            [
                {"name": "unit tests", "bucket": "pass"},
                {"name": "merge-queue-runner", "bucket": "cancel"},
            ],
        )
        self.assertEqual(state, "green")
        self.assertEqual([row["name"] for row in rows], ["unit tests"])

    @pytest.mark.spec("A repository names the CI checks the verdict ignores")
    def test_an_ignored_pending_check_leaves_the_verdict_green(self):
        self.ignore(*QUEUE)
        state, _rows = self.checks(
            8,
            [
                {"name": "unit tests", "bucket": "pass"},
                {"name": "lint", "bucket": "skipping"},
                {"name": "merge-queue", "bucket": "pending"},
            ],
        )
        self.assertEqual(state, "green")

    @pytest.mark.spec("A repository names the CI checks the verdict ignores")
    def test_an_ignored_name_never_hides_another_failure(self):
        self.ignore(*QUEUE)
        state, _rows = self.checks(
            1,
            [
                {"name": "unit tests", "bucket": "fail"},
                {"name": "merge-queue-runner", "bucket": "cancel"},
            ],
        )
        self.assertEqual(state, "failed")

    @pytest.mark.spec("A repository names the CI checks the verdict ignores")
    def test_without_the_key_every_row_counts(self):
        self.write("plans:\n  dir: docs/plans\n")
        self.assertEqual(config.load(self.root).ci_ignore, ())
        state, rows = self.checks(
            1,
            [
                {"name": "unit tests", "bucket": "pass"},
                {"name": "merge-queue-runner", "bucket": "cancel"},
            ],
        )
        self.assertEqual(state, "failed")
        self.assertEqual(len(rows), 2)
