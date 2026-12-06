"""`playbook brief <plan>`: the playbook agent's brief for one run, and the end of the run's word about its rewrites.

The brief is what the Lead hands the playbook agent at the end of a run: the stalls the run recorded, both playbooks'
paths and the path of each pending copy, which the brief seeds from the live playbook so the agent rewrites the copy
and never the file the user approves. Where the Lead already reads the end of a run - `await`'s finished line and
`status` - a pending copy that differs from its live playbook is named with the lines it adds and removes.
"""

import json
import unittest

import pytest
from agent_orchestrator import contracts, events
from agent_orchestrator.driver import playbook
from fixtures import RunFixture

pytestmark = pytest.mark.integration

UNIT = "t4"
FACT_ONLY_UNIT = "t3"
REASON = "the worker ended its turn mid-task"
DECIDED_REASON = "the endpoint refuses a start receipt the hook never signs"
DECISION_REASON = "restart it from the signed start receipt"
HELD_TEXT = "the checkout has no push credentials"
FACT = "t4 · time 45 min · machine 46 min · review round 2 · context worker 61%"
OTHER_FACT = "t3 · context 50% · worker · 100000 of 200000 tokens"


def text_of(path):
    """A file's text, or "" when the run never wrote it."""
    return path.read_text(encoding="utf-8") if path.exists() else ""


REPO_PLAYBOOK = "# Our playbook\n\n## The suite is red\n**Signs:** CI fails\n**Cause:** main is red\n**Unblock:** fix it\n"


class PlaybookBriefFixture(RunFixture):
    """The fixture plan's run directory, holding the stalls a brief reports and an optional finished run."""

    def setUp(self):
        super().setUp()
        # Each test starts from its own state directory: the plan's world is shared by the class, its run is not.
        self.state_dir = self.root / ("state-" + self._testMethodName)

    def run_dir(self):
        return self.run_dir_of()

    def write_request(self, unit, number, kind, reason, decision=None):
        """One request of a unit as the driver leaves it: `request.json` is #1, `request.2.json` is #2."""
        document = contracts.make_request(unit, unit, kind, reason, [])
        document.update(status="resolved" if decision else "open", decision=decision)
        directory = self.run_dir() / unit
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / ("request.json" if number == 1 else "request.%d.json" % number)
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        return path

    def write_decision(self, unit, number, action, reason):
        """The decision the Lead wrote beside that request."""
        directory = self.run_dir() / unit
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / ("decision.json" if number == 1 else "decision.%d.json" % number)
        path.write_text(
            json.dumps({"contract": contracts.LEAD_VERSION, "action": action, "reason": reason})
            + "\n",
            encoding="utf-8",
        )
        return path

    def state_request(self, unit, number):
        """A request the Lead answered: the decision file first, so the request can name it."""
        decision = self.write_decision(unit, number, "answer", DECISION_REASON)
        return self.write_request(unit, number, "blocked", DECIDED_REASON, decision=str(decision))

    def hold_message(self, request):
        """The message a worker sent while that request was open, as the driver lists it in the request."""
        document = json.loads(request.read_text(encoding="utf-8"))
        document["held"] = [
            {"at": "2026-12-06T09:00:00+00:00", "kind": "blocked", "text": HELD_TEXT}
        ]
        request.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    def fact(self, unit, text):
        """One fact the driver stated about the unit, as `wakes.jsonl` holds it."""
        wake = self.run_dir() / "wakes.jsonl"
        wake.parent.mkdir(parents=True, exist_ok=True)
        events.append(
            wake,
            "fact",
            unit=unit,
            text=text,
            key="%s:time:45" % unit,
        )

    def configure(self, text):
        """The repository's `.orchestrate/config.yaml`, replaced whole."""
        path = self.repo / ".orchestrate" / "config.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def brief(self, expect=0):
        """`playbook brief <plan>`, as the Lead runs it."""
        result = self.cli("playbook", "brief", str(self.plan), "--state-dir", str(self.state_dir))
        self.assertEqual(result.returncode, expect, result.stderr)
        return result.stdout

    def status(self):
        """`status <plan>`, as the Lead reads it."""
        result = self.cli("status", str(self.plan), "--state-dir", str(self.state_dir))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def playbook_lines(self):
        """The lines `status` gives the run's pending copies: none unless one differs from its live playbook."""
        return [line for line in self.status().splitlines() if line.startswith("playbook ")]

    def awaited(self):
        """`await <plan>`'s next line: the finished line of a run whose driver has logged its end."""
        result = self.cli(
            "await", str(self.plan), "--state-dir", str(self.state_dir), "--poll-seconds", "0"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def finish(self):
        """The run's log, as a driver that started and ended leaves it: no wakes, no lock."""
        self.run_dir().mkdir(parents=True, exist_ok=True)
        events.append(self.run_dir() / "events.jsonl", "start", pid=4242)
        events.append(self.run_dir() / "events.jsonl", "finish")


class PlaybookBriefTests(PlaybookBriefFixture, unittest.TestCase):
    """The brief a run hands the playbook agent, and what the end of the run says about its copies."""

    @pytest.mark.spec("The playbook brief is rendered for a run")
    def test_the_brief_carries_its_units_requests_decisions_held_messages_and_facts(self):
        self.state_request(UNIT, 1)
        self.hold_message(self.write_request(UNIT, 2, "blocked", REASON))
        self.fact(UNIT, FACT)
        self.fact(FACT_ONLY_UNIT, OTHER_FACT)

        brief = self.brief()

        for value in (DECIDED_REASON, DECISION_REASON, REASON, HELD_TEXT, FACT, OTHER_FACT):
            self.assertIn(value, brief)
        # Per unit: its requests with the Lead's decisions, the messages held behind them, then its facts.
        self.assertIn("### %s" % UNIT, brief)
        self.assertIn("### %s" % FACT_ONLY_UNIT, brief)
        ordered = [DECIDED_REASON, DECISION_REASON, REASON, HELD_TEXT, FACT]
        self.assertEqual(ordered, sorted(ordered, key=brief.index))
        # Then both playbooks' paths and the path of each pending copy.
        copies = playbook.pending(self.run_dir())
        paths = [
            str(playbook.orchestration_playbook()),
            str(self.repo / ".orchestrate" / "playbook.md"),
            str(copies[0]),
            str(copies[1]),
        ]
        for path in paths:
            self.assertIn(path, brief)
        self.assertEqual(paths, sorted(paths, key=brief.index))

    @pytest.mark.spec("The playbook brief is rendered for a run")
    def test_the_repository_playbook_is_the_path_its_config_names_or_the_default_beside_it(self):
        self.configure("playbook: notes/our-playbook.md\n")

        named = self.repo / "notes" / "our-playbook.md"
        brief = self.brief()
        self.assertIn(str(named), brief)

        # No key names a playbook: the default sits beside the config, and the brief says it is empty.
        self.configure("plans:\n  dir: docs/plans\n")
        default = self.repo / ".orchestrate" / "playbook.md"
        line = next(row for row in self.brief().splitlines() if str(default) in row)
        self.assertIn("empty", line)

        # The repository wrote one: the same line no longer calls it empty.
        default.write_text(REPO_PLAYBOOK, encoding="utf-8")
        line = next(row for row in self.brief().splitlines() if str(default) in row)
        self.assertNotIn("empty", line)

    @pytest.mark.spec("The playbook brief is rendered for a run")
    def test_the_pending_copies_are_seeded_from_the_live_playbooks_and_a_rewrite_is_kept(self):
        (self.repo / ".orchestrate").mkdir(parents=True, exist_ok=True)
        (self.repo / ".orchestrate" / "playbook.md").write_text(REPO_PLAYBOOK, encoding="utf-8")
        orchestration, repo_copy = playbook.pending(self.run_dir())

        brief = self.brief()

        self.assertEqual(
            text_of(orchestration), playbook.orchestration_playbook().read_text(encoding="utf-8")
        )
        self.assertEqual(text_of(repo_copy), REPO_PLAYBOOK)
        self.assertIn(str(orchestration), brief)

        # The playbook agent's rewrite is what the next call builds on, so it is never put back.
        rewrite = "# The orchestration playbook, after one run\n"
        orchestration.write_text(rewrite, encoding="utf-8")
        self.assertIn(str(orchestration), self.brief())
        self.assertEqual(text_of(orchestration), rewrite)

        # A live playbook the run never had seeds an empty copy.
        repo_copy.unlink()
        (self.repo / ".orchestrate" / "playbook.md").unlink()
        self.brief()
        self.assertEqual(text_of(repo_copy), "")

    @pytest.mark.spec("A finished run names its pending playbook rewrites")
    def test_a_finished_run_names_each_pending_copy_that_differs_from_its_live_playbook(self):
        live = playbook.orchestration_playbook()
        live_bytes = live.read_bytes()
        orchestration, _ = playbook.pending(self.run_dir())
        orchestration.parent.mkdir(parents=True, exist_ok=True)
        added = [
            "## The suite is red",
            "**Signs:** CI fails on a branch nobody touched",
            "**Cause:** main is red",
            "**Unblock:** fix main",
        ]
        orchestration.write_text(
            live.read_text(encoding="utf-8") + "\n".join(added) + "\n", encoding="utf-8"
        )
        self.finish()

        clause = "playbook %s differs from %s: +4 -0" % (orchestration, live)
        finished = self.awaited()
        self.assertEqual(finished, "finished -> %s · %s" % (self.run_dir() / "retro.md", clause))
        self.assertEqual(self.playbook_lines(), [clause])
        # The run never writes a live playbook: the user approves that diff.
        self.assertEqual(live.read_bytes(), live_bytes)

    @pytest.mark.spec("A finished run names its pending playbook rewrites")
    def test_a_finished_run_with_no_differing_copy_says_nothing_about_playbooks(self):
        self.finish()
        finished = "finished -> %s" % (self.run_dir() / "retro.md")

        self.assertEqual(self.awaited(), finished)
        self.assertEqual(self.playbook_lines(), [])

        # A pending copy seeded from its live playbook is the same bytes, so it says nothing either.
        self.brief()
        self.assertEqual(self.awaited(), finished)
        self.assertEqual(self.playbook_lines(), [])
