"""Builds on the operator's screen: how one is approved, how far it is, and what waits after it."""

import pytest
from agent_dispatcher import overview, planning, tui
from test_plan_screen import RUN, plan, seen
from test_team_screen import BOARD, opened
from test_tui import answer as answered
from test_tui import status, world  # noqa: F401

pytestmark = [pytest.mark.spec("Builds drawn in Dispatcher")]
BUILD = "building-0123456789ab"
TEAM = {
    **BOARD,
    "agents": [{"name": "T1", "state": "working", "doing": "in review · The rows", "since": 1.0}],
    "questions": [],
}


def build(phase="building", **over):
    return plan(phase, assignment_id=BUILD, board=TEAM, note="", **over)


def shows(world, plans=(), builds=(), follows=False):  # noqa: F811
    said = {**status(), "planning": list(plans), "building": list(builds), "interactive_jobs": []}
    said["follows"] = follows
    world.queue = {"queue": {"workspace": "/work", "next": None, "triage": None, "by_step": {}}}
    world.agents = {"claude-code": None, "pi-openai": None}
    world.overview = answered(needs=overview.run_needs(said, {}), dispatcher=said)
    return world.screen()


@pytest.fixture
def ran(monkeypatch):
    commands = []
    monkeypatch.setattr(tui, "run_command", lambda argv, *_a, **_k: commands.append(argv[4:]) or "")
    return commands


def test_one_press_approves_a_plan_and_builds_it(world, ran):  # noqa: F811
    screen = shows(world, [plan("ready", can_build=True)])
    opened(world, screen, "app #7")
    opened(world, screen, "Approve and build")
    assert ran == [["build", RUN]]


@pytest.mark.parametrize("over", [{}, {"can_build": False}])
def test_nothing_is_built_where_building_has_no_place(world, over):  # noqa: F811
    screen = shows(world, [plan("ready", **over)])
    assert "Approve and build" not in opened(world, screen, "app #7")


def test_a_plan_says_which_merge_it_should_wait_for(world, ran):  # noqa: F811
    screen = shows(world, [plan("ready", can_build=True, number=8, behind=[7])])
    said = opened(world, screen, "#8")
    assert "Merge #7 first" in said and "Approve and build" not in said
    opened(world, screen, "before #7 is merged")
    assert ran == [["build", RUN]], "the operator decides"


def test_a_second_build_waits_for_the_first(world):  # noqa: F811
    screen = shows(world, [plan("ready", can_build=True, number=8)], [build()])
    said = opened(world, screen, "#8")
    assert "once the other build is over" in said and "Approve and build" not in said


def test_a_plan_that_is_built_leads_to_its_build_and_waits_no_more(world):  # noqa: F811
    screen = shows(world, [plan("ready", build=BUILD)], [build()])
    assert not overview.run_needs({"planning": [plan("ready", build=BUILD)]}, {})
    assert "Working 1 ⣦⡀ app #7" in seen(screen)
    opened(world, screen, "app #7")
    screen.press("left")
    screen.press("h")
    opened(world, screen, "#7")
    opened(world, screen, "✓ Plan")
    assert "Stop" in opened(world, screen, "Open its build")


def test_a_built_plan_leaves_a_pull_request_that_waits(world):  # noqa: F811
    screen = shows(world, builds=[build("ready")])
    assert "PR to merge" in seen(screen)
    said = opened(world, screen, "app #7")
    assert "Read decisions" in said and "Read plan" not in said and "Go on" not in said


def test_a_merged_build_and_its_plan_say_so_and_wait_for_nobody(world):  # noqa: F811
    done = build("ready", became="merged")
    screen = shows(world, [plan("ready", build=BUILD, built=True)], [done])
    assert "Nothing needs you" in seen(screen)
    said = opened(world, screen, "#7")
    assert "merged" in said and "built" in said and "to merge" not in said
    assert "✓ built" in opened(world, screen, "✓ Plan")
    alone = shows(world, builds=[done])
    opened(world, alone, "#7")
    assert "✓ merged" in opened(world, alone, "✓ Build")
    closed = shows(world, builds=[build("ready", became="closed")])
    assert "Nothing needs you" in seen(closed)
    assert "PR closed" in opened(world, closed, "#7")


def test_a_build_that_failed_goes_on_or_is_set_aside(world, ran, monkeypatch):  # noqa: F811
    aside = []
    monkeypatch.setattr(planning, "set_aside", lambda name: aside.append(name) or "x")
    screen = shows(world, builds=[build("failed")])
    opened(world, screen, "#7")
    opened(world, screen, "Go on")
    opened(world, screen, "Set aside")
    assert ran == [["build", BUILD]] and aside == [BUILD]
