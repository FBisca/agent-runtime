"""The workbench as a control panel: each ticket names the agents the driver started for it, each active plan says
who works on it and which PRs wait for a merge, and a dead driver's stale items leave Needs me."""

import json
import os
from datetime import datetime, timedelta, timezone

import pytest
from fixtures import load_script
from test_workbench import WorkbenchFixture, graph

pytestmark = pytest.mark.integration

PR = "https://example.invalid/pull/%d"


def dead_pid():
    for pid in range(99999, 1000, -1):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return pid
        except PermissionError:
            continue
    raise AssertionError("no free pid found")


class PanelFixture(WorkbenchFixture):
    def setUp(self):
        super().setUp()
        self.t0 = datetime.now(timezone.utc) - timedelta(days=2)

    def at(self, minutes, t0=None):
        return ((t0 or self.t0) + timedelta(minutes=minutes)).isoformat()

    def state(
        self, minutes, unit, task=None, gate=(None, None), status=("ACTIVE", "ACTIVE"), t0=None
    ):
        return {
            "at": self.at(minutes, t0),
            "kind": "state",
            "unit": unit,
            "task": task or unit,
            "gate": list(gate),
            "status": list(status),
        }

    def approved(self, slug, *edges):
        data = graph(*(edges or ([],)))
        data["slug"] = slug
        return self.write_plan(data)

    def ledger(self, slug, statuses, plan_state, tasks=None, agents=None):  # ty: ignore[invalid-method-override]
        key = load_script().repo_key(self.repo)
        path = self.state_dir / key / (slug + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "version": 1,
            "tasks": tasks or {},
            "ticket_status": statuses,
            "plan": {"state": plan_state, "history": [{"state": plan_state, "at": "t"}]},
        }
        if agents is not None:
            data["agents"] = agents
        path.write_text(json.dumps(data), encoding="utf-8")

    def events(self, slug, rows):
        run = self.state_dir / load_script().repo_key(self.repo) / slug
        run.mkdir(parents=True, exist_ok=True)
        with open(run / "events.jsonl", "w", encoding="utf-8") as stream:
            for row in rows:
                stream.write(json.dumps(row) + "\n")

    def listing(self):
        code, out, err = self.workbench("plans")
        self.assertEqual(code, 0, out + err)
        return json.loads(out)

    def by_slug(self, shown):
        return {entry["slug"]: entry for entry in shown["plans"]}


AGENTS = {
    "bench-t1": {"role": "worker", "unit": "t1", "address": "t9a"},
    "bench-t1-review": {"role": "reviewer", "unit": "t1", "address": "t9b"},
    "bench-t2": {"role": "worker", "unit": "t2"},
    "bench-archive": {"role": "worker", "unit": "archive", "address": "t9z"},
    "bench-gaps": {"role": "worker", "unit": "gaps", "address": "t9y"},
}


class BaselineTests(PanelFixture):
    def test_baseline_an_approved_plan_is_listed_and_viewed(self):
        path = self.approved("bench")
        self.assertEqual(list(self.by_slug(self.listing())), ["bench"])
        self.assertEqual([t["id"] for t in self.view(path)["tickets"]], ["T1"])


class AgentTests(PanelFixture):
    def test_S1_each_ticket_names_the_worker_and_reviewer_the_driver_started_for_it(self):
        path = self.approved("bench", [], [])
        self.ledger("bench", {"T1": "IN PROGRESS", "T2": "IN PROGRESS"}, "RUNNING", agents=AGENTS)
        tickets = {t["id"]: t for t in self.view(path)["tickets"]}
        self.assertEqual(
            sorted(tickets["T1"]["agents"], key=lambda a: a["name"]),
            [
                {"name": "bench-t1", "role": "worker", "address": "t9a"},
                {"name": "bench-t1-review", "role": "reviewer", "address": "t9b"},
            ],
        )
        self.assertEqual(
            tickets["T2"]["agents"], [{"name": "bench-t2", "role": "worker", "address": None}]
        )

    def test_S1_agents_join_tickets_by_their_ledger_unit_not_by_name(self):
        path = self.approved("bench", *([[]] * 10))
        agents = {
            "renamed-worker": {"role": "worker", "unit": "t10", "address": "t8a"},
            "bench-t1-review": {"role": "reviewer", "unit": "t10", "address": "t8b"},
        }
        self.ledger("bench", {}, "RUNNING", agents=agents)
        tickets = {t["id"]: t for t in self.view(path)["tickets"]}
        self.assertEqual(tickets["T1"]["agents"], [])
        self.assertEqual(
            sorted((a["name"], a["role"]) for a in tickets["T10"]["agents"]),
            [("bench-t1-review", "reviewer"), ("renamed-worker", "worker")],
        )

    def test_S1_a_ticket_no_agent_was_started_for_has_none(self):
        path = self.approved("bench")
        self.ledger("bench", {"T1": "TO-DO"}, "RUNNING")
        self.assertEqual(self.view(path)["tickets"][0]["agents"], [])

    def test_S2_an_active_plan_lists_its_ticket_agents_and_the_prs_awaiting_merge(self):
        self.approved("bench", [], [], [])
        tasks = {
            "t2": {
                "packet": {"task_id": "t2", "unit": "t2"},
                "status": "ACTIVE",
                "gate": "awaiting-merge",
                "pr": PR % 7,
            },
            "t3": {
                "packet": {"task_id": "t3", "unit": "t3"},
                "status": "ACTIVE",
                "gate": "ready-for-ci",
                "pr": PR % 8,
            },
        }
        self.ledger(
            "bench",
            {"T1": "IN PROGRESS", "T2": "IN PROGRESS", "T3": "IN PROGRESS"},
            "RUNNING",
            tasks=tasks,
            agents=AGENTS,
        )
        entry = self.by_slug(self.listing())["bench"]
        self.assertEqual(
            sorted(entry["agents"], key=lambda a: a["name"]),
            [
                {"name": "bench-t1", "role": "worker", "ticket": "T1", "address": "t9a"},
                {"name": "bench-t1-review", "role": "reviewer", "ticket": "T1", "address": "t9b"},
                {"name": "bench-t2", "role": "worker", "ticket": "T2", "address": None},
            ],
        )
        self.assertEqual(entry["awaiting_merge"], [{"ticket": "T2", "pr": PR % 7}])

    def test_S2_an_older_plan_lists_no_agents_and_nothing_awaiting_merge(self):
        self.approved("done")
        self.ledger("done", {"T1": "COMPLETE"}, "ARCHIVED", agents=AGENTS)
        entry = self.by_slug(self.listing())["done"]
        self.assertEqual((entry["agents"], entry["awaiting_merge"]), ([], []))


class NeedsMeTests(PanelFixture):
    def escalated(self, slug, pid):
        self.approved(slug, [], [])
        asked = {
            "packet": {"unit": "t2"},
            "gate": "requested",
            "event": {"at": self.at(2), "kind": "gate", "reason": "x"},
            "request": {"path": str(self.root / "request.json"), "kind": "gate"},
        }
        statuses = {"T1": "needs you: sign off", "T2": "IN PROGRESS"}
        self.ledger(slug, statuses, "RUNNING", tasks={"t2": asked})
        self.events(
            slug,
            [
                {"at": self.at(0), "kind": "start", "pid": pid},
                self.state(1, "t2"),
                {"at": self.at(3), "kind": "error", "unit": "t2", "task": "t2", "error": "boom"},
            ],
        )

    def mine(self, slug):
        return {
            (i.get("ticket"), i["kind"]) for i in self.listing()["needs_me"] if i["plan"] == slug
        }

    def test_S3_a_dead_driver_drops_its_lead_and_error_items_and_keeps_the_rest(self):
        self.escalated("crashed", dead_pid())
        self.assertEqual(self.mine("crashed"), {(None, "driver_gone"), ("T1", "needs_you")})

    def test_S3_a_live_driver_keeps_its_lead_and_error_items(self):
        self.escalated("live", os.getpid())
        kinds = self.mine("live")
        self.assertIn(("T2", "lead_pending"), kinds)
        self.assertIn((None, "error"), kinds)
        self.assertIn(("T1", "needs_you"), kinds)
