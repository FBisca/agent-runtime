"""Session identity: who the caller is, proved by the process ancestry; one generation per process,
whatever session ids it carries; and the one hook exception the docs must name."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packages" / "agent-runtime" / "src"))
from agent_runtime import agent_runtime as app  # noqa: E402

pytestmark = pytest.mark.integration


class CallerIdentityTests(unittest.TestCase):
    """S16: resolve --json reports who the caller is, proved by the process ancestry.

    hc is faked in its real shapes: `hc ls` rows carry no pid; `hc get` carries pid and parent."""

    CHAIN = {50: (40, "bash"), 40: (30, "node worker"), 30: (1, "claude")}

    def caller(self, env, terminals, **broken):
        """terminals: address -> `hc get` reply; every one is listed live unless its state says else."""

        def get(address):
            if address not in terminals:
                raise RuntimeError("no such terminal")
            return {k: v for k, v in terminals[address].items() if k != "state"}

        def run(argv):
            self.assertEqual(argv[:2], ["hc", "ls"])
            rows = [
                {"address": a, "agent": "claude-code", "state": t.get("state", "live")}
                for a, t in terminals.items()
            ]
            return json.dumps({"terminals": rows})

        real_resolve = app.resolve
        buf = io.StringIO()
        with (
            patch.dict(app.os.environ, env, clear=True),
            patch.object(app.os, "getppid", return_value=50),
            patch.object(app, "ps_entry", side_effect=self.CHAIN.get),
            patch.object(app, "hc_get", get),
            patch.object(app, "run_command", run),
            patch.object(app, "resolve", side_effect=lambda e, c: real_resolve(e, c, get)),
            patch.multiple(app, **broken) if broken else nullcontext(),
            redirect_stdout(buf),
        ):
            app.main(["resolve", "--json", "--cli", "claude"])
        return json.loads(buf.getvalue())["caller"]

    @pytest.mark.spec("Caller identity")
    def test_S16_ancestry_in_a_child_terminal_is_a_verified_worker(self):
        self.assertEqual(
            self.caller({}, {"t1": {"pid": 40, "parent": "tX"}}),
            {"kind": "worker", "verified": True, "terminal": "t1"},
            "observed worker ancestry wins over missing markers",
        )

    @pytest.mark.spec("Caller identity")
    def test_S16_ancestry_in_a_parentless_terminal_is_a_verified_lead(self):
        self.assertEqual(
            self.caller({}, {"t1": {"pid": 40, "parent": None}}),
            {"kind": "lead", "verified": True, "terminal": "t1"},
        )

    @pytest.mark.spec("Caller identity")
    def test_S16_own_terminal_id_is_verified_when_its_pid_is_an_ancestor(self):
        terminals = {"t1": {"pid": 30, "parent": "tX"}}
        self.assertEqual(
            self.caller({"HC_TERMINAL_ID": "t1"}, terminals),
            {"kind": "worker", "verified": True, "terminal": "t1"},
        )

    @pytest.mark.spec("Caller identity")
    def test_S16_worker_markers_alone_are_never_verified(self):
        terminals = {"t1": {"pid": 999, "parent": "tX"}}
        caller = self.caller({"HC_TERMINAL_ID": "t1"}, terminals)
        self.assertEqual(caller, {"kind": "worker", "verified": False})

    @pytest.mark.spec("Caller identity")
    def test_S16_a_finished_terminal_with_an_ancestor_pid_never_verifies(self):
        terminals = {"t1": {"pid": 40, "parent": "tX", "state": "finished"}}
        self.assertEqual(self.caller({}, terminals), {"kind": "unknown", "verified": False})

    @pytest.mark.spec("Caller identity")
    def test_S16_a_marker_naming_a_finished_terminal_never_verifies(self):
        terminals = {"t1": {"pid": 30, "parent": "tX", "state": "finished"}}
        self.assertEqual(
            self.caller({"HC_TERMINAL_ID": "t1"}, terminals), {"kind": "worker", "verified": False}
        )

    @pytest.mark.spec("Caller identity")
    def test_S16_the_nearest_live_ancestor_terminal_decides_the_kind(self):
        terminals = {
            "far": {"pid": 30, "parent": None},
            "near": {"pid": 40, "parent": "far"},
        }
        near = {"kind": "worker", "verified": True, "terminal": "near"}
        self.assertEqual(self.caller({}, terminals), near)
        self.assertEqual(self.caller({"HC_TERMINAL_ID": "far"}, terminals), near)

    @pytest.mark.spec("Caller identity")
    def test_S16_no_marker_and_no_ancestry_is_unknown(self):
        self.assertEqual(self.caller({}, {}), {"kind": "unknown", "verified": False})

    @pytest.mark.spec("Caller identity")
    def test_a_caller_the_lookup_could_not_place_says_what_it_could_not_read(self):
        """`unknown` alone reads as "outside any hc terminal", which a failed lookup never showed."""
        elsewhere = {"t1": {"pid": 999, "parent": None}}

        def broken(*_args):
            raise RuntimeError("hc did not answer")

        for what, target, value, terminals in (
            ("the process table", "ps_entry", lambda pid: None, elsewhere),
            ("the list of terminals", "run_command", broken, elsewhere),
            ("one live terminal", "hc_get", broken, elsewhere),
            ("the store", "hc_role", lambda *_args: None, {"t1": {"pid": 40, "parent": "tX"}}),
            ("a listing of nothing it knows", "run_command", lambda _argv: "{}", elsewhere),
            (
                "a row without an address",
                "run_command",
                lambda _argv: '{"terminals": [{"state": "live"}]}',
                elsewhere,
            ),
            ("a terminal without a pid", "hc_get", lambda _address: {"parent": None}, elsewhere),
            ("a terminal without a parent", "hc_get", lambda _address: {"pid": 40}, elsewhere),
        ):
            with self.subTest(what):
                caller = self.caller({}, terminals, **{target: value})
                self.assertEqual((caller["kind"], caller["verified"]), ("unknown", False))
                self.assertTrue(caller.get("unread"))

    @pytest.mark.spec("Caller identity")
    def test_a_listing_not_shaped_as_hc_shapes_it_is_unread(self):
        """Taken for a listing without live terminals, it would place a worker outside all of them."""
        good = {"address": "t1", "state": "finished"}

        def unread(listing):
            caller = self.caller({}, {}, run_command=lambda _argv: json.dumps(listing))
            self.assertEqual((caller["kind"], caller["verified"]), ("unknown", False))
            return "unread" in caller

        for rows in ([], [good], [good, dict(good, address="t2")]):
            with self.subTest(rows):
                self.assertFalse(unread({"terminals": rows}))
        for listing in ([], {}, *({"terminals": rows} for rows in ({}, "", None, 5))):
            with self.subTest(listing):
                self.assertTrue(unread(listing))
        for row in (
            "t1",
            {"address": "t1"},
            {"state": "finished"},
            *(dict(good, state=state) for state in (None, "", 1, True)),
            *(dict(good, address=address) for address in (None, "", 1)),
        ):
            with self.subTest(row):
                self.assertTrue(unread({"terminals": [good, row]}))

    @pytest.mark.spec("Caller identity")
    def test_a_terminal_not_shaped_as_hc_shapes_it_is_unread(self):
        """Taken for another process's terminal, it would hide that the caller runs in it."""

        def caller(reply):
            terminals = {"t1": {"state": "live"}}
            return self.caller({}, terminals, hc_get=lambda _address: reply)

        for kind, reply in (
            ("lead", {"pid": 40, "parent": None}),
            ("worker", {"pid": 40, "parent": "t0"}),
        ):
            with self.subTest(reply):
                self.assertEqual(caller(reply), {"kind": kind, "verified": True, "terminal": "t1"})
        for reply in (
            [],
            None,
            {"parent": None},
            {"pid": 40},
            *({"pid": pid, "parent": None} for pid in (1, 0, -1, True, 40.0, "5", None)),
            *({"pid": 40, "parent": parent} for parent in (7, 0, False, "", {})),
        ):
            with self.subTest(reply):
                self.assertIn("t1", caller(reply).get("unread", ""))

    @pytest.mark.spec("Caller identity")
    def test_a_terminal_that_did_not_answer_is_named_beside_the_one_that_verifies(self):
        """It may be the nearer one. Who only needs a Lead goes on; who must know which one can refuse."""
        terminals = {"far": {"pid": 30, "parent": None}, "near": {"pid": 40, "parent": "far"}}

        def get(address):
            if address == "near":
                raise RuntimeError("hc did not answer")
            return terminals[address]

        caller = self.caller({}, terminals, hc_get=get)
        self.assertIn("near", caller.pop("unread"))
        self.assertEqual(caller, {"kind": "lead", "verified": True, "terminal": "far"})


class SharedGenerationTests(unittest.TestCase):
    PROCS = {
        100: (90, "/bin/zsh -c mcp"),
        90: (80, "/opt/homebrew/bin/codex exec"),
        80: (1, "launchd"),
    }
    STAMPS = {90: "Wed Nov  4 10:00:00 2026"}

    def generation(self, env=None):
        with (
            patch.object(app, "ps_entry", side_effect=self.PROCS.get),
            patch.object(app, "lstart", side_effect=self.STAMPS.get),
            patch.object(app.os, "getppid", return_value=100),
        ):
            return app.cli_generation()

    @pytest.mark.spec("Session generation")
    def test_generation_is_nearest_cli_pid_and_lstart_without_session_suffix(self):
        plain = self.generation({})
        self.assertEqual(plain, "90:Wed Nov  4 10:00:00 2026")
        env = {
            "CODEX_THREAD_ID": "thread-a",
            "CLAUDE_CODE_SESSION_ID": "sess-a",
            "CLAUDE_SESSION_ID": "sess-b",
        }
        self.assertEqual(self.generation(env), plain)

    @pytest.mark.spec("Session generation")
    def test_lstart_is_locale_independent(self):
        with tempfile.TemporaryDirectory() as tmp:
            ps = Path(tmp) / "ps"
            ps.write_text(
                "#!/bin/sh\n[ \"$LC_ALL\" = C ] && echo 'Wed Nov  4 10:00:00 2026' || echo 'Mi Nov  4 10:00:00 2026'\n"
            )
            ps.chmod(0o755)
            stamps = set()
            for loc in (
                {},
                {"LC_ALL": "de_DE.UTF-8"},
                {"LC_TIME": "en_GB.UTF-8", "LC_ALL": "en_GB.UTF-8"},
            ):
                with (
                    patch.dict(os.environ, dict(loc, PATH="%s:%s" % (tmp, os.environ["PATH"]))),
                    patch.object(app, "PS_TIMEOUT_SECONDS", 10),
                    patch.object(app, "PS_EXECUTABLE", str(ps)),
                ):
                    stamps.add(app.lstart(os.getpid()))
        self.assertEqual(stamps, {"Wed Nov  4 10:00:00 2026"})

    @pytest.mark.spec("Session generation")
    def test_a_process_table_slowed_by_a_busy_machine_still_gives_the_start_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            ps = Path(tmp) / "ps"
            ps.write_text("#!/bin/sh\nsleep 0.25\necho 'Wed Nov  4 10:00:00 2026'\n")
            ps.chmod(0o755)
            with patch.object(app, "PS_EXECUTABLE", str(ps)):
                self.assertEqual(
                    app.process_start_stamp(os.getpid()), (True, "Wed Nov  4 10:00:00 2026")
                )

    @pytest.mark.spec("Session generation")
    def test_a_process_table_slowed_by_a_busy_machine_still_gives_the_generation(self):
        """Two launchers below the harness, each lookup slow: the walk needs the time of every hop."""
        with tempfile.TemporaryDirectory() as tmp:
            ps = Path(tmp) / "ps"
            ps.write_text(
                "#!/bin/sh\nsleep 0.25\n"
                'case "$2 $4" in\n'
                "  lstart=*) echo 'Wed Nov  4 10:00:00 2026' ;;\n"
                "  *' 70') echo '1 claude' ;;\n"
                "  *' 71') echo '70 sh' ;;\n"
                "  *) echo '71 sh' ;;\n"
                "esac\n"
            )
            ps.chmod(0o755)
            # The real lookup by name: test_agent_runtime_resolve turns it off for the whole process.
            with (
                patch.object(app, "PS_EXECUTABLE", str(ps)),
                patch.object(app, "ps_entry", app.real_ps_entry),
            ):
                self.assertEqual(
                    app.cli_generation(allow_override=False), "70:Wed Nov  4 10:00:00 2026"
                )

    @pytest.mark.spec("Session generation")
    def test_new_session_id_in_same_process_keeps_generation(self):
        before = self.generation({"CODEX_THREAD_ID": "thread-a"})
        after = self.generation({"CODEX_THREAD_ID": "thread-b"})
        self.assertEqual(before, after)


class HookExceptionDocsTests(unittest.TestCase):
    @pytest.mark.spec("Hook-only exceptions")
    def test_S18_agents_md_and_spec_name_the_one_hook_only_exception(self):
        root = Path(__file__).resolve().parents[1]
        for doc in (root / "AGENTS.md", root / "docs" / "specs" / "agent-runtime.md"):
            text = " ".join(doc.read_text().split())
            self.assertIn("native in-process subagent cannot be told from its Lead", text, doc.name)
            self.assertIn("the hook alone denies", text, doc.name)
            self.assertIn("no other refusal is an exception", text.lower(), doc.name)
