"""The issue behind a run, a plan or a build, opened on GitHub from the screen it stands on."""

import pytest
from agent_dispatcher import issue_list, overview, queue_report, triage_approval, tui
from agent_runtime.interactive_triage import CHECK_REPOSITORY
from test_build_screen import build
from test_choose_issue import ISSUES, typed
from test_choose_issue import shows as listed
from test_plan_screen import plan, shows
from test_team_screen import opened
from test_tui import hc, job, over, refreshed, select, selected, text, triage, world  # noqa: F401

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
    if of == "a proposal":  # that waits for nobody
        opened(world, screen, "#7")
    opened(world, screen, "✓ Triage" if of == "a proposal" else "app #7")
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


def test_an_issue_of_the_list_opens(world, ran, monkeypatch):  # noqa: F811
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


def went(world, screen, one, needs=()):  # noqa: F811
    refreshed(screen, world, triage(one, needs=[(kind, one) for kind in needs]))
    text(screen)


@pytest.mark.parametrize("phase", ["preparing", "investigating"])
def test_a_run_that_moves_on_still_offers_first_what_it_did(world, ran, phase, monkeypatch):  # noqa: F811
    """Its own action comes later than this one, and Enter runs it as if this one were not there."""
    screen = runs(world, job("a", "preparing"))
    opened(world, screen, "app #7")
    assert "Open on GitHub" in "".join(text(screen)) and selected(screen) == []
    screen.press("enter")
    world.settle()
    assert ran == []
    if phase == "preparing":
        asked = {**job("a", "approval"), "request": "r"}
        start = {"assignment": "a", "issue": "acme/app#7", "provider": "claude-code"}
        said = {"request": "r", "start": start, "limits": []}
        monkeypatch.setattr(triage_approval, "read", lambda _request: said)
        monkeypatch.setattr(triage_approval, "limits", lambda *_: [])
        went(world, screen, asked)
        assert selected(screen) == ["↳ Approve and start "]
    else:
        live = {**job("a", "investigating"), "address": "t4", "child": "a"}
        went(world, screen, live)
        assert "Open its conversation" in selected(screen)[0]


def test_a_failed_run_still_offers_its_conversation_first(world, monkeypatch):  # noqa: F811
    failed, terminal = over("a", "failed")
    hc(monkeypatch, terminal, "no quota\n")
    screen = runs(world, failed)
    select(screen, "#7")
    screen.press("enter")
    world.settle()
    select(screen, "✕ Triage")
    screen.press("enter")
    text(screen)  # drawn before its conversation was read
    world.settle()
    assert selected(screen) == ["↳ Read conversation t9"]


def test_opening_the_issue_keeps_what_else_failed_on_the_screen(world, ran):  # noqa: F811
    screen = shows(world, plan("ready"))
    opened(world, screen, "app #7")
    screen.outcomes = [{"label": "x", "text": "x: refused", "failed": True, "running": False}]
    assert "x: refused" in opened(world, screen, "Open on GitHub")


def test_a_check_has_no_issue_to_open(world):  # noqa: F811
    one = {**job("a", "investigating"), "repository": "synthetic-example/readiness-check"}
    screen = runs(world, one)
    assert "Open on GitHub" not in opened(world, screen, "readiness-check")
    assert tui.CHECK_REPOSITORY == CHECK_REPOSITORY


def test_a_popup_still_closes_where_only_the_browser_failed(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(issue_list, "read", lambda _workspace: ISSUES)
    screen = listed(world, pick=True)
    for label, closes in ((tui.GITHUB, True), ("Investigate", False)):
        screen.outcomes = [{"label": label, "text": "no", "failed": True, "running": False}]
        screen._finished()
        assert bool(screen.over) == closes
