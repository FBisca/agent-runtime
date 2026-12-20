"""Unread Lead notes at the driver's hand-in and runtime boundaries."""

import copy
import json
import unittest
from contextlib import contextmanager
from unittest import mock

import pytest
from fixtures import RunFixture, assignment, load_script

pytestmark = pytest.mark.integration


class NoteHandInTests(RunFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from agent_orchestrator.driver import runtime

        self.enterContext(mock.patch.dict("os.environ", self.env()))
        self.enterContext(mock.patch.object(runtime, "runtime_process", self.runtime_process))
        spec = load_script()
        self.driver = spec.Driver(spec.build_parser().parse_args(self.driver_args()))
        self.driver.start()
        self.driver.dispatch(self.driver.last_plan, self.driver.last_plan["tickets"][0])
        self.task_id = "t1"

    def save_note(self, text="Reuse the retry helper", **fields):
        note = dict({"id": "note-one", "text": text, "sent": None}, **fields)
        with self.driver.book() as data:
            data.setdefault("notes", {}).setdefault("t1", []).append(note)
        return note

    def send_note(self):
        from agent_orchestrator.driver.notes import deliver_notes

        self.save_note()
        deliver_notes(self.driver)

    def hand_in(self, **fields):
        task = self.driver.task(self.task_id)
        report = dict(
            contract=3,
            covers={},
            task_id=self.task_id,
            status="COMPLETE",
            summary="done",
            acceptance_met=True,
            files=[],
            decisions=[],
            interfaces=[],
            checks=[],
            head=self.base,
            pr=None,
        )
        report.update(fields)
        self.driver.take_report(task["packet"]["task_id"], json.dumps(report))

    def progress(self, message_id, assignment_id="a-demo-t1"):
        (self.home / "progress.json").write_text(
            json.dumps(
                {
                    "demo-t1": [
                        dict(message_id=message_id, assignment_id=assignment_id, text="working")
                    ]
                }
            ),
            encoding="utf-8",
        )

    @pytest.mark.spec("A hand-in goes back with an unread note")
    def test_progress_committed_after_the_send_allows_the_hand_in(self):
        from agent_orchestrator.driver import watch

        self.progress("before-send")
        self.send_note()
        self.progress("after-send")
        call = watch.runtime_call

        def bounded_status(*args):
            return dict(call(*args), progress_omitted=1)

        with mock.patch.object(watch, "runtime_call", side_effect=bounded_status):
            self.driver.read_progress([assignment("demo-t1")])
        self.hand_in()
        self.assertEqual(self.driver.task("t1").get("gate"), "reported")
        self.assertEqual(self.calls("resume"), [])

    @pytest.mark.spec("A hand-in goes back with an unread note")
    def test_diagnostic_only_status_cannot_prove_progress_followed_the_note(self):
        from agent_orchestrator.driver import notes

        call = notes.runtime_call

        def diagnostic_status(lead, tool, args):
            if tool == "status":
                return {"state": "working", "delivery_error": "store unavailable"}
            return call(lead, tool, args)

        self.progress("before-send")
        with mock.patch.object(notes, "runtime_call", side_effect=diagnostic_status):
            self.send_note()
        self.driver.read_progress([assignment("demo-t1")])
        self.hand_in()
        self.assertEqual(len(self.calls("resume")), 1)
        self.assertEqual(self.run_events("report"), [])

    @pytest.mark.spec("A hand-in goes back with an unread note")
    def test_an_older_progress_report_reappearing_after_truncation_stays_unread(self):
        from agent_orchestrator.driver import notes, watch

        older = dict(message_id="older", assignment_id="a-demo-t1", text="first")
        latest = dict(message_id="latest", assignment_id="a-demo-t1", text="second")
        bounded = {"state": "working", "progress": [latest], "progress_omitted": 1}
        expanded = {"state": "working", "progress": [older, latest]}
        call = notes.runtime_call

        def bounded_status(lead, tool, args):
            return bounded if tool == "status" else call(lead, tool, args)

        with mock.patch.object(notes, "runtime_call", side_effect=bounded_status):
            self.send_note()
        with mock.patch.object(watch, "runtime_call", return_value=expanded):
            self.driver.read_progress([assignment("demo-t1")])
        self.hand_in()
        self.assertEqual(len(self.calls("resume")), 1)
        self.assertEqual(self.run_events("report"), [])

    @pytest.mark.spec("A hand-in goes back with an unread note")
    def test_progress_from_before_the_send_does_not_prove_the_note_was_read(self):
        self.progress("before-send")
        self.send_note()
        self.driver.read_progress([assignment("demo-t1")])
        self.hand_in()
        self.assertEqual(len(self.calls("resume")), 1)
        self.assertEqual(self.run_events("report"), [])

    @pytest.mark.spec("A hand-in goes back with an unread note")
    def test_a_second_hand_in_after_the_note_return_is_gated(self):
        self.send_note()
        self.hand_in()
        self.hand_in()
        self.assertEqual(self.driver.task("t1").get("gate"), "reported")
        self.assertEqual(len(self.calls("resume")), 1)

    @pytest.mark.spec("A hand-in goes back with an unread note")
    def test_a_restart_after_binding_the_resumed_worker_does_not_return_the_note_twice(self):
        self.send_note()
        book_type = type(self.driver.book)
        write = book_type.__call__
        interrupted = False

        @contextmanager
        def stop_after_binding(book):
            nonlocal interrupted
            with write(book) as data:
                yield data
            if not interrupted and data["tasks"]["t1"].get("nudges") == 1:
                interrupted = True
                raise KeyboardInterrupt("stopped after committing the resumed assignment")

        with (
            mock.patch.object(book_type, "__call__", stop_after_binding),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.hand_in()
        spec = load_script()
        self.driver = spec.Driver(spec.build_parser().parse_args(self.driver_args()))
        self.driver.start()
        self.hand_in()
        self.assertEqual(self.driver.task("t1").get("gate"), "reported")
        self.assertEqual(len(self.calls("resume")), 1)

    @pytest.mark.spec("A note leaves the ticket's state alone")
    def test_returning_a_note_preserves_fix_and_refusal_counts(self):
        self.send_note()
        with self.driver.book() as data:
            data.setdefault("rounds", {})["t1"] = 2
            data["tasks"]["t1"]["refused"] = 1
        self.hand_in()
        with self.driver.book() as data:
            counts = (data["rounds"]["t1"], data["tasks"]["t1"].get("refused"))
        self.assertEqual(counts, (2, 1))
        self.assertEqual(len(self.calls("resume")), 1)
        self.assertEqual(self.run_events("report-refused"), [])

    @pytest.mark.spec("A note leaves the ticket's state alone")
    def test_a_return_logs_the_ticket_and_note_id(self):
        self.send_note()
        self.hand_in()
        self.assertEqual(
            [(event["unit"], event["note_id"]) for event in self.run_events("note-returned")],
            [("t1", "note-one")],
        )

    @pytest.mark.spec("A saved note survives an interruption")
    def test_a_new_attempt_still_owes_the_previous_attempts_unread_note(self):
        self.send_note()
        with self.driver.book() as data:
            previous = data["tasks"]["t1"]
            successor = copy.deepcopy(previous)
            previous["status"] = "RELEASED"
            successor["packet"]["task_id"] = "t1r1"
            successor["assignment_id"] = "replacement-assignment"
            data["tasks"]["t1r1"] = successor
        self.task_id = "t1r1"
        self.progress("replacement-progress", "replacement-assignment")
        self.driver.read_progress([assignment("demo-t1", id="replacement-assignment")])
        self.hand_in()
        resumes = self.calls("resume")
        self.assertEqual(len(resumes), 1)
        self.assertIn("Reuse the retry helper", resumes[0]["args"]["task"])
        self.assertIsNone(self.driver.task("t1r1").get("gate"))

    @pytest.mark.spec("A hand-in goes back with an unread note")
    def test_a_blocked_hand_in_returns_every_note_including_unsent_guidance(self):
        self.send_note()
        self.save_note("Keep the existing interface", id="note-two")
        self.hand_in(status="BLOCKED", acceptance_met=False, blocker="needs credentials")
        resumes = self.calls("resume")
        self.assertEqual(len(resumes), 1)
        self.assertIn("Reuse the retry helper", resumes[0]["args"]["task"])
        self.assertIn("Keep the existing interface", resumes[0]["args"]["task"])
        self.assertEqual(self.run_events("report"), [])
        self.assertIsNone(self.driver.task("t1").get("request"))

    @pytest.mark.spec("A hand-in goes back with an unread note")
    def test_an_unread_note_resumes_the_sender_with_its_text(self):
        self.send_note()
        self.hand_in()
        resumes = self.calls("resume")
        self.assertEqual(len(resumes), 1)
        self.assertEqual(resumes[0]["args"]["name"], "demo-t1")
        self.assertIn("Reuse the retry helper", resumes[0]["args"]["task"])
        self.assertIn("hand in again", resumes[0]["args"]["task"])
        self.assertEqual(self.run_events("report"), [])
        self.assertIsNone(self.driver.task("t1").get("gate"))
