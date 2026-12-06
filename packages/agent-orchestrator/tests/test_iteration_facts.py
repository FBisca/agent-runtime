"""The facts a unit's iteration states: its review rounds and its Lead requests, and the metrics that count every
fact against the Lead's action."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_orchestrator import events
from agent_orchestrator.driver import Driver, facts

pytestmark = pytest.mark.unit

if (
    TYPE_CHECKING
):  # the fixture is mixed into a `unittest.TestCase`; the base is for the type checker only
    _Case = unittest.TestCase
else:
    _Case = object

BASE = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def at(minutes):
    return (BASE + timedelta(minutes=minutes)).isoformat()


def state(minutes, gate, unit="t1"):
    """One `state` event: the gate the event left the unit in, as [the gate before, the gate after]."""
    return {
        "at": at(minutes),
        "kind": "state",
        "unit": unit,
        "task": unit,
        "gate": [None, gate],
        "status": [None, "ACTIVE"],
    }


def enter_review(minutes, unit="t1"):
    """A unit's change went to its reviewer: the round that starts here is one review of that change."""
    return {
        "at": at(minutes),
        "kind": "state",
        "unit": unit,
        "task": unit,
        "gate": ["converged", "reviewing"],
        "status": [None, "ACTIVE"],
    }


def verdict(minutes, claim=None, unit="t1"):
    """One `review` event: the findings a reviewer's accepted verdict raised, in the shape it wrote them."""
    raised = [{"file": "a.py", "line": 12, "quote": "x", "claim": claim}] if claim else []
    return {
        "at": at(minutes),
        "kind": "review",
        "unit": unit,
        "task": unit,
        "verdict": "block" if claim else "pass",
        "findings": raised,
    }


def refused_verdict(minutes, unit="t1"):
    """One `review-refused` event: a hand-in the driver sent back, so no round of that reviewer's is over."""
    return {"at": at(minutes), "kind": "review-refused", "unit": unit, "task": unit, "reason": "no"}


def request(minutes, cause, unit="t1"):
    """One `escalation` event: a request the unit opened for the Lead, of the kind its cause names."""
    return {
        "at": at(minutes),
        "kind": "escalation",
        "unit": unit,
        "task": unit,
        "cause": cause,
        "reason": "the unit needs the Lead",
    }


class RecordingDrive:
    """A drive that only states facts: the wake it writes is recorded, and the log it reads is the run's."""

    def __init__(self, run_dir):
        self.run_dir = run_dir
        self.ledger_path = run_dir / "ledger.json"
        self.wakes = []

    def wake(self, kind, unit, text, key=None, measure=None, level=None):
        self.wakes.append({"kind": kind, "unit": unit, "text": text, "key": key})
        self.wakes[-1].update(measure=measure, level=level)
        return True


class FactRound(_Case):
    """One open unit's run: the log the facts are read from, and the wakes one round of the drive states over it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name)
        self.unit("t1", "ACTIVE")

    def unit(self, unit, status):
        """The ledger a drive reads: one task per unit, open unless its status says it finished."""
        path = self.run_dir / "ledger.json"
        data: dict = (
            json.loads(path.read_text(encoding="utf-8"))
            if path.exists()
            else {"version": 1, "kind": "agent-orchestrator/ledger", "tasks": {}}
        )
        data["tasks"][unit] = {"packet": {"unit": unit}, "status": status}
        path.write_text(json.dumps(data), encoding="utf-8")

    def stated(self, rows, minutes):
        """The wakes one round of a drive writes over `rows`, `minutes` after the last event."""
        (self.run_dir / "events.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
        drive = RecordingDrive(self.run_dir)
        facts.report_facts(drive, BASE + timedelta(minutes=minutes))
        return drive.wakes

    def measures(self, rows, minutes, measure):
        """The wakes of one measure, which is how a fact names what it states."""
        return [w for w in self.stated(rows, minutes) if w["measure"] == measure]


@pytest.mark.spec("Review rounds are reported to the Lead")
class ReviewRoundFactTests(FactRound, unittest.TestCase):
    def test_a_third_or_later_review_round_states_its_number_its_machine_time_and_the_findings(
        self,
    ):
        """S7: one fact per round from the third on, naming the round, the time behind it and the last verdict."""
        rows = [
            state(0, "working"),
            enter_review(10),
            verdict(20, "a.py raises instead of returning"),
            enter_review(30),
            verdict(40, "b.py loses the retry"),
            enter_review(50),
            verdict(60, "c.py drops the lock"),
            enter_review(70),
        ]
        rounds = self.measures(rows, 70, "review_round")
        self.assertEqual(
            [(w["key"], w["level"], w["text"]) for w in rounds],
            [
                (
                    "t1:review_round:3",
                    3,
                    "t1 · review round 3 · machine 70 min · last verdict: a.py:12 b.py loses the retry",
                ),
                (
                    "t1:review_round:4",
                    4,
                    "t1 · review round 4 · machine 70 min · "
                    "last verdict: a.py:12 c.py drops the lock",
                ),
            ],
        )

    def test_a_round_counts_the_verdicts_accepted_and_not_the_hand_ins_refused(self):
        """S7: a refused verdict ends no round, so the third round is the third review the unit was given."""
        rows = [
            state(0, "working"),
            enter_review(10),
            refused_verdict(15),
            verdict(20),
            enter_review(30),
            verdict(40),
            enter_review(50),
        ]
        rounds = self.measures(rows, 50, "review_round")
        self.assertEqual([(w["key"], w["level"]) for w in rounds], [("t1:review_round:3", 3)])

    def test_an_early_review_round_states_nothing_and_the_third_states_one(self):
        """S8: round 1 and round 2 send no review-round fact, and the round after them sends its own."""
        rows = [
            state(0, "working"),
            enter_review(10),
            verdict(20, "a.py raises instead of returning"),
            enter_review(30),
            verdict(40),
        ]
        self.assertEqual(self.measures(rows, 40, "review_round"), [])
        third = self.measures(rows + [enter_review(50)], 50, "review_round")
        self.assertEqual([w["key"] for w in third], ["t1:review_round:3"])


@pytest.mark.spec("Repeated requests on a unit are reported to the Lead")
class RequestFactTests(FactRound, unittest.TestCase):
    def test_a_third_or_later_lead_request_states_the_count_the_kinds_in_order_and_the_time(self):
        """S22: one fact per request from the third on, naming how many opened, of what, and the time behind them."""
        rows = [
            state(0, "working"),
            request(5, "blocked"),
            state(10, "converged"),
            request(15, "review"),
            state(20, "working"),
            request(25, "report"),
            state(31, "working"),
            request(35, "ci"),
            state(41, "reviewing"),
        ]
        counted = self.measures(rows, 41, "requests")
        self.assertEqual(
            [(w["key"], w["level"], w["text"]) for w in counted],
            [
                (
                    "t1:requests:3",
                    3,
                    "t1 · requests 3 · machine 41 min · blocked, review, report",
                ),
                (
                    "t1:requests:4",
                    4,
                    "t1 · requests 4 · machine 41 min · blocked, review, report, ci",
                ),
            ],
        )

    def test_the_first_two_lead_requests_state_nothing_and_the_third_states_one(self):
        """S23: a unit's first and second request send no request-count fact, and the third sends its own."""
        rows = [
            state(0, "working"),
            request(5, "blocked"),
            state(10, "converged"),
            request(15, "review"),
        ]
        self.assertEqual(self.measures(rows, 20, "requests"), [])
        third = self.measures(rows + [request(25, "report")], 30, "requests")
        self.assertEqual([w["key"] for w in third], ["t1:requests:3"])

    def test_the_requests_a_fact_counts_are_the_units_own_over_all_its_attempts(self):
        """S22: another unit's requests are its own, and a unit's attempts share the one count."""
        self.unit("t2", "ACTIVE")
        rows = [
            state(0, "working"),
            request(5, "blocked"),
            request(6, "review", unit="t2"),
            request(7, "report", unit="t2"),
            request(8, "ci", unit="t2"),
            state(10, "converged"),
            request(15, "review"),
        ]
        counted = self.measures(rows, 20, "requests")
        self.assertEqual([(w["unit"], w["key"]) for w in counted], [("t2", "t2:requests:3")])


@pytest.mark.spec("Facts are measured against the Lead's actions")
class WrittenFactMetricsTests(FactRound, unittest.TestCase):
    """The seam the metrics really read: a drive's own wake and its own log, rolled up as `metrics.json` is made."""

    def test_the_metrics_count_a_fact_from_the_events_the_drive_itself_writes(self):
        """S24: the measure and level a fact's wake is logged with are what `metrics.json` counts it under."""
        drive = Driver.__new__(Driver)
        drive.run_dir = self.run_dir
        drive.wake("fact", "t1", "t1 · time 30 min", key="t1:time:30", measure="time", level=30)
        drive.log("decision", unit="t1", action="skip", reason="carry on")
        metrics = events.rollup(events.read(self.run_dir / "events.jsonl"), "demo")
        self.assertEqual(metrics["facts"], {"time": {"30": {"sent": 1, "acted": 1}}})


@pytest.mark.spec("Facts are measured against the Lead's actions")
class FactMetricsTests(unittest.TestCase):
    """The rollup is a pure function of the log: no fixture builds a repository for the metrics."""

    def fact(self, unit, measure, level):
        return {
            "at": at(0),
            "kind": "wake",
            "wake": "fact",
            "unit": unit,
            "measure": measure,
            "level": level,
            "text": "%s · %s %s" % (unit, measure, level),
        }

    def decision(self, unit):
        return {"at": at(0), "kind": "decision", "unit": unit, "action": "skip", "reason": "r"}

    def test_a_decision_between_a_fact_and_the_units_next_fact_counts_it_acted_on(self):
        """S24: the Lead decided that unit's request while the fact was the last one it was told."""
        rows = [self.fact("t1", "time", 30), self.decision("t1")]
        self.assertEqual(
            events.rollup(rows, "demo")["facts"], {"time": {"30": {"sent": 1, "acted": 1}}}
        )

    def test_a_fact_the_lead_left_alone_is_sent_and_not_acted_on(self):
        """S25: the unit's next fact, another unit's decision, or the run's end leaves a fact unacted."""
        rows = [
            self.fact("t1", "time", 30),
            self.fact("t1", "time", 45),
            self.decision("t2"),
            self.fact("t2", "context", 50),
            self.decision("t1"),
        ]
        self.assertEqual(
            events.rollup(rows, "demo")["facts"],
            {
                "time": {"30": {"sent": 1, "acted": 0}, "45": {"sent": 1, "acted": 1}},
                "context": {"50": {"sent": 1, "acted": 0}},
            },
        )
