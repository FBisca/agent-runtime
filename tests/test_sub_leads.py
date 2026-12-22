"""A Lead starts a sub-Lead with `spawn kind=lead` and stops it: hc starts the terminal unparented, the
store keeps the start edge, and the sub-Lead is no work the starter's wait or Stop guard waits on."""

import json
import os
import sqlite3
import sys
from contextlib import nullcontext
from unittest import mock

import pytest
from test_mcp_server import InProcessSession
from tools_harness import RUNTIME_SRC, InProcessToolCase

sys.path.insert(0, str(RUNTIME_SRC))
sys.path.insert(0, str(RUNTIME_SRC.parents[2] / "hooks"))
import hook_lib  # noqa: E402
from agent_runtime import agent_runtime as lib  # noqa: E402
from agent_runtime import hc_tools, rhythm  # noqa: E402
from agent_runtime.dispatch_store import Store  # noqa: E402

pytestmark = pytest.mark.integration

SUB = {"name": "sub", "address": "t5", "parent": None, "status": "working"}
STARTER = {
    "name": "lead",
    "address": "t0",
    "parent": None,
    "status": "working",
    "pid": os.getppid(),
}


class SubLeadCase(InProcessToolCase):
    """A starter Lead on t0 whose hc answers a sub-Lead named `sub` at t5, with no parent."""

    def setUp(self):
        super().setUp()
        self.env = {"HC_SCOPE": "sub-leads", "AGENT_RUNTIME_DISPATCH": "1"}
        replies = {
            "get:t0": {"out": json.dumps(STARTER)},
            "get:sub": {"out": json.dumps(SUB)},
            "get:t5": {"out": json.dumps(SUB)},
            "ls": {"out": json.dumps({"terminals": [STARTER, SUB]})},
        }
        self.starter = self.start(replies, dict(self.env, CODEX_THREAD_ID="starter-session"))

    def spawn_sub(self):
        result, text = self.call(
            self.starter,
            "spawn",
            {"kind": "lead", "name": "sub", "task": "continue the plan", "cwd": "/tmp/other-repo"},
        )
        self.assertFalse(result["isError"], text)
        return result["structuredContent"]

    def team_of(self, lead):
        with sqlite3.connect(Store(self.full_env()).path) as db:
            row = db.execute(
                "SELECT id FROM teams WHERE lead=? ORDER BY rowid DESC", (lead,)
            ).fetchone()
        return row[0] if row else None

    def show(self, *rows):
        """What `hc ls` answers from now on, beside the starter."""
        replies = json.loads((self.dir / "replies").read_text())
        replies["ls"] = {"out": json.dumps({"terminals": [STARTER, *rows]})}
        (self.dir / "replies").write_text(json.dumps(replies))

    def wait(self, timeout=0):
        result, text = self.call(self.starter, "receive_events", {"timeout": timeout})
        self.assertFalse(result["isError"], text)
        return result["structuredContent"]

    @staticmethod
    def events(batch):
        """The sub-Lead events of a wait result, without their next steps."""
        return [(e["name"], e["role"], e["state"]) for e in batch.get("leads", [])]

    def full_env(self, **extra):
        env = {
            "PATH": "%s:/usr/bin:/bin" % (self.dir / "bin"),
            "HOME": str(self.dir / "home"),
            "HC_TERMINAL_ID": "t0",
        }
        env.update(self.env, **extra)
        return env


class SubLeadStartTests(SubLeadCase):
    @pytest.mark.spec("Sub-Lead start")
    def test_a_sub_lead_starts_unparented_and_its_team_names_the_starter(self):
        started = self.spawn_sub()
        self.assertEqual((started["name"], started["address"]), ("sub", "t5"))
        self.assertNotIn("assignment_id", started)  # a sub-Lead owes no report
        (argv,) = self.runs("run")
        self.assertEqual(argv[argv.index("--cwd") + 1], "/tmp/other-repo")
        sub_env = self.full_env(HC_TERMINAL_ID="t5", CODEX_THREAD_ID="sub-session")
        self.assertEqual(lib.resolve(sub_env, hc_runner=lambda _: SUB)["role"], "lead")
        sub = InProcessSession(sub_env)
        sub.handshake()
        result, text = self.call(sub, "receive_events", {"timeout": 0})
        self.assertFalse(result["isError"], text)
        store = Store(self.full_env())
        self.assertEqual(store.starter(self.team_of("t5")), self.team_of("t0"))
        self.assertIsNone(store.starter(self.team_of("t0")))

    @pytest.mark.spec("Sub-Lead start")
    def test_the_starter_s_wait_and_stop_guard_ignore_a_working_sub_lead(self):
        self.spawn_sub()
        with sqlite3.connect(Store(self.full_env()).path) as db:
            scope, generation = db.execute(
                "SELECT scope,generation FROM teams WHERE lead='t0'"
            ).fetchone()
        who = (scope, "t0", generation)
        # Before any wait: a working sub-Lead alone holds no Stop guard.
        _, before = hook_lib.lead_check(self.full_env(), who=who)
        self.assertIsNotNone(before)
        self.assertIsNone(rhythm.stop_refusal(before))
        result, text = self.call(self.starter, "receive_events", {"timeout": 0})
        self.assertFalse(result["isError"], text)
        batch = result["structuredContent"]
        self.assertEqual(batch["unfinished"], [])
        self.assertEqual(batch["assignments"], [])
        _, found = hook_lib.lead_check(self.full_env(), who=who)
        self.assertIsNotNone(found)
        self.assertIsNone(rhythm.stop_refusal(found))

    @pytest.mark.spec("Wait")
    def test_a_live_sub_lead_keeps_the_wait_pending_and_an_exited_one_leaves_it_empty(self):
        self.spawn_sub()
        self.assertEqual(self.wait()["reason"], "timeout")
        self.show(dict(SUB, state="exited"))
        self.assertEqual(self.wait(30)["reason"], "attention")
        self.assertEqual(self.wait(30)["reason"], "empty")


class OrdinarySubLeadCleanupTests(SubLeadCase):
    @pytest.mark.spec("Managed sub-lead launch evidence")
    def test_a_manual_sub_lead_whose_launch_fails_is_still_removed_by_name(self):
        def lost(argv, *args, **kwargs):
            answer = real_run(argv, *args, **kwargs)
            if argv[:2] == ["hc", "run"]:
                raise hc_tools.ToolError("hc run timed out after 30s")
            return answer

        def unsent():
            replies = json.loads((self.dir / "replies").read_text())
            replies["run"] = {"out": json.dumps({"first_message": {"sent": False}})}
            (self.dir / "replies").write_text(json.dumps(replies))
            return nullcontext()

        real_run = hc_tools.run
        for failure, arrange in (
            ("timed out", lambda: mock.patch.object(hc_tools, "run", lost)),
            ("task was not sent", unsent),
        ):
            with self.subTest(failure), arrange():
                before = len(self.runs())
                result, text = self.call(
                    self.starter,
                    "spawn",
                    {"kind": "lead", "name": "sub", "task": "continue", "cwd": "/tmp"},
                )
                self.assertTrue(result["isError"], text)
                self.assertIn(failure, text)
                self.assertIn("its terminal was removed; spawn it again", text)
                self.assertEqual(
                    [c for c in self.runs()[before:] if c[0] in ("kill", "rm")],
                    [["kill", "sub"], ["rm", "sub"]],
                )


class SubLeadEventTests(SubLeadCase):
    """A sub-Lead's terminal needing its starter is an event of the starter's wait."""

    def setUp(self):
        super().setUp()
        self.spawn_sub()

    @pytest.mark.spec("Sub-Lead events at the starter")
    def test_a_blocked_sub_lead_is_attention_and_not_unfinished_work(self):
        self.show(dict(SUB, status={"app": "claude", "state": "blocked"}))
        batch = self.wait()
        self.assertEqual(batch["reason"], "attention", batch)
        self.assertEqual(self.events(batch), [("sub", "lead", "blocked")])
        self.assertIn("ask the user", batch["leads"][0]["next"])
        self.assertEqual((batch["unfinished"], batch["assignments"]), ([], []))

    @pytest.mark.spec("Sub-Lead events at the starter")
    def test_a_sub_lead_that_errors_or_ends_is_attention_naming_that_state(self):
        stranger = dict(SUB, name="stranger", parent=None)  # hc gave t5 to another terminal
        for case, rows, state in (
            ("error", [dict(SUB, status="error")], "error"),
            ("exited", [dict(SUB, state="exited")], "exited"),
            ("removed", [], "exited"),
            ("address reused", [stranger], "exited"),
        ):
            with self.subTest(case):
                self.show(SUB)
                self.wait()
                self.show(*rows)
                batch = self.wait()
                self.assertEqual(batch["reason"], "attention", batch)
                self.assertEqual(self.events(batch), [("sub", "lead", state)])

    @pytest.mark.spec("Attention once per episode")
    def test_a_sub_lead_still_blocked_is_not_returned_again_until_it_blocks_anew(self):
        blocked = dict(SUB, status="blocked", turn=1)
        self.show(blocked)
        self.assertEqual(self.events(self.wait()), [("sub", "lead", "blocked")])
        again = self.wait()
        self.assertEqual((again["reason"], self.events(again)), ("timeout", []))
        self.show(SUB)
        self.wait()
        self.show(blocked)
        self.assertEqual(self.events(self.wait()), [("sub", "lead", "blocked")])


class TakenSubLeadTests(SubLeadCase):
    """hc gives a gone terminal's address and name away, perhaps before the starter's next wait."""

    def setUp(self):
        super().setUp()
        self.spawn_sub()
        self.store = Store(self.full_env())
        self.team = self.team_of("t0")
        with sqlite3.connect(self.store.path) as db:
            (self.scope,) = db.execute(
                "SELECT scope FROM teams WHERE id=?", (self.team,)
            ).fetchone()
        self.other = self.store.team(self.scope, "t8", "other-session")

    def bind_worker(self, team, name, address):
        identity = self.store.register(team, name)
        self.store.bind(identity["assignment_id"], address, self.scope)

    def start_lead(self, team, name, address):
        self.store.start_lead(team, name, address, self.store.team_mark())

    @pytest.mark.spec("Sub-Lead events at the starter")
    def test_an_exit_is_still_returned_after_the_address_or_the_name_was_taken(self):
        theirs = {"name": "w", "address": "t5", "parent": "t8", "status": "working"}
        for case, take, now in (
            ("another Lead's worker", lambda: self.bind_worker(self.other, "w", "t5"), theirs),
            ("another Lead's sub-Lead", lambda: self.start_lead(self.other, "w", "t5"), theirs),
            (
                "the starter's next sub-Lead",
                lambda: self.start_lead(self.team, "sub", "t6"),
                dict(SUB, address="t6"),
            ),
            (
                "the starter's next worker",
                lambda: self.bind_worker(self.team, "sub", "t9"),
                dict(SUB, address="t9", parent="t0"),
            ),
        ):
            with self.subTest(case):
                self.spawn_sub()
                self.show(SUB)
                self.wait()  # the new sub-Lead runs, and what an earlier case left is heard
                take()
                self.show(now)
                batch = self.wait()
                self.assertEqual(batch["reason"], "attention", batch)
                self.assertEqual(self.events(batch), [("sub", "lead", "exited")])
                self.assertIn("nothing to collect or stop", batch["leads"][0]["next"])
                self.assertEqual(self.events(self.wait()), [])

    @pytest.mark.spec("Attention once per episode")
    def test_an_exit_already_returned_or_a_stopped_sub_lead_leaves_nothing_owed(self):
        for case, end in (
            ("returned", lambda: (self.show(), self.wait())),
            ("stopped", lambda: self.call(self.starter, "stop", {"name": "sub"})),
        ):
            with self.subTest(case):
                self.spawn_sub()
                self.show(SUB)
                self.wait()
                end()
                self.bind_worker(self.other, case, "t5")
                batch = self.wait()
                self.assertEqual((batch["reason"], self.events(batch)), ("empty", []))


class SubLeadStopTests(SubLeadCase):
    @pytest.mark.spec("Sub-Lead stop")
    def test_stopping_a_sub_lead_ends_its_terminal_and_list_shows_it_stopped(self):
        self.spawn_sub()
        result, text = self.call(self.starter, "stop", {"name": "sub"})
        self.assertFalse(result["isError"], text)
        self.assertEqual(self.runs("kill"), [["kill", "sub"]])
        self.assertEqual(self.runs("rm"), [["rm", "sub"]])
        result, text = self.call(self.starter, "list", {})
        self.assertFalse(result["isError"], text)
        listed = json.loads(text)
        listed = listed.get("result", listed) if isinstance(listed, dict) else listed
        sub = [row for row in listed if row["name"] == "sub"]
        self.assertEqual([(row["role"], row["state"]) for row in sub], [("lead", "stopped")])

    @pytest.mark.spec("Sub-Lead stop")
    def test_stop_ends_a_worker_that_took_a_gone_sub_lead_s_name(self):
        self.spawn_sub()
        # The sub-Lead is removed outside stop, and a worker of the same name starts at a new address.
        replies = json.loads((self.dir / "replies").read_text())
        worker = {"name": "sub", "address": "t9", "parent": "t0", "status": "working"}
        replies["get:sub"] = replies["get:t9"] = {"out": json.dumps(worker)}
        (self.dir / "replies").write_text(json.dumps(replies))
        result, text = self.call(
            self.starter, "spawn", {"kind": "worker", "name": "sub", "task": "t", "cwd": "/tmp"}
        )
        self.assertFalse(result["isError"], text)
        result, text = self.call(self.starter, "stop", {"name": "sub"})
        self.assertFalse(result["isError"], text)
        self.assertEqual(text, "stopped sub")
        self.assertEqual(self.runs("kill"), [["kill", "sub"]])


class StartEdgeTests(InProcessToolCase):
    """The start edge names the sub-Lead's own team, not whichever Lead holds its address later."""

    def setUp(self):
        super().setUp()
        self.store = Store({"HOME": str(self.dir / "home")})
        self.starter_team = self.store.team("scope", "t0", "starter-session")

    @pytest.mark.spec("Sub-Lead start")
    def test_a_lead_that_reuses_a_sub_lead_s_address_has_no_starter(self):
        mark = self.store.team_mark()
        self.store.start_lead(self.starter_team, "sub", "t5", mark)
        sub = self.store.team("scope", "t5", "sub-session")
        self.assertEqual(self.store.starter(sub), self.starter_team)
        # The sub-Lead's terminal is removed outside stop and hc gives t5 to an unrelated Lead.
        stranger = self.store.team("scope", "t5", "stranger-session")
        self.assertIsNone(self.store.starter(stranger))

    @pytest.mark.spec("Sub-Lead start")
    def test_a_sub_lead_that_registers_before_its_edge_is_recorded_names_its_starter(self):
        earlier = self.store.team(
            "scope", "t5", "earlier-session"
        )  # a Lead t5 held before the launch
        mark = self.store.team_mark()
        sub = self.store.team(
            "scope", "t5", "sub-session"
        )  # the sub-Lead's first call wins the race
        self.store.start_lead(self.starter_team, "sub", "t5", mark)
        self.assertEqual(self.store.starter(sub), self.starter_team)
        self.assertIsNone(self.store.starter(earlier))
