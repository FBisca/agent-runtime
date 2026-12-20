"""Lead notes at the command/ledger and driver/runtime boundaries."""

import json
import subprocess
import unittest
from unittest import mock

import pytest
from fixtures import RunFixture, assignment, load_script
from test_launch import FAKE_HC

pytestmark = pytest.mark.integration


class NoteTests(RunFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.alias_state(self.plan)
        self.ledger_file = self.state_dir / "demo.json"
        self.run_dir_of().mkdir(parents=True, exist_ok=True)
        self.seed()
        hc = self.home / "hc"
        hc.write_text(FAKE_HC, encoding="utf-8")
        hc.chmod(0o755)
        self.terminal()

    def env(self):
        return dict(super().env(), FAKE_HC_HOME=str(self.home))

    def seed(self, **fields):
        task = dict(
            status="ACTIVE",
            runtime_id="term-demo-t1",
            address="term-demo-t1",
            assignment_id="a-demo-t1",
            packet={"unit": "t1", "task_id": "demo-t1", "worker": "demo-t1"},
        )
        task.update(fields)
        self.ledger_file.write_text(
            json.dumps(
                {
                    "version": 1,
                    "kind": "agent-orchestrator/ledger",
                    "lead": "orchestrate:demo",
                    "tasks": {"demo-t1": task},
                }
            ),
            encoding="utf-8",
        )

    def terminal(self, state="live", status="working", address="term-demo-t1"):
        (self.home / "live.json").write_text(
            json.dumps(
                {
                    "terminals": [
                        {
                            "name": "demo-t1",
                            "address": address,
                            "state": state,
                            "status": status,
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

    def message(self):
        return self.cli(
            "message",
            str(self.plan),
            "T1",
            "Reuse the retry helper",
            "--state-dir",
            str(self.state_dir),
        )

    def dispatched_driver(self):
        from agent_orchestrator.driver import runtime

        spec = load_script()
        self.ledger_file.unlink()
        driver = spec.Driver(spec.build_parser().parse_args(self.driver_args()))
        with (
            mock.patch.dict("os.environ", self.env()),
            mock.patch.object(runtime, "runtime_process", self.runtime_process),
        ):
            driver.start()
            driver.dispatch(driver.last_plan, driver.last_plan["tickets"][0])
        return driver

    @pytest.mark.spec("The Lead sends a note to a ticket's worker")
    def test_a_note_is_saved_for_the_named_worker(self):
        self.dispatched_driver()
        result = self.message()
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer.get("ticket"), "T1")
        self.assertEqual(answer["worker"], "demo-t1")
        note = self.ledger()["notes"]["t1"][0]
        self.assertEqual(note["id"], answer["note_id"])
        self.assertEqual(note["text"], "Reuse the retry helper")
        self.assertIsNone(note["sent"])
        self.round(self.loop_driver())
        sent = self.calls("message")
        self.assertEqual([call["args"]["to"] for call in sent], ["demo-t1"])
        self.assertEqual(self.ledger()["notes"]["t1"][0]["sent"]["assignment_id"], "a-demo-t1")

    @pytest.mark.spec("The Lead sends a note to a ticket's worker")
    def test_a_replacement_after_an_empty_exit_accepts_a_note(self):
        from agent_orchestrator.driver import runtime

        driver = self.dispatched_driver()
        self.states({"demo-t1": "exited"})
        (self.home / "addresses.json").write_text(
            json.dumps({"demo-t1": "replacement-terminal"}), encoding="utf-8"
        )
        with (
            mock.patch.dict("os.environ", self.env()),
            mock.patch.object(runtime, "runtime_process", self.runtime_process),
        ):
            driver.check_ended([assignment("demo-t1", state="failed", runtime_state="exited")])
        self.terminal(address="replacement-terminal")
        self.assertEqual(self.ledger()["agents"]["demo-t1"]["address"], "replacement-terminal")
        result = self.message()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ledger()["tasks"]["t1"]["address"], "replacement-terminal")
        self.assertEqual(self.ledger()["tasks"]["t1"]["runtime_id"], "replacement-terminal")
        self.round(self.loop_driver())
        self.assertEqual(self.ledger()["notes"]["t1"][0]["sent"]["assignment_id"], "a-demo-t1-2")

    @pytest.mark.spec("The Lead sends a note to a ticket's worker")
    def test_parallel_tickets_deliver_only_to_the_selected_worker(self):
        data = self.ledger()
        data["tasks"]["demo-t2"] = {
            "status": "ACTIVE",
            "runtime_id": "term-demo-t2",
            "address": "term-demo-t2",
            "assignment_id": "a-demo-t2",
            "packet": {"unit": "t2", "task_id": "demo-t2", "worker": "demo-t2"},
        }
        self.ledger_file.write_text(json.dumps(data), encoding="utf-8")
        terminals = json.loads((self.home / "live.json").read_text(encoding="utf-8"))
        terminals["terminals"].append(
            {
                "name": "demo-t2",
                "address": "term-demo-t2",
                "state": "live",
                "status": "working",
            }
        )
        (self.home / "live.json").write_text(json.dumps(terminals), encoding="utf-8")
        result = self.message()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.round(self.loop_driver())
        inbox = json.loads((self.home / "inbox.json").read_text(encoding="utf-8"))
        self.assertEqual([note["to"] for note in inbox], ["demo-t1"])
        self.assertEqual(json.loads(result.stdout)["worker"], "demo-t1")
        self.assertEqual(list(self.ledger()["notes"]), ["t1"])

    @pytest.mark.spec("The Lead sends a note to a ticket's worker")
    def test_saving_and_sending_a_note_log_its_ticket_and_id(self):
        answer = json.loads(self.message().stdout)
        self.round(self.loop_driver())
        logged = self.run_events("note", "note-sent")
        self.assertEqual([e["kind"] for e in logged], ["note", "note-sent"])
        self.assertEqual(
            [(e["unit"], e["note_id"]) for e in logged], [("t1", answer["note_id"])] * 2
        )

    def refused(self, mention):
        before = self.ledger_file.read_bytes()
        result = self.message()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        refusal = json.loads(result.stderr)
        self.assertEqual(sorted(refusal), ["error", "reason", "way_out"])
        self.assertIn(mention, refusal["reason"])
        self.assertTrue(refusal["way_out"])
        self.assertEqual(self.ledger_file.read_bytes(), before)
        self.assertEqual(self.run_events("note"), [])
        return refusal

    @pytest.mark.spec("A note that cannot reach its worker is refused")
    def test_a_ticket_without_a_live_worker_refuses_without_saving(self):
        for case in ("stopped", "unbound", "unstarted", "released"):
            with self.subTest(case=case):
                self.seed()
                self.terminal(state="live" if case != "stopped" else "finished")
                data = self.ledger()
                if case == "unbound":
                    data["tasks"]["demo-t1"]["runtime_id"] = None
                elif case == "unstarted":
                    data["tasks"] = {}
                elif case == "released":
                    data["tasks"]["demo-t1"]["status"] = "RELEASED"
                self.ledger_file.write_text(json.dumps(data), encoding="utf-8")
                self.refused("no live worker")

    @pytest.mark.spec("A note that cannot reach its worker is refused")
    def test_a_reused_worker_name_is_not_the_bound_terminal(self):
        for status in ("working", "blocked"):
            with self.subTest(status=status):
                self.seed()
                self.terminal(address="another-leads-terminal", status=status)
                self.refused("no live worker")

    @pytest.mark.spec("A note that cannot reach its worker is refused")
    def test_an_unreadable_terminal_listing_is_an_error_not_an_absent_worker(self):
        for listing in ("not json", "[]", '{"terminals":{}}'):
            with self.subTest(listing=listing):
                (self.home / "live.json").write_text(listing, encoding="utf-8")
                before = self.ledger_file.read_bytes()
                result = self.message()
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("hc ls", json.loads(result.stderr)["error"])
                self.assertNotIn("no live worker", result.stderr)
                self.assertEqual(self.ledger_file.read_bytes(), before)
                self.assertEqual(self.run_events("note"), [])

    @pytest.mark.spec("A note that cannot reach its worker is refused")
    def test_an_open_permission_dialog_refuses_without_saving(self):
        for observed in (False, True):
            with self.subTest(driver_observed=observed):
                self.seed()
                self.terminal(status="blocked")
                if observed:
                    self.loop_driver().check_ended(
                        [assignment("demo-t1", state="blocked", runtime_state="blocked")]
                    )
                    request = self.ledger()["tasks"]["demo-t1"]["request"]
                    self.assertEqual(request["prompt"], "a-demo-t1")
                refusal = self.refused("dialog is open")
                self.assertIn("settle", refusal["way_out"])
                self.assertIn("demo-t1", refusal["reason"])

    @pytest.mark.spec("A note that cannot reach its worker is refused")
    def test_an_accepted_hand_in_refuses_and_names_its_step(self):
        for gate in (
            "reported",
            "converged",
            "reviewing",
            "reviewed",
            "ready-for-ci",
            "awaiting-merge",
            "cleanup",
        ):
            with self.subTest(gate=gate):
                self.seed(gate=gate, report={"status": "COMPLETE"})
                self.refused(gate)

    @pytest.mark.spec("A note that cannot reach its worker is refused")
    def test_an_accepted_blocked_hand_in_refuses_a_later_note(self):
        driver = self.dispatched_driver()
        report = {
            "contract": 3,
            "covers": {},
            "task_id": "t1",
            "status": "BLOCKED",
            "summary": "needs a decision",
            "acceptance_met": False,
            "files": [],
            "decisions": [],
            "interfaces": [],
            "checks": [],
            "head": self.base,
            "pr": None,
            "blocker": "needs the staging database",
        }
        driver.take_report("t1", json.dumps(report))
        self.assertEqual(self.run_events("report-refused"), [])
        self.assertEqual(len(self.run_events("report")), 1)
        task = self.ledger()["tasks"]["t1"]
        self.assertEqual(task["gate"], "requested")
        self.assertIsNone(task["request"]["from_gate"])
        self.refused("requested")

    @pytest.mark.spec("A note leaves the ticket's state alone")
    def test_a_note_reminds_the_lead_an_open_request_still_needs_decide(self):
        from agent_orchestrator import contracts

        path = self.run_dir_of() / "t1" / "request.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        request = contracts.make_request("t1", "demo-t1", "question", "Which helper?", [])
        path.write_text(json.dumps(request), encoding="utf-8")
        self.seed(gate="requested", request={"path": str(path), "from_gate": None})
        result = self.message()
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer.get("request"), str(path))
        self.assertIn("decide", answer["reminder"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), request)
        self.assertEqual(self.ledger()["tasks"]["demo-t1"]["gate"], "requested")

    @pytest.mark.spec("A saved note survives an interruption")
    def test_a_note_saved_without_a_driver_waits_for_the_next_launch(self):
        answer = json.loads(self.message().stdout)
        self.assertIs(answer.get("driver_running"), False)
        self.assertIn("next launch delivers", answer["delivery"])
        self.assertEqual(self.calls("message"), [])
        self.assertEqual(self.ledger()["notes"]["t1"][0]["id"], answer["note_id"])

    @pytest.mark.spec("A saved note survives an interruption")
    def test_a_restart_after_send_keeps_one_inbox_note_under_the_same_id(self):
        from agent_orchestrator.driver import notes

        self.assertEqual(self.message().returncode, 0)
        call = notes.runtime_call

        def interrupted(*args, **kwargs):
            call(*args, **kwargs)
            raise KeyboardInterrupt("driver stopped before recording the send")

        with (
            mock.patch.object(notes, "runtime_call", side_effect=interrupted),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.round(self.loop_driver())
        self.assertIsNone(self.ledger()["notes"]["t1"][0]["sent"])
        self.round(self.loop_driver())
        sent = self.calls("message")
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]["args"]["message_id"], sent[1]["args"]["message_id"])
        inbox = json.loads((self.home / "inbox.json").read_text(encoding="utf-8"))
        self.assertEqual(len(inbox), 1)
        self.assertEqual(inbox[0]["message_id"], self.ledger()["notes"]["t1"][0]["id"])

    @pytest.mark.spec("A saved note survives an interruption")
    def test_a_refused_send_stays_pending_and_retries_with_the_same_id(self):
        self.assertEqual(self.message().returncode, 0)
        refusal = self.home / "refuse_message.json"
        refusal.write_text("true", encoding="utf-8")
        self.round(self.loop_driver())
        self.assertIsNone(self.ledger()["notes"]["t1"][0]["sent"])
        self.assertEqual(self.run_events("note-sent"), [])
        self.assertEqual(len(self.run_events("note-send-failed")), 1)
        refusal.write_text("false", encoding="utf-8")
        self.round(self.loop_driver())
        sent = self.calls("message")
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]["args"]["message_id"], sent[1]["args"]["message_id"])
        self.assertEqual(self.ledger()["notes"]["t1"][0]["sent"]["assignment_id"], "a-demo-t1")

    @pytest.mark.spec("The Lead alone sends notes")
    def test_a_spawned_worker_cannot_send_notes(self):
        from agent_orchestrator import runtime_client

        worker = subprocess.CompletedProcess(
            [], 0, json.dumps({"role": "worker", "parent": "driver"}), ""
        )
        with mock.patch.object(runtime_client, "runtime_process", return_value=worker):
            refusal = self.refused("notes belong to the Lead")
        self.assertIn("Lead", refusal["way_out"])

    def loop_driver(self):
        spec = load_script()
        driver = spec.Driver(spec.build_parser().parse_args(self.driver_args()))
        driver.ledger_path, driver.run_dir, driver.lead = (
            self.ledger_file,
            self.run_dir_of(),
            "orchestrate:demo",
        )
        for name in ("read_plan", "adopt_reroute", "refresh_attention", "idle_ticks"):
            setattr(driver, name, mock.Mock())
        driver.advance = mock.Mock(return_value=0)
        driver.current_plan = mock.Mock(return_value=({}, False))
        driver.park_due = mock.Mock(return_value=False)
        driver.receive = mock.Mock()
        driver.reconciled = True
        driver.parked_assignments = mock.Mock(return_value=set())
        driver.nudged = False
        driver.idle = mock.Mock()
        return driver

    def round(self, driver):
        from agent_orchestrator.driver import engine, runtime

        with (
            mock.patch.dict("os.environ", self.env()),
            mock.patch.object(runtime, "runtime_process", self.runtime_process),
            mock.patch.object(engine, "report_facts", return_value=0),
        ):
            return driver._loop_round()

    @pytest.mark.spec("The Lead sends a note to a ticket's worker")
    def test_round_and_wait_deliver_pending_notes_as_the_driver_lead(self):
        from agent_orchestrator.driver import runtime

        for point in ("round", "wait"):
            with self.subTest(point=point):
                self.seed()
                self.assertEqual(self.message().returncode, 0)
                driver = self.loop_driver()

                def delivery_precedes_gate(*_args):
                    self.assertIsNotNone(self.ledger()["notes"]["t1"][0]["sent"])
                    return 0

                driver.advance.side_effect = delivery_precedes_gate
                driver.receive.side_effect = delivery_precedes_gate
                before = len(self.calls("message"))
                if point == "round":
                    self.round(driver)
                else:
                    with (
                        mock.patch.dict("os.environ", self.env()),
                        mock.patch.object(runtime, "runtime_process", self.runtime_process),
                    ):
                        driver._loop_settle(0, 0)
                sent = self.calls("message")[before:]
                self.assertEqual(len(sent), 1)
                self.assertEqual(sent[0]["lead"], "orchestrate:demo")
                self.assertEqual(sent[0]["args"]["to"], "demo-t1")
                self.assertEqual(sent[0]["args"]["text"], "Reuse the retry helper")
                note = self.ledger()["notes"]["t1"][0]
                self.assertEqual(sent[0]["args"]["message_id"], note["id"])
                self.assertEqual(note["sent"]["assignment_id"], "a-demo-t1")
                self.round(driver)
                self.assertEqual(len(self.calls("message")), before + 1)
