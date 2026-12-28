"""The state dir holds only plans that are not yet archived: a driver start and `plan approve` sweep the rest."""

import fcntl
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from agent_orchestrator import events
from agent_orchestrator import ledger as ledgers
from agent_orchestrator.driver import prune
from fixtures import RunFixture, assignment, wait_result

pytestmark = [pytest.mark.integration, pytest.mark.spec("Archived plans leave no state")]


def plant(state, key, slug, plan_state="ARCHIVED", digests=(), days=30):
    """One plan's state as a driver leaves it: ledger, lock, run dir and the snapshots its digests name."""
    ledger = state / key / (slug + ".json")
    run_dir = state / key / slug
    run_dir.mkdir(parents=True)
    data = ledgers.new()
    at = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    data["plan"] = {"state": plan_state, "history": [{"state": plan_state, "at": at}]}
    if digests:
        data["approval"] = {"base": "b", "digest": digests[-1]}
    ledger.write_text(json.dumps(data), encoding="utf-8")
    ledger.with_name(ledger.name + ".lock").write_text("")
    events.append(run_dir / "events.jsonl", "start", pid=2**22 + 7)
    for earlier, later in zip(digests, digests[1:]):
        events.append(run_dir / "events.jsonl", "amended", prev_digest=earlier, digest=later)
    for digest in digests:
        (state / "approvals" / digest).mkdir(parents=True)
        (state / "approvals" / digest / "plan.yaml").write_text("x")
    return ledger, run_dir


def plant_ci(parent, sha, days):
    """One finished local CI run, last written `days` ago."""
    directory = parent / ("local-ci-" + sha)
    directory.mkdir(parents=True)
    at = (datetime.now(timezone.utc) - timedelta(days=days)).timestamp()
    for name in ("ci.log", "exit"):
        (directory / name).write_text("0\n", encoding="utf-8")
        os.utime(directory / name, (at, at))
    os.utime(directory, (at, at))
    return directory


class SweepTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp())

    def test_an_archived_plan_loses_ledger_lock_run_dir_and_its_snapshots(self):
        ledger, run_dir = plant(self.state, "r-1", "old", digests=("d1", "d2"))
        prune.sweep(self.state)
        left = [p for p in self.state.rglob("*") if p.is_file()]
        self.assertEqual(left, [])  # nothing of it is left, snapshots included
        self.assertFalse(ledger.exists() or run_dir.exists())

    def test_an_archived_plan_younger_than_30_days_is_kept(self):
        ledger, run_dir = plant(self.state, "r-1", "recent", digests=("d1",), days=29)
        prune.sweep(self.state)
        self.assertTrue(ledger.is_file() and run_dir.is_dir())
        self.assertTrue((self.state / "approvals" / "d1" / "plan.yaml").is_file())

    def test_an_archived_plan_30_days_old_is_swept(self):
        ledger, run_dir = plant(self.state, "r-1", "aged", digests=("d1",), days=30)
        prune.sweep(self.state)
        self.assertFalse(ledger.exists() or run_dir.exists())

    def test_a_plan_not_archived_keeps_everything(self):
        ledger, run_dir = plant(self.state, "r-1", "live", plan_state="RUNNING", digests=("d1",))
        prune.sweep(self.state)
        self.assertTrue(ledger.is_file() and run_dir.is_dir())
        self.assertTrue((self.state / "approvals" / "d1" / "plan.yaml").is_file())

    def test_a_snapshot_no_ledger_names_stays(self):
        plant(self.state, "r-1", "old", digests=("d1",))
        (self.state / "approvals" / "approved-not-started").mkdir()
        prune.sweep(self.state)
        self.assertTrue((self.state / "approvals" / "approved-not-started").is_dir())

    def test_a_ledger_whose_lock_is_held_is_skipped(self):
        ledger, run_dir = plant(self.state, "r-1", "busy", digests=("d1",))
        with open(ledger.with_name(ledger.name + ".lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            prune.sweep(self.state)
        self.assertTrue(ledger.is_file() and run_dir.is_dir())

    def test_a_ledger_whose_driver_pid_is_alive_is_skipped(self):
        ledger, run_dir = plant(self.state, "r-1", "busy", digests=("d1",))
        events.append(run_dir / "events.jsonl", "start", pid=os.getpid())
        prune.sweep(self.state)
        self.assertTrue(ledger.is_file() and run_dir.is_dir())

    def test_ci_runs_30_days_old_go_and_the_rest_of_the_plan_stays(self):
        for plan_state in ("RUNNING", "ACCEPTED", "ARCHIVED"):
            with self.subTest(plan_state):
                ledger, run_dir = plant(self.state, "r-1", plan_state, plan_state, days=1)
                old = [plant_ci(run_dir, "base-a", 31), plant_ci(run_dir / "t1", "b", 31)]
                recent = plant_ci(run_dir / "t1", "c", 29)
                (run_dir / "t1" / "task.md").write_text("x")
                prune.sweep(self.state)
                self.assertFalse(any(directory.exists() for directory in old))
                self.assertTrue((recent / "ci.log").is_file())
                self.assertTrue(ledger.is_file() and (run_dir / "t1" / "task.md").is_file())

    def test_an_old_ci_run_that_was_written_to_again_is_kept(self):
        _, run_dir = plant(self.state, "r-1", "live", plan_state="RUNNING")
        directory = plant_ci(run_dir / "t1", "a", 31)
        (directory / "ci.log").write_text("again")
        prune.sweep(self.state)
        self.assertTrue(directory.is_dir())

    def test_an_old_ci_run_that_still_has_its_worktree_is_kept(self):
        _, run_dir = plant(self.state, "r-1", "live", plan_state="RUNNING")
        directory = plant_ci(run_dir / "t1", "a", 31)
        (directory / "tree").mkdir()
        at = (datetime.now(timezone.utc) - timedelta(days=31)).timestamp()
        os.utime(directory / "tree", (at, at))
        os.utime(directory, (at, at))
        prune.sweep(self.state)
        self.assertTrue(directory.is_dir())

    def test_old_ci_runs_of_a_live_driver_are_kept(self):
        _, run_dir = plant(self.state, "r-1", "live", plan_state="RUNNING")
        directory = plant_ci(run_dir / "t1", "a", 31)
        events.append(run_dir / "events.jsonl", "start", pid=os.getpid())
        prune.sweep(self.state)
        self.assertTrue(directory.is_dir())


class SweepTriggerTests(RunFixture, unittest.TestCase):
    def test_a_driver_start_sweeps(self):
        ledger, _ = plant(self.state_dir, "other-1", "old", digests=("d9",))
        self.waits([wait_result([assignment("demo-t1", "working")], reason="timeout")])
        self.run_driver(expect=0)
        self.assertFalse(ledger.exists())

    def test_plan_approve_sweeps(self):
        ledger, _ = plant(self.state_dir, "other-1", "old", digests=("d9",))
        self.approved_yaml_plan(("T1",), name="second.plan.yaml")
        self.assertFalse(ledger.exists())
