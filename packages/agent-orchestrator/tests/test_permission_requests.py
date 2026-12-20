"""A permission prompt the hook left, between the driver and the Lead: the request, the answer and what ends it.

`Prompt` stands in for the hook: it keeps the prompt's file locked as the hook's process does.
`tests/test_permission_hook.py` runs the real hook against the same `driver/permissions.py`."""

import fcntl
import json
import os
import subprocess
import sys
import unittest
import uuid
from pathlib import Path
from unittest import mock

import pytest
from agent_orchestrator import contracts, runtime_client
from agent_orchestrator.driver import permissions
from agent_orchestrator.runtime_client import permission_refusal
from fixtures import assignment, wait_result
from test_gates import GateFixture

LEAD = "t-lead"
COMMAND = "psql -c 'drop table s3cret'"
DECIDE = "decide plan.yaml t1"  # what the driver books as the start of the command it spells out
ASKS_THE_LEAD = pytest.mark.spec("A command the hook leaves goes to the drive's Lead first")
ONE_PROMPT = pytest.mark.spec("A Lead's answer reaches only the prompt it was written for")
PERSON_ONLY = pytest.mark.spec("Some commands only a person may allow")
LOGGED = pytest.mark.spec("Every permission decision is logged")
WAITS = pytest.mark.spec("A worker waiting on a prompt is named as such")

pytestmark = pytest.mark.integration


class Prompt:
    """One prompt the hook holds, until `close`."""

    def __init__(self, run_dir, worktree, command=COMMAND, person=False):
        self.id = uuid.uuid4().hex
        self.answer_path = run_dir.joinpath(*permissions.ANSWERS, self.id + ".json")
        self.path = run_dir.joinpath(*permissions.PROMPTS, self.id + ".json")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = open(self.path, "w", encoding="utf-8")  # noqa: SIM115 - it holds the lock
        fcntl.flock(self.stream, fcntl.LOCK_EX)
        row = {
            "id": self.id,
            "at": "2026-12-20T12:00:%02d+00:00" % len(list(self.path.parent.iterdir())),
            "assignment_id": "a-demo-t1",
            "worker": "demo-t1",
            "worktree": str(worktree),
            "command": command,
            "why": "no rule covers this program",
            "person": person,
        }
        json.dump(row, self.stream)
        self.stream.flush()

    def answer(self):
        """What the hook would read, without its time."""
        if not self.answer_path.exists():
            return None
        return json.loads(self.answer_path.read_text(encoding="utf-8"))

    def close(self):
        self.stream.close()


class PermissionCase(GateFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.alias_state(self.plan)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.caller("lead", LEAD)
        asked = mock.patch.object(runtime_client, "runtime_process", self.who_calls)
        asked.start()
        self.addCleanup(asked.stop)

    def env(self):
        """The Lead's own terminal starts the run and runs `decide`."""
        return dict(super().env(), HC_TERMINAL_ID=LEAD)

    def caller(self, kind, terminal=None):
        """Who `agent-runtime resolve` says runs `decide` from now on."""
        self.who = {"kind": kind, "verified": terminal is not None}
        self.who.update({"terminal": terminal} if terminal else {})

    def who_calls(self, argv, timeout=None):
        return subprocess.CompletedProcess(argv, 0, json.dumps({"caller": self.who}), "")

    def prompt(self, **how):
        found = Prompt(self.run_dir, self.worktree, **how)
        self.addCleanup(found.close)
        return found

    def blocked(self, **more):
        return wait_result([assignment("demo-t1", "blocked", "blocked")], **more)

    def working(self):
        return wait_result([assignment("demo-t1", "working", "working")])

    def finished(self):
        return [self.worker_done(tests=True), self.reviewer_done()]

    def lets_go(self, prompt):
        """A step before whose answer the hook let the prompt go."""
        return {"run": [["rm", str(prompt.path)]]}

    def nth_request(self, nth=1):
        name = "request.json" if nth == 1 else "request.%d.json" % nth
        return json.loads((self.run_dir / "t1" / name).read_text(encoding="utf-8"))

    def requests(self):
        return len(list((self.run_dir / "t1").glob("request*.json")))

    def actions(self, nth=1):
        return [option["action"] for option in self.nth_request(nth)["menu"]]

    def seeded(self, prompt):
        """The request the driver books and writes for this prompt, for a test of `decide` alone."""
        path = self.run_dir / "t1" / "request.json"
        task = {
            "packet": {"unit": "t1", "task_id": "t1"},
            "gate": "requested",
            "request": {
                "path": str(path),
                "kind": "permission",
                "permission": prompt.id,
                "decide": DECIDE,
            },
        }
        ledger = {"version": 1, "tasks": {"t1": task}, "lead_terminal": LEAD}
        (self.state_dir / "demo.json").write_text(json.dumps(ledger), encoding="utf-8")
        path.parent.mkdir(exist_ok=True)
        request = contracts.make_request(
            "t1",
            "t1",
            "permission",
            "demo-t1 waits on a permission prompt",
            [],
            menu=contracts.PERMISSION_ACTIONS,
            permission=permissions.prompt_shown(self.run_dir, prompt.id, DECIDE),
        )
        path.write_text(json.dumps(request), encoding="utf-8")
        return path

    def asked(self, *prompts):
        """A run whose driver stopped after it wrote one request per prompt: only the last is open, and the driver
        saw each of the others go."""
        steps = [self.blocked()]
        for prompt in prompts[:-1]:
            steps.append(self.blocked(**self.lets_go(prompt)))
        self.waits([*steps, {"run": [["false"]]}])  # the driver dies in the wait after
        self.run_until_dead()
        self.assertEqual(self.requests(), len(prompts))

    def run_until_dead(self):
        with self.assertRaises(Exception):  # noqa: B017 - whatever the fake's failed command raises
            self.run_driver()

    def decide(self, action, reason="because", prompt=None):
        """The Lead's `decide`, with the prompt it read: the one in the newest request, unless the test names one."""
        read = prompt.id if prompt else self.nth_request(self.requests())["permission"]["id"]
        return self.cli(*self.decide_argv("t1", action, reason)[4:], "--prompt", read)

    def answer_argv(self, prompt, action):
        return [*self.decide_argv("t1", action), "--prompt", prompt.id]

    def answers(self, prompt, action, **more):
        """A wait step during which the Lead answers the prompt."""
        return wait_result(run=[self.answer_argv(prompt, action)], **more)

    def log_lines(self):
        path = self.run_dir / "receipts" / "permissions.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def assert_refused(self, result, *words):
        self.assertEqual(result.returncode, 2, result.stdout)
        for word in words:
            self.assertIn(word, result.stderr)


@ASKS_THE_LEAD
class LeadRequestTests(PermissionCase):
    def test_the_request_shows_the_command_the_worker_its_worktree_and_why(self):
        self.asked(self.prompt())
        request = self.nth_request()
        shown = request["permission"]
        self.assertEqual(
            (shown["command"], shown["worker"], shown["worktree"], shown["why"]),
            (COMMAND, "demo-t1", str(self.worktree), "no rule covers this program"),
        )
        self.assertEqual(self.actions(), ["allow once", "refuse"])
        (wake,) = self.wake_lines("decision")
        self.assertIn("permission", wake)

    def test_the_command_stays_out_of_the_logs_and_the_ledger(self):
        """It can hold a secret, and those are read by more than the Lead."""
        prompt = self.prompt()
        self.waits([self.blocked(), self.answers(prompt, "allow once"), *self.finished()])
        self.run_driver()
        self.assertIn("s3cret", (self.run_dir / "t1" / "request.json").read_text())
        for path in (
            self.run_dir / "events.jsonl",
            self.run_dir / "wakes.jsonl",
            self.state_dir / "demo.json",
            self.run_dir / "receipts" / "permissions.jsonl",
            prompt.answer_path,
        ):
            with self.subTest(path.name):
                self.assertNotIn("s3cret", path.read_text())

    def test_a_command_of_any_length_is_shown_whole(self):
        command = "psql -c '%s'" % ("\n" * 200_000)  # JSON writes each of these as two characters
        prompt = self.prompt(command=command)
        self.asked(prompt)
        self.assertEqual(self.nth_request()["permission"]["command"], command)
        self.assertEqual(self.decide("allow once").returncode, 0)

    def test_an_allow_reaches_the_hook_and_the_worker_goes_on_undisturbed(self):
        prompt = self.prompt()
        self.waits([self.blocked(), self.answers(prompt, "allow once"), *self.finished()])
        self.run_driver()
        self.assertEqual((prompt.answer() or {}).get("answer"), "allow once")
        self.assertEqual(self.requests(), 1)
        self.assertEqual(self.calls("resume"), [])
        self.assertEqual(self.task()["gate"], "done")
        self.assertEqual([row["action"] for row in self.run_events("decision")], ["allow once"])

    def test_a_refusal_reaches_the_hook_with_its_reason(self):
        prompt = self.prompt()
        self.asked(prompt)
        result = self.decide("refuse", "use the fixture database")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            prompt.answer(), {"answer": "refuse", "reason": "use the fixture database"}
        )
        log = self.run_dir / "receipts" / "permissions.jsonl"
        for path in (log, prompt.answer_path, self.run_dir / "t1" / "request.json"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_the_json_form_answers_too(self):
        prompt = self.prompt()
        self.seeded(prompt)
        path = self.root / "decision-in.json"
        path.write_text(json.dumps({"action": "allow once", "reason": "fine", "prompt": prompt.id}))
        argv = ["decide", str(self.plan), "t1", "--json", str(path)]
        result = self.cli(*argv, "--state-dir", str(self.state_dir))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((prompt.answer() or {}).get("answer"), "allow once")


@ONE_PROMPT
class AnswerBindingTests(PermissionCase):
    def test_an_answer_after_the_prompt_closed_is_refused(self):
        prompt = self.prompt()
        self.seeded(prompt)
        prompt.close()
        for action in ("allow once", "refuse"):
            with self.subTest(action):
                self.assert_refused(self.decide(action), "the prompt is gone")
        self.assertIsNone(prompt.answer())
        self.assertEqual(self.log_lines(), [])

    def test_an_answer_after_the_request_expired_is_refused(self):
        prompt = self.prompt()
        self.waits([self.blocked(), self.lets_go(prompt), *self.finished()])
        self.run_driver()
        self.assert_refused(self.decide("allow once"), "the prompt is gone")

    def test_an_answer_to_a_command_another_took_the_place_of_is_refused(self):
        first, second = self.prompt(command="make a"), self.prompt(command="make b")
        self.asked(first, second)
        self.assert_refused(self.decide("allow once", prompt=first), "the prompt is gone")
        self.assertIsNone(second.answer())
        self.assertEqual(self.decide("allow once", prompt=second).returncode, 0)
        self.assertEqual((second.answer() or {}).get("answer"), "allow once")

    def test_a_request_that_shows_anything_else_than_its_prompt_is_refused(self):
        """The request lies where a worker can write; the hook's own file does not."""
        for field in ("worktree", "worker", "why", "command", "id", "decide", "note"):
            with self.subTest(field):
                prompt = self.prompt()
                path = self.seeded(prompt)
                request = json.loads(path.read_text())
                request["permission"][field] = "something else"
                path.write_text(json.dumps(request))
                result = self.decide("allow once", prompt=prompt)
                self.assert_refused(result, "the prompt is gone", "another %s" % field)
                self.assertIsNone(prompt.answer())

    def test_an_answer_for_a_prompt_whose_request_file_was_removed_reaches_no_other(self):
        """A worker can remove the file of an expired request, and the next one then takes its name."""
        first, second = self.prompt(command="make a"), self.prompt(command="make b")
        hidden = second.path.with_suffix(".hidden")
        os.rename(second.path, hidden)
        request = str(self.run_dir / "t1" / "request.json")
        opens = [["rm", request], ["mv", str(hidden), str(second.path)]]
        gone = dict(self.working(), **self.lets_go(first))
        self.waits([self.blocked(), gone, self.blocked(run=opens), {"run": [["false"]]}])
        self.run_until_dead()
        self.assertEqual(self.nth_request()["permission"]["command"], "make b")
        self.assertEqual(len(self.wake_lines("decision")), 2)
        self.assert_refused(self.decide("allow once", "a", prompt=first), "the prompt is gone")
        self.assertIsNone(second.answer())
        self.assertEqual(self.decide("allow once", "b", prompt=second).returncode, 0)

    def test_a_request_rewritten_to_another_open_prompt_is_refused(self):
        """Two workers wait; one makes its unit's request show the other's prompt after the Lead read it."""
        mine, other = self.prompt(command="make a"), self.prompt(command="make b")
        path = self.seeded(mine)
        request = json.loads(path.read_text())
        shown = permissions.prompt_shown(self.run_dir, other.id, DECIDE)
        path.write_text(json.dumps(dict(request, permission=shown)))
        self.assert_refused(self.decide("allow once", "a", prompt=mine), "the prompt is gone")
        self.assertIsNone(mine.answer())
        self.assertIsNone(other.answer())

    def test_an_answer_that_names_no_prompt_is_refused(self):
        prompt = self.prompt()
        self.seeded(prompt)
        result = self.cli(*self.decide_argv("t1", "allow once")[4:])
        self.assert_refused(result, "does not name the prompt", "--prompt")
        self.assertIsNone(prompt.answer())

    def test_only_the_runs_lead_or_a_person_answers(self):
        prompt = self.prompt()
        self.seeded(prompt)
        for who, kind, terminal in (
            ("a spawned worker", "worker", "t-worker"),
            ("the Lead of another run", "lead", "t-other"),
            ("a session nobody can place", "unknown", None),
        ):
            for action in ("allow once", "refuse"):
                with self.subTest(who, action=action):
                    self.caller(kind, terminal)
                    self.assert_refused(self.decide(action), "the run's Lead", LEAD)
        self.assertIsNone(prompt.answer())
        self.assertEqual(self.nth_request()["status"], "open")


@ONE_PROMPT
def test_a_person_in_a_plain_terminal_answers_and_an_agent_nobody_can_place_does_not():
    class Done:
        returncode, stdout, stderr = 0, '{"caller": {"kind": "unknown", "verified": false}}', ""

    def process(argv, timeout=None):
        return Done

    assert permission_refusal(LEAD, env={}, process=process) is None
    refusal = permission_refusal(LEAD, env={"CLAUDECODE": "1"}, process=process)
    assert refusal and LEAD in refusal


@ONE_PROMPT
@pytest.mark.parametrize(
    "answer",
    [
        subprocess.TimeoutExpired("agent-runtime", 10),
        "{}",
        '{"caller": {"kind": "unknown", "verified": false, "unread": "hc did not answer"}}',
        '{"caller": {"kind": "lead", "verified": true, "terminal": "%s", "unread": "t9"}}' % LEAD,
    ],
    ids=["no answer", "no caller", "a lookup that could not see", "a nearer one may be missing"],
)
def test_a_lookup_that_failed_makes_nobody_a_person(answer):
    """A worker can lack every marker of its host, so their absence is no evidence."""

    def process(argv, timeout=None):
        if isinstance(answer, Exception):
            raise answer
        return subprocess.CompletedProcess(argv, 0, answer, "")

    refusal = permission_refusal(LEAD, env={}, process=process)
    assert refusal and "could not say who asks" in refusal


@PERSON_ONLY
class PersonOnlyTests(PermissionCase):
    def test_the_request_offers_no_allow_and_sends_a_person_to_the_terminal(self):
        prompt = self.prompt(command="rm ../outside", person=True)
        self.asked(prompt)
        request = self.nth_request()
        self.assertEqual(self.actions(), ["refuse"])
        self.assertIn("a person must answer it in the worker's terminal", request["reason"])
        self.assert_refused(self.decide("allow once"), "a person must answer")
        self.assertIsNone(prompt.answer())
        self.assertEqual(self.nth_request()["status"], "open")

    def test_the_menu_in_the_request_does_not_decide_who_may_allow(self):
        """A worker could write one that offers `allow once`; the hook's own file says who may."""
        prompt = self.prompt(person=True)
        path = self.seeded(prompt)
        self.assert_refused(self.decide("allow once"), "a person must answer")
        self.assertIsNone(prompt.answer())
        self.assertEqual(json.loads(path.read_text())["status"], "open")


@LOGGED
class AnswerLogTests(PermissionCase):
    def test_an_answer_leaves_a_line_after_one_that_was_cut_short(self):
        prompt = self.prompt()
        self.seeded(prompt)
        log = self.run_dir / "receipts" / "permissions.jsonl"
        log.write_text('{"verdict": "lead"}\n{"at": "cut')
        self.assertEqual(self.decide("allow once", "a local database").returncode, 0)
        _, line = self.log_lines()
        self.assertEqual(
            (line["request"], line["answer"], line["reason"], line["worker"]),
            (prompt.id, "allow once", "a local database", "demo-t1"),
        )

    def test_no_answer_is_given_when_the_log_cannot_be_written(self):
        prompt = self.prompt()
        self.seeded(prompt)
        (self.run_dir / "receipts" / "permissions.jsonl").mkdir()
        self.assertNotEqual(self.decide("allow once").returncode, 0)
        self.assertIsNone(prompt.answer())
        self.assertEqual(self.nth_request()["status"], "open")


@WAITS
class PromptRequestTests(PermissionCase):
    def test_one_prompt_makes_one_request_however_often_the_terminal_reads_blocked(self):
        prompt = self.prompt()
        decided = self.answers(
            prompt, "refuse", assignments=[assignment("demo-t1", "blocked", "blocked")]
        )
        self.waits([self.blocked(), self.blocked(), decided, *self.finished()])
        self.run_driver()
        self.assertEqual(self.requests(), 1)
        self.assertIn("permission", self.nth_request())
        self.assertEqual(self.wake_lines("held"), [])

    def test_the_hooks_prompt_replaces_a_request_the_driver_raised_before_it_opened(self):
        """The terminal reads blocked the moment the prompt shows, before the hook has judged the command."""
        prompt = self.prompt()
        hidden = prompt.path.with_suffix(".hidden")
        os.rename(prompt.path, hidden)
        opens = self.blocked(run=[["mv", str(hidden), str(prompt.path)]])
        self.waits([self.blocked(), opens, self.answers(prompt, "allow once"), *self.finished()])
        self.run_driver()
        self.assertIn("hc read", self.nth_request(1)["reason"])
        self.assertEqual(self.nth_request(1)["status"], "resolved")
        self.assertEqual(self.requests(), 2)
        self.assertEqual((prompt.answer() or {}).get("answer"), "allow once")

    def test_a_request_expires_when_its_hook_lets_go(self):
        prompt = self.prompt()
        self.waits([self.blocked(), self.lets_go(prompt), *self.finished()])
        self.run_driver()
        self.assertEqual(self.nth_request()["status"], "resolved")
        self.assertEqual(len(self.wake_lines("expired")), 1)
        wake = self.wake_lines("expired")[0]
        self.assertIn("the prompt is gone", wake)
        self.assertIn("send no keys", wake)
        self.assertEqual(self.requests(), 1)

    def test_a_prompt_the_hook_left_standing_is_a_persons(self):
        prompt = self.prompt()
        self.waits(
            [self.blocked(), self.blocked(**self.lets_go(prompt)), self.working(), *self.finished()]
        )
        self.run_driver()
        self.assertEqual(len(self.wake_lines("expired")), 2)  # each request, with its own prompt
        self.assertEqual(self.requests(), 2)
        reason = self.nth_request(2)["reason"]
        self.assertIn("hc read", reason)
        self.assertIn("a person's to answer", reason)

    def test_a_person_who_answers_in_the_terminal_ends_the_request_and_the_hooks_wait(self):
        prompt = self.prompt()
        self.waits([self.blocked(), self.working(), *self.finished()])
        self.run_driver()
        self.assertEqual(len(self.wake_lines("expired")), 1)
        self.assertEqual((prompt.answer() or {}).get("answer"), "closed")
        self.assertEqual(self.requests(), 1)

    def test_a_terminal_that_does_not_read_blocked_yet_does_not_expire_the_request(self):
        """The terminal's state arrives after the prompt does; until it was seen blocked, `working` is old news."""
        prompt = self.prompt()
        self.waits(
            [
                self.working(),
                self.working(),
                self.blocked(),
                self.answers(prompt, "allow once"),
                *self.finished(),
            ]
        )
        self.run_driver()
        self.assertEqual(self.wake_lines("expired"), [])
        self.assertEqual((prompt.answer() or {}).get("answer"), "allow once")

    def cut_short(self, prompt):
        """A `decide` that died after the hook had its answer and before the request was resolved."""
        script = (
            "import sys; from agent_orchestrator.driver import permissions as p; "
            "assert p.give_answer(sys.argv[1], sys.argv[2], 'allow once', 'a local database')"
        )
        return [sys.executable, "-c", script, str(self.run_dir), prompt.id]

    def test_an_answer_whose_decide_died_is_recorded_as_the_leads(self):
        prompt = self.prompt()
        self.waits([self.blocked(), {"run": [self.cut_short(prompt)]}, *self.finished()])
        self.run_driver()
        self.assertEqual(self.wake_lines("expired"), [])
        decision = json.loads(Path(self.nth_request()["decision"]).read_text())
        self.assertEqual(
            (decision["action"], decision["reason"]), ("allow once", "a local database")
        )

    def test_a_complete_after_a_decide_that_died_keeps_the_leads_answer(self):
        prompt = self.prompt()
        done = self.worker_done(tests=True)
        done["run"] = [*done.get("run", []), self.cut_short(prompt)]
        self.waits([self.blocked(), done, self.reviewer_done()])
        self.run_driver()
        decision = json.loads(Path(self.nth_request()["decision"]).read_text())
        self.assertEqual(decision["action"], "allow once")
        self.assertEqual(self.task()["gate"], "done")

    def test_the_workers_complete_resolves_its_permission_request(self):
        self.prompt()
        self.waits([self.blocked(), *self.finished()])
        self.run_driver()
        self.assertEqual(self.nth_request()["status"], "resolved")
        self.assertEqual(self.wake_lines("held"), [])
        self.assertEqual(self.task()["gate"], "done")

    def test_a_complete_that_arrives_with_the_leads_answer_is_read(self):
        prompt = self.prompt()
        done = self.worker_done(tests=True)
        done["run"] = [*done.get("run", []), self.answer_argv(prompt, "allow once")]
        self.waits([self.blocked(), done, self.reviewer_done()])
        self.run_driver()
        self.assertEqual(self.task()["gate"], "done")
        self.assertEqual(self.requests(), 1)


@ASKS_THE_LEAD
class RunsLeadTests(PermissionCase):
    def test_the_ledger_names_the_terminal_that_started_the_run(self):
        self.waits([*self.finished()])
        self.run_driver()
        self.assertEqual(self.ledger().get("lead_terminal"), LEAD)
        (self.home / "hc").write_text("#!/bin/sh\n", encoding="utf-8")
        (self.home / "hc").chmod(0o755)
        self.run_driver("--notify-terminal", "t-other")  # who hears of a wake decides nothing
        self.assertEqual(self.ledger().get("lead_terminal"), LEAD)

    def test_a_launched_run_is_its_launchers(self):
        """`launch` runs the driver in a pane of its own, so it names the terminal it was run in."""
        self.waits([*self.finished()])
        self.run_driver("--lead-terminal", "t-launcher")
        self.assertEqual(self.ledger().get("lead_terminal"), "t-launcher")
