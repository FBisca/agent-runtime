"""The panel's Dispatcher section (herdr/agent-workbench/views/dispatcher.js) under `node --test`.

One `node --test` run answers every test here: each names the JS tests that prove it and requires that they ran
and passed, so a renamed or deleted JS test fails instead of passing silently.
"""

import functools
import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

MOD = Path(__file__).resolve().parent.parent / "herdr" / "agent-workbench"


@functools.cache
def node_run():
    """(the names of the JS tests that passed, the output) of the one run over the section's tests."""
    node = shutil.which("node")
    if node is None:
        pytest.fail("node is not installed: the Dispatcher section's tests need `node` on PATH")
    done = subprocess.run(
        [node, "--test", "--test-reporter=tap", "test/dispatcher.test.js"],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=MOD,
    )
    return set(re.findall(r"^ok \d+ - (.*)$", done.stdout, re.M)), done.stdout + done.stderr


def node_passes(name):
    passed, output = node_run()
    assert name in passed, f"the node test did not pass: {name}\n{output}"


@pytest.mark.spec("Dispatcher section")
def test_the_state_reads_paused_or_draining_in_place_of_the_mode():
    node_passes("the state reads paused or draining in place of the mode")


@pytest.mark.spec("Dispatcher section")
def test_a_route_with_no_weekly_reading_reads_no_reading_never_0():
    node_passes("a route with no weekly reading reads no reading, never 0")


@pytest.mark.spec("Dispatcher section")
def test_a_weekly_quota_stands_above_how_much_of_its_week_is_left_and_when_that_resets():
    node_passes("a weekly quota stands above how much of its week is left and when that resets")


@pytest.mark.spec("Dispatcher section")
def test_the_next_issue_shows_its_step_with_the_count_of_each_step():
    node_passes("the next issue shows its step, with the count of each step")


@pytest.mark.spec("Offered actions")
def test_resume_stands_in_for_pause_and_drain_while_paused_or_draining():
    node_passes("Resume stands in for Pause and Drain while paused or draining")


@pytest.mark.spec("Panel actions")
def test_each_control_runs_its_one_dispatcher_command_and_shows_that_it_finished():
    node_passes("each control runs its one dispatcher command and shows that it finished")


@pytest.mark.spec("Panel actions")
def test_a_control_pressed_while_a_quota_refresh_runs_still_runs_its_command():
    node_passes("a control pressed while a quota refresh runs still runs its command")


@pytest.mark.spec("Panel actions")
def test_a_refused_action_shows_the_dispatchers_own_reason():
    node_passes("a refused action shows the dispatcher's own reason")


@pytest.mark.spec("Offered actions")
def test_only_a_held_triage_slot_offers_release():
    node_passes("only a held triage slot offers Release")


@pytest.mark.spec("Panel actions")
def test_release_reconciles_the_reservation_it_was_drawn_for():
    node_passes("Release reconciles the reservation it was drawn for")


@pytest.mark.spec("Dispatcher section")
def test_a_dispatcher_that_cannot_be_read_shows_its_error_and_offers_no_control():
    node_passes("a dispatcher that cannot be read shows its error and offers no control")


@pytest.mark.spec("Operate one investigation in Herdr")
def test_panel_actions_select_the_assignment():
    node_passes("the panel opens Dispatcher for review and targets Stop by assignment")


@pytest.mark.spec("Triage runs")
def test_the_panel_lists_the_triage_runs_and_opens_one_that_is_over():
    node_passes(
        "the triage runs have a header, a row for each and one line for those without a proposal"
    )
    node_passes("a run that is over opens to be read in a terminal of its own")
