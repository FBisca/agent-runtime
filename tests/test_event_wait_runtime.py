"""Runtime status in a wait: what the hc probe observes, and which rows it costs."""

import json
import sys
import time
from unittest import mock

from test_event_wait import (
    EventRig,
)
from test_mcp_server import RUNTIME_SRC

sys.path.insert(0, str(RUNTIME_SRC))
import pytest
from agent_runtime import dispatch_wait, hc_tools
from agent_runtime.dispatch_store import MAX_BASE_BYTES, Store

pytestmark = pytest.mark.integration


class RuntimeStatusTests(EventRig):
    @pytest.mark.spec("Wait attention and failure")
    @pytest.mark.spec("Probe timeouts")
    def test_a_slow_status_probe_does_not_hide_the_failed_worker(self):
        """the probe is what sees the exit; a probe that misses its budget
        would answer with the queued report instead of the failure."""
        self.prepare()
        self.rows[0]["status"] = "exited"
        replies = json.loads((self.dir / "replies").read_text())
        replies["ls"] = {"out": json.dumps({"terminals": self.rows}), "sleep": 0.5}
        (self.dir / "replies").write_text(json.dumps(replies))
        batch = self.batch(self.rpc, self.rpc.tool("receive_events", {"timeout": 5}))
        self.assertEqual(batch["reason"], "failed")

    @pytest.mark.spec("Wait attention and failure")
    def test_completion_committed_during_bounded_probe_overrides_observed_exit(self):
        store = Store({"HOME": str(self.dir / "home")})
        team = store.team("events", "t0", "lead")
        assignment = store.register(team, "w1")["assignment_id"]
        store.bind(assignment, "t1", "events")
        done = []

        def complete_during_probe(members, timeout):
            self.assertEqual([m["assignment_id"] for m in members], [assignment])
            self.assertGreater(timeout, 0)
            self.assertLessEqual(timeout, dispatch_wait.OBSERVE_TIMEOUT)
            done.append(store.publish("events", "t1", "t0", assignment, "done", "complete"))
            return {assignment: "exited"}

        observe = mock.Mock(side_effect=complete_during_probe)
        batch = dispatch_wait.wait(store, team, "t0", 1, None, hc_tools.Context(), observe)
        self.assertEqual(batch["reason"], "completed")
        self.assertEqual(batch["unfinished"], [])
        self.assertEqual(batch["messages"], done)
        observe.assert_called_once()
        with store.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0], 1)

    @pytest.mark.spec("Attention once per episode")
    def test_a_state_already_returned_does_not_end_the_next_wait(self):
        for state, runtime, report in (
            ("blocked", "blocked", None),
            ("blocked", "working", "blocked"),
            ("decision", "working", "decision"),
            ("working", "unreported", None),
            ("working", "error", None),
            ("working", "idle", None),  # a turn that ended without a report
        ):
            with self.subTest(runtime=runtime, report=report):
                store, team, assignment, _, seen, wait = self.stall_rig()
                other = store.register(team, "w2")["assignment_id"]
                store.bind(other, "t2", "events")
                seen.update(runtime=runtime, turn=1)
                if report:
                    store.publish("events", "t1", "t0", assignment, "need input", report)
                self.assertEqual(wait()["reason"], "attention")
                again = wait()
                self.assertEqual(again["reason"], "timeout")
                (row,) = [a for a in again["assignments"] if a["assignment_id"] == assignment]
                self.assertEqual(row["state"], state)
                self.assertNotIn("attention", row)
                self.assertNotIn("next", row)
                done = store.publish("events", "t2", "t0", other, "done", "complete")
                event = wait()
                self.assertEqual(event["reason"], "messages")
                self.assertIn(done, event["messages"])

    @pytest.mark.spec("Attention once per episode")
    def test_a_state_left_and_entered_again_needs_attention_again(self):
        def runtime(store, assignment, seen, wait):
            seen.update(runtime="blocked")
            self.assertEqual(wait()["reason"], "attention")
            seen.update(runtime="working")
            self.assertEqual(wait()["reason"], "timeout")
            seen.update(runtime="blocked")

        def second_prompt(store, assignment, seen, wait):
            seen.update(runtime="blocked", turn=1)
            self.assertEqual(wait()["reason"], "attention")
            # Answered, working and at a second prompt before any wait looked: hc raises `turn` each time
            # the status leaves `working`, a prompt included.
            seen.update(turn=2)

        def later_turn(store, assignment, seen, wait):
            seen.update(runtime="idle", turn=1)
            self.assertEqual(wait()["reason"], "attention")
            seen.update(turn=2)  # it took a turn no wait saw and ended it without a report

        def report(store, assignment, seen, wait):
            store.publish("events", "t1", "t0", assignment, "need input", "blocked")
            first = wait()
            self.assertEqual(first["reason"], "attention")
            store.publish("events", "t1", "t0", assignment, "on it", "progress")
            store.publish("events", "t1", "t0", assignment, "stuck again", "blocked")
            with store.transaction() as db:  # delivered elsewhere, as a piggybacked inbox does
                db.execute("UPDATE messages SET acked=1")

        for episode in (runtime, second_prompt, later_turn, report):
            with self.subTest(episode=episode.__name__):
                store, _, assignment, _, seen, wait = self.stall_rig()
                episode(store, assignment, seen, wait)
                self.assertEqual(wait()["reason"], "attention")

    @pytest.mark.spec("Progress on request")
    def test_progress_leaves_a_pending_wait_pending_and_types_nothing(self):
        self.prepare()
        waiting = self.begin(timeout=30)
        self.publish(0, "progress", "half way")
        self.pending(self.rpc, waiting)
        done = self.publish(0)
        batch = self.batch(self.rpc, waiting)
        self.assertEqual(batch["messages"], [done])
        self.assertEqual(self.runs("send"), [])

    @pytest.mark.spec("Progress on request")
    def test_status_holds_the_progress_reports_oldest_first_within_the_byte_budget(self):
        self.prepare()

        def status():
            answer = self.rpc.get(self.rpc.tool("status", {"name": "w1"}))["result"]
            body = answer["content"][0]["text"]
            return body, json.loads(body)

        texts = ["first", "second"]
        for text in texts:
            self.publish(0, "progress", text)
        _, info = status()
        self.assertEqual([p["text"] for p in info.get("progress", [])], texts)
        self.assertEqual(info["state"], "working")
        large = [letter * 40000 for letter in "abc"]
        for text in large:
            self.publish(0, "progress", text)
        body, info = status()
        self.assertLessEqual(len(body.encode()), MAX_BASE_BYTES)
        # The newest that fit are kept, still oldest first, and the result says how many are left out.
        self.assertEqual([p["text"] for p in info["progress"]], large[1:])
        self.assertEqual(info["progress_omitted"], 3)

    @pytest.mark.spec("Progress on request")
    def test_status_by_terminal_address_holds_the_progress_reports_too(self):
        self.prepare()
        self.publish(0, "progress", "half way")
        answer = self.rpc.get(self.rpc.tool("status", {"name": "t1"}))["result"]
        info = json.loads(answer["content"][0]["text"])
        self.assertEqual([p["text"] for p in info.get("progress", [])], ["half way"])

    @pytest.mark.spec("Unreported workers")
    def test_never_reported_worker_past_grace_needs_attention(self):
        self.prepare()
        self.silent(0, age=60)
        batch = self.wait_all()
        self.assertEqual(batch["reason"], "attention")
        silent = next(a for a in batch["assignments"] if a["name"] == "w1")
        self.assertEqual(silent["runtime_state"], "unreported")
        self.assertEqual(silent["state"], "working")
        for verb in ("collect", "ask the user", "hc keys", "stop"):
            self.assertIn(verb, silent["next"])
        rows = hc_tools.lib.hc_next("w1", "unreported")
        self.assertTrue(silent["next"].endswith("; ".join(r["do"] for r in rows)))

    @pytest.mark.spec("Unreported workers")
    def test_never_reported_worker_inside_grace_keeps_working(self):
        self.prepare()
        self.silent(0, age=5)
        batch = self.wait_all(timeout=0.3)
        self.assertEqual(batch["reason"], "timeout")
        self.assertNotIn("unreported", json.dumps(batch["assignments"]))

    @pytest.mark.spec("Unreported workers")
    def test_worker_that_reported_before_is_not_unreported(self):
        self.prepare()
        self.set_row(
            0,
            None,
            state="live",
            status_ms=1000,
            reported=True,
            turn=2,
            created_ms=int((time.time() - 60) * 1000),
            exit_code=None,
        )
        batch = self.wait_all(timeout=0.3)
        self.assertEqual(batch["reason"], "timeout")
        self.assertNotIn("unreported", json.dumps(batch["assignments"]))

    @pytest.mark.spec("Unreported workers")
    def test_exited_never_reported_worker_fails_not_unreported(self):
        for state in ("exited", "interrupted", "replaced"):
            with self.subTest(state=state):
                self.prepare()
                self.silent(0, age=60)
                if state == "replaced":
                    self.set_row(0, None, name="other")
                else:
                    self.set_row(0, None, state=state)
                batch = self.wait_all()
                self.assertEqual(batch["reason"], "failed")
                self.assertNotIn("unreported", json.dumps(batch))

    @pytest.mark.spec("Unreported workers")
    def test_failed_hc_get_falls_back_to_unknown(self):
        self.prepare()
        self.silent(0, age=60)
        for reply in ({"rc": 1, "err": "boom"}, {"rc": 0, "out": "not json"}):
            with self.subTest(reply=reply):
                self.replies["get:t1"] = reply
                self.replies["get:w1"] = reply
                (self.dir / "replies").write_text(json.dumps(self.replies))
                batch = self.wait_all(timeout=0.3)
                self.assertEqual(batch["reason"], "timeout")
                self.assertNotIn("unreported", json.dumps(batch["assignments"]))

    @pytest.mark.spec("Unreported workers")
    def test_rows_missing_reported_or_created_ms_are_never_flagged(self):
        for missing in ("reported", "created_ms"):
            with self.subTest(missing=missing):
                self.prepare()
                self.silent(0, age=60)
                row = json.loads(self.replies["get:t1"]["out"])
                del row[missing]
                self.replies["get:t1"] = self.replies["get:w1"] = {"out": json.dumps(row)}
                (self.dir / "replies").write_text(json.dumps(self.replies))
                batch = self.wait_all(timeout=0.3)
                self.assertEqual(batch["reason"], "timeout")

    @pytest.mark.spec("Unreported workers")
    def test_member_that_reported_once_costs_no_repeated_get(self):
        """One observer, polled: a wait and the Lead's watcher each have their own, so counting the calls
        of a whole server counts both."""
        row = {"address": "t1", "name": "w1", "parent": "t0", "status": None, "state": "live"}
        asked = []

        def run(argv, *_):
            asked.append(argv[1])
            detail = dict(row, reported=True, status_ms=1000, turn=2, created_ms=0)
            return 0, json.dumps({"terminals": [row]} if argv[1] == "ls" else detail), ""

        member = {"assignment_id": "a1", "address": "t1", "name": "w1", "lead": "t0"}
        with mock.patch.object(hc_tools, "run", run):
            observe = hc_tools.observer(None, None, "t0", {}, hc_tools.Context())
            for _ in range(3):
                self.assertNotEqual(observe([member], 1)["a1"], "unreported")
        self.assertEqual(asked, ["ls", "get", "ls", "ls"])

    @pytest.mark.spec("Wait attention and failure")
    def test_hc_error_status_needs_attention(self):
        self.prepare()
        self.set_row(0, "error")
        batch = self.wait_all()
        self.assertEqual(batch["reason"], "attention")
        silent = next(a for a in batch["assignments"] if a["name"] == "w1")
        self.assertEqual(silent["runtime_state"], "error")
        self.assertIn("ask the user", silent["next"])

    @pytest.mark.spec("Unreported workers")
    def test_all_statuses_non_null_runs_no_hc_get(self):
        self.prepare()

        def workers():
            return [c for c in self.runs("get") if c[1] in ("w1", "w2", "t1", "t2")]

        before = len(workers())
        self.wait_all(
            timeout=0.3
        )  # nothing to report: the wait takes its deadline, so keep it short
        self.assertEqual(len(workers()), before)
