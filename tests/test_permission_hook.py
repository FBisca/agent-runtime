"""The permission hook: whose prompts it answers, what it prints for the host, and the line it leaves in the run's log.

What each command deserves is `test_permission_rules.py`'s subject. Here a real store, ledger and checkout
stand behind the hook, so the tests show that it finds the run it belongs to and stays silent everywhere else.
"""

import json
import shutil
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packages" / "agent-runtime" / "src"))
import pytest  # noqa: E402
from agent_runtime import dispatch_store  # noqa: E402
from hook_harness import HOOKS, PLUGIN, SHIM, FakeCliProcess  # noqa: E402
from hook_helpers import HookStoreCase  # noqa: E402

pytestmark = pytest.mark.integration

PERMISSION = HOOKS / "permission_request.py"
SLUG, BRANCH = "some-plan", "feat/some-plan-t1"
ALLOWED = {
    "hookSpecificOutput": {
        "hookEventName": "PermissionRequest",
        "decision": {"behavior": "allow"},
    }
}


def git(folder, *args):
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    subprocess.run(["git", "-C", str(folder), *identity, *args], check=True, capture_output=True)


class PermissionHookCase(HookStoreCase):
    """A run whose ticket t1 is being built by the worker in terminal t0, on its branch in its worktree."""

    def setUp(self):
        super().setUp()
        self.tree = self.root.resolve() / "tree"
        self.tree.mkdir()
        git(self.tree, "init", "-q", "-b", BRANCH)
        git(self.tree, "commit", "-q", "--allow-empty", "-m", "one")
        self.store = dispatch_store.Store(self.env)
        self.team_id = self.store.team("scope", "driver", "orchestrate:" + SLUG)
        self.assignment = self.bound("some-plan-t1", "t0")
        runs = Path(self.env["HOME"]) / ".local/state/orchestrate/repo-0123"
        self.ledger, self.run_dir = runs / (SLUG + ".json"), runs / SLUG
        self.run_dir.mkdir(parents=True)
        self.log = self.run_dir / "receipts" / "permissions.jsonl"
        self.write_ledger()
        self.cli = FakeCliProcess(self.env, self.root)
        self.addCleanup(self.cli.close)

    def bound(self, name, address, team=None):
        found = self.store.register(team or self.team_id, name)["assignment_id"]
        self.store.bind(found, address, "scope")
        return found

    def write_ledger(self, **task):
        self.task = {
            "packet": {
                "task_id": "t1",
                "worker": "some-plan-t1",
                "checkout": str(self.tree),
            },
            "status": "ACTIVE",
            "assignment_id": self.assignment,
            "checkout_at_claim": {"checkout": str(self.tree), "branch": BRANCH},
            **task,
        }
        self.ledger.write_text(
            json.dumps(
                {
                    "version": 1,
                    "kind": "agent-orchestrator/ledger",
                    "tasks": {"t1": self.task},
                    "lead": "orchestrate:" + SLUG,
                }
            )
        )

    def payload(self, command="rm notes.txt", **extra):
        return {
            "hook_event_name": "PermissionRequest",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": str(self.tree),
            **extra,
        }

    def ask(self, command="rm notes.txt", raw=None, **extra):
        out, err, code = self.cli.run(PERMISSION, self.payload(command, **extra), raw=raw)
        self.assertEqual((err, code), ("", 0))
        return out

    def lines(self):
        text = self.log.read_text() if self.log.exists() else ""
        return [json.loads(line) for line in text.splitlines()]

    def assert_silent(self, **how):
        self.assertIsNone(self.ask(**how))
        self.assertFalse(self.log.exists())


@pytest.mark.spec("An implementer's shell prompt is judged before a person is asked")
class WhoseGetsJudgedTests(PermissionHookCase):
    def test_a_session_that_is_no_current_implementer_gets_no_answer(self):
        """Every row starts from the fixture whose prompt is answered, and changes the one thing it names."""
        self.assertEqual(self.ask(), ALLOWED)
        self.log.unlink()
        with self.subTest("a native subagent"):
            self.assert_silent(agent_id="sub-1")
        review = {"name": "some-plan-t1-review", "assignment_id": self.assignment}
        for who, task in (
            ("a reviewer", {"assignment_id": "other", "gate": "reviewing", "review": review}),
            ("its work is handed in", {"gate": "reported"}),
            ("its ticket is under review", {"gate": "reviewing"}),
            ("its attempt was released", {"status": "RELEASED"}),
            ("the ticket has a newer assignment", {"assignment_id": "newer"}),
            ("it waits on a decision", {"gate": "requested", "request": {"from_gate": None}}),
        ):
            with self.subTest(who):
                self.write_ledger(**task)
                self.assert_silent()
        self.write_ledger()
        with self.subTest("a person's session"):
            self.cli.env["HC_TERMINAL_ID"] = "person"
            self.assert_silent()
        with self.subTest("a worker a Lead spawned itself"):
            team = self.store.team("scope", "lead", self.other_live_generation())
            self.bound("helper", "t-helper", team)
            self.cli.env["HC_TERMINAL_ID"] = "t-helper"
            self.assert_silent()

    def test_the_request_the_driver_opened_for_this_prompt_does_not_silence_the_hook(self):
        request = {"from_gate": None, "prompt": self.assignment}
        self.write_ledger(gate="requested", request=request)
        self.assertEqual(self.ask(), ALLOWED)

    def test_a_prompt_for_another_tool_gets_no_answer(self):
        self.assert_silent(tool_name="Write", tool_input={"file_path": "x", "command": "rm x"})

    def test_input_or_state_the_hook_cannot_read_gets_no_answer(self):
        for what, how in (
            ("no JSON", {"raw": "{"}),
            ("no object", {"raw": "[]"}),
            ("no command", {"tool_input": {}}),
            ("no folder", {"cwd": None}),
        ):
            with self.subTest(what):
                self.assert_silent(**how)
        with self.subTest("a ledger cut short"):
            self.ledger.write_text(self.ledger.read_text()[:-9])
            self.assert_silent()
        with self.subTest("no ledger"):
            self.ledger.unlink()
            self.assert_silent()
        with self.subTest("no store"):
            self.write_ledger()
            shutil.rmtree(self.state)
            self.assert_silent()


@pytest.mark.spec("A delete inside the ticket's own folders is allowed")
class DeleteAnswerTests(PermissionHookCase):
    def test_the_sessions_temporary_folder_comes_from_the_prompt(self):
        scratch = self.root.resolve() / "scratch"
        scratch.mkdir()
        command = "rm -rf %s/run" % scratch
        self.assertIsNone(self.ask(command))
        self.assertEqual(self.ask(command, scratchpad_dir=str(scratch)), ALLOWED)


@pytest.mark.spec("A reset that keeps every file is allowed on the ticket's branch")
class ResetAnswerTests(PermissionHookCase):
    def test_the_checkout_itself_says_which_branch_a_reset_moves(self):
        self.assertEqual(self.ask("git reset --soft HEAD"), ALLOWED)
        git(self.tree, "checkout", "-q", "-b", "other")
        self.assertIsNone(self.ask("git reset --soft HEAD"))
        git(self.tree, "checkout", "-q", "--detach")
        self.assertIsNone(self.ask("git reset --soft HEAD"))

    def test_a_refusal_reaches_the_worker_with_its_reason(self):
        decision = self.ask("git reset --hard")["hookSpecificOutput"]["decision"]
        self.assertEqual(decision["behavior"], "deny")
        self.assertIn("git reset --soft", decision["message"])


@pytest.mark.spec("Every permission decision is logged")
class LogTests(PermissionHookCase):
    def test_every_verdict_leaves_one_line_without_the_commands_arguments(self):
        for command in (
            "rm s3cret",
            "git reset --hard s3cret",
            "/opt/bin/psql s3cret",
            "rm /s3cret",
            "make s3cret && rm s3cret",
            "TOKEN=s3cret rm notes.txt",
        ):
            self.ask(command)
        found = self.lines()
        self.assertEqual(
            [(line["verdict"], line["rule"], line["programs"]) for line in found],
            [
                ("allow", "delete-inside", ["rm"]),
                ("refuse", "reset-hard", ["git"]),
                ("lead", "unknown", ["psql"]),
                ("person", "delete-outside", ["rm"]),
                ("person", "joined", ["make", "rm"]),
                ("person", "unreadable", []),
            ],
        )
        for line in found:
            self.assertEqual(line["worker"], "some-plan-t1")
            self.assertIsNotNone(datetime.fromisoformat(line["at"]).tzinfo)
        self.assertNotIn("s3cret", self.log.read_text())
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)

    def test_nothing_is_answered_when_the_log_cannot_be_written(self):
        self.log.mkdir(parents=True)  # a folder in the log's place
        self.assertIsNone(self.ask("rm notes.txt"))
        self.assertIsNone(self.ask("git reset --hard"))


@pytest.mark.spec("An implementer's shell prompt is judged before a person is asked")
class WiringTests(PermissionHookCase):
    def test_the_plugin_and_the_shim_run_the_hook_for_shell_prompts(self):
        (entry,) = json.loads((HOOKS / "hooks.json").read_text())["hooks"]["PermissionRequest"]
        self.assertEqual(entry["matcher"], "Bash")
        plugin = entry["hooks"][0]["command"].replace("${CLAUDE_PLUGIN_ROOT}", str(PLUGIN))
        for command in (plugin, "%s permission" % SHIM):
            with self.subTest(command):
                out, err, code = self.cli.run([command], self.payload())
                self.assertEqual((out, err, code), (ALLOWED, "", 0))


if __name__ == "__main__":
    unittest.main()
