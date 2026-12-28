"""The issue behind a run, a plan or a build, opened on GitHub from the screen it stands on."""

import pytest
from agent_dispatcher import issue_list, overview, queue_report, tui
from test_build_screen import build
from test_choose_issue import ISSUES, typed
from test_choose_issue import shows as listed
from test_plan_screen import plan, shows
from test_team_screen import opened
from test_tui import job, over, select, text, triage, world  # noqa: F401

pytestmark = [pytest.mark.spec("Open an issue on GitHub")]
ISSUE = "https://github.com/acme/app/issues/7"


@pytest.fixture
def ran(monkeypatch):
    commands = []
    monkeypatch.setattr(tui, "run_command", lambda argv, *_a, **_k: commands.append(argv) or "")
    return commands


def runs(world, one, needs=()):  # noqa: F811
    world.overview = triage(one, needs=[(kind, one) for kind in needs])
    return world.screen()


@pytest.mark.parametrize(
    "of",
    ["a proposal", "a run that goes on", "a run that asks", "a plan", "a build"],
)
def test_the_issue_opens_from_each_screen_about_it(world, ran, of):  # noqa: F811
    screen = {
        "a proposal": lambda: runs(world, over("a", "completed", result=1)[0]),
        "a run that goes on": lambda: runs(world, job("a", "investigating")),
        "a run that asks": lambda: runs(world, {**job("a", "approval"), "request": "r"}),
        "a plan": lambda: shows(world, plan("ready")),
        "a build": lambda: builds(world, build("ready")),
    }[of]()
    opened(world, screen, "app #7")
    ran.clear()
    said = opened(world, screen, "Open on GitHub")
    assert ran == [["open", ISSUE]]
    assert "GitHub: opened on this Mac" in said and ISSUE in said.replace(" ", "")


def builds(world, one):  # noqa: F811
    screen = shows(world)
    said = {**world.overview["dispatcher"], "building": [one]}
    world.overview = {
        **world.overview,
        "dispatcher": said,
        "needs_you": overview.run_needs(said, {}),
    }
    screen.refresh()
    world.settle()
    return screen


def test_an_issue_of_the_list_opens_and_is_not_what_enter_does_first(world, ran, monkeypatch):  # noqa: F811
    monkeypatch.setattr(issue_list, "read", lambda _workspace: ISSUES)
    monkeypatch.setattr(queue_report, "find_workspace", lambda cwd: (cwd / "plans", []))
    monkeypatch.setattr(tui, "limits_on", lambda _status, _provider: [])
    screen = listed(world)
    typed(world, screen, ["i", *"30", "enter"])
    shown = [line for line in text(screen, 72, 60) if "↳" in line]
    assert "Open on GitHub" in shown[-1] and len(shown) > 1
    ran.clear()
    select(screen, "Open on GitHub")
    typed(world, screen, ["enter"])
    assert ran == [["open", "https://github.com/acme/web/issues/30"]]


def test_a_browser_that_does_not_open_is_said(world, monkeypatch):  # noqa: F811
    def fails(*_a, **_k):
        raise ValueError("no browser")

    screen = shows(world, plan("ready"))
    opened(world, screen, "app #7")
    monkeypatch.setattr(tui, "run_command", fails)
    said = opened(world, screen, "Open on GitHub")
    assert "GitHub: no browser" in said


def test_nothing_opens_before_what_a_run_asks_is_read(world):  # noqa: F811
    screen = runs(world, {**job("a", "approval"), "request": "r"})
    select(screen, "app #7")
    screen.press("enter")  # and its question is still on its way
    said = "\n".join(text(screen))
    assert "reading what it asks" in said and "Open on GitHub" not in said


def test_a_check_has_no_issue_to_open(world):  # noqa: F811
    one = {**job("a", "investigating"), "repository": "synthetic-example/readiness-check"}
    screen = runs(world, one)
    assert "Open on GitHub" not in opened(world, screen, "readiness-check")
