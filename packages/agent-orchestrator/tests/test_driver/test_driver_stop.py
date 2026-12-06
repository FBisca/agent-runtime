"""Stopping a merged unit's agents: only an agent the runtime says is gone is skipped."""

import contextlib
import subprocess
import unittest
from unittest import mock

import pytest
from agent_orchestrator.driver import spawn

pytestmark = pytest.mark.unit


class FakeDriver:
    lead = "lead"

    def __init__(self):
        self.data = {
            "agents": {
                "demo-t2": {"unit": "t2", "role": "worker"},
                "demo-t2-review": {"unit": "t2", "role": "reviewer"},
                "demo-t3": {"unit": "t3", "role": "worker"},
            }
        }
        self.logged = []

    @contextlib.contextmanager
    def book(self):
        yield self.data

    def log(self, *args, **fields):
        self.logged.append((args, fields))


class StopUnitAgentsTests(unittest.TestCase):
    def stopped(self, status):
        """The names a stop was sent to, when `status(name)` is the runtime's answer to each status call."""
        sent = []

        def runtime(lead, operation, arguments):
            if operation == "status":
                return status(arguments["name"])
            sent.append(arguments["name"])
            return {}

        with mock.patch.object(spawn, "runtime_call", runtime):
            spawn.Spawning(FakeDriver()).stop_unit_agents("t2", "merged")
        return sent

    @pytest.mark.spec("A merged worktree is removed after its panes settle")
    def test_an_agent_whose_status_reads_unknown_is_still_stopped(self):
        sent = self.stopped(lambda name: {"state": "unknown", "native": {"error": "timed out"}})
        self.assertEqual(sent, ["demo-t2", "demo-t2-review"])

    @pytest.mark.spec("A merged worktree is removed after its panes settle")
    def test_an_agent_whose_status_call_fails_is_still_stopped(self):
        def status(name):
            raise subprocess.TimeoutExpired("hc", 1)

        self.assertEqual(self.stopped(status), ["demo-t2", "demo-t2-review"])

    @pytest.mark.spec("A merged worktree is removed after its panes settle")
    def test_an_agent_the_runtime_says_is_gone_is_not_stopped(self):
        gone = {
            "demo-t2": {"state": "exited"},
            "demo-t2-review": {
                "state": "unknown",
                "native": {"error": '{"error": {"kind": "not_found"}}'},
            },
        }
        self.assertEqual(self.stopped(gone.__getitem__), [])
        self.assertEqual(
            self.stopped(lambda name: {"state": "working"}), ["demo-t2", "demo-t2-review"]
        )


if __name__ == "__main__":
    unittest.main()
