"""Spawn failures after hc run end the terminal; invalid spawns start none (hardening D4, D9).

These two classes stay in this module because their old path is the only one the budget grandfathers:
FastReportTests holds a test of 52 lines, longer than the 50-line ceiling a new path would measure it
against. The store failures S7 and S8 name live beside this module, in test_store_failures.py."""

import json
import sys
import time
from unittest import mock

import test_event_wait as event_helpers
from spawn_harness import ARGS, ENV
from test_mcp_server import RUNTIME_SRC
from tools_harness import raw, unwrap

sys.path.insert(0, str(RUNTIME_SRC))
import pytest
from agent_runtime import hc_tools
from agent_runtime.dispatch_store import Store, StoreError

pytestmark = pytest.mark.integration


class SpawnCleanupTests(event_helpers.HcCase):
    def test_S20_unknown_profile_is_rejected_before_hc_run(self):
        """S20: unknown profile names register no assignment and start no terminal."""
        lead = self.start({}, ENV)
        result, text = self.call(lead, "spawn", dict(ARGS, cli="absent-profile"))
        self.assertTrue(result["isError"])
        self.assertIn("unknown profile 'absent-profile'", text)
        self.assertEqual(self.runs("run"), [])
        self.assertEqual(self.removed(), [])
        with Store({"HOME": str(self.dir / "home")}).transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0], 0)

    @pytest.mark.spec("Claude profile settings")
    def test_S23_malformed_config_falls_back_and_refuses_profiles_before_run(self):
        """S23 : invalid JSON or invalid shape publishes built-ins and explains failed profile spawns."""
        path = self.dir / "profiles.json"
        lead = self.start({}, dict(ENV, AGENT_RUNTIME_PROFILES=str(path)))
        for body in (
            "{",
            "[]",
            "{}",
            '{"profiles": []}',
            '{"profiles": {"custom": null}}',
            '{"profiles": {"custom": {"cli": "claude", "env": {"ANTHROPIC_AUTH_TOKEN": "literal-secret"}}}}',
            '{"profiles": {"custom": {"cli": "claude", "env": {"ANTHROPIC_API_KEY": "literal-secret"}}}}',
            '{"profiles": {"custom": {"cli": "claude", "env": {"TOKEN": 1}}}}',
            '{"profiles": {"custom": {"cli": "claude", "env": {"BAD=NAME": "x"}}}}',
            '{"profiles": {"custom": {"cli": "claude", "env": {"TOKEN": "$"}}}}',
            # : launch options are claude-only, a known mode, an absolute or ~/ path
            '{"profiles": {"custom": {"cli": "claude", "env": {}, "permission_mode": "yolo"}}}',
            '{"profiles": {"custom": {"cli": "claude", "env": {}, "permission_mode": 1}}}',
            '{"profiles": {"custom": {"cli": "claude", "env": {}, "settings": "relative.json"}}}',
            '{"profiles": {"custom": {"cli": "claude", "env": {}, "settings": "--settings"}}}',
            '{"profiles": {"custom": {"cli": "claude", "env": {}, "settings": 1}}}',
            '{"profiles": {"custom": {"cli": "codex", "env": {}, "permission_mode": "acceptEdits"}}}',
            '{"profiles": {"custom": {"cli": "codex", "env": {}, "settings": "/tmp/s.json"}}}',
        ):
            with self.subTest(body=body):
                path.write_text(body)
                tools = lead.send("tools/list")["result"]["tools"]
                self.assertEqual(
                    tools[0]["inputSchema"]["properties"]["cli"]["enum"], ["claude", "codex", "pi"]
                )
                result, text = self.call(lead, "spawn", dict(ARGS, cli="custom"))
                self.assertTrue(result["isError"])
                self.assertIn("invalid profile config", text)
                self.assertEqual(self.runs("run"), [])

    def test_S24_unknown_cli_family_is_rejected_before_hc_run(self):
        """S24: a configured profile cannot launch an unsupported CLI family."""
        path = self.dir / "profiles.json"
        path.write_text(json.dumps({"profiles": {"custom": {"cli": "unsupported", "env": {}}}}))
        lead = self.start({}, dict(ENV, AGENT_RUNTIME_PROFILES=str(path)))
        result, text = self.call(lead, "spawn", dict(ARGS, cli="custom"))
        self.assertTrue(result["isError"])
        self.assertIn("unsupported CLI family 'unsupported'", text)
        self.assertIn("custom", text)
        self.assertEqual(self.runs("run"), [])
        self.assertEqual(self.removed(), [])

    def test_S25_control_plane_environment_is_rejected_before_run(self):
        """S25: profiles cannot rewrite runtime identity, dispatch or executable lookup."""
        path = self.dir / "profiles.json"
        lead = self.start({}, dict(ENV, AGENT_RUNTIME_PROFILES=str(path)))
        for variable in (
            "HC_TERMINAL_ID",
            "HC_SCOPE",
            "HC_TERMINAL_SOCKET",
            "HERDR_PANE_ID",
            "HERDR_ENV",
            "HERDR_SOCKET_PATH",
            "HERDR_SESSION",
            "AGENT_RUNTIME_DISPATCH",
            "PATH",
            "HC_SESSION",
            "HERDR_FUTURE_CONTROL",
            "HERDR_PLUGIN_TEST",
        ):
            with self.subTest(variable=variable):
                path.write_text(
                    json.dumps(
                        {"profiles": {"custom": {"cli": "claude", "env": {variable: "changed"}}}}
                    )
                )
                result, text = self.call(lead, "spawn", dict(ARGS, cli="custom"))
                self.assertTrue(result["isError"])
                self.assertIn("reserved", text)
                self.assertIn(variable, text)
                self.assertEqual(self.runs("run"), [])
        with Store({"HOME": str(self.dir / "home")}).transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0], 0)

    def removed(self):
        return [c[:2] for c in self.runs() if c[0] in ("kill", "rm")]

    def assert_failed_and_inactive(self, expect_worker=True):
        store = Store({"HOME": str(self.dir / "home")})
        with store.transaction() as db:
            states = [r[0] for r in db.execute("SELECT state FROM assignments")]
            active = [r[0] for r in db.execute("SELECT active FROM workers")]
        self.assertEqual(states, ["failed"])
        self.assertEqual(active, [0])

    @pytest.mark.spec("Spawn failure cleanup")
    def test_unsent_first_message_removes_the_terminal_and_fails_the_assignment(self):
        lead = self.start({"run": {"out": json.dumps({"first_message": {"sent": False}})}}, ENV)
        result, _ = self.call(lead, "spawn", ARGS)
        self.assertTrue(result["isError"])
        self.assertEqual(self.removed(), [["kill", "w1"], ["rm", "w1"]])
        self.assert_failed_and_inactive()

    @pytest.mark.spec("Spawn failure cleanup")
    def test_unreadable_address_removes_the_terminal(self):
        lead = self.start({"get:w1": {"rc": 1, "err": "boom"}}, ENV)
        result, _ = self.call(lead, "spawn", ARGS)
        self.assertTrue(result["isError"])
        self.assertEqual(self.removed(), [["kill", "w1"], ["rm", "w1"]])
        self.assert_failed_and_inactive()

    @pytest.mark.spec("Spawn failure cleanup")
    def test_cancel_during_address_read_removes_the_terminal(self):
        hangs = {"get:w1": {"out": raw("w1", "t0"), "sleep": 30}}
        lead = self.start(hangs, ENV, process=True)  # the cancellation kills a real `hc`
        write = lambda m: (lead.proc.stdin.write(json.dumps(m) + "\n"), lead.proc.stdin.flush())  # noqa: E731
        write(
            {
                "jsonrpc": "2.0",
                "id": 70,
                "method": "tools/call",
                "params": {"name": "spawn", "arguments": ARGS},
            }
        )
        deadline = time.monotonic() + 5
        while not self.runs("get") or not [c for c in self.runs("get") if c[1] == "w1"]:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        write({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 70}})
        lead.proc.stdin.close()
        self.assertEqual(lead.proc.wait(timeout=15), 0)
        self.assertEqual(self.removed(), [["kill", "w1"], ["rm", "w1"]])
        self.assert_failed_and_inactive()

    @pytest.mark.spec("Spawn failure cleanup")
    def test_duplicate_name_spawn_keeps_the_live_worker_active_and_reporting(self):
        lead = self.start({"get:w1": {"out": raw("w1", "t0")}, "live": []}, ENV)
        result, text = self.call(lead, "spawn", ARGS)
        self.assertFalse(result["isError"], text)
        first = result["structuredContent"]
        result, text = self.call(lead, "spawn", ARGS)  # hc refuses: w1 is live
        self.assertTrue(result["isError"])
        self.assertIn("name_taken", text)
        self.assertEqual(self.removed(), [])  # the live terminal is not ours to discard
        store = Store({"HOME": str(self.dir / "home")})
        with store.transaction() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT active FROM workers")], [1])
        store.publish(
            "/hc/sock",
            "t9",
            "t0",
            first["assignment_id"],
            "still here",
            "progress",
            caller_name="w1",
        )

    @pytest.mark.spec("Spawn failure cleanup")
    def test_interrupted_hc_run_discards_only_an_orphan_we_started(self):
        self.install_hc({"get:w1": {"out": raw("w1", "t0")}}, ENV)
        env = {
            "PATH": "%s:/usr/bin:/bin" % (self.dir / "bin"),
            "HOME": str(self.dir / "home"),
            "HC_TERMINAL_ID": "t0",
        }
        env.update(ENV)
        real_run = hc_tools.run

        def timing_out(argv, env_, ctx, timeout=10):
            if argv[1] == "run":
                raise hc_tools.ToolError("hc run timed out")
            return real_run(argv, env_, ctx, timeout)

        with mock.patch.object(hc_tools, "run", timing_out):
            with self.assertRaises(hc_tools.ToolError):
                hc_tools.spawn(ARGS, env, hc_tools.Context())
            self.assertEqual(
                self.removed(), [["kill", "w1"], ["rm", "w1"]]
            )  # unbound orphan under our parent
            self.log.write_text("")
            # An earlier live w1 already bound to that address is not an orphan.
            store = Store(env)
            team = store.team(
                *hc_tools.dispatch_identity(env)[:1], "t0", hc_tools.dispatch_identity(env)[1]
            )
            earlier = store.register(team, "w1")
            store.bind(earlier["assignment_id"], "t9", hc_tools.dispatch_identity(env)[0])
            with self.assertRaises(hc_tools.ToolError):
                hc_tools.spawn(ARGS, env, hc_tools.Context())
            self.assertEqual(self.removed(), [])
            with store.transaction() as db:
                self.assertEqual([r[0] for r in db.execute("SELECT active FROM workers")], [1])

    @pytest.mark.spec("Spawn failure cleanup")
    def test_bind_error_removes_the_terminal(self):
        self.install_hc({"get:w1": {"out": raw("w1", "t0")}}, ENV)
        env = {
            "PATH": "%s:/usr/bin:/bin" % (self.dir / "bin"),
            "HOME": str(self.dir / "home"),
            "HC_TERMINAL_ID": "t0",
        }
        env.update(ENV)
        with mock.patch.object(Store, "bind", side_effect=StoreError("assignment is stale")):
            with self.assertRaises(
                StoreError
            ):  # the original error is re-raised (the server reports it)
                hc_tools.spawn(ARGS, env, hc_tools.Context())
        self.assertEqual(self.removed(), [["kill", "w1"], ["rm", "w1"]])
        self.assert_failed_and_inactive()

    @pytest.mark.spec("Spawn failure cleanup")
    def test_failed_respawn_of_an_existing_worker_leaves_it_inactive(self):
        lead = self.start({"get:w1": {"out": raw("w1", "t0")}, "live": []}, ENV)
        result, text = self.call(lead, "spawn", ARGS)
        self.assertFalse(result["isError"], text)
        self.replies = json.loads((self.dir / "replies").read_text())
        self.replies["live"] = []  # the earlier terminal is gone, so the name is free again
        self.replies["run"] = {"out": json.dumps({"first_message": {"sent": False}})}
        (self.dir / "replies").write_text(json.dumps(self.replies))
        result, _ = self.call(lead, "spawn", ARGS)
        self.assertTrue(result["isError"])
        store = Store({"HOME": str(self.dir / "home")})
        with store.transaction() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT active FROM workers")], [0])

    @pytest.mark.spec("Spawn failure cleanup")
    def test_a_failed_unsent_spawn_can_be_spawned_again_with_the_same_name(self):
        lead = self.start(
            {
                "run": {"out": json.dumps({"first_message": {"sent": False}})},
                "get:w1": {"out": raw("w1", "t0")},
            },
            ENV,
        )
        result, _ = self.call(lead, "spawn", ARGS)
        self.assertTrue(result["isError"])
        replies = json.loads((self.dir / "replies").read_text())
        replies["run"] = {"out": ""}
        (self.dir / "replies").write_text(json.dumps(replies))
        result, text = self.call(lead, "spawn", ARGS)
        self.assertFalse(result["isError"], text)

    @pytest.mark.spec("Task release on worker loss")
    @pytest.mark.spec("Spawn failure cleanup")
    def test_failed_spawn_releases_its_linked_task(self):
        self.install_hc({"run": {"out": json.dumps({"first_message": {"sent": False}})}}, ENV)
        env = {
            "PATH": "%s:/usr/bin:/bin" % (self.dir / "bin"),
            "HOME": str(self.dir / "home"),
            "HC_TERMINAL_ID": "t0",
        }
        env.update(ENV)
        store = Store(env)
        real_register = Store.register

        def register_with_task(self_, team, name, *rest, **more):
            identity = real_register(self_, team, name, *rest, **more)
            with self_.transaction() as db:
                db.execute(
                    "INSERT INTO tasks VALUES ('t1',?,'s','in_progress',?,?,'[]')",
                    (team, identity["worker_id"], identity["assignment_id"]),
                )
            return identity

        with mock.patch.object(Store, "register", register_with_task):
            with self.assertRaises(hc_tools.ToolError):
                hc_tools.spawn(ARGS, env, hc_tools.Context())
        with store.transaction() as db:
            self.assertEqual(
                tuple(db.execute("SELECT status,owner,assignment FROM tasks").fetchone()),
                ("pending", None, None),
            )

    @pytest.mark.spec("Spawn failure cleanup")
    def test_unresolvable_identity_starts_no_terminal_and_registers_nothing(self):
        self.install_hc({}, ENV)
        env = {
            "PATH": "%s:/usr/bin:/bin" % (self.dir / "bin"),
            "HOME": str(self.dir / "home"),
            "HC_TERMINAL_ID": "t0",
        }
        env.update(ENV)
        with mock.patch.object(
            hc_tools, "dispatch_identity", side_effect=hc_tools.ToolError("no session")
        ):
            with self.assertRaises(hc_tools.ToolError):
                hc_tools.spawn(ARGS, env, hc_tools.Context())
        self.assertEqual(self.runs("run"), [])
        with Store(env).transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0], 0)

    @pytest.mark.spec("Spawn model")
    @pytest.mark.spec("Spawn failure cleanup")
    def test_invalid_model_starts_no_terminal_and_registers_nothing(self):
        lead = self.start({}, ENV)
        for model in ("  ", 3, "-x"):
            result, _ = self.call(lead, "spawn", dict(ARGS, model=model))
            self.assertTrue(result["isError"])
        self.assertEqual(self.runs("run"), [])
        with Store({"HOME": str(self.dir / "home")}).transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0], 0)

    @pytest.mark.spec("Spawn agent role")
    def test_invalid_agent_starts_no_terminal_and_registers_nothing(self):
        lead = self.start({}, ENV)
        for cli, agent in (
            ("claude", "-x"),
            ("claude", 3),
            ("codex", "a/b"),
            ("codex", "plugin:x"),
        ):
            result, _ = self.call(lead, "spawn", dict(ARGS, cli=cli, agent=agent))
            self.assertTrue(result["isError"])
        self.assertEqual(self.runs("run"), [])
        with Store({"HOME": str(self.dir / "home")}).transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0], 0)

    @pytest.mark.spec("Spawn agent role")
    def test_codex_agent_without_instructions_starts_no_terminal_and_registers_nothing(self):
        lead = self.start({}, ENV)
        result, text = self.call(lead, "spawn", dict(ARGS, cli="codex", agent="reviewer"))
        self.assertTrue(result["isError"])
        self.assertIn("reviewer.toml", text)
        self.assertEqual(self.runs("run"), [])
        with Store({"HOME": str(self.dir / "home")}).transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0], 0)

    @pytest.mark.spec("Spawn instructions file")
    def test_invalid_instructions_file_starts_no_terminal_and_registers_nothing(self):
        home = self.dir / "home"
        (home / "blank.md").write_text("   \n")
        lead = self.start({}, ENV)
        for value in (
            "",
            "   ",
            5,
            ["a"],
            True,
            "relative.md",
            str(home / "missing.md"),
            str(home / "blank.md"),
            str(self.dir),
        ):
            with self.subTest(value=value):
                result, text = self.call(
                    lead, "spawn", dict(ARGS, cli="codex", instructions_file=value)
                )
                self.assertTrue(result["isError"])
                self.assertIn("instructions_file", text)
        self.assertEqual(self.runs("run"), [])
        with Store({"HOME": str(self.dir / "home")}).transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0], 0)

    @pytest.mark.spec("Spawn instructions file")
    def test_instructions_file_is_refused_for_a_family_that_loads_the_role_itself(self):
        """— the family that loads the role itself takes no instructions_file."""
        home = self.dir / "home"
        (home / "role.md").write_text("ROLE FILE RULES\n")
        lead = self.start({}, ENV)
        result, text = self.call(
            lead, "spawn", dict(ARGS, cli="claude", instructions_file=str(home / "role.md"))
        )
        self.assertTrue(result["isError"])
        self.assertIn("instructions_file", text)
        self.assertEqual(self.runs("run"), [])
        with Store({"HOME": str(self.dir / "home")}).transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0], 0)

    @pytest.mark.spec("Spawn instructions file")
    def test_S6_instructions_file_applies_to_a_backend_with_no_role_file(self):
        """— a Pi worker reads the file the caller names."""
        home = self.dir / "home"
        (home / "role.md").write_text("ROLE FILE RULES\n")
        lead = self.start({"get:w1": {"out": raw("w1", "t0")}}, ENV)
        result, text = self.call(
            lead, "spawn", dict(ARGS, cli="pi", instructions_file=str(home / "role.md"))
        )
        self.assertFalse(result["isError"], text)
        program = unwrap(self.runs("run")[-1][10:])
        self.assertTrue(program[-1].startswith("ROLE FILE RULES"))
        self.assertIn("Worker protocol:", program[-1])

    @pytest.mark.spec("Spawn instructions file")
    def test_agent_and_instructions_file_are_mutually_exclusive(self):
        home = self.dir / "home"
        (home / "role.md").write_text("ROLE FILE RULES\n")
        lead = self.start({}, ENV)
        for cli in ("codex", "pi"):
            for agent in ("none", "reviewer"):
                with self.subTest(cli=cli, agent=agent):
                    result, text = self.call(
                        lead,
                        "spawn",
                        dict(ARGS, cli=cli, agent=agent, instructions_file=str(home / "role.md")),
                    )
                    self.assertTrue(result["isError"])
                    self.assertIn("instructions_file", text)
        self.assertEqual(self.runs("run"), [])
        with Store({"HOME": str(self.dir / "home")}).transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0], 0)

    @pytest.mark.spec("Spawn failure cleanup")
    def test_codex_without_instructions_starts_no_terminal_and_registers_nothing(self):
        (self.dir / "home" / ".codex" / "agents" / "implementer.toml").unlink()
        lead = self.start({}, ENV)
        result, _ = self.call(lead, "spawn", dict(ARGS, cli="codex", agent="implementer"))
        self.assertTrue(result["isError"])
        self.assertEqual(self.runs("run"), [])
        store = Store({"HOME": str(self.dir / "home")})
        with store.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0], 0)


class FastReportTests(event_helpers.HcCase):
    """A report that lands while hc run is still in flight (publish binds the pending assignment)."""

    def setUp(self):
        super().setUp()
        self.env = {
            "PATH": "%s:/usr/bin:/bin" % (self.dir / "bin"),
            "HOME": str(self.dir / "home"),
            "HC_TERMINAL_ID": "t0",
        }
        self.env.update(ENV)

    def spawn_with_fast_report(self, replies, kind, link_task=True):
        self.install_hc(replies, ENV)
        store = Store(self.env)
        real_register, real_run = Store.register, hc_tools.run
        seen = {}

        def register(self_, team, name, *rest, **more):
            identity = real_register(self_, team, name, *rest, **more)
            seen.update(identity)
            if link_task:
                with self_.transaction() as db:
                    db.execute(
                        "INSERT INTO tasks VALUES ('t1',?,'s','in_progress',?,?,'[]')",
                        (team, identity["worker_id"], identity["assignment_id"]),
                    )
            return identity

        def run(argv, env_, ctx, timeout=10):
            if argv[1] == "run":
                scope = hc_tools.dispatch_identity(self.env)[0]
                store.publish(
                    scope, "t9", "t0", seen["assignment_id"], "early", kind, caller_name="w1"
                )
                if replies.get("timeout"):
                    raise hc_tools.ToolError("hc run timed out")
            return real_run(argv, env_, ctx, timeout)

        with (
            mock.patch.object(Store, "register", register),
            mock.patch.object(hc_tools, "run", run),
        ):
            with self.assertRaises(hc_tools.ToolError):
                hc_tools.spawn(ARGS, self.env, hc_tools.Context())
        return store, seen

    def check_unsent(self, kind):
        store, seen = self.spawn_with_fast_report(
            {
                "run": {"out": json.dumps({"first_message": {"sent": False}})},
                "get:w1": {"out": raw("w1", "t0")},
            },
            kind,
        )
        self.assertEqual(
            [c[:2] for c in self.runs() if c[0] in ("kill", "rm")], [["kill", "w1"], ["rm", "w1"]]
        )
        with store.transaction() as db:
            self.assertEqual(db.execute("SELECT state FROM assignments").fetchone()[0], "failed")
            self.assertEqual([r[0] for r in db.execute("SELECT active FROM workers")], [0])
            self.assertEqual(
                tuple(db.execute("SELECT status,owner,assignment FROM tasks").fetchone()),
                ("pending", None, None),
            )
        self.assertEqual(self.failed_count(store), 1)
        self.assert_rejects_messages_and_resumes(store)

    def assert_rejects_messages_and_resumes(self, store):
        scope, actor = self.lead_actor(store)
        with self.assertRaisesRegex(StoreError, "not an active teammate"):
            store.peer(actor, "w1", "ping")
        replies = json.loads((self.dir / "replies").read_text())
        replies["get:w1"] = {"rc": 1, "err": "no such terminal"}  # the discarded terminal is gone
        (self.dir / "replies").write_text(json.dumps(replies))
        ctx = hc_tools.Context()
        ctx.actor = {"scope": scope}
        ctx.ack = None
        with self.assertRaises(hc_tools.ToolError):
            hc_tools.resume({"name": "w1", "task": "again"}, self.env, ctx)
        self.assertEqual(self.runs("send"), [])

    @pytest.mark.spec("Tests start only what they exercise")
    def test_S11_a_spawn_driven_in_process_starts_no_server(self):
        """S11: the spawn handler reads the fake binary and the store; no server answers for it."""
        started = self.count_sessions()
        self.check_unsent("blocked")
        self.assertEqual(started, [])

    @pytest.mark.spec("Task release on worker loss")
    @pytest.mark.spec("Spawn failure cleanup")
    def test_unsent_spawn_after_a_blocked_report_fails_and_releases_the_task(self):
        self.check_unsent("blocked")

    @pytest.mark.spec("Task release on worker loss")
    @pytest.mark.spec("Spawn failure cleanup")
    def test_unsent_spawn_after_a_decision_report_fails_and_releases_the_task(self):
        self.check_unsent("decision")

    def failed_count(self, store):
        with store.transaction() as db:
            return [
                json.loads(r[0])["kind"] for r in db.execute("SELECT body FROM messages")
            ].count("failed")

    def lead_actor(self, store):
        scope, lead = hc_tools.dispatch_identity(self.env)[:2]
        return scope, {
            "team_id": store.team(scope, "t0", lead),
            "recipient": "t0",
            "worker_id": None,
            "assignment_id": None,
            "scope": scope,
            "address": "t0",
            "parent": None,
        }

    @pytest.mark.spec("Spawn failure cleanup")
    def test_timed_out_hc_run_after_a_fast_report_leaves_the_worker_inactive(self):
        store, seen = self.spawn_with_fast_report(
            {"timeout": True, "get:w1": {"out": raw("w1", "t0")}}, "progress", link_task=False
        )
        self.assertEqual(
            [c[:2] for c in self.runs() if c[0] in ("kill", "rm")], [["kill", "w1"], ["rm", "w1"]]
        )
        with store.transaction() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT active FROM workers")], [0])
        self.assert_rejects_messages_and_resumes(store)
        self.assertEqual(self.failed_count(store), 1)

    @pytest.mark.spec("Task release on worker loss")
    @pytest.mark.spec("Spawn failure cleanup")
    def test_timed_out_hc_run_after_a_fast_blocked_report_releases_the_task(self):
        store, seen = self.spawn_with_fast_report(
            {"timeout": True, "get:w1": {"out": raw("w1", "t0")}}, "blocked"
        )
        with store.transaction() as db:
            self.assertEqual(db.execute("SELECT state FROM assignments").fetchone()[0], "failed")
            self.assertEqual(
                tuple(db.execute("SELECT status,owner,assignment FROM tasks").fetchone()),
                ("pending", None, None),
            )
        self.assertEqual(self.failed_count(store), 1)

    @pytest.mark.spec("Spawn failure cleanup")
    def test_a_live_worker_bound_by_a_concurrent_spawn_is_not_discarded(self):
        self.install_hc({"timeout": True, "get:w1": {"out": raw("w1", "t0")}}, ENV)
        store = Store(self.env)
        real_register, real_run = Store.register, hc_tools.run
        scope, generation = hc_tools.dispatch_identity(self.env)[:2]
        team = store.team(scope, "t0", generation)
        first = real_register(store, team, "w1")  # spawn #1 registered, but has not bound yet

        def register(self_, team_, name, *rest, **more):
            self_.bind(
                first["assignment_id"], "t9", scope
            )  # #1 binds after #2 read its earlier address
            return real_register(self_, team_, name, *rest, **more)

        def run(argv, env_, ctx, timeout=10):
            if argv[1] == "run":
                raise hc_tools.ToolError("hc run timed out")
            return real_run(argv, env_, ctx, timeout)

        with (
            mock.patch.object(Store, "register", register),
            mock.patch.object(hc_tools, "run", run),
        ):
            with self.assertRaises(hc_tools.ToolError):
                hc_tools.spawn(ARGS, self.env, hc_tools.Context())
        self.assertEqual([c for c in self.runs() if c[0] in ("kill", "rm")], [])
        with store.transaction() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT active FROM workers")], [1])
            states = sorted(r[0] for r in db.execute("SELECT state FROM assignments"))
        self.assertEqual(states, ["failed", "working"])

    @pytest.mark.spec("Task release on worker loss")
    @pytest.mark.spec("Spawn failure cleanup")
    def test_respawn_of_a_finished_worker_after_a_fast_blocked_report_is_cleaned_up(self):
        self.install_hc({"timeout": True, "get:w1": {"out": raw("w1", "t0")}}, ENV)
        store = Store(self.env)
        scope, generation = hc_tools.dispatch_identity(self.env)[:2]
        team = store.team(scope, "t0", generation)
        old = store.register(team, "w1")
        store.bind(old["assignment_id"], "t5", scope)
        store.publish(scope, "t5", "t0", old["assignment_id"], "done", "complete", caller_name="w1")
        real_register, real_run = Store.register, hc_tools.run
        seen = {}

        def register(self_, team_, name, *rest, **more):
            identity = real_register(self_, team_, name, *rest, **more)
            seen.update(identity)
            with self_.transaction() as db:
                db.execute(
                    "INSERT INTO tasks VALUES ('t1',?,'s','in_progress',?,?,'[]')",
                    (team_, identity["worker_id"], identity["assignment_id"]),
                )
            return identity

        def run(argv, env_, ctx, timeout=10):
            if argv[1] == "run":
                store.publish(
                    scope, "t9", "t0", seen["assignment_id"], "stuck", "blocked", caller_name="w1"
                )
                raise hc_tools.ToolError("hc run timed out")
            return real_run(argv, env_, ctx, timeout)

        with (
            mock.patch.object(Store, "register", register),
            mock.patch.object(hc_tools, "run", run),
        ):
            with self.assertRaises(hc_tools.ToolError):
                hc_tools.spawn(ARGS, self.env, hc_tools.Context())
        self.assertEqual(
            [c[:2] for c in self.runs() if c[0] in ("kill", "rm")], [["kill", "w1"], ["rm", "w1"]]
        )
        with store.transaction() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT active FROM workers")], [0])
            self.assertEqual(
                db.execute(
                    "SELECT state FROM assignments WHERE id=?", (seen["assignment_id"],)
                ).fetchone()[0],
                "failed",
            )
            self.assertEqual(
                tuple(db.execute("SELECT status,owner,assignment FROM tasks").fetchone()),
                ("pending", None, None),
            )
        self.assertEqual(self.failed_count(store), 1)

    @pytest.mark.spec("Spawn failure cleanup")
    def test_a_store_error_in_the_orphan_check_keeps_the_original_error_and_still_fails(self):
        self.install_hc({"timeout": True, "get:w1": {"out": raw("w1", "t0")}}, ENV)
        real_run = hc_tools.run

        def run(argv, env_, ctx, timeout=10):
            if argv[1] == "run":
                raise hc_tools.ToolError("hc run timed out")
            return real_run(argv, env_, ctx, timeout)

        with (
            mock.patch.object(hc_tools, "run", run),
            mock.patch.object(Store, "started_by_other", side_effect=StoreError("db locked")),
        ):
            with self.assertRaisesRegex(hc_tools.ToolError, "hc run timed out"):
                hc_tools.spawn(ARGS, self.env, hc_tools.Context())
        with Store(self.env).transaction() as db:
            self.assertEqual(
                [r[0] for r in db.execute("SELECT state FROM assignments")], ["failed"]
            )

    @pytest.mark.spec("Spawn failure cleanup")
    def test_a_completed_result_is_mentioned_when_hc_run_times_out(self):
        self.install_hc({"timeout": True, "get:w1": {"out": raw("w1", "t0")}}, ENV)
        store = Store(self.env)
        real_register, real_run = Store.register, hc_tools.run
        seen = {}
        scope = hc_tools.dispatch_identity(self.env)[0]

        def register(self_, team, name, *rest, **more):
            seen.update(real_register(self_, team, name, *rest, **more))
            return seen

        def run(argv, env_, ctx, timeout=10):
            if argv[1] == "run":
                store.publish(
                    scope, "t9", "t0", seen["assignment_id"], "done", "complete", caller_name="w1"
                )
                raise hc_tools.ToolError("hc run timed out")
            return real_run(argv, env_, ctx, timeout)

        with (
            mock.patch.object(Store, "register", register),
            mock.patch.object(hc_tools, "run", run),
        ):
            with self.assertRaisesRegex(hc_tools.ToolError, "result had already landed"):
                hc_tools.spawn(ARGS, self.env, hc_tools.Context())

    @pytest.mark.spec("Task release on worker loss")
    @pytest.mark.spec("Spawn failure cleanup")
    def test_failure_after_the_exit_was_observed_adds_no_second_failed_message(self):
        self.install_hc(
            {
                "run": {"out": json.dumps({"first_message": {"sent": False}})},
                "get:w1": {"out": raw("w1", "t0")},
            },
            ENV,
        )
        store = Store(self.env)
        real_register, real_run = Store.register, hc_tools.run
        seen = {}
        scope = hc_tools.dispatch_identity(self.env)[0]

        def register(self_, team, name, *rest, **more):
            seen.update(real_register(self_, team, name, *rest, **more))
            return seen

        def run(argv, env_, ctx, timeout=10):
            if argv[1] == "run":
                store.publish(
                    scope, "t9", "t0", seen["assignment_id"], "stuck", "blocked", caller_name="w1"
                )
                store.fail_observed({seen["assignment_id"]: "exited"})
            return real_run(argv, env_, ctx, timeout)

        with (
            mock.patch.object(Store, "register", register),
            mock.patch.object(hc_tools, "run", run),
        ):
            with self.assertRaises(hc_tools.ToolError):
                hc_tools.spawn(ARGS, self.env, hc_tools.Context())
        self.assertEqual(self.failed_count(store), 1)

    @pytest.mark.spec("Spawn failure cleanup")
    @pytest.mark.spec("Resume with a task")
    def test_resume_failing_after_the_report_landed_keeps_the_report_and_task(self):
        self.check_failed_resume("blocked", "blocked")

    @pytest.mark.spec("Spawn failure cleanup")
    @pytest.mark.spec("Resume with a task")
    def test_resume_failing_after_a_completed_report_keeps_it_and_the_task(self):
        self.check_failed_resume("complete", "complete")

    def check_failed_resume(self, kind, status):
        self.install_hc({"get:w1": {"out": raw("w1", "t0")}}, ENV)
        store = Store(self.env)
        scope, generation = hc_tools.dispatch_identity(self.env)[:2]
        team = store.team(scope, "t0", generation)
        first = store.register(team, "w1")
        store.bind(first["assignment_id"], "t9", scope)
        with store.transaction() as db:
            db.execute(
                "INSERT INTO tasks VALUES ('t1',?,'s','in_progress',?,?,'[]')",
                (team, first["worker_id"], first["assignment_id"]),
            )
        real_hc = hc_tools.hc

        def hc(argv, env_, ctx, timeout=10):
            if argv[0] == "send":
                with store.transaction() as db:
                    new = db.execute("SELECT id FROM assignments ORDER BY rowid DESC").fetchone()[0]
                store.publish(scope, "t9", "t0", new, "landed", kind, caller_name="w1")
                raise hc_tools.ToolError("send failed")
            return real_hc(argv, env_, ctx, timeout)

        ctx = hc_tools.Context()
        ctx.actor = {"scope": scope}
        ctx.ack = None
        with mock.patch.object(hc_tools, "hc", hc):
            with self.assertRaises(hc_tools.ToolError):
                hc_tools.resume({"name": "w1", "task": "again", "task_id": "t1"}, self.env, ctx)
        with store.transaction() as db:
            states = [r[0] for r in db.execute("SELECT state FROM assignments ORDER BY rowid")]
            task = dict(db.execute("SELECT status,owner,assignment FROM tasks").fetchone())
            newest = db.execute("SELECT id FROM assignments ORDER BY rowid DESC").fetchone()[0]
        self.assertEqual(states[-1], status)
        self.assertEqual(
            task, {"status": status, "owner": first["worker_id"], "assignment": newest}
        )
        self.assertEqual(self.failed_count(store), 0)
