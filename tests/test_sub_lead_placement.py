"""A sub-Lead runs as a child of its starter's terminal that outlives the starter, so Herdr shows it in the
starter's tab; hc then names the starter as its parent, and the store's start edge keeps it a Lead."""

import io
import json
import os
import sqlite3
from contextlib import redirect_stdout
from unittest import mock

import pytest
from agent_runtime import agent_runtime as lib
from agent_runtime.dispatch_store import Store
from test_mcp_server import InProcessSession
from tools_harness import InProcessToolCase

pytestmark = pytest.mark.integration

STARTER = {"name": "lead", "address": "t0", "parent": None, "state": "live", "status": "working"}
SUB = {"name": "sub", "address": "t5", "parent": "t0", "state": "live", "status": "working"}


class PlacementCase(InProcessToolCase):
    """A starter Lead on t0 whose hc answers a sub-Lead named `sub` at t5, parented to t0."""

    def setUp(self):
        super().setUp()
        self.env = {"HC_SCOPE": "sub-lead-placement", "AGENT_RUNTIME_DISPATCH": "1"}
        sub = dict(SUB, pid=os.getppid())  # the sub-Lead's terminal root is this process's parent
        replies = {
            "get:t0": {"out": json.dumps(STARTER)},
            "get:sub": {"out": json.dumps(sub)},
            "get:t5": {"out": json.dumps(sub)},
            "ls": {"out": json.dumps({"terminals": [STARTER, sub]})},
        }
        self.starter = self.start(replies, self.full_env(CODEX_THREAD_ID="starter-session"))
        result, text = self.call(
            self.starter,
            "spawn",
            {"kind": "lead", "name": "sub", "task": "continue the plan", "cwd": "/tmp/other-repo"},
        )
        self.assertFalse(result["isError"], text)

    def full_env(self, **extra):
        env = {
            "PATH": "%s:/usr/bin:/bin" % (self.dir / "bin"),
            "HOME": str(self.dir / "home"),
            "HC_TERMINAL_ID": "t0",
        }
        env.update(self.env, **extra)
        return env

    def sub_env(self):
        return self.full_env(HC_TERMINAL_ID="t5", CODEX_THREAD_ID="sub-session")

    def team_of(self, lead):
        with sqlite3.connect(Store(self.full_env()).path) as db:
            row = db.execute(
                "SELECT id FROM teams WHERE lead=? ORDER BY rowid DESC", (lead,)
            ).fetchone()
        return row[0] if row else None


class ShownWithItsStarterTests(PlacementCase):
    @pytest.mark.spec("Sub-Lead placement")
    def test_a_sub_lead_starts_as_a_child_of_its_starter_that_outlives_it(self):
        (argv,) = self.runs("run")
        self.assertIn("--parent", argv)
        self.assertEqual(argv[argv.index("--parent") + 1], "t0")
        self.assertIn("--outlive-parent", argv)

    @pytest.mark.spec("Sub-Lead placement")
    def test_the_starter_lists_its_live_sub_lead_once_as_a_lead(self):
        result, text = self.call(self.starter, "list", {})
        self.assertFalse(result["isError"], text)
        listed = json.loads(text)
        listed = listed.get("result", listed) if isinstance(listed, dict) else listed
        sub = [row for row in listed if row["name"] == "sub"]
        self.assertEqual([(row["role"], row["state"]) for row in sub], [("lead", "working")])


class ALeadDespiteItsParentTests(PlacementCase):
    @pytest.mark.spec("Sub-Lead placement")
    def test_a_sub_lead_parented_to_its_starter_acts_for_its_own_team(self):
        sub = InProcessSession(self.sub_env())
        sub.handshake()
        result, text = self.call(sub, "wait", {"target": "inbox", "timeout": 0})
        self.assertFalse(result["isError"], text)
        store = Store(self.full_env())
        self.assertIsNotNone(self.team_of("t5"))
        self.assertEqual(store.starter(self.team_of("t5")), self.team_of("t0"))

    @pytest.mark.spec("Sub-Lead placement")
    def test_agent_runtime_resolve_answers_lead_for_a_sub_lead(self):
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, self.sub_env(), clear=True),
            mock.patch.object(lib, "ps_entry", lambda pid, timeout=None: (1, "sh")),
            redirect_stdout(out),
        ):
            lib.main(["resolve", "--json"])
        answer = json.loads(out.getvalue())
        self.assertEqual(answer["role"], "lead")
        self.assertNotIn("parent", answer)
        self.assertEqual(answer["caller"], {"kind": "lead", "verified": True})

    @pytest.mark.spec("Sub-Lead placement")
    def test_a_terminal_the_start_edge_does_not_name_resolves_as_a_worker(self):
        worker = {"name": "w1", "address": "t1", "parent": "t0", "state": "live"}
        reused = {"name": "sub", "address": "t5", "parent": "t9", "state": "live"}
        for case, address, reply in (
            ("another child of the starter", "t1", worker),
            ("the sub-Lead's address under another parent", "t5", reused),
        ):
            with self.subTest(case):
                env = self.full_env(HC_TERMINAL_ID=address)
                with mock.patch.dict(os.environ, env, clear=True):
                    info = lib.resolve(env, hc_runner=lambda _, reply=reply: reply)
                self.assertEqual((info["role"], info.get("parent")), ("worker", reply["parent"]))
