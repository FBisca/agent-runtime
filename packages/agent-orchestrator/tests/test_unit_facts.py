"""The facts a run states about a unit: its machine time per level, and its agents' context and compaction."""

import unittest
from datetime import datetime, timedelta, timezone

import pytest
from agent_orchestrator.driver import facts

pytestmark = pytest.mark.unit

BASE = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def at(minutes):
    return (BASE + timedelta(minutes=minutes)).isoformat()


def state(minutes, gate=None, unit="t1", task=None):
    """One `state` event: the gate the event left the unit in, as [the gate before, the gate after]."""
    return {
        "at": at(minutes),
        "kind": "state",
        "unit": unit,
        "task": task or unit,
        "gate": [None, gate],
        "status": [None, "ACTIVE"],
    }


def sample(used, window=200000, **over):
    """A context sample the driver reads: what the runtime reports of an agent's window."""
    return dict(
        {
            "kind": "current_context",
            "source": "test",
            "model": "opus",
            "context_tokens": used,
            "effective_window": window,
            "observed_at": datetime.now(timezone.utc).isoformat(),
        },
        **over,
    )


def usage(minutes, assignment, used, unit="t1", **over):
    """One `usage` event: the runtime's sample of one assignment, as the driver keeps it."""
    return {
        "at": at(minutes),
        "kind": "usage",
        "unit": unit,
        "assignment_id": assignment,
        "usage": sample(used, **over),
    }


@pytest.mark.spec("A slow unit is reported to the Lead")
class MachineTimeTests(unittest.TestCase):
    def test_machine_time_sums_the_time_of_every_attempt_a_unit_made(self):
        """S1: an attempt hands its gate on to the next, so the unit's attempts share one timeline."""
        rows = [
            state(0),
            state(10, gate="reviewing", task="t1"),
            state(12, gate=None, task="t1r1"),
            state(20, gate="reviewing", task="t1r1"),
        ]
        self.assertEqual(facts.machine_minutes(rows, "t1", BASE + timedelta(minutes=31)), 31.0)

    def test_time_waiting_for_a_merge_a_request_a_block_or_a_decision_is_not_machine_time(self):
        """S2: the time a unit spends waiting on a person or a merge is not added to its machine time."""
        for gate in ("awaiting-merge", "requested", "blocked", "decided"):
            with self.subTest(gate=gate):
                rows = [state(0, gate=gate), state(20, gate="reviewing")]
                self.assertEqual(
                    facts.machine_minutes(rows, "t1", BASE + timedelta(minutes=31)), 11.0
                )

    def test_a_unit_crosses_30_45_60_90_and_then_every_30_minutes(self):
        """S1: the levels a machine time crosses, each reported once."""
        for crossed, levels in (
            (0, ()),
            (29.9, ()),
            (30, (30,)),
            (44, (30,)),
            (45, (30, 45)),
            (60, (30, 45, 60)),
            (89, (30, 45, 60)),
            (90, (30, 45, 60, 90)),
            (119, (30, 45, 60, 90)),
            (120, (30, 45, 60, 90, 120)),
            (150, (30, 45, 60, 90, 120, 150)),
        ):
            with self.subTest(minutes=crossed):
                self.assertEqual(facts.machine_levels(crossed), levels)

    def test_a_time_fact_names_the_unit_its_machine_time_its_review_rounds_and_its_agents_context(
        self,
    ):
        """S1: one line, and never a question."""
        self.assertEqual(
            facts.time_text("t4", 45, 46.4, 2, "demo-t4 61%"),
            "t4 · time 45 min · machine 46 min · review round 2 · context demo-t4 61%",
        )

    def test_the_review_rounds_of_a_fact_are_the_verdicts_the_unit_went_through(self):
        """S1: the rounds of this unit's work, not of another's."""
        rows = [
            {"at": at(0), "kind": "review", "unit": "t1"},
            {"at": at(1), "kind": "review", "unit": "t2"},
            {"at": at(2), "kind": "review", "unit": "t1"},
            {"at": at(3), "kind": "state", "unit": "t1", "gate": [None, "reviewing"]},
        ]
        self.assertEqual(facts.review_rounds(rows, "t1"), 2)

    def test_the_context_a_time_fact_carries_is_each_of_the_units_agents(self):
        """S1: its own agents' context, from the samples the run holds; unknown when it holds none."""
        data = {
            "agents": {
                "demo-t1": {"unit": "t1", "assignment_id": "a1"},
                "demo-t1-review": {"unit": "t1", "assignment_id": "a2"},
                "demo-t2": {"unit": "t2", "assignment_id": "a3"},
                "demo-t1-spare": {"unit": "t1", "assignment_id": "a4"},
            },
            "usage": {
                "a1": sample(100000),
                "a2": {"context": sample(150000)},
                "a3": sample(190000),
            },
        }
        self.assertEqual(facts.agents_context(data, "t1"), "demo-t1 50%, demo-t1-review 75%")
        self.assertEqual(facts.agents_context({"agents": {}}, "t1"), "unknown")


@pytest.mark.spec("An agent's context is reported to the Lead")
class ContextFactTests(unittest.TestCase):
    def test_a_sample_crosses_50_75_or_100_percent_of_the_window(self):
        """S4: the three levels of an effective window."""
        for used, levels in (
            (0, ()),
            (99999, ()),
            (100000, (50,)),
            (149999, (50,)),
            (150000, (50, 75)),
            (199999, (50, 75)),
            (200000, (50, 75, 100)),
        ):
            with self.subTest(used=used):
                self.assertEqual(facts.context_levels(used, 200000), levels)

    def test_a_context_fact_names_the_agent_its_unit_the_percentage_and_the_tokens(self):
        """S4: one line naming the agent and what it holds, and never a question."""
        self.assertEqual(
            facts.context_text("t1", 50, "demo-t1", 100000, 200000),
            "t1 · context 50% · demo-t1 · 100000 of 200000 tokens",
        )

    def test_a_sample_smaller_than_the_previous_one_is_a_compaction_from_how_many_to_how_many(self):
        """S5: the sample after a compaction holds fewer tokens than the one before it."""
        rows = [usage(0, "a1", 200000), usage(10, "a1", 20000)]
        self.assertEqual(
            facts.context_samples(rows, "t1", {"a1": "demo-t1"}),
            [
                ("demo-t1", 200000, 200000, None, at(0)),
                ("demo-t1", 20000, 200000, 200000, at(10)),
            ],
        )
        self.assertEqual(
            facts.compaction_text("t1", "demo-t1", 200000, 20000),
            "t1 · compact · demo-t1 · 200000 -> 20000 tokens",
        )

    def test_a_missing_stale_or_malformed_sample_states_nothing(self):
        """S6: no context fact is sent from a sample the driver cannot trust, and a trusted one is still read."""
        stale = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        rows = [
            {"at": at(0), "kind": "usage", "unit": "t1", "assignment_id": "a1"},
            {"at": at(1), "kind": "usage", "unit": "t1", "assignment_id": "a1", "usage": None},
            usage(2, "a1", 100000, observed_at=stale),
            usage(3, "a1", 100000, effective_window=0),
            usage(4, "a1", 300000),
            usage(5, "a1", 100000, kind="cumulative_usage"),
            usage(6, "a1", None),
            usage(7, "a1", 100000, source=""),
            usage(8, "a1", 125000),
        ]
        self.assertEqual(
            facts.context_samples(rows, "t1", {"a1": "demo-t1"}),
            [("demo-t1", 125000, 200000, None, at(8))],
        )
