"""The watcher a Lead's MCP server runs: its heartbeat, which the Stop hook reads, and the one line it
types into the Lead's idle terminal when events land."""

import json
import sqlite3
import subprocess
import sys
import threading
import time
from unittest import mock

import pytest
from tools_harness import RUNTIME_SRC, ToolCase, hc_in_process

sys.path.insert(0, str(RUNTIME_SRC))
sys.path.insert(0, str(RUNTIME_SRC.parents[2] / "hooks"))
import hook_lib  # noqa: E402
from agent_runtime import dispatch_store as dispatch  # noqa: E402
from agent_runtime import lead_watch  # noqa: E402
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
        result, text = self.call(session, "receive_events", {"timeout": 0})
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
        self.assertEqual(
            self.typed(), [("t0", "agent-runtime: 1 event: w1 complete; call receive_events")]
        )


class TickCase(WatchCase):
    """A watcher of the Lead, driven tick by tick."""

    in_process = True  # a server process would run a second watcher of this Lead on its own clock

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

    def tick(self, watch=None):
        with hc_in_process(self.dir / "bin" / "hc"):
            (watch or self.watch).tick()

    def wake(self):
        """The lines one more tick types."""
        before = len(self.typed())
        self.tick()
        return self.typed()[before:]

    def line(self, text):
        return [("t0", "agent-runtime: %s; call receive_events" % text)]

    def stalled_since(self, assignment, at_ms):
        with sqlite3.connect(dispatch.Store(self.full).path) as db:
            db.execute(
                "UPDATE stall_progress SET last_progress_ms=? WHERE assignment=?",
                (at_ms, assignment),
            )


class LeadWakeTests(TickCase):
    """What one look of the watcher types."""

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
        self.stalled_since(w2, 0)  # w2 has been idle for ages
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


class WakeDedupTests(TickCase):
    """An event is named by one line at most, whichever watcher looks and however often."""

    @pytest.mark.spec("Wake dedup")
    def test_a_lead_idle_again_hears_only_of_events_that_landed_since(self):
        w1, w2 = self.seed_worker("w1", "t1"), self.seed_worker("w2", "t2")
        one, two = terminal("w1", "t1"), terminal("w2", "t2")
        blocked = dict(two, status="blocked")
        self.report(w1, "t1", "complete")
        self.show(one, blocked)
        self.assertEqual(self.wake(), self.line("2 events: w1 complete · w2 blocked"))
        self.show(one, blocked, lead="working")
        self.assertEqual(self.wake(), [])
        self.show(one, blocked)
        self.assertEqual(self.wake(), [])
        self.show(one, dict(two, status="unknown"))  # a look that cannot tell
        self.assertEqual(self.wake(), [])
        self.show(one, blocked)
        self.assertEqual(self.wake(), [])
        self.watch = self.watcher("claude")  # the server restarted
        self.assertEqual(self.wake(), [])
        self.show(one, two)
        self.assertEqual(self.wake(), [])
        self.show(one, blocked)  # blocked again: a new event
        self.assertEqual(self.wake(), self.line("1 event: w2 blocked"))
        self.show(one, two)
        self.stalled_since(w2, 0)
        self.assertEqual(self.wake(), self.line("1 event: w2 stalled"))
        self.assertEqual(self.wake(), [])
        self.stalled_since(w2, 1)  # it moved, then stalled again
        self.assertEqual(self.wake(), self.line("1 event: w2 stalled"))

    @pytest.mark.spec("Wake dedup")
    def test_an_event_a_wait_returned_is_never_announced(self):
        w1 = self.seed_worker("w1", "t1")
        self.seed_worker("w2", "t2")
        rows = terminal("w1", "t1"), terminal("w2", "t2", status="blocked")
        self.show(*rows, lead="working")
        self.report(w1, "t1", "complete")
        self.assertEqual(self.wake(), [])
        result, text = self.call(self.lead, "receive_events", {"timeout": 0})
        self.assertFalse(result["isError"], text)
        returned = result["structuredContent"]
        self.assertEqual([m["kind"] for m in returned["messages"]], ["complete"])
        self.assertIn("blocked", [a["state"] for a in returned["assignments"]])
        self.show(*rows)
        self.assertEqual(self.wake(), [])

    @pytest.mark.spec("Wake dedup")
    def test_two_servers_of_one_lead_announce_each_event_in_one_line(self):
        other = self.watcher("claude")
        w1, w2 = self.seed_worker("w1", "t1"), self.seed_worker("w2", "t2")
        self.show(terminal("w1", "t1"), terminal("w2", "t2"))
        self.report(w1, "t1", "complete")
        self.tick()
        self.tick(other)
        self.report(w2, "t2", "complete")
        self.tick(other)
        self.tick()
        self.assertEqual(
            self.typed(), self.line("1 event: w1 complete") + self.line("1 event: w2 complete")
        )

    @pytest.mark.spec("Wake dedup")
    def test_overlapping_looks_of_two_servers_announce_a_state_once(self):
        other = self.watcher("claude")
        self.seed_worker("w1", "t1")
        self.show(terminal("w1", "t1"))
        observe = other.observe

        def overtaken(members, timeout):
            seen = observe(members, timeout)  # w1 still working
            self.show(terminal("w1", "t1", status="blocked"))
            self.tick()  # the first server looks while this look is under way
            return seen

        other.observe = overtaken
        self.tick(other)
        other.observe = observe
        self.tick()
        self.tick(other)
        self.tick()
        self.assertEqual(self.typed(), self.line("1 event: w1 blocked"))

    @pytest.mark.spec("Wake dedup")
    def test_a_line_still_held_when_its_server_exits_is_typed_by_the_next(self):
        self.report(self.seed_worker("w1", "t1"), "t1", "complete")

        def held(*_):  # hc holds the line behind the person's unfinished draft
            return subprocess.Popen(["sleep", "60"], stderr=subprocess.PIPE, text=True)

        with mock.patch.object(lead_watch, "type_wake", held):
            self.tick()
        self.watch.stop()
        self.watch = self.watcher("claude")
        self.assertEqual(self.wake(), self.line("1 event: w1 complete"))

    @pytest.mark.spec("Wake dedup")
    def test_a_line_hc_could_not_start_to_type_gives_its_events_back(self):
        self.report(self.seed_worker("w1", "t1"), "t1", "complete")

        def missing(*_):
            raise FileNotFoundError("hc")

        with mock.patch.object(lead_watch, "type_wake", missing), self.assertRaises(OSError):
            self.tick()
        self.assertEqual(self.wake(), self.line("1 event: w1 complete"))
