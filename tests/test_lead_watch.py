"""The watcher a Lead's MCP server runs: its heartbeat, which the Stop hook reads, and the one line it
types into the Lead's idle terminal when events land."""

import json
import sqlite3
import sys
import threading
import time

import pytest
from tools_harness import RUNTIME_SRC, ToolCase, hc_in_process

sys.path.insert(0, str(RUNTIME_SRC))
sys.path.insert(0, str(RUNTIME_SRC.parents[2] / "hooks"))
import hook_lib  # noqa: E402
from agent_runtime import dispatch_store as dispatch  # noqa: E402
from agent_runtime.dispatch_events import Listener  # noqa: E402
from agent_runtime.lead_watch import LeadWatch  # noqa: E402

pytestmark = pytest.mark.integration

ENV = {"HC_SCOPE": "lead-watch", "AGENT_RUNTIME_DISPATCH": "1"}
# Far beyond the watcher's own interval: only a watcher that never ticks misses it.
TYPED_DEADLINE = 12


def terminal(name, address, parent="t0", status="working", **extra):
    return dict(name=name, address=address, parent=parent, status=status, **extra)


class WatchCase(ToolCase):
    """A Lead on t0 whose hc lists whatever `show` last set."""

    def serve(self, process=False):
        replies = {"ls": {"out": json.dumps({"terminals": [terminal("lead", "t0", None, "idle")]})}}
        self.lead = self.start(replies, ENV, process=process)
        self.full = {
            "PATH": "%s:/usr/bin:/bin" % (self.dir / "bin"),
            "HOME": str(self.dir / "home"),
            "HC_TERMINAL_ID": "t0",
            "CODEX_THREAD_ID": "test-session",
            **ENV,
        }

    def first_call(self, session):
        result, text = self.call(session, "wait", {"timeout": 0})
        self.assertFalse(result["isError"], text)

    def lead_team(self):
        """(team, scope) the Lead on t0 registered, found the way the Stop hook finds it."""
        store = dispatch.Store(self.full)
        with sqlite3.connect(store.path) as db:
            scope, generation = db.execute(
                "SELECT scope,generation FROM teams WHERE lead='t0'"
            ).fetchone()
        db = hook_lib.open_readonly(self.full)
        try:
            return hook_lib.led_team(db, (scope, "t0", generation)), scope
        finally:
            db.close()

    def running(self, later_s=0):
        team, _ = self.lead_team()
        db = hook_lib.open_readonly(self.full)
        try:
            return dispatch.watcher_running(db, team, int((time.time() + later_s) * 1000))
        finally:
            db.close()

    def seed_worker(self, name, address):
        """A bound worker of the Lead, written to the store as a spawn would leave it."""
        team, scope = self.lead_team()
        store = dispatch.Store(self.full)
        assignment = store.register(team, name)["assignment_id"]
        store.bind(assignment, address, scope)
        return assignment

    def report(self, assignment, address, kind):
        _, scope = self.lead_team()
        dispatch.Store(self.full).publish(scope, address, "t0", assignment, "done", kind)

    def typed(self):
        """Every line typed so far, as (terminal, line)."""
        return [(argv[-2], argv[-1]) for argv in self.runs("send")]


class LeadWatcherTests(WatchCase):
    """The watcher's life is the server process's, so these run the real server."""

    @pytest.mark.spec("Lead watcher")
    def test_a_lead_s_first_call_leaves_a_watcher_the_stop_hook_reads_until_the_server_exits(self):
        self.serve(process=True)
        self.first_call(self.lead)
        self.assertTrue(self.running())
        self.assertFalse(self.running(later_s=3600))  # a heartbeat that stopped is no watcher
        self.lead.proc.stdin.close()
        self.lead.proc.wait(timeout=10)
        self.assertFalse(self.running())

    @pytest.mark.spec("Lead watcher")
    def test_a_killed_server_s_watcher_reads_as_not_running_at_once(self):
        self.serve(process=True)
        self.first_call(self.lead)
        self.assertTrue(self.running())
        self.lead.proc.kill()
        self.lead.proc.wait(timeout=10)
        self.assertFalse(self.running())

    @pytest.mark.spec("Lead watcher")
    def test_a_worker_s_server_runs_no_watcher(self):
        self.serve(process=True)
        replies = json.loads((self.dir / "replies").read_text())
        replies["get:w1"] = replies["get:t1"] = {"out": json.dumps(terminal("w1", "t1"))}
        (self.dir / "replies").write_text(json.dumps(replies))
        result, text = self.call(
            self.lead, "spawn", {"kind": "worker", "name": "w1", "task": "t", "cwd": "/tmp"}
        )
        self.assertFalse(result["isError"], text)
        worker = self.start(
            replies, dict(ENV, HC_TERMINAL_ID="t1", CODEX_THREAD_ID="w1-session"), process=True
        )
        result, text = self.call(
            worker,
            "report",
            {
                "kind": "progress",
                "text": "on it",
                "assignment_id": result["structuredContent"]["assignment_id"],
            },
        )
        self.assertFalse(result["isError"], text)
        with sqlite3.connect(dispatch.Store(self.full).path) as db:
            (watchers,) = db.execute("SELECT COUNT(*) FROM watchers").fetchone()
        self.assertEqual(watchers, 1)

    @pytest.mark.spec("Lead wake")
    def test_the_server_s_watcher_types_the_wake_without_any_further_call(self):
        self.serve(process=True)
        self.first_call(self.lead)
        self.report(self.seed_worker("w1", "t1"), "t1", "complete")
        deadline = time.monotonic() + TYPED_DEADLINE
        while not self.typed() and time.monotonic() < deadline:
            threading.Event().wait(0.05)
        self.assertEqual(self.typed(), [("t0", "agent-runtime: 1 event: w1 complete; call wait")])


class LeadWakeTests(WatchCase):
    """What one look of the watcher types, driven tick by tick."""

    def setUp(self):
        super().setUp()
        self.serve()
        self.first_call(self.lead)
        self.show()
        self.watch = self.watcher("claude")

    def watcher(self, cli):
        team, _ = self.lead_team()
        return LeadWatch(self.full, team, "t0", cli)

    def show(self, *rows, lead="idle"):
        replies = json.loads((self.dir / "replies").read_text())
        listed = [terminal("lead", "t0", None, lead), *rows]
        replies["ls"] = {"out": json.dumps({"terminals": listed})}
        (self.dir / "replies").write_text(json.dumps(replies))

    def tick(self):
        with hc_in_process(self.dir / "bin" / "hc"):
            self.watch.tick()

    def wake(self):
        """The lines one more tick types."""
        before = len(self.typed())
        self.tick()
        return self.typed()[before:]

    def line(self, text):
        return [("t0", "agent-runtime: %s; call wait" % text)]

    def sub_lead(self):
        """A started sub-Lead on t5 that has called the runtime, and its row."""
        team, scope = self.lead_team()
        store = dispatch.Store(self.full)
        mark = store.team_mark()
        store.start_lead(team, "sub", "t5", mark)
        self.sub_team = store.team(scope, "t5", "sub-session")
        return terminal("sub", "t5")

    def sub_message(self, text):
        _, scope = self.lead_team()
        store = dispatch.Store(self.full)
        store.peer(store.actor(scope, "t5", None, "sub-session"), "lead", text)

    @pytest.mark.spec("Lead wake")
    def test_each_event_a_lead_must_act_on_types_one_line_into_its_idle_terminal(self):
        w1, w2 = self.seed_worker("w1", "t1"), self.seed_worker("w2", "t2")
        sub = self.sub_lead()
        one, two = terminal("w1", "t1"), terminal("w2", "t2")
        self.show(one, two, sub)
        self.report(w1, "t1", "progress")
        self.assertEqual(self.wake(), [])
        with sqlite3.connect(dispatch.Store(self.full).path) as db:  # w2 has been idle for ages
            db.execute("UPDATE stall_progress SET last_progress_ms=0 WHERE assignment=?", (w2,))
        self.assertEqual(self.wake(), self.line("1 event: w2 stalled"))
        self.report(w1, "t1", "complete")
        self.assertEqual(self.wake(), self.line("1 event: w1 complete"))
        # hc refuses this if the Lead turned working meanwhile; without --force, a blocked one too.
        self.assertEqual(self.runs("send")[-1][1:-2], ["--if", "idle"])
        self.assertEqual(self.wake(), [])  # one line, not one per look
        self.show(one, dict(two, status="blocked"), sub, lead="done")
        self.assertEqual(self.wake(), self.line("1 event: w2 blocked"))
        self.assertEqual(self.runs("send")[-1][1:-2], [])  # `--if idle` would refuse `done`
        self.show(one, dict(two, status="done", turn=2), sub)
        self.assertEqual(self.wake(), self.line("1 event: w2 unreported"))
        self.sub_message("which schema?")
        self.assertEqual(self.wake(), self.line("1 event: sub message"))
        self.show(one, dict(two, status="done", turn=2), dict(sub, status="error"))
        self.assertEqual(self.wake(), self.line("1 event: sub error"))
        self.show(one, dict(sub, status="error"))
        self.assertEqual(self.wake(), self.line("1 event: w2 exited"))

    @pytest.mark.spec("Lead wake")
    def test_more_than_five_events_name_the_first_five_and_count_the_rest(self):
        names = ["w%d" % n for n in range(1, 8)]
        for n, name in enumerate(names, 1):
            self.report(self.seed_worker(name, "t%d" % n), "t%d" % n, "complete")
        self.assertEqual(
            self.wake(),
            self.line(
                "7 events: w1 complete · w2 complete · w3 complete · w4 complete · w5 complete "
                "· +2 more"
            ),
        )

    @pytest.mark.spec("Lead wake")
    def test_a_working_or_blocked_lead_is_typed_into_only_once_it_turns_idle(self):
        w1, w2 = self.seed_worker("w1", "t1"), self.seed_worker("w2", "t2")
        rows = terminal("w1", "t1"), terminal("w2", "t2")
        self.show(*rows, lead="working")
        self.report(w1, "t1", "complete")
        self.assertEqual(self.wake(), [])
        self.show(*rows, lead="blocked")
        self.report(w2, "t2", "decision")
        self.assertEqual(self.wake(), [])
        self.show(*rows)
        self.assertEqual(self.wake(), self.line("2 events: w1 complete · w2 decision"))

    @pytest.mark.spec("Lead wake")
    def test_a_line_hc_did_not_type_is_typed_on_a_later_look(self):
        self.report(self.seed_worker("w1", "t1"), "t1", "complete")
        replies = json.loads((self.dir / "replies").read_text())
        replies["send"] = {"rc": 9, "err": "blocked"}
        (self.dir / "replies").write_text(json.dumps(replies))
        self.tick()
        del replies["send"]
        (self.dir / "replies").write_text(json.dumps(replies))
        self.tick()
        self.tick()
        self.assertEqual(self.typed(), self.line("1 event: w1 complete") * 2)

    @pytest.mark.spec("Peer messages")
    def test_nothing_is_typed_while_the_lead_has_a_wait_pending(self):
        team, _ = self.lead_team()
        self.report(self.seed_worker("w1", "t1"), "t1", "complete")
        with Listener(dispatch.Store(self.full).directory, owner=(team, "t0")):
            self.assertEqual(self.wake(), [])

    @pytest.mark.spec("Lead wake")
    def test_a_pi_lead_is_never_typed_into(self):
        self.watch = self.watcher("pi")
        self.report(self.seed_worker("w1", "t1"), "t1", "complete")
        self.assertEqual(self.wake(), [])
