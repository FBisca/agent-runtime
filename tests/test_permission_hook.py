"""The permission hook: whose prompts it answers, what it prints for the host, and the line it leaves in the run's log.

What each command deserves is `test_permission_rules.py`'s subject. Here a real store, ledger and checkout
stand behind the hook, so the tests show that it finds the run it belongs to and stays silent everywhere else.
"""

import json
import os
import shutil
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packages" / "agent-runtime" / "src"))
import pytest  # noqa: E402
from agent_orchestrator.driver import permissions  # noqa: E402
from agent_runtime import agent_runtime as lib  # noqa: E402
from agent_runtime import dispatch_store  # noqa: E402
from hook_harness import HOOKS, PLUGIN, SHIM, FakeCliProcess, _load  # noqa: E402
from hook_helpers import HookStoreCase  # noqa: E402

pytestmark = pytest.mark.integration

PERMISSION = HOOKS / "permission_request.py"
HOOK: Any = _load(PERMISSION)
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
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "hc").write_text('#!/bin/sh\ncat "%s/$2.json"\n' % self.root)
        (bin_dir / "hc").chmod(0o755)
        self.env["PATH"] = "%s:%s" % (bin_dir, self.env["PATH"])
        self.default_state = Path(self.env["HOME"]) / ".local/state/orchestrate"
        self.keep_run_in(self.default_state)
        self.cli = self.session()
        self.terminal(self.cli)
        # A prompt the hook holds waits on this clock, which only its own sleep moves: no test waits ten minutes.
        self.now, self.while_held = 0.0, lambda: None
        for name, double in (("clock", lambda: self.now), ("sleep", self.pass_time)):
            patched = mock.patch.object(HOOK, name, double)
            patched.start()
            self.addCleanup(patched.stop)

    def pass_time(self, seconds):
        self.now += seconds
        self.while_held()

    def keep_run_in(self, state, repository="repo-0123"):
        runs = state / repository
        self.ledger, self.run_dir = runs / (SLUG + ".json"), runs / SLUG
        self.run_dir.mkdir(parents=True)
        self.log = self.run_dir / "receipts" / "permissions.jsonl"
        self.write_ledger()

    def session(self):
        """One more CLI process that inherits this terminal's environment."""
        folder = self.root / ("cli%d" % len(list(self.root.glob("cli*"))))
        folder.mkdir()
        cli = FakeCliProcess(self.env, folder)
        self.addCleanup(cli.close)
        return cli

    def terminal(self, cli, address="t0", task=None):
        """hc's record of a terminal: the program it was started with, and the command that started it."""
        task = task or "Read %s/t1/task.md and follow it." % self.run_dir
        launch = ["/bin/zsh", "-lc", "claude '%s'" % task]
        (self.root / (address + ".json")).write_text(
            json.dumps({"address": address, "pid": cli.proc.pid, "argv": launch})
        )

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
                    "remote": "origin",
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

    def ask(self, command="rm notes.txt", raw=None, cli=None, **extra):
        out, err, code = (cli or self.cli).run(PERMISSION, self.payload(command, **extra), raw=raw)
        self.assertEqual((err, code), ("", 0))
        return out

    def lines(self):
        text = self.log.read_text() if self.log.exists() else ""
        return [self.parsed(line) for line in text.splitlines()]

    @staticmethod
    def parsed(line):
        try:
            return json.loads(line)
        except ValueError:
            return {"rule": "not JSON"}

    def assert_silent(self, **how):
        self.assertIsNone(self.ask(**how))
        self.assertFalse(self.log.exists())

    def assert_hard_reset_refused(self):
        answer = self.ask("git reset --hard")
        self.assertIsNotNone(answer)
        self.assertEqual(answer["hookSpecificOutput"]["decision"]["behavior"], "deny")
        self.assertEqual([line["rule"] for line in self.lines()], ["reset-hard"])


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
            self.terminal(self.cli, "t-helper")
            self.cli.env["HC_TERMINAL_ID"] = "t-helper"
            self.assert_silent()

    def test_another_session_in_the_implementers_terminal_gets_no_answer(self):
        """It inherits the terminal's environment; only hc and the store know whose the terminal is."""
        other = self.session()
        self.assert_silent(cli=other)
        self.assertEqual(self.ask(), ALLOWED)
        self.log.unlink()
        with self.subTest("a new program in the terminal of a worker that has proved its session"):
            self.store.pin(("scope", "t0", self.cli.generation, self.team_id))
            self.terminal(other)
            self.assert_silent(cli=other)
        with self.subTest("hc cannot say"):
            (self.root / "t0.json").unlink()
            self.assert_silent()

    def test_only_a_launcher_may_stand_between_the_terminal_and_the_session(self):
        session, between, root = self.cli.proc.pid, 50, 40
        record = {"pid": root, "argv": ["launcher"]}
        (self.root / "t0.json").write_text(json.dumps(record))
        for program, expected in (("/bin/sh launcher", ALLOWED), ("claude --model opus", None)):
            table = {session: (between, "claude"), between: (root, program), root: (1, "zsh")}
            with self.subTest(program), mock.patch.object(lib, "ps_entry", table.get):
                self.assertEqual(self.ask(), expected)

    def test_a_replacement_started_with_any_text_is_found_by_its_assignment(self):
        self.terminal(self.cli, task="Your hand-in was refused. Fix it and hand it in again.")
        self.assert_hard_reset_refused()

    def test_two_repositories_with_one_slug_are_told_apart_by_the_assignment(self):
        mine, run_dir = self.assignment, self.run_dir
        for repository in ("repo-0000", "repo-9999"):
            self.assignment = "theirs"
            self.keep_run_in(self.default_state, repository)
        self.assignment = mine
        self.terminal(self.cli, task="Read %s/t1/task.md and follow it." % self.run_dir)
        others_log, self.log = self.log, run_dir / "receipts" / "permissions.jsonl"
        self.assert_hard_reset_refused()
        self.assertFalse(others_log.exists())

    def test_a_run_outside_the_default_state_folder_gets_no_answer(self):
        """Its state is out of the hook's reach, and the command that started the worker is no record of it."""
        self.ledger.unlink()
        self.keep_run_in(self.root / "state")
        for launch in (None, "Your hand-in was refused. Fix it and hand it in again."):
            with self.subTest(launch or "the command names the run's path"):
                self.terminal(self.cli, task=launch)
                self.assert_silent(command="git reset --hard")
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


@pytest.mark.spec("A force push is allowed only with a lease to the ticket's own branch")
class PushAnswerTests(PermissionHookCase):
    PUSH = "git push --force-with-lease %s " + BRANCH

    def test_the_ledger_says_which_remote_is_the_runs(self):
        self.assertEqual(self.ask(self.PUSH % "origin"), ALLOWED)
        self.assertIsNone(self.ask(self.PUSH % "fork"))
        ledger = json.loads(self.ledger.read_text())
        del ledger["remote"]  # a run started before its ledger named one
        self.ledger.write_text(json.dumps(ledger))
        self.assertIsNone(self.ask(self.PUSH % "origin"))

    def test_git_says_what_a_short_destination_would_become(self):
        git(self.tree, "tag", "v1")
        self.assertEqual(
            self.ask("git push --force-with-lease origin HEAD:refs/heads/" + BRANCH), ALLOWED
        )
        self.assertIsNone(self.ask("git push --force-with-lease origin refs/tags/v1:" + BRANCH))
        git(self.tree, "tag", BRANCH)
        self.assertIsNone(self.ask(self.PUSH % "origin"))

    def test_the_checkouts_configuration_can_send_the_branch_elsewhere(self):
        git(self.tree, "config", "push.default", "upstream")
        self.assertIsNone(self.ask(self.PUSH % "origin"))


@pytest.mark.spec("The command that will run is the one judged")
class RewrittenCommandTests(PermissionHookCase):
    def test_the_verdict_is_about_the_prompts_command_not_the_one_the_worker_sent(self):
        """Claude Code puts a rewritten command in the prompt; the transcript still holds what the worker sent."""
        transcript = self.root / "transcript.jsonl"
        for sent, rewritten, expected in (
            ("rm ../outside", "rm notes.txt", ALLOWED),
            ("rm notes.txt", "rm ../outside", None),
        ):
            call = {"type": "tool_use", "name": "Bash", "input": {"command": sent}}
            transcript.write_text(json.dumps({"message": {"content": [call]}}) + "\n")
            with self.subTest(rewritten):
                answer = self.ask(rewritten, transcript_path=str(transcript))
                self.assertEqual(answer, expected)


class HeldPromptCase(PermissionHookCase):
    """A command the rules leave: the hook holds its prompt while the orchestrator's own code reads and answers it."""

    LEFT = "psql -c 'drop table s3cret'"

    def setUp(self):
        super().setUp()
        self.shown = []  # every prompt the Lead could read while the hook waited, once each

    def answering(self, *answers):
        """Give each answer, in order, to the prompt that is open when its turn comes."""
        left = list(answers)

        def look():
            for prompt in permissions.open_prompts(self.run_dir):
                if prompt not in self.shown:
                    self.shown.append(prompt)
                    if left:
                        self.assertTrue(
                            permissions.give_answer(self.run_dir, prompt["id"], *left.pop(0))
                        )

        self.while_held = look


@pytest.mark.spec("A command the hook leaves goes to the drive's Lead first")
class LeadAnswerTests(HeldPromptCase):
    def test_the_lead_reads_the_command_the_hook_left(self):
        self.answering()
        self.ask(self.LEFT)
        self.assertEqual(len(self.shown), 1)
        (prompt,) = self.shown
        self.assertEqual(prompt["command"], self.LEFT)
        self.assertEqual(prompt["worker"], "some-plan-t1")
        self.assertEqual(prompt["worktree"], str(self.tree))
        self.assertEqual(prompt["assignment_id"], self.assignment)
        self.assertIn("no rule", prompt["why"])
        self.assertIs(prompt["person"], False)

    def test_a_command_of_any_length_is_held(self):
        command = "psql -c '%s'" % ("s" * 200_000)
        self.answering(("allow once", "a long insert"))
        self.assertEqual(self.ask(command), ALLOWED)
        self.assertEqual([prompt["command"] for prompt in self.shown], [command])

    def test_allow_once_runs_that_command_and_the_next_one_asks_again(self):
        self.answering(("allow once", "a local database"))
        self.assertEqual(self.ask(self.LEFT), ALLOWED)
        self.assertIsNone(self.ask(self.LEFT))
        self.assertEqual([prompt["command"] for prompt in self.shown], [self.LEFT] * 2)

    def test_a_refusal_stops_the_command_and_carries_the_leads_reason(self):
        self.answering(("refuse", "use the fixture database"))
        answer = self.ask(self.LEFT)
        self.assertIsNotNone(answer)
        decision = answer["hookSpecificOutput"]["decision"]
        self.assertEqual(decision["behavior"], "deny")
        self.assertIn("use the fixture database", decision["message"])


@pytest.mark.spec("A Lead's answer reaches only the prompt it was written for")
class PromptLifeTests(HeldPromptCase):
    def test_after_ten_minutes_the_hook_lets_go_and_a_late_answer_is_not_taken(self):
        self.answering()
        self.assertIsNone(self.ask(self.LEFT))
        self.assertEqual(self.now, 600)
        self.assertEqual(permissions.open_prompts(self.run_dir), [])
        (prompt,) = self.shown
        self.assertFalse(permissions.give_answer(self.run_dir, prompt["id"], "allow once", "late"))

    def test_the_host_gives_the_hook_longer_than_it_waits(self):
        (entry,) = json.loads((HOOKS / "hooks.json").read_text())["hooks"]["PermissionRequest"]
        self.assertGreater(entry["hooks"][0]["timeout"], HOOK.WAIT_SECONDS)

    def test_a_prompt_whose_hook_was_killed_is_not_open(self):
        def killed():
            raise SystemExit(143)

        prompts = self.run_dir.joinpath(*permissions.PROMPTS)
        kept = mock.patch.object(
            os, "unlink", lambda *_a, **_k: None
        )  # a killed process cleans nothing up
        self.while_held = killed
        with kept:
            self.assertIsNone(self.ask(self.LEFT))
        self.assertEqual(len(list(prompts.glob("*.json"))), 1)
        self.assertEqual(permissions.open_prompts(self.run_dir), [])


@pytest.mark.spec("Some commands only a person may allow")
class PersonOnlyTests(HeldPromptCase):
    def test_the_hook_takes_no_allow_for_a_command_only_a_person_may_allow(self):
        for command in ("git push --force-with-lease origin main", "rm ../outside"):
            with self.subTest(command):
                self.shown = []
                self.answering(("allow once", "go on"))
                self.assertIsNone(self.ask(command))
                self.assertEqual([prompt["person"] for prompt in self.shown], [True])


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
            "bash -c 's3cret'",
            "git push --force origin s3cret:refs/heads/" + BRANCH,
            "rtk s3cret",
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
                ("refuse", "joined", ["make", "rm"]),
                ("refuse", "unreadable", []),
                ("refuse", "wrapper", ["bash"]),
                ("refuse", "push-plain-force", ["git"]),
                ("lead", "unknown", ["rtk"]),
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

    def test_a_line_cut_short_does_not_swallow_the_next_verdict(self):
        write = os.write
        with mock.patch.object(os, "write", lambda fd, data: write(fd, data[: len(data) // 2])):
            self.assertIsNone(self.ask("rm lost.txt"))
        self.assertEqual(self.ask("git reset --soft HEAD"), ALLOWED)
        self.assertEqual(self.ask("rm notes.txt"), ALLOWED)
        self.assertEqual(
            [line["rule"] for line in self.lines()], ["reset-keeps-files", "delete-inside"]
        )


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
