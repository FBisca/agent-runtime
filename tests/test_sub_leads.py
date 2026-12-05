"""A Lead starts a sub-Lead with `spawn kind=lead` and stops it: hc starts the terminal unparented, the
store keeps the start edge, and the sub-Lead is no work the starter's wait or Stop guard waits on."""

import json
import sqlite3
import sys

import pytest
from test_mcp_server import InProcessSession
from tools_harness import RUNTIME_SRC, InProcessToolCase

sys.path.insert(0, str(RUNTIME_SRC))
sys.path.insert(0, str(RUNTIME_SRC.parents[2] / "hooks"))
import hook_lib  # noqa: E402
from agent_runtime import agent_runtime as lib  # noqa: E402
from agent_runtime import rhythm  # noqa: E402
from agent_runtime.dispatch_store import Store  # noqa: E402

pytestmark = pytest.mark.integration

SUB = {"name": "sub", "address": "t5", "parent": None, "status": "working"}
STARTER = {"name": "lead", "address": "t0", "parent": None, "status": "working"}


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
        self.assertNotIn("--parent", argv)
        self.assertEqual(argv[argv.index("--cwd") + 1], "/tmp/other-repo")
        sub_env = self.full_env(HC_TERMINAL_ID="t5", CODEX_THREAD_ID="sub-session")
        self.assertEqual(lib.resolve(sub_env, hc_runner=lambda _: SUB)["role"], "lead")
        sub = InProcessSession(sub_env)
        sub.handshake()
        result, text = self.call(sub, "wait", {"target": "inbox", "timeout": 0})
        self.assertFalse(result["isError"], text)
        store = Store(self.full_env())
        self.assertEqual(store.starter(self.team_of("t5")), self.team_of("t0"))
        self.assertIsNone(store.starter(self.team_of("t0")))

    @pytest.mark.spec("Sub-Lead start")
    def test_the_starter_s_wait_and_stop_guard_ignore_a_working_sub_lead(self):
        self.spawn_sub()
        result, text = self.call(self.starter, "wait", {"target": "all", "timeout": 0})
        self.assertFalse(result["isError"], text)
        batch = result["structuredContent"]
        self.assertEqual(batch["unfinished"], [])
        self.assertEqual(batch["assignments"], [])
        with sqlite3.connect(Store(self.full_env()).path) as db:
            scope, generation = db.execute(
                "SELECT scope,generation FROM teams WHERE lead='t0'"
            ).fetchone()
        _, found = hook_lib.lead_check(self.full_env(), who=(scope, "t0", generation))
        self.assertIsNotNone(found)
        self.assertIsNone(rhythm.stop_refusal(found))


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
