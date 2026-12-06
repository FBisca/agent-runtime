"""The shipped orchestration playbook stays within its ceiling, and every category carries its three parts.

The playbook is what the playbook agent rewrites: a list of generic categories, each with the signs that match
it, the cause underneath and the unblock a Lead applies. Only the shipped file is checked here; a repository's
own playbook and the run's pending copies are the Lead's to approve.
"""

import re
import unittest
from pathlib import Path

import agent_orchestrator
import pytest
from agent_orchestrator.driver import playbook

pytestmark = pytest.mark.unit

PACKAGE = Path(agent_orchestrator.__file__).parent
PLAYBOOK = PACKAGE / "playbook.md"
BRIEF = PACKAGE / "driver" / "prompts" / "playbook.md"
CEILING = 250
PARTS = ("Signs", "Cause", "Unblock")

FACTS = {
    "unit": "t4",
    "request": "request.2: the worker asks whether the start receipt is signed.",
    "machine_time": "46 minutes, summed over 2 attempts",
    "review_rounds": "2",
    "context": "worker 61% of 200k",
    "held": "blocked: the endpoint has no start receipt.",
    "orchestration_playbook": "/engine/playbook.md",
    "repo_playbook": "/repo/.orchestrate/playbook.md",
    "pending_orchestration": "/run/playbook/orchestration.md",
    "pending_repo": "/run/playbook/repo.md",
}


def categories(text):
    """{category: the text up to the next `## ` heading}, so a part is found in its own category."""
    found = {}
    for block in re.split(r"(?m)^## ", text)[1:]:
        title, _, body = block.partition("\n")
        found[title.strip()] = body
    return found


class PlaybookFileTests(unittest.TestCase):
    @pytest.mark.spec("The orchestration playbook stays within its ceiling")
    def test_the_shipped_playbook_stays_within_its_line_ceiling(self):
        counted = len(PLAYBOOK.read_text(encoding="utf-8").splitlines())
        self.assertLessEqual(
            counted,
            CEILING,
            "the playbook holds %d lines; the ceiling is %d" % (counted, CEILING),
        )

    @pytest.mark.spec("The orchestration playbook stays within its ceiling")
    def test_every_category_carries_its_signs_cause_and_unblock(self):
        found = categories(PLAYBOOK.read_text(encoding="utf-8"))
        self.assertTrue(found, "the playbook names no `## <Category>` section")
        for title, body in found.items():
            for part in PARTS:
                with self.subTest(category=title, part=part):
                    self.assertIn(
                        "**%s:**" % part, body, "category %r lacks its %s" % (title, part)
                    )

    def test_the_brief_confines_the_agent_to_the_pending_copies(self):
        rendered = playbook.brief(**FACTS)
        for path in (
            FACTS["orchestration_playbook"],
            FACTS["repo_playbook"],
            FACTS["pending_orchestration"],
            FACTS["pending_repo"],
        ):
            self.assertIn(path, rendered)
        for phrase in (
            "live playbooks",
            "pending copies",
            "250 lines",
            "**Signs:**",
        ):
            self.assertIn(phrase, rendered)
