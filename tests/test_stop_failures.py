"""Stop and observed worker failures never strand later waits (hardening D1, D2, D9, D12, D13)."""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

import test_event_wait as event_helpers
from test_mcp_server import RUNTIME_SRC
from tools_harness import raw

sys.path.insert(0, str(RUNTIME_SRC))
import pytest
from agent_runtime import hc_tools
from agent_runtime.dispatch_store import StorageError, Store, StoreError

pytestmark = pytest.mark.integration


NOT_FOUND = json.dumps(
    {"error": {"hint": "see `hc ls --all`", "kind": "not_found", "message": 'no terminal "w1"'}}
)


def put_task(store, assignment, worker, team, status="in_progress"):
    with store.transaction() as db:
        db.execute(
            "INSERT INTO tasks VALUES (?,?,?,?,?,?,'[]')",
            ("task1", team, "subject", status, worker, assignment),
        )


def task_row(store):
    with store.transaction() as db:
        return dict(
            db.execute("SELECT status,owner,assignment FROM tasks WHERE id='task1'").fetchone()
        )


class StopFailureTests(event_helpers.EventRig):
    def set_reply(self, key, reply):
        self.replies[key] = reply
        (self.dir / "replies").write_text(json.dumps(self.replies))

    def wait(self, timeout=0, **extra):
        result = self.rpc_call("receive_events", dict({"timeout": timeout}, **extra))
        return result["structuredContent"]

    def rpc_call(self, name, arguments):
        result = self.rpc.get(self.rpc.tool(name, arguments))[
            "result"
        ]  # prepare() gave the lead's stdout to rpc
        self.assertFalse(result["isError"], result)
        return result

    @pytest.mark.spec("Tests start only what they exercise")
    def test_S11_a_stop_test_that_talks_to_the_lead_alone_starts_no_worker_session(self):
        """S11: the stop and wait go through the lead's server; no worker session is started for them."""
        started = self.count_sessions()
        self.prepare()
        self.rpc_call("stop", {"name": "w1"})
        self.wait()
        self.assertEqual(started, ["t0"])

    @pytest.mark.spec("Stopped workers")
    def test_stop_of_a_vanished_terminal_succeeds_and_later_waits_exclude_it(self):
        self.prepare()
        self.set_reply("get:w1", {"rc": 1, "err": NOT_FOUND})
        self.rpc_call("stop", {"name": "w1"})
        self.assertEqual(self.runs("kill") + self.runs("rm"), [])
        batch = self.wait()
        self.assertEqual([a["name"] for a in batch["assignments"]], ["w2"])
        self.assertNotEqual(batch["reason"], "failed")

    @pytest.mark.spec("Stopped workers")
    def test_other_hc_errors_leave_the_record_active(self):
        self.prepare()
        for err in (
            "timeout talking to hc",
            "cannot run hc: [Errno 2] No such file or directory",
            json.dumps({"error": {"kind": "io", "message": "no such socket"}}),
        ):
            self.set_reply("get:w1", {"rc": 1, "err": err})
            result = self.rpc.get(self.rpc.tool("stop", {"name": "w1"}))["result"]
            self.assertTrue(result["isError"], err)
        self.assertEqual(self.runs("kill") + self.runs("rm"), [])
        self.assertEqual({a["name"] for a in self.wait()["assignments"]}, {"w1", "w2"})

    @pytest.mark.spec("Stopped workers")
    def test_stop_of_a_name_owned_by_another_lead_touches_only_our_record(self):
        self.prepare()
        other = dict(self.rows[0], parent="t7", address="t8")
        self.set_reply("get:w1", {"out": json.dumps(other)})
        self.rpc_call("stop", {"name": "w1"})
        self.assertEqual(self.runs("kill") + self.runs("rm"), [])
        self.assertEqual([a["name"] for a in self.wait()["assignments"]], ["w2"])

    @pytest.mark.spec("Wait attention and failure")
    def test_observed_exit_persists_one_failure_and_ack_clears_it(self):
        self.prepare()
        self.rows.remove(self.rows[0])  # w1's terminal disappeared from hc ls
        self.set_reply("ls", {"out": json.dumps({"terminals": self.rows})})
        first = self.wait(3)
        self.assertEqual(first["reason"], "failed")
        failures = [m for m in first["messages"] if m["kind"] == "failed"]
        self.assertEqual(len(failures), 1)
        again = self.wait(3)  # unacknowledged: same single message, never a second one
        self.assertEqual([m["message_id"] for m in again["messages"]], [failures[0]["message_id"]])
        later = self.wait(0, receipt=again["receipt"])
        self.assertEqual([a["name"] for a in later["assignments"]], ["w2"])
        self.assertEqual(later["messages"], [])

    @pytest.mark.spec("Wait attention and failure")
    def test_replaced_terminal_is_a_persisted_failure_too(self):
        self.prepare()
        self.rows[0]["parent"] = "t7"  # the address now belongs to another lead's terminal
        self.set_reply("ls", {"out": json.dumps({"terminals": self.rows})})
        first = self.wait(3)
        self.assertEqual(first["reason"], "failed")
        self.assertEqual([m["kind"] for m in first["messages"]], ["failed"])
        later = self.wait(0, receipt=first["receipt"])
        self.assertEqual([a["name"] for a in later["assignments"]], ["w2"])

    @pytest.mark.spec("Task release on worker loss")
    def test_observed_failure_returns_the_linked_task_to_pending(self):
        self.prepare()
        store = Store(self.env)
        put_task(
            store,
            self.assignments[0]["assignment_id"],
            self.assignments[0]["worker_id"],
            self.assignments[0]["team_id"],
        )
        self.rows.remove(self.rows[0])
        self.set_reply("ls", {"out": json.dumps({"terminals": self.rows})})
        self.assertEqual(self.wait(3)["reason"], "failed")
        self.assertEqual(task_row(store), {"status": "pending", "owner": None, "assignment": None})

    @pytest.mark.spec("Wait attention and failure")
    def test_resumed_worker_exit_persists_one_message_for_the_current_assignment(self):
        self.prepare()
        old = self.assignments[0]
        self.assignments[0] = self.rpc_call("resume", {"name": "w1", "task": "again"})[
            "structuredContent"
        ]
        store = Store(self.env)
        put_task(store, old["assignment_id"], old["worker_id"], old["team_id"])
        self.rows.remove(self.rows[0])
        self.set_reply("ls", {"out": json.dumps({"terminals": self.rows})})
        first = self.wait(3)
        failures = [m for m in first["messages"] if m["kind"] == "failed"]
        self.assertEqual(
            [m["assignment_id"] for m in failures], [self.assignments[0]["assignment_id"]]
        )
        with store.transaction() as db:
            states = [
                r[0]
                for r in db.execute(
                    "SELECT state FROM assignments WHERE worker=?", (old["worker_id"],)
                )
            ]
        self.assertEqual(states, ["failed", "failed"])


class StoreTaskReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store({"HOME": self.temp.name})
        self.team = self.store.team("test", "t0", "lead")
        self.identity = self.store.register(self.team, "w1")
        put_task(self.store, self.identity["assignment_id"], self.identity["worker_id"], self.team)

    @pytest.mark.spec("Task release on worker loss")
    def test_stopped_worker_releases_its_unfinished_task(self):
        self.store.bind(self.identity["assignment_id"], "t1", "test")
        self.store.stopped(self.team, "w1")
        self.assertEqual(
            task_row(self.store), {"status": "pending", "owner": None, "assignment": None}
        )

    @pytest.mark.spec("Wait attention and failure")
    def test_a_look_begun_before_a_resume_does_not_silence_the_resumed_worker_s_exit(self):
        """The Lead's watcher and its wait look at the same workers: a look that listed them before the
        resume still names the superseded assignment."""
        old = self.identity["assignment_id"]
        self.store.bind(old, "t1", "test")
        resumed = self.store.register(self.team, "w1", transfer=True)["assignment_id"]
        self.store.bind(resumed, "t1", "test")
        self.store.fail_observed({old: "exited"})
        self.store.fail_observed({resumed: "exited"})
        with self.store.transaction() as db:
            told = [json.loads(row[0]) for row in db.execute("SELECT body FROM messages")]
        self.assertEqual([(m["kind"], m["assignment_id"]) for m in told], [("failed", resumed)])

    @pytest.mark.spec("Task release on worker loss")
    def test_failed_spawn_releases_its_unfinished_task(self):
        self.store.fail(self.identity["assignment_id"])
        self.assertEqual(
            task_row(self.store), {"status": "pending", "owner": None, "assignment": None}
        )

    @pytest.mark.spec("Task release on worker loss")
    def test_stopped_worker_releases_its_blocked_task(self):
        self.store.bind(self.identity["assignment_id"], "t1", "test")
        with self.store.transaction() as db:
            db.execute("UPDATE tasks SET status='blocked'")
        self.store.stopped(self.team, "w1")
        self.assertEqual(
            task_row(self.store), {"status": "pending", "owner": None, "assignment": None}
        )

    def report_then(self, kind):
        self.store.bind(self.identity["assignment_id"], "t1", "test")
        self.store.publish(
            "test", "t1", "t0", self.identity["assignment_id"], "stuck", kind, caller_name="w1"
        )

    def failed_messages(self):
        with self.store.transaction() as db:
            return [
                json.loads(r[0])["kind"]
                for r in db.execute("SELECT body FROM messages")
                if json.loads(r[0])["kind"] == "failed"
            ]

    @pytest.mark.spec("Task release on worker loss")
    @pytest.mark.spec("Spawn failure cleanup")
    def test_removed_terminal_after_a_blocked_report_fails_and_releases_the_task(self):
        self.report_then("blocked")
        self.store.fail(self.identity["assignment_id"], inactive=True)
        self.assertEqual(
            task_row(self.store), {"status": "pending", "owner": None, "assignment": None}
        )
        with self.store.transaction() as db:
            self.assertEqual(db.execute("SELECT state FROM assignments").fetchone()[0], "failed")
        self.assertEqual(self.failed_messages(), ["failed"])

    @pytest.mark.spec("Task release on worker loss")
    @pytest.mark.spec("Spawn failure cleanup")
    def test_removed_terminal_after_a_decision_report_fails_and_releases_the_task(self):
        self.report_then("decision")
        self.store.fail(self.identity["assignment_id"], inactive=True)
        self.assertEqual(
            task_row(self.store), {"status": "pending", "owner": None, "assignment": None}
        )
        self.assertEqual(self.failed_messages(), ["failed"])
        self.store.fail(self.identity["assignment_id"], inactive=True)  # repeating adds nothing
        self.assertEqual(self.failed_messages(), ["failed"])

    @pytest.mark.spec("Task release on worker loss")
    @pytest.mark.spec("Spawn failure cleanup")
    def test_removed_terminal_keeps_a_completed_assignment(self):
        self.report_then("complete")
        self.store.fail(self.identity["assignment_id"], inactive=True)
        self.assertEqual(task_row(self.store)["status"], "complete")
        self.assertEqual(self.failed_messages(), [])

    @pytest.mark.spec("Task release on worker loss")
    @pytest.mark.spec("Spawn failure cleanup")
    def test_failed_resume_after_a_blocked_report_keeps_the_task_owned(self):
        self.report_then("blocked")
        before = task_row(self.store)
        self.store.fail(self.identity["assignment_id"])  # resume failure: the worker is still alive
        self.assertEqual(task_row(self.store), before)
        self.assertEqual(before["status"], "blocked")
        self.assertIsNotNone(before["owner"])
        self.assertEqual(self.failed_messages(), [])

    @pytest.mark.spec("Task release on worker loss")
    def test_stop_keeps_a_completed_task(self):
        with self.store.transaction() as db:
            db.execute("UPDATE tasks SET status='complete'")
        self.store.stopped(self.team, "w1")
        self.assertEqual(task_row(self.store)["status"], "complete")


class StopStoreFailureTests(event_helpers.HcCase):
    """A store failure after the terminal was killed names the kill and the record left to reconcile."""

    ENV = {
        "CODEX_THREAD_ID": "lead-session",
        "HC_SCOPE": "lead-token",
        "HC_TERMINAL_SOCKET": "/hc/sock",
        "AGENT_RUNTIME_DISPATCH": "1",
    }

    def setUp(self):
        super().setUp()
        self.started = self.count_sessions()
        self.install_hc({"get:w1": {"out": raw("w1", "t0")}}, self.ENV)
        self.env = {
            "PATH": "%s:/usr/bin:/bin" % (self.dir / "bin"),
            "HOME": str(self.dir / "home"),
            "HC_TERMINAL_ID": "t0",
        }
        self.env.update(self.ENV)
        # The identity lookup runs the hc binary with the process PATH, not the call's env.
        patched = mock.patch.dict(os.environ, {"PATH": self.env["PATH"]})
        patched.start()
        self.addCleanup(patched.stop)
        self.store = Store(self.env)
        scope, generation = hc_tools.dispatch_identity(self.env)[:2]
        self.team = self.store.team(scope, "t0", generation)
        first = self.store.register(self.team, "w1")
        self.store.bind(first["assignment_id"], "t9", scope)

    @pytest.mark.spec("Tests start only what they exercise")
    def test_S11_a_stop_driven_in_process_starts_no_server(self):
        """S11: the stop reads the fake binary and the store; no server answers for it."""
        self.stop()
        self.assertEqual(self.started, [])

    def stop(self):
        out = hc_tools.call("stop", {"name": "w1"}, self.env, hc_tools.Context())
        return out, out["content"][0]["text"]

    def record(self):
        with self.store.transaction() as db:
            return db.execute("SELECT active FROM workers WHERE name='w1'").fetchone()[0]

    @pytest.mark.spec("Store failure handling")
    def test_S8_stop_store_failure_after_the_kill_names_the_kill_and_the_record(self):
        for error in (
            sqlite3.OperationalError("database is locked"),
            StorageError("store is busy"),
        ):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(Store, "stopped", side_effect=error):
                    result, text = self.stop()
                self.assertTrue(result["isError"])
                self.assertIn(str(error), text)
                self.assertIn("terminal was killed and removed", text)
                self.assertIn("still recorded active", text)
                self.assertIn("retry the stop", text)
                self.assertEqual(self.record(), 1)

    @pytest.mark.spec("Store failure handling")
    def test_S8_stop_store_refusal_after_the_kill_names_the_kill_and_gives_no_retry(self):
        """a refusal answers the same on every retry, so it carries no retry advice."""
        refusal = StoreError("invalid receipt")
        with mock.patch.object(Store, "stopped", side_effect=refusal):
            result, text = self.stop()
        self.assertTrue(result["isError"])
        self.assertIn("terminal was killed and removed", text)
        self.assertIn("invalid receipt", text)
        self.assertNotIn("still recorded active", text)
        self.assertNotIn("retry", text)

    @pytest.mark.spec("Store failure handling")
    def test_S8_stop_of_an_unregistered_name_whose_terminal_is_gone_keeps_the_stores_refusal(self):
        replies = json.loads((self.dir / "replies").read_text())
        replies["get:ghost"] = {"rc": 1, "err": NOT_FOUND}
        (self.dir / "replies").write_text(json.dumps(replies))
        for _ in range(2):  # a retry answers the same
            out = hc_tools.call("stop", {"name": "ghost"}, self.env, hc_tools.Context())
            text = out["content"][0]["text"]
            self.assertTrue(out["isError"])
            self.assertEqual(text, "worker is not registered in this team")
        self.assertEqual([c for c in self.runs() if c[0] in ("kill", "rm")], [])

    @pytest.mark.spec("Store failure handling")
    def test_S8_stop_retry_after_a_store_failure_reconciles_the_record(self):
        with mock.patch.object(Store, "stopped", side_effect=sqlite3.OperationalError("locked")):
            self.stop()
        replies = json.loads((self.dir / "replies").read_text())
        replies["get:w1"] = {"rc": 1, "err": NOT_FOUND}  # the terminal is gone now
        (self.dir / "replies").write_text(json.dumps(replies))
        result, text = self.stop()
        self.assertFalse(result["isError"], text)
        self.assertEqual(self.record(), 0)

    @pytest.mark.spec("Store failure handling")
    def test_S8_stop_store_failure_with_the_terminal_untouched_says_so(self):
        other = json.loads(raw("w1", "t7"))
        replies = json.loads((self.dir / "replies").read_text())
        replies["get:w1"] = {"out": json.dumps(other)}  # another lead owns this name
        (self.dir / "replies").write_text(json.dumps(replies))
        with mock.patch.object(Store, "stopped", side_effect=sqlite3.OperationalError("locked")):
            result, text = self.stop()
        self.assertTrue(result["isError"])
        self.assertIn("terminal was not touched", text)
        self.assertEqual([c for c in self.runs() if c[0] in ("kill", "rm")], [])


if __name__ == "__main__":
    unittest.main()
