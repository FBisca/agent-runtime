"""The TUI's screen driven by its keys, with the overview, the controls and the other reads faked."""

import contextlib
import itertools
import json
import subprocess
import threading
from datetime import datetime, timezone
from functools import cache
from types import SimpleNamespace

import pytest
from agent_dispatcher import (
    cli,
    controls,
    interactive_result,
    issue_list,
    overview,
    quota,
    reading,
    triage_approval,
    triage_terminal,
    tui,
    writing,
)
from agent_runtime import (
    guest_releases,
    interactive_launch,
    interactive_triage,
    managed_controls,
    ssh_approval,
)

pytestmark = pytest.mark.unit

BLOCKED = b"\x1b]7501;state=blocked:app=agent-dispatcher\x1b\\"
DONE = b"\x1b]7501;state=done:app=agent-dispatcher\x1b\\"
WORKING = b"\x1b]7501;state=working:app=agent-dispatcher\x1b\\"
IDLE = b"\x1b]7501;state=idle:app=agent-dispatcher\x1b\\"


def hold(reservation, *, step="triage", number=7):
    return {
        "reservation_id": reservation,
        "assignment_id": f"assignment-{reservation}",
        "repository": "acme/app",
        "number": number,
        "step": step,
        "route": "claude-code",
        "started_at": 0.0,
        "address": None,
    }


def status(*holds, intent="running"):
    return {
        "mode": "disabled",
        "operator_intent": intent,
        "slots_held": len(holds),
        "unresolved_operations": list(holds),
        "providers": {
            "claude-code": {
                "available": True,
                "observation": {"weekly": {"used_percent": 17}},
                "quota": {"state": "eligible", "available": True, "reason": "eligible"},
            },
            "pi-openai": {
                "available": False,
                "quota": {"state": "held", "available": False, "reason": "sample-missing"},
            },
        },
    }


def agent(name, address, *, live=True, state="working", ticket="T1", step="build", since=None):
    return {
        "name": name,
        "address": address,
        "live": live,
        "status": state,
        "ticket": ticket,
        "step": step,
        "since": since,
    }


NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc).timestamp()


def ago(minutes):
    return datetime.fromtimestamp(NOW - 60 * minutes, timezone.utc).isoformat()


def driven(slug, minutes, lead="working", **over):
    """A plan whose drive was launched `minutes` ago, with its lead in the state named."""
    return {
        **plan(slug, **over),
        "started_at": ago(minutes),
        "finished_at": None,
        "lead": {"address": "lead", "state": lead} if lead else None,
    }


def plan(slug, *, agents=(), merges=(), state="RUNNING", done=0, total=2):
    return {
        "slug": slug,
        "path": f"/work/{slug}/plan.yaml",
        "format": "yaml",
        "state": state,
        "tickets": {"total": total, "by_state": {"COMPLETE": done}},
        "agents": list(agents),
        "awaiting_merge": [
            {"ticket": ticket, "pr": f"https://github.com/acme/app/pull/{number}"}
            for ticket, number in merges
        ],
    }


def need(kind, project, slug=None, *, ticket=None, since=None, reservation=None):
    return {
        "kind": kind,
        "project": project,
        "plan": slug,
        "ticket": ticket,
        "since": since,
        "reservation_id": reservation,
    }


def answer(projects=(), needs=(), dispatcher=None, errors=()):
    return {
        "schema_version": 1,
        "dispatcher": status() if dispatcher is None else dispatcher,
        "needs_you": list(needs),
        "projects": [
            {"name": name, "repo": f"/repos/{name}", "plans": list(plans)}
            for name, plans in projects
        ],
        "errors": list(errors),
    }


class World:
    """What the screen reads, and every command it runs; `jobs` holds what runs off its thread."""

    def __init__(self):
        self.now = NOW
        self.overview = answer()
        self.queue = {"queue": None, "way_out": "no workspace lists its repositories"}
        self.tickets = []
        self.pulls = {}
        self.output = ""
        self.newest = {}
        self.agents = {"claude-code": None, "pi-openai": None}
        self.refusal = None
        self.collected = "ok"
        self.report = {"candidate": None}
        self.ran = []
        self.read = []
        self.jobs = []
        self.written = []
        self.paged = []
        self.chosen = []
        self.any_open = []

    def start(self, work, done, *, keep=False):
        self.jobs.append((work, done))

    def settle(self):
        while self.jobs:
            work, done = self.jobs.pop(0)
            try:
                result = work()
            except Exception as error:
                done(None, error)
            else:
                done(result, None)

    def answer_overview(self):
        if isinstance(self.overview, Exception):
            raise self.overview
        return self.overview

    def control(self, *command):
        self.ran.append(command)
        if self.refusal:
            raise controls.ControlError(self.refusal)

    def reconcile(self, reservation):
        self.control("reconcile", reservation)
        return {
            "released": True,
            "reservation_id": reservation,
            "state": "stopped",
            "container": "",
        }

    def triage(self, workspace, picked):
        self.read.append(("triage", workspace))
        if isinstance(self.report, Exception):
            raise self.report
        if found := self.report["candidate"]:
            picked((found["repository"], found["number"]))
        return self.report

    def refresh_quota(self, provider):
        self.control("quota", provider)
        return [
            {"route": "claude-code", "attempt_reason": self.collected, "remedy": "Sign in again."}
        ]

    def screen(self, debug=False, menu=None, folds=None):
        built = tui.Screen(
            self.start, self.written.append, lambda: self.now, debug=debug, folds=folds
        )
        built.refresh(queue=True)
        self.settle()
        if menu:
            select(built, menu)
            built.press("right")
        return built


@pytest.fixture
def world(monkeypatch):
    built = World()
    monkeypatch.setattr(overview, "overview", built.answer_overview)
    monkeypatch.setattr(overview, "runs_now", lambda last: built.answer_overview())
    monkeypatch.setattr(issue_list, "read", lambda _workspace: [])
    monkeypatch.setattr(controls, "request", built.control)
    monkeypatch.setattr(controls, "reconcile", built.reconcile)
    monkeypatch.setattr(quota, "refresh", built.refresh_quota)
    monkeypatch.setattr(tui, "read_queue", lambda: built.queue)
    monkeypatch.setattr(controls, "newest_clients", lambda: built.newest)
    monkeypatch.setattr(controls, "agents", lambda: built.agents)
    monkeypatch.setattr(tui, "read_triage", built.triage)
    monkeypatch.setattr(
        tui, "read_pulls", lambda urls: {u: built.pulls[u] for u in urls if u in built.pulls}
    )
    monkeypatch.setattr(tui, "page", lambda *text: built.paged.append(text))
    monkeypatch.setattr(
        tui, "read_tickets", lambda path, repo: built.read.append((path, repo)) or built.tickets
    )
    monkeypatch.setattr(
        tui, "read_output", lambda address: built.read.append((address,)) or built.output
    )
    return built


@cache
def styles():
    """The styles the screen can be drawn in, as `palette` makes them in a terminal."""
    with pytest.MonkeyPatch.context() as patch:
        for name in ("start_color", "use_default_colors", "init_pair"):
            patch.setattr(tui.curses, name, lambda *_: None)
        patch.setattr(tui.curses, "color_pair", lambda number: number << 8)
        return frozenset(tui.palette())


def text(screen, width=46, height=60):
    """The screen as the lines a person reads, each row's state after two spaces."""
    lines = list(screen.frame(width, height))
    for line in lines:  # one that is not there ends the program once it is drawn
        used = {line.style, line.edge, line.tail or "", *(style for *_, style in line.spans)}
        assert used <= styles(), f"no such style: {used - styles()} in {line.left!r}"
    return [f"{line.left}  {line.right}".rstrip() for line in lines]


def shown(screen, part, **size):
    found = [line for line in text(screen, **size) if part in line]
    assert found, f"no line holds {part!r} in:\n" + "\n".join(text(screen, **size))
    return found[0]


def selected(screen, **size):
    frame = screen.frame(size.get("width", 46), size.get("height", 60))
    return [
        f"{line.left} {line.right}" if line.left.lstrip().startswith("↳ ") else line.left
        for line in frame
        if line.selected
    ]


def select(screen, part):
    """Moves down from the top until the selected row holds `part`."""
    for _ in range(60):
        if any(part in left for left in selected(screen)):
            return
        screen.press("down")
    raise AssertionError(f"{part!r} cannot be selected in:\n" + "\n".join(text(screen)))


@pytest.mark.spec("Dispatcher TUI")
def test_the_screen_shows_the_dispatcher_needs_and_plans_by_project_in_order(world):
    world.overview = answer(
        projects=[
            ("alpha", [plan("plan-a", merges=[("T2", 12)], done=1)]),
            ("beta", [plan("plan-b", state="DRAFT")]),
        ],
        needs=[need("needs_you", "beta", "plan-b", ticket="T2", since=ago(6))],
        errors=[{"checkout": "/repos/gamma", "reason": "bad config"}],
    )
    world.queue = {
        "queue": {
            "workspace": "/repos/alpha",
            "next": {"repository": "acme/app", "number": 986, "step": "release-verification"},
            "by_step": {"release-verification": 8, "triage": 32},
        },
        "way_out": None,
    }

    screen = world.screen()

    lines = text(screen)
    order = [
        lines.index(line)
        for line in (
            shown(screen, "Dispatcher"),
            shown(screen, "! NEEDS YOU"),
            shown(screen, "→ Next"),
            shown(screen, "Plans"),
            "▾ alpha",
            "! plan-a  1 to merge 1/2",
            "▾ beta",
            "! plan-b  needs approval 0/2",
            shown(screen, "1 checkout can't be read"),
        )
    ]
    assert order == sorted(order), lines
    assert shown(screen, "Dispatcher") == "Dispatcher  disabled"
    assert shown(screen, "Claude").endswith("▰▰▰▰▰▰▰▰▱▱  83%")
    assert shown(screen, "OpenAI").endswith("  no reading")
    assert shown(screen, "#986") == "app #986  verify"
    assert lines.index("→ Next issue") < lines.index("8 verify · 32 triage")
    actions = [line for line in lines if line.startswith(("↳", "▸"))]
    assert actions == ["↳ Choose an issue  [i]"], "nothing to investigate and no check offered"
    assert shown(screen, "plan-b · T2") == "plan-b · T2  asks you · 6m"
    assert "  This step is yours, and the others" in lines


def borders(screen):
    return {line.style for line in screen.frame(46, 60) if line.left[:1] in ("╭", "╰")}


@pytest.mark.spec("Dispatcher TUI")
def test_the_card_is_red_only_while_something_is_urgent(world):
    world.overview = answer(projects=[("alpha", [plan("plan-a")])])
    screen = world.screen()
    assert borders(screen) == {"dim"}
    assert "✓ Nothing needs you" in text(screen)

    world.overview = answer(
        projects=[("alpha", [plan("plan-a")])], needs=[need("driver_gone", "alpha", "plan-a")]
    )
    screen.refresh()
    world.settle()

    assert borders(screen) == {"bad"}


QUEUE = {
    "queue": {"workspace": "/work/plans", "next": None, "by_step": {"triage": 3}},
    "way_out": None,
}


def report(*, gaps=(), duplicates=(), thread="included", negative=True, code=2):
    return {
        "candidate": {"repository": "acme/app", "number": 742},
        "thread": thread,
        "duplicates": [
            {"repository": "acme/app", "number": n, "state": "open", "reason": "same-error"}
            for n in duplicates
        ],
        "no_duplicate_found": negative,
        "code": [
            {
                "repository": "acme/app",
                "revision": "abc",
                "path": f"src/file{n}.py",
                "first_line": 1,
                "last_line": 9,
            }
            for n in range(code)
        ],
        "gaps": [
            {"source": source, "repository": "acme/app", "reason": reason}
            for source, reason in gaps
        ],
        "complete": not gaps,
    }


def section(screen, label):
    """The lines under one label of the card, up to an empty one or the card's border."""
    lines = text(screen)
    assert label in lines, "\n".join(lines)
    found = itertools.takewhile(
        lambda line: line and line[0] != "╰", lines[lines.index(label) + 1 :]
    )
    return list(found)


@pytest.mark.spec("Triage screen")
def test_triage_lists_its_steps_as_they_are_done_then_its_result(world):
    world.queue = QUEUE
    world.report = report()
    screen = world.screen()

    screen.press("t")

    assert "● Pick the next issue to triage" in text(screen)
    assert "○ Read its thread, code and duplicates" in text(screen)
    screen.views[-1].picked = ("acme/app", 742)
    assert "✓ Pick the next issue to triage" in text(screen)
    assert "● Read its thread, code and duplicates" in text(screen)
    assert shown(screen, "Triage") == "Triage  app #742"

    world.settle()

    assert world.read == [("triage", "/work/plans")]
    assert shown(screen, "Triage") == "Triage  app #742"
    assert not [line for line in text(screen) if "Pick the next issue" in line]
    assert section(screen, "✓ Result") == [
        "Issue thread collected",
        "2 code excerpts collected",
        "No duplicate issue found",
    ]
    assert "! Watch out" not in text(screen), "nothing is missing"
    shown(screen, "triage-one --pilot")
    shown(screen, "src/file1.py:1-9")
    assert shown(screen, "file1", width=16) == "…/file1.py:1-9", "a long path keeps its file"
    screen.press("escape")
    shown(screen, "Dispatcher")


@pytest.mark.spec("Triage screen")
def test_triage_names_each_gap_and_the_quota_and_numbers_what_to_do(world):
    world.queue = QUEUE
    held = status()
    held["providers"]["claude-code"]["quota"] = {"state": "held", "reason": "daily-discontinuity"}
    world.overview = answer(dispatcher=held)
    world.report = report(
        gaps=[("duplicates", "bound-reached"), ("thread", "sensitive-content")],
        duplicates=[12],
        thread="withheld",
        negative=False,
        code=0,
    )
    screen = world.screen()
    screen.press("t")
    world.settle()

    assert section(screen, "✓ Result") == ["1 possible duplicate found"]
    assert section(screen, "! Watch out") == [
        "Duplicates, app: too many matches to",
        "read them all",
        "Issue thread, app: held back, it may",
        "contain a secret",
        "No code excerpt was collected",
        "Claude's daily usage is unknown",
    ]
    steps = section(screen, "→ Next")
    assert steps[:3] == [
        "1. Check the gaps before you conclude",
        "2. Compare the possible duplicates below",
        "3. Wait for the midnight quota reading",
    ]
    assert borders(screen) == {"need"}
    assert shown(screen, "app #12") == "app #12  open"


@pytest.mark.spec("Triage screen")
def test_triage_never_claims_that_duplicates_are_ruled_out_when_they_are_not(world):
    world.queue = QUEUE
    world.report = report(negative=False)
    screen = world.screen()
    screen.press("t")
    world.settle()

    assert not [line for line in text(screen) if "No duplicate" in line]
    assert "Duplicates are not ruled out" in section(screen, "! Watch out")


@pytest.mark.spec("Triage screen")
def test_triage_is_collected_when_it_opens_and_on_refresh_only(world):
    world.queue = QUEUE
    world.report = ValueError("GitHub refused the read")
    screen = world.screen()
    screen.press("t")
    world.settle()
    shown(screen, "GitHub refused the read")
    shown(screen, "1. Press g to try again")

    screen.refresh()
    world.settle()
    assert len(world.read) == 1, "the timer collects nothing"

    world.report = {"candidate": None}
    screen.press("g")
    world.settle()
    assert len(world.read) == 2
    assert section(screen, "✓ Result") == ["No issue waits for triage"]
    assert borders(screen) == {"dim"}


@pytest.mark.spec("Triage screen")
def test_triage_is_not_offered_without_a_workspace(world):
    screen = world.screen()

    screen.press("t")

    assert not [line for line in text(screen) if "triage" in line.lower()]
    assert not world.jobs


@pytest.mark.spec("Dispatcher TUI")
def test_a_weekly_quota_stands_above_the_week_it_must_last_and_when_that_resets(world):
    world.now = datetime(2026, 12, 3, 10, 0).timestamp()  # in the zone the tests run in
    week = {"window_minutes": 10080, "resets_at": datetime(2026, 12, 9, 8, 5).timestamp()}
    for route, used, state in (("claude-code", 11, "eligible"), ("pi-openai", 92, "held")):
        world.overview["dispatcher"]["providers"][route] = {
            "available": True,
            "observation": {"weekly": {"used_percent": used, **week}},
            "quota": {"state": state},
        }
    screen = world.screen()

    lines = text(screen)
    at = lines.index("Claude  ▰▰▰▰▰▰▰▰▰▱  89%")
    assert lines[at + 1 : at + 4] == [
        "  week  ▰▰▰▰▰▰▰▰▱▱  5d 22h  Wed 08:05 ↻",
        "OpenAI  ▰▱▱▱▱▱▱▱▱▱  8% held",
        "  week  ▰▰▰▰▰▰▰▰▱▱  5d 22h  Wed 08:05 ↻",
    ]
    wide = "  week  ▰▰▰▰▰▰▰▰▰▰▱▱  5d 22h  resets Wed 9 Dec, 08:05"
    assert text(screen, width=72).count(wide) == 2
    narrow = text(screen, width=40)
    assert narrow.count("  week  ▰▰▰▰▰▰▰▰▱▱  5d 22h") == 2, "the time left outlasts the day"


@pytest.mark.spec("Dispatcher TUI")
def test_an_unknown_day_leaves_the_week_as_it_is(world):
    world.overview["dispatcher"]["providers"]["pi-openai"] = {
        "available": True,
        "observation": {"weekly": {"used_percent": 3}},
        "quota": {"state": "unknown", "reason": "daily-discontinuity"},
    }
    screen = world.screen()

    assert "OpenAI  ▰▰▰▰▰▰▰▰▰▰  97% today unknown" in text(screen)
    line = next(line for line in screen.frame(46, 60) if "97%" in line.left)
    styles = {style for start, stop, style in line.spans if line.left[start:stop].strip()}
    assert styles == {"", "ok", "dim"}, "nothing in it asks for the operator"


@pytest.mark.spec("TUI navigation")
def test_enter_on_a_project_folds_its_plans_behind_their_count_and_opens_them_again(world):
    world.overview = answer(
        projects=[("alpha", [plan("plan-a"), plan("plan-b")]), ("beta", [plan("plan-c")])]
    )
    screen = world.screen()
    select(screen, "alpha")

    screen.press("enter")

    assert shown(screen, "alpha").endswith("  2")
    assert not [line for line in text(screen) if "plan-a" in line or "plan-b" in line]
    shown(screen, "plan-c")
    screen.refresh()
    world.settle()
    assert not [line for line in text(screen) if "plan-a" in line], "a refresh keeps it folded"

    screen.press("enter")
    shown(screen, "plan-a")
    assert "alpha" in selected(screen)[0]


@pytest.mark.spec("TUI navigation")
@pytest.mark.spec("Text reader")
def test_checkouts_that_cannot_be_read_are_one_line_that_opens_to_name_each(world):
    world.overview = answer(
        errors=[
            {"checkout": "/repos/old", "reason": "config: acceptance: unknown key"},
            {"checkout": "/repos/older", "reason": "config: runner: unknown key"},
            {"checkout": None, "reason": "the terminals cannot be listed"},
        ]
    )
    screen = world.screen()

    shown(screen, "the terminals cannot be listed")
    assert "unknown key" not in "\n".join(text(screen))

    select(screen, "2 checkouts can't be read")
    screen.press("enter")

    ((said, language),) = world.paged
    assert language == "markdown"
    for checkout, reason in (("old", "acceptance"), ("older", "runner")):
        assert f"`/repos/{checkout}` config: {reason}: unknown key" in said
    assert "terminals" not in said
    assert "2 checkouts can't be read" in selected(screen)[0]


@pytest.mark.spec("Dispatcher TUI")
@pytest.mark.parametrize("slug", ["a-plan-name-far-wider-than-a-phone", "計画" * 20])
def test_a_wide_row_shortens_its_name_and_keeps_its_state(world, slug):
    world.overview = answer(projects=[("alpha", [plan(slug, merges=[("T2", 12)], done=1)])])

    screen = world.screen()

    rows = [line for line in screen.frame(30, 40) if line.right == "1 to merge 1/2"]
    assert len(rows) == 1, text(screen, width=30)
    row = rows[0]
    assert row.left.startswith(f"! {slug[:3]}") and row.left.endswith("…"), row
    assert tui.cells(row.left) + 1 + tui.cells(row.right) <= 28, row


@pytest.mark.spec("Dispatcher TUI")
def test_loading_and_failure_are_said_and_the_last_answer_stays(world):
    screen = tui.Screen(world.start, world.written.append)
    screen.refresh()

    shown(screen, "loading")

    world.overview = answer(projects=[("alpha", [plan("plan-a")])])
    world.settle()
    assert not [line for line in text(screen) if "loading" in line]
    shown(screen, "plan-a")

    world.overview = RuntimeError("the state directory cannot be read")
    screen.refresh()
    world.settle()

    shown(screen, "the state directory cannot be read", width=80)
    shown(screen, "plan-a")


@pytest.mark.spec("Dispatcher TUI")
def test_a_part_that_cannot_be_read_says_why_and_leaves_the_plans(world, monkeypatch):
    world.overview = answer(
        projects=[("alpha", [plan("plan-a")])],
        dispatcher={"error": "the runtime is missing", "way_out": "install it"},
    )

    def no_queue():
        raise ValueError("gh is not signed in")

    monkeypatch.setattr(tui, "read_queue", no_queue)
    screen = world.screen()

    assert shown(screen, "Dispatcher") == "Dispatcher  unavailable"
    for part in ("the runtime is missing", "install it", "queue not read: gh is not signed in"):
        shown(screen, part)
    shown(screen, "plan-a")
    assert "[p] pause" not in " ".join(text(screen))

    unread = {"address_error": "Terminal addresses are unreadable; check the dispatch store."}
    world.overview = answer(dispatcher=status({**hold("a"), **unread}, {**hold("b"), **unread}))
    screen.refresh()
    world.settle()

    said = [line for line in text(screen, width=80) if "addresses are unreadable" in line]
    assert said == [unread["address_error"]], text(screen, width=80)


@pytest.mark.spec("TUI navigation")
def test_enter_opens_a_plan_then_a_worker_and_escape_returns_to_each_selection(world):
    workers = [
        agent("worker-one", "t1"),
        agent("worker-two", "t2"),
        agent("gone", "t3", live=False),
    ]
    world.overview = answer(
        projects=[
            ("alpha", [plan("plan-a"), plan("plan-b", agents=workers, merges=[("T2", 12)])]),
        ]
    )
    world.tickets = [
        {"id": "T1", "delivers": "the first thing", "state": "IN PROGRESS"},
        {"id": "T2", "delivers": "the second thing", "state": "COMPLETE"},
    ]
    world.output = "first line\nlast line of the worker\n"
    screen = world.screen()
    select(screen, "plan-b")

    screen.press("enter")
    world.settle()

    assert world.read == [("/work/plan-b/plan.yaml", "/repos/alpha")]
    for part in ("plan-b", "worker-one", "worker-two", "T2 to merge", "the first thing"):
        shown(screen, part)
    assert shown(screen, "#12")
    assert shown(screen, "T1  in progress")
    assert not [line for line in text(screen) if "gone" in line]

    select(screen, "worker-two")
    screen.press("enter")
    world.settle()

    assert world.read[-1] == ("t2",)
    shown(screen, "last line of the worker")

    screen.press("escape")
    assert selected(screen) == ["● worker-two"]
    screen.press("escape")
    assert selected(screen) == ["! plan-b"]


@pytest.mark.spec("TUI navigation")
def test_right_opens_and_left_goes_back_to_the_same_row_then_its_project_then_folds_it(world):
    world.overview = answer(
        projects=[("alpha", [plan("plan-a"), plan("plan-b", agents=[agent("worker", "t1")])])]
    )
    world.output = "the worker's last line"
    screen = world.screen()
    select(screen, "plan-b")

    for part, seen in (("plan-b", "worker"), ("worker", "the worker's last line")):
        select(screen, part)
        screen.press("right")
        world.settle()
        shown(screen, seen)
    for back in ("● worker", "○ plan-b", "▾ alpha"):
        screen.press("left")
        assert selected(screen) == [back]

    screen.press("right")
    shown(screen, "plan-a")  # an open project stays open
    screen.press("left")
    assert selected(screen) == ["▸ alpha"]
    assert not [line for line in text(screen) if "plan-a" in line]
    screen.press("left")
    assert selected(screen) == ["▸ alpha"]
    screen.press("right")
    shown(screen, "plan-a")


@pytest.mark.spec("TUI navigation")
def test_right_never_runs_a_control(world):
    needs = [need("held_slot", "acme/app", reservation="2")]
    world.overview = answer(needs=needs, dispatcher=status(hold("1"), hold("2")))
    screen = world.screen()

    for _ in range(3):
        assert "app #7" in selected(screen)[0]
        screen.press("right")
        screen.press("left")
        world.settle()
        screen.press("down")

    assert world.ran == []


@pytest.mark.spec("Plan running line")
def test_the_lead_grid_turns_clockwise_one_dot_a_step():
    def lit(moment):
        """The dots of the grid that are on, as (row, column)."""
        found = set()
        for place, char in enumerate(tui.lead_grid(moment)):
            bits = ord(char) - 0x2800
            assert not bits & 0b1001, "the top row stays empty: letters stand in the lower three"
            # A character's dots by row, left and right.
            rows = ((1, 4), (2, 5), (6, 7))
            found |= {
                (row, 2 * place + column)
                for row, pair in enumerate(rows)
                for column, bit in enumerate(pair)
                if bits & (1 << bit)
            }
        return found

    clockwise = [(0, 0), (0, 1), (0, 2), (1, 2), (2, 2), (2, 1), (2, 0), (1, 0)]
    steps = [lit((step + 0.5) * tui.STEP_SECONDS) for step in range(9)]
    assert all(len(dots) == 6 and (1, 1) in dots for dots in steps), steps
    assert [now - before for before, now in itertools.pairwise(steps)] == [
        {clockwise[step % 8]} for step in range(1, 9)
    ]


@pytest.mark.spec("Plan running line")
@pytest.mark.parametrize(
    ("lead", "needs", "line", "moves"),
    [
        ("working", None, " lead working  21m", True),
        ("idle", None, "  ◇  lead idle  21m", False),
        ("stopped", "lead_pending", "  ◇  lead stopped · decision open  21m", False),
        ("gone", "driver_gone", "  ✕  lead gone · driver stopped  21m", False),
        (None, None, "  2 agents  21m", False),
    ],
)
def test_a_driven_plan_says_what_its_lead_does_and_its_total_time(world, lead, needs, line, moves):
    agents = [agent("one", "t1"), agent("two", "t2"), agent("gone", "t3", live=False)]
    world.overview = answer(
        projects=[("alpha", [driven("plan-a", 21, lead, agents=agents, done=1, total=16)])],
        needs=[need(needs, "alpha", "plan-a", since=ago(6))] if needs else [],
    )
    screen = world.screen()

    lines = text(screen)
    at = lines.index("● plan-a  1/16")
    assert lines[at + 1].endswith(line), lines
    world.now += tui.STEP_SECONDS
    assert (text(screen) != lines) is moves


@pytest.mark.spec("Plan running line")
def test_a_step_of_the_operators_that_holds_nothing_up_is_only_counted_on_the_plans_line(world):
    moving = driven("plan-a", 21, "working")
    moving["tickets"]["by_state"]["needs you"] = 1
    world.overview = answer(projects=[("alpha", [moving])])
    screen = world.screen()

    assert shown(screen, "lead working").endswith(" lead working · 1 step for you  21m")
    assert "✓ Nothing needs you" in text(screen)

    moving["tickets"]["by_state"]["needs you"] = 2
    world.overview = answer(
        projects=[("alpha", [moving])],
        needs=[need("needs_you", "alpha", "plan-a", ticket="T1", since=ago(6))],
    )
    screen.refresh()
    world.settle()
    assert shown(screen, "lead working").endswith(" lead working · asks you  21m")


@pytest.mark.spec("Plan running line")
def test_each_live_worker_has_a_row_under_the_lead_with_what_it_does_and_its_time(world):
    agents = [
        agent("one", "t1", step="fix", state="done", since=ago(5)),
        agent("two", "t2", step="review", since=ago(1)),
        agent("three", "t3", ticket="T2", state="blocked", since=ago(64)),
        agent("gone", "t4", ticket="T3", live=False, since=ago(9)),
        agent("four", "t5", ticket="T4", state=None),
    ]
    world.overview = answer(
        projects=[("alpha", [driven("plan-a", 90, "idle", agents=agents), plan("next")])]
    )

    lines = text(world.screen())

    at = next(index for index, line in enumerate(lines) if "lead idle" in line)
    assert lines[at + 1 : at + 5] == [
        "  ├ ◇ T1 fix  waiting  5m",
        "  ├ ● T1 review  1m",
        "  ├ ! T2 build  blocked  1h 04m",
        "  └ ● T4 build",
    ]
    assert "next" in lines[at + 5], lines


@pytest.mark.spec("Plan running line")
@pytest.mark.spec("TUI navigation")
def test_right_opens_a_worker_from_the_plans_and_left_goes_to_its_plan(world):
    agents = [agent("one", "t1"), agent("two", "t2", ticket="T2")]
    world.overview = answer(projects=[("alpha", [driven("plan-a", 9, agents=agents)])])
    world.output = "the second worker's last line"
    screen = world.screen()
    select(screen, "T2 build")

    screen.press("right")
    world.settle()

    assert shown(screen, "the second worker's last line")
    screen.press("left")
    assert "T2 build" in selected(screen)[0]
    screen.press("left")
    assert "plan-a" in selected(screen)[0]
    screen.press("left")
    assert "alpha" in selected(screen)[0]


@pytest.mark.spec("Plan running line")
def test_the_words_for_every_lead_start_in_one_column(world):
    states = ("working", "idle", "stopped", "gone")
    world.overview = answer(projects=[("alpha", [driven(state, 21, state) for state in states])])

    lines = [line.left for line in world.screen().frame(46, 60) if " lead " in line.left]

    assert len(lines) == 4, lines
    assert len({tui.cells(left[: left.index("lead")]) for left in lines}) == 1, lines


@pytest.mark.spec("Plan running line")
@pytest.mark.parametrize(
    ("kind", "lead", "word", "why"),
    [
        ("lead_pending", "stopped", "decision · 6m", "Its lead stopped without answering"),
        ("lead_pending", "gone", "decision · 6m", "Its lead stopped without answering"),
        ("driver_gone", "stopped", "driver stopped · 6m", "Its driver stopped, and its lead"),
    ],
)
def test_a_need_says_how_long_it_waits_and_what_the_lead_left_undone(world, kind, lead, word, why):
    world.overview = answer(
        projects=[("alpha", [driven("plan-a", 64, lead)])],
        needs=[need(kind, "alpha", "plan-a", ticket="T1", since=ago(6))],
    )

    lines = section(world.screen(), " ! NEEDS YOU   1")

    assert lines[0] == f"plan-a · T1  {word}", lines
    assert lines[1].startswith(f"  {why}"), lines


@pytest.mark.spec("Plan running line")
def test_an_open_plan_shows_its_lead_its_total_time_and_each_tickets_time(world):
    def ticket(name, state, *attempts, after=()):
        moments = [{"started_at": begun, "finished_at": end} for begun, end in attempts]
        found = {"id": name, "state": state, "attempts": moments}
        return {**found, "blocked_by": list(after), "delivers": f"what {name} does"}

    world.overview = answer(
        projects=[("alpha", [driven("plan-a", 125, agents=[agent("one", "t1")], done=1, total=4)])]
    )
    world.tickets = [
        # Its second attempt goes on: the time is the ticket's, not the attempt's.
        ticket("T1", "IN PROGRESS", (ago(21), ago(10)), (ago(9), None)),
        ticket("T2", "COMPLETE", (ago(100), ago(90)), (ago(89), ago(86))),
        ticket("T3", "TO-DO", after=("T1", "T2")),
        ticket("T4", "TO-DO", after=("T2",)),
        ticket("T5", "COMPLETE", (ago(100), None)),
    ]
    screen = world.screen()
    select(screen, "plan-a")
    screen.press("right")
    world.settle()

    lines = text(screen)

    assert lines[1] == "‹ plan-a  running"
    assert lines[3].endswith(" lead working  1 agent")
    assert lines[4].endswith("  1 of 4")
    assert lines[5] == "Total time  2h 05m"
    rows = [line.split() for line in lines if line[2:4] in ("T1", "T2", "T3", "T4", "T5")]
    assert [" ".join(row[1:]) for row in rows] == [
        "T1 in progress 21m",
        "T2 merged 14m",
        "T3 after T1",
        "T4 to-do",
        "T5 merged",
    ]


@pytest.mark.spec("Plan running line")
def test_the_time_of_a_finished_plan_stands_still(world):
    done = {**driven("plan-a", 90), "finished_at": ago(30), "state": "ACCEPTED"}
    done["awaiting_merge"] = [{"ticket": "archive", "pr": "https://github.com/a/b/pull/12"}]
    world.overview = answer(projects=[("alpha", [done])])
    screen = world.screen()
    assert shown(screen, "plan-a") == "! plan-a  1 to merge 0/2"
    select(screen, "plan-a")
    screen.press("right")
    world.settle()

    assert shown(screen, "Total time") == "Total time  1h 00m"


@pytest.mark.spec("Overview needs you")
def test_a_plan_that_does_not_load_is_red_in_its_row_and_nothing_waits(world):
    error = {"kind": "invalid_plan", "message": "cycle: T1 -> T2"}
    world.overview = answer(
        projects=[("alpha", [{**plan("plan-a"), "state": None, "tickets": None, "error": error}])]
    )
    screen = world.screen()

    row = next(line for line in screen.frame(46, 60) if "plan-a" in line.left)

    assert (row.left, row.right, row.style) == ("✕ plan-a", "load error", "bad")
    assert borders(screen) == {"dim"}


@pytest.mark.parametrize(
    ("minutes", "said"),
    [(0, "<1m"), (1, "1m"), (59, "59m"), (64, "1h 04m"), (1440, "1d 0h"), (3000, "2d 2h")],
)
@pytest.mark.spec("Plan running line")
def test_a_time_reads_in_at_most_two_units(minutes, said):
    assert tui.lasted(ago(minutes), NOW) == said


@pytest.mark.spec("TUI navigation")
def test_a_long_worker_output_opens_at_its_end_and_scrolls(world):
    world.overview = answer(projects=[("alpha", [plan("plan-a", agents=[agent("one", "t1")])])])
    world.output = "\n".join(f"line {number}" for number in range(100))
    screen = world.screen()
    select(screen, "plan-a")
    screen.press("enter")
    world.settle()
    select(screen, "one")
    screen.press("enter")
    world.settle()

    lines = text(screen, height=12)
    assert "line 99" in lines and "line 0" not in lines and len(lines) <= 12, lines

    for _ in range(100):
        screen.press("up")
        screen.frame(46, 12)
    assert "line 0" in text(screen, height=12)


@pytest.mark.spec("TUI actions")
@pytest.mark.parametrize(
    ("key", "intent", "command"),
    [
        ("p", "running", ("pause",)),
        ("d", "running", ("drain",)),
        ("r", "paused", ("resume",)),
        ("u", "running", ("quota", "all")),
    ],
)
def test_the_key_of_a_control_runs_that_one_control(world, key, intent, command):
    world.overview = answer(dispatcher=status(intent=intent))
    screen = world.screen()

    screen.press(key)
    world.settle()

    assert world.ran == [command]
    shown(screen, "done")


@pytest.mark.spec("TUI actions")
def test_a_refusal_shows_its_reason(world):
    world.refusal = "Agent sessions cannot change operator intent. Use a plain terminal."
    screen = world.screen()

    screen.press("p")
    world.settle()

    reason = " ".join(line.strip() for line in text(screen))
    assert world.ran == [("pause",)] and world.refusal in reason, reason

    # A route that a refresh could not read is a refusal too, though the command itself ran.
    world.refusal, world.collected = None, "collector-failed"
    screen.press("u")
    world.settle()

    shown(screen, "claude-code: collector-failed — Sign in again.", width=80)


@pytest.mark.spec("TUI actions")
def test_enter_on_a_held_triage_slot_reconciles_that_reservation(world):
    slots = [hold("first", number=1), hold("second", number=2)]
    world.overview = answer(
        dispatcher=status(*slots),
        needs=[need("held_slot", "acme/app", reservation="second")],
    )
    screen = world.screen()

    assert text(screen).count("↳ Reconcile slot  app #2") == 1
    select(screen, "#2")
    screen.press("enter")
    world.settle()

    assert world.ran == [("reconcile", "second")]
    shown(screen, "released")


@pytest.mark.spec("Offered actions")
@pytest.mark.parametrize("intent", ["paused", "draining"])
def test_a_halted_dispatcher_offers_resume_in_place_of_pause_and_drain(world, intent):
    world.overview = answer(dispatcher=status(intent=intent))
    screen = world.screen()

    assert shown(screen, "Dispatcher") == f"Dispatcher  {intent}"
    hints = " ".join(text(screen))
    assert "[r] resume" in hints and "[p] pause" not in hints and "[d] drain" not in hints, hints
    screen.press("p")
    screen.press("d")
    world.settle()
    assert world.ran == []


@pytest.mark.spec("Offered actions")
def test_a_running_dispatcher_offers_pause_and_drain_and_no_resume(world):
    screen = world.screen()

    hints = " ".join(text(screen))
    assert "[p] pause" in hints and "[d] drain" in hints and "[r] resume" not in hints, hints
    screen.press("r")
    world.settle()
    assert world.ran == []


@pytest.mark.spec("Offered actions")
def test_a_slot_that_is_not_a_triage_attempt_offers_no_release(world):
    world.overview = answer(
        dispatcher=status(hold("work", step="planning", number=3)),
        needs=[need("held_slot", "acme/app", reservation="work")],
    )
    screen = world.screen()

    assert "release" not in " ".join(text(screen)).lower()
    assert len([line for line in text(screen) if "#3" in line]) == 2
    for _ in range(5):
        screen.press("enter")
        screen.press("down")
    world.settle()
    assert world.ran == []


@pytest.mark.spec("Dispatcher TUI")
def test_controls_are_ready_while_the_first_project_scan_is_still_running(world):
    screen = tui.Screen(world.start, world.written.append)
    screen.refresh(queue=True)
    scan, finish = world.jobs.pop(0)
    old = scan()
    world.settle()
    assert "no active plans" not in " ".join(text(screen)) and IDLE not in world.written
    screen.press("p")
    shown(screen, "pause: running")
    world.overview = answer(dispatcher=status(intent="paused"))
    world.settle()
    finish(old, None)
    assert shown(screen, "Dispatcher") == "Dispatcher  paused"
    shown(screen, "no active plans")
    assert IDLE in world.written


@pytest.mark.spec("Dispatcher TUI")
def test_a_pause_is_visible_before_a_slow_project_scan_finishes(world, monkeypatch):
    screen = world.screen()
    screen.refresh()
    scan, finish = world.jobs.pop()
    old = scan()

    def unexpected():
        raise AssertionError("a command rediscovered projects")

    monkeypatch.setattr(overview, "overview", unexpected)
    screen.press("p")
    shown(screen, "pause: running")
    world.overview = answer(dispatcher=status(intent="paused"))
    world.settle()
    assert shown(screen, "Dispatcher") == "Dispatcher  paused"

    finish(old, None)
    world.settle()
    assert shown(screen, "Dispatcher") == "Dispatcher  paused"
    assert not screen.failure


@pytest.mark.spec("Dispatcher TUI")
def test_only_the_runs_are_read_between_two_readings_of_every_project(world, monkeypatch):
    """Reading every checkout starts hundreds of programs, which slows the run being watched."""
    read = []
    monkeypatch.setattr(overview, "overview", lambda: read.append("all") or world.overview)
    monkeypatch.setattr(
        overview, "runs_now", lambda last: read.append("runs") or last or world.overview
    )
    working = {**status(), "interactive_jobs": [job("a", "investigating")]}
    world.overview = answer(dispatcher=working)
    screen = world.screen()
    read.clear()

    def after(seconds):
        screen.tick(seconds)
        world.settle()

    after(0)
    after(0.5)
    assert read == ["runs"], "active jobs should be visible within half a second"
    for half in range(2, 241):
        after(half / 2)

    assert read.count("all") == 2 and read.count("runs") == 240
    read.clear()
    world.overview = answer()
    screen.refresh()
    world.settle()
    for second in range(121, 180):
        after(second)
    assert read == ["all"], "with no run there is nothing to read in between"


def following(world, monkeypatch, *states):
    """A screen that follows a run; each reading of the runs alone gives the next of `states`."""
    left = list(states)

    def runs_now(last):
        found = left.pop(0) if left else last["dispatcher"]
        if isinstance(found, Exception):
            raise found
        return {**last, "dispatcher": found}

    monkeypatch.setattr(overview, "overview", world.answer_overview)
    world.overview = answer(dispatcher=under_way())
    screen = world.screen()
    monkeypatch.setattr(overview, "runs_now", runs_now)
    screen.tick(0)
    return screen


def under_way(phase="investigating"):
    return {**status(), "interactive_jobs": [job("a", phase)]}


@pytest.mark.spec("Dispatcher TUI")
def test_a_status_that_could_not_be_read_is_read_again_as_soon_as_a_run_would_be(
    world, monkeypatch
):
    unread = {"error": "locked", "way_out": "wait"}
    screen = following(world, monkeypatch, unread, under_way("approval"))
    for second in (3, 6):
        screen.tick(second)
        world.settle()
    assert screen.answer["dispatcher"] == under_way("approval")


@pytest.mark.spec("Dispatcher TUI")
def test_a_start_whose_run_was_not_seen_yet_is_looked_for_without_waiting(world, monkeypatch):
    screen = following(world, monkeypatch, under_way())
    screen.answer, screen.starting = answer(), "listing"
    screen.tick(3)
    world.settle()
    assert screen.starting is None


@pytest.mark.spec("Dispatcher TUI")
def test_projects_that_could_not_be_read_are_said_to_be_old_until_they_are(world, monkeypatch):
    screen = following(world, monkeypatch, RuntimeError("late"))
    world.overview = RuntimeError("no projects")
    screen.tick(60)
    world.settle()
    for second in (63, 66):  # one reading of the runs fails, and the next does not
        screen.tick(second)
        world.settle()
        assert screen.failure
    world.overview = answer(dispatcher=under_way())
    screen.tick(120)
    world.settle()
    assert screen.failure is None


@pytest.mark.spec("Dispatcher TUI")
def test_one_reading_is_under_way_at_a_time_and_a_due_one_follows_it(world, monkeypatch):
    """A late reading of the runs would otherwise put the projects of an older one back."""
    screen = following(world, monkeypatch)
    screen.tick(3)
    for second in (6, 60, 63):
        screen.tick(second)
    assert len(world.jobs) == 1 and screen.again
    shown(screen, "loading the overview")
    world.settle()
    assert not (screen.loading or screen.again)


@pytest.mark.spec("TUI actions")
def test_a_refresh_never_moves_an_action_to_another_row(world):
    def slots(*names):
        return answer(dispatcher=status(*(hold(name, number=int(name)) for name in names)))

    world.overview = slots("1", "2")
    screen = world.screen()
    select(screen, "#2")

    world.overview = slots("3", "2", "1")
    screen.refresh()
    world.settle()
    assert ["#2" in left for left in selected(screen)] == [True]
    screen.press("enter")
    world.settle()
    assert world.ran == [("reconcile", "2")]

    world.ran.clear()
    world.overview = slots("3", "1")
    screen.refresh()
    world.settle()
    assert selected(screen) == []
    screen.press("enter")
    world.settle()

    assert world.ran == []
    shown(screen, "gone")


@pytest.mark.spec("TUI navigation")
def test_a_refresh_never_opens_another_plan_or_worker(world):
    def plans(*slugs):
        return answer(
            projects=[
                ("alpha", [plan(slug, agents=[agent(f"of-{slug}", f"t-{slug}")]) for slug in slugs])
            ]
        )

    world.overview = plans("plan-a", "plan-b")
    screen = world.screen()
    select(screen, "plan-b")

    world.overview = plans("plan-c", "plan-b", "plan-a")
    screen.refresh()
    world.settle()
    screen.press("enter")
    world.settle()
    select(screen, "of-plan-b")

    world.overview = plans("plan-a")
    screen.refresh()
    world.settle()
    world.read.clear()
    screen.press("enter")
    world.settle()

    assert world.read == []
    shown(screen, "gone")


@pytest.mark.spec("TUI navigation")
def test_a_need_row_never_opens_the_plan_of_a_repository_that_took_its_name(world):
    def of(repo):
        built = answer(
            projects=[("app", [plan("plan-a")])], needs=[need("driver_gone", "app", "plan-a")]
        )
        built["projects"][0]["repo"] = repo
        return built

    world.overview = of("/first/app")
    screen = world.screen()
    assert selected(screen) == ["plan-a"]

    world.overview = of("/second/app")
    screen.refresh()
    world.settle()
    screen.press("enter")
    world.settle()

    assert world.read == []
    shown(screen, "gone")


@pytest.mark.spec("TUI program status")
@pytest.mark.parametrize(
    ("needs", "holds", "report"),
    [
        ([need("driver_gone", "alpha", "plan-a")], [hold("a")], BLOCKED),
        ([], [hold("a")], WORKING),
        ([], [], IDLE),
    ],
    ids=["blocked", "working", "idle"],
)
def test_the_program_status_says_whether_the_operator_is_needed(world, needs, holds, report):
    world.overview = answer(needs=needs, dispatcher=status(*holds))
    screen = world.screen()

    screen.refresh()
    world.settle()

    assert world.written == [report]


def job(assignment, phase, *, number=7, route="claude-code"):
    return {
        "assignment_id": assignment,
        "repository": "acme/app",
        "number": number,
        "route": route,
        "phase": phase,
    }


def triage(*jobs, holds=(), needs=()):
    """An answer whose dispatcher runs these jobs; `needs` names (kind, job) pairs."""
    asked = [
        {
            **need(f"triage_{kind}", one["repository"], ticket=f"#{one['number']}"),
            "assignment_id": one["assignment_id"],
        }
        for kind, one in needs
    ]
    return answer(needs=asked, dispatcher={**status(*holds), "interactive_jobs": list(jobs)})


def refreshed(screen, world, overview_answer):
    world.overview = overview_answer
    screen.refresh()
    world.settle()


@pytest.mark.spec("Herdr triage visibility")
@pytest.mark.parametrize("route, provider", [("claude-code", "Claude"), ("pi-openai", "Pi")])
def test_a_healthy_triage_job_reads_as_working_and_only_its_approval_needs_you(
    world, route, provider
):
    world.overview = answer()
    screen = world.screen()
    held = {**hold("a"), "route": route, "address": None}

    for phase, word in (
        ("preparing", "preparing"),
        ("collecting", "collecting evidence"),
        ("investigating", "investigating"),
    ):
        running = job(held["assignment_id"], phase, route=route)
        refreshed(screen, world, triage(running, holds=[held]))

        assert run_rows(screen) == ["⣦⡀ app #7", f"   Triage · {word}  {provider}"], phase
        assert "release" not in " ".join(text(screen)).lower(), "no Release stands for a shutdown"
        assert "✓ Nothing needs you" in text(screen), phase
        assert world.written[-1] == WORKING, phase

    waiting = job("b", "approval", number=8, route=route)
    refreshed(screen, world, triage(waiting, needs=[("approval", waiting)]))

    assert " ! NEEDS YOU   1" in text(screen)
    assert run_rows(screen)[:2] == [
        "app #8  Triage",
        "  It starts once you approve what it",
    ]
    assert world.written[-1] == BLOCKED


def run_rows(screen, **size):
    """The rows of the runs, by level, without the headings of the levels."""
    lines = text(screen, **size)
    heads = (" ! NEEDS YOU", "Ready for you", "Working", "Recent", "✓ Nothing needs you")
    start = next(at for at, line in enumerate(lines) if line.startswith(heads))
    ends = (at for at, line in enumerate(lines) if line.startswith(("→ Next", "Actions", "╰")))
    rows = lines[start : next(at for at in ends if at > start)]
    return [row for row in rows if row and not row.startswith(heads)]


@pytest.mark.spec("Herdr triage visibility")
@pytest.mark.spec("Triage runs")
def test_runs_that_are_over_stand_with_their_issue_each_with_its_own_outcome(world):
    # The same issue again and again: every name is reused, each assignment keeps its own outcome.
    ended = [job(f"was-{phase}", phase) for phase in ("completed", "failed", "cancelled")]
    kept, stuck = {**job("kept", "completed"), "result": 1}, job("stuck", "blocked")
    now = job("now", "investigating")
    world.overview = triage(now, stuck, kept, *ended, needs=[("blocked", stuck)])
    screen = world.screen()
    assert run_rows(screen) == [
        "app #7  Triage",
        "  It ended, and its place could not be",
        "  freed.",
        "⣦⡀ app #7",
        "   Triage · investigating  Claude",
    ], "an issue that stands above is not told of again"

    world.overview = triage(kept, *ended)
    screen = world.screen()
    assert unfold(world, screen) == ["✓ Triage  proposal · Claude", "▸ 3 earlier"]
    select(screen, "3 earlier")
    screen.press("right")
    assert ran_rows(screen) == [
        "✓ Triage  proposal · Claude",
        "▾ 3 earlier",
        "✓ Triage  completed · Claude",
        "✕ Triage  failed · Claude",
        "○ Triage  cancelled · Claude",
    ]
    screen.press("enter")
    assert ran_rows(screen) == ["✓ Triage  proposal · Claude", "▸ 3 earlier"]
    assert world.ran == world.read == [], "no terminal is opened or controlled"


@pytest.mark.spec("Triage runs")
def test_finished_issues_are_cleared_from_the_main_screen_and_stay_readable(world, tmp_path):
    done, failed = {**job("done", "completed"), "result": 1}, job("was-failed", "failed", number=6)
    waits = {**job("waits", "completed", number=8), "result": 1, "update": HELD}
    # A later run of its issue replaced what this one proposed, so it waits for nobody.
    replaced = {**job("replaced", "completed"), "result": 1, "update": HELD}
    runs = (waits, done, replaced, failed)
    going_on = job("now", "investigating", number=9)
    world.overview = triage(going_on, *runs, needs=[("held", waits)])
    screen, other = (world.screen(folds=tmp_path / "folds.json") for _ in range(2))
    asks = ["◆  app #8", "   Triage · result to approve"]
    going = ["⣦⡀ app #9", "   Triage · investigating  Claude"]
    ended = ["#7     app", "       ✓ Triage", "#6     app", "       ✕ Triage"]
    assert run_rows(screen) == [*asks, *going, *ended]
    assert "↳ Clear  2 finished" in text(screen)

    select(screen, "Clear")
    screen.press("enter")

    assert run_rows(screen) == [*asks, *going, "▸ 2 in History"], "what goes on or waits stays"
    assert screen.views[-1].selected == ("history",), "the next key acts on what is there"
    assert not [row for row in text(screen) if "↳ Clear" in row], "nothing is left to clear"
    assert world.ran == [], "nothing of a run is changed"
    other._fold("/repos/alpha")  # a second screen, open since before, takes nothing back
    again = world.screen(folds=tmp_path / "folds.json")
    assert run_rows(again) == [*asks, *going, "▸ 2 in History"]
    refreshed(again, world, triage(going_on, *runs, needs=[("held", waits), ("held", done)]))
    assert "◆  app #7" in run_rows(again) and "▸ 1 in History" in run_rows(again), "it waits now"

    new = {**job("new", "completed", number=10), "result": 1}
    refreshed(again, world, triage(new, done, failed))
    assert run_rows(again) == ["#10    app", "       ✓ Triage", "▸ 2 more"]
    select(again, "2 more")
    again.press("right")
    assert unfold(world, again) == ["✓ Triage  proposal · Claude"], "its result still opens"


@pytest.mark.spec("Herdr triage visibility")
def test_a_slot_held_after_its_run_ended_is_still_the_operators_to_reconcile(world):
    held = {**hold("a"), "assignment_id": "was-failed"}
    world.overview = triage(job("was-failed", "failed"), holds=[held])
    screen = world.screen()

    select(screen, "↳ Reconcile slot app #7")
    screen.press("enter")
    world.settle()

    assert world.ran == [("reconcile", "a")]


@pytest.mark.spec("Interactive assignment settlement")
def test_the_screen_frees_the_slot_of_a_run_that_died_and_shows_it(world, monkeypatch):
    dead = {**job("was-running", "blocked"), "held": True}
    world.overview = triage(dead, holds=[{**hold("a"), "assignment_id": "was-running"}])
    tries = []

    def free():
        tries.append(world.now)
        if len(tries) < 3:
            return None  # not proven yet
        world.overview = triage(job("was-running", "failed"))
        return ["triage-x"]

    monkeypatch.setattr(overview, "free_dead", free)
    screen = world.screen()
    assert len(tries) == 1 and "Reconcile slot" in "\n".join(text(screen))
    screen.refresh()
    world.settle()
    assert len(tries) == 1, "not at every look"
    for _ in range(2):
        world.now += tui.FREE_SECONDS
        screen.refresh()
        world.settle()
    assert len(tries) == 3 and "Reconcile slot" not in "\n".join(text(screen))
    assert "gave its slot back" in screen.notice and "container delete triage-x" in screen.notice


@pytest.mark.spec("Interactive assignment settlement")
def test_a_screen_without_a_dead_run_asks_for_no_slot(world, monkeypatch):
    monkeypatch.setattr(overview, "free_dead", lambda: pytest.fail("nothing died"))
    world.overview = triage(
        {**job("runs", "investigating"), "held": True}, {**job("over", "failed"), "held": False}
    )
    world.screen()


def hc(monkeypatch, listed, said=""):
    """`hc` answering for one terminal; returns the commands that ran."""
    ran = []

    def run_command(argv, timeout):
        ran.append(argv[1])
        return json.dumps(listed) if argv[1] == "get" else said

    monkeypatch.setattr(tui, "run_command", run_command)
    monkeypatch.setattr(overview, "terminal_at", lambda address: ran.append("get") or listed)
    return ran


def ran_rows(screen):
    """What ran on the issue that is open."""
    lines = text(screen)
    start = next(at for at, line in enumerate(lines) if line.startswith("What ran on it")) + 1
    return lines[start : lines.index("", start)]


def unfold(world, screen, number=7):
    """Opens the issue whose runs are over; what ran on it."""
    select(screen, f"#{number}")
    screen.press("enter")
    world.settle()
    return ran_rows(screen)


def over(assignment, phase, *, minutes=30, **more):
    """A run that is over after four minutes, and what `hc` says of the terminal it had."""
    until = NOW - 60 * minutes
    times = {"began_at": until - 240, "ended_at": until}
    ended = {**job(assignment, phase), "ran_at": "t9", **times, **more}
    return ended, {"name": triage_terminal.child_name(ended), "state": "finished"}


@pytest.mark.spec("Triage runs")
@pytest.mark.spec("Text reader")
@pytest.mark.spec("Operate one investigation in Herdr")
@pytest.mark.spec("Attended Pi delivery")
def test_a_run_with_a_proposal_opens_to_read_it_and_its_conversation(world, monkeypatch):
    kept, terminal = over("kept", "completed", result=1)
    hc(monkeypatch, terminal, "Pi looked around\nagent-dispatcher: done")
    monkeypatch.setattr(tui, "read_result", lambda assignment: f"# {assignment}")
    world.overview = triage(kept)
    screen = world.screen()
    (row,) = unfold(world, screen)
    assert row.startswith("✓ Triage  proposal · Claude  ")

    select(screen, "✓ Triage")
    screen.press("right")
    world.settle()

    assert shown(screen, "✓ completed").endswith("  30m ago")
    assert shown(screen, "ran for 4m") and "Why it ended" not in text(screen)
    assert selected(screen) == ["↳ Read whole report app #7"]
    screen.press("right")
    screen.press("down")
    screen.press("enter")
    assert world.paged == [
        ("# kept", "markdown"),
        ("Pi looked around\nagent-dispatcher: done", "txt"),
    ]
    screen.press("left")
    assert "✓ Triage" in selected(screen)[0]
    assert world.ran == []


@pytest.mark.spec("Triage runs")
def test_a_run_without_a_proposal_says_why_it_ended(world, monkeypatch):
    failed, terminal = over("failed", "failed")
    ran = hc(monkeypatch, terminal, "Review?\nagent-dispatcher: Launch denied: no quota.\n")
    world.overview = triage(failed)
    screen = world.screen()
    unfold(world, screen)
    select(screen, "✕ Triage")
    screen.press("enter")
    world.settle()

    lines = text(screen)
    assert lines[lines.index("Why it ended") + 1] == "Launch denied: no quota."
    assert not [line for line in lines if "Read whole report" in line]

    # What is over does not change, so it is read once.
    before = list(ran)
    screen.refresh()
    world.settle()
    assert ran == before


@pytest.mark.spec("Triage runs")
@pytest.mark.parametrize("name", ["a-replacement", None])
def test_a_terminal_that_is_not_the_runs_shows_nothing_and_the_proposal_stays(
    world, monkeypatch, name
):
    unknown = {"began_at": None, "ended_at": None}
    kept, terminal = over("kept", "completed", result=1, **unknown)
    ran = hc(monkeypatch, {**terminal, "name": name}, "someone else's words")
    monkeypatch.setattr(tui, "read_result", lambda assignment: f"# {assignment}")
    world.overview = triage(kept)
    screen = world.screen()
    assert unfold(world, screen) == ["✓ Triage  proposal · Claude"]

    select(screen, "✓ Triage")
    screen.press("enter")
    world.settle()

    assert "read" not in ran
    said = " ".join(text(screen))
    assert "no longer this run's" in said and "Read conversation" not in said
    screen.press("enter")
    assert world.paged == [("# kept", "markdown")]


HELD = {"state": "held", "reason": "it needs your decision", "added": [], "next_step": False}


@pytest.mark.spec("Issue update after triage")
@pytest.mark.parametrize(
    ("verb", "leave"), [("Approve", False), ("Leave the issue as it is", True)]
)
def test_a_held_proposal_is_settled_from_what_needs_you(world, monkeypatch, verb, leave):
    kept, terminal = over("kept", "completed", result=1)
    hc(monkeypatch, terminal, "words")
    settled = []
    monkeypatch.setattr(
        tui, "settle_result", lambda *asked, **how: settled.append((asked, how)) or "done"
    )
    held = {**kept, "update": HELD}
    world.overview = answer(
        needs=[
            {**need("triage_held", "acme/app", ticket="#7"), "assignment_id": kept["assignment_id"]}
        ],
        dispatcher={**status(), "interactive_jobs": [held]},
    )
    offering(world, monkeypatch)
    screen = world.screen()
    assert run_rows(screen) == ["◆  app #7", "   Triage · result to approve"]

    select(screen, "app #7")
    screen.press("enter")
    world.settle()
    said = " ".join(text(screen))
    assert "it needs your decision" in said and "Answer and continue" not in said
    assert "Approve this result?" in said and "not on GitHub yet" in said
    select(screen, f"↳ {verb}")
    screen.press("enter")
    assert not world.jobs, "the Enter that opened it, pressed twice, settles nothing"
    world.now += tui.TWICE_SECONDS
    select(screen, f"↳ {verb}")
    screen.press("enter")
    world.settle()

    assert settled == [(("/plans", "kept"), {"leave": leave})]


def asking(world, monkeypatch, said, *, running=(), update=HELD, **quotas):
    """The card of a run whose proposal asks the operator something, who then types `said`."""
    kept, terminal = over("kept", "completed", result=1, route="pi-openai")
    hc(monkeypatch, terminal, "words")
    needs = [{**need("triage_held", "acme/app", ticket="#7"), "assignment_id": "kept"}]
    jobs = [*running, {**kept, "update": update, "asks": True}]
    world.overview = answer(needs=needs, dispatcher={**ready(**quotas), "interactive_jobs": jobs})
    offering(world, monkeypatch)
    noted = []
    monkeypatch.setattr(tui, "ask", lambda assignment, agent, company: said)
    monkeypatch.setattr(interactive_result, "note_answer", lambda *answered: noted.append(answered))
    screen = world.screen()
    assert any("your decision" in line for line in text(screen))
    select(screen, "app #7")
    screen.press("enter")
    world.settle()
    if update["state"] == "updated":
        shown = " ".join(text(screen))
        assert "↳ Approve" not in shown and "Leave the issue as it is" not in shown
        assert "Updated on GitHub" in shown and "Dismiss question" in shown
    select(screen, "↳ Answer and continue")
    screen.press("enter")
    world.settle()
    return screen, noted


@pytest.mark.spec("Answer to a held decision")
@pytest.mark.parametrize("posted", [False, True])
def test_an_answer_starts_the_same_agent_again_at_one_word(world, monkeypatch, posted):
    update = (
        {
            **HELD,
            "state": "updated",
            "reason": "",
            "added": ["needs-decision"],
            "pending_decision": True,
        }
        if posted
        else HELD
    )
    _, noted = asking(world, monkeypatch, "Keep it.", update=update)
    assert noted == [("kept", "Keep it.")]
    assert world.ran == [("pi-openai", "/plans", "acme/app#7")]
    assert [start["issue"] for start in world.chosen] == ["acme/app#7"], "typing it approves it"


@pytest.mark.spec("Answer to a held decision")
def test_the_question_is_shown_whole_and_inert_before_it_is_answered(monkeypatch, capsys):
    kept = {
        "issue": {"repository": "acme/app", "number": 7},
        "next_step": "Keep the \u202eheader?",
        "open_questions": ["And the footer?"],
    }
    monkeypatch.setattr(interactive_result, "reopen", {"kept": kept}.get)
    monkeypatch.setattr(tui, "lent", contextlib.nullcontext)
    monkeypatch.setattr(tui.curses, "COLS", 60, raising=False)
    monkeypatch.setattr(writing, "written", lambda heading, *_: print(heading(60)) or "Both.")
    assert tui.ask("kept", "Pi", "OpenAI") == "Both."
    said = " ".join(capsys.readouterr().out.split())
    assert "acme/app#7 asks you 1. Keep the \\u202eheader? 2. And the footer?" in said
    assert "goes to OpenAI" in said


@pytest.mark.spec("Answer to a held decision")
def test_a_question_that_comes_back_says_an_answer_is_kept(world, monkeypatch):
    kept, terminal = over("kept", "completed", result=1)
    hc(monkeypatch, terminal, "words")
    needs = [{**need("triage_held", "acme/app", ticket="#7"), "assignment_id": "kept"}]
    held = {**kept, "update": HELD, "asks": True, "answered": True}
    world.overview = answer(needs=needs, dispatcher={**ready(), "interactive_jobs": [held]})
    offering(world, monkeypatch)
    screen = world.screen()
    select(screen, "app #7")
    screen.press("enter")
    world.settle()
    assert "Your answer is kept" in " ".join(text(screen))


@pytest.mark.spec("Answer to a held decision")
def test_an_empty_answer_changes_nothing(world, monkeypatch):
    screen, noted = asking(world, monkeypatch, "")
    assert (noted, world.ran) == ([], [])
    assert "Nothing was answered" in " ".join(text(screen))


@pytest.mark.spec("Answer to a held decision")
@pytest.mark.spec("Operator override")
def test_an_answer_past_a_limit_is_kept_and_its_run_asks_first(world, monkeypatch):
    _, noted = asking(world, monkeypatch, "Keep it.", pi_openai=STALE)
    assert noted and world.ran == [("pi-openai", "/plans", "acme/app#7")]
    assert world.chosen == [], "only its own approval passes a limit"


@pytest.mark.spec("Answer to a held decision")
@pytest.mark.parametrize("why", ["busy", "not-installed"])
def test_an_answer_that_agent_cannot_take_now_is_kept_for_later(world, monkeypatch, why):
    if why == "busy":
        busy = job("other", "investigating", number=8, route="pi-openai")
        screen, noted = asking(world, monkeypatch, "Keep it.", running=[busy])
    else:
        world.agents = {"claude-code": None, "pi-openai": tui.NOT_INSTALLED}
        screen, noted = asking(world, monkeypatch, "Keep it.")
    assert noted and world.ran == []
    said = " ".join(text(screen))
    assert "answer is kept" in said and "Investigate again" in said


@pytest.mark.spec("Issue update after triage")
@pytest.mark.parametrize("asked", [True, False], ids=["no-queue-yet", "a-later-run-replaced-it"])
def test_what_cannot_be_applied_now_is_not_offered(world, monkeypatch, asked):
    kept, terminal = over("kept", "completed", result=1)
    hc(monkeypatch, terminal, "words")
    needs = [{**need("triage_held", "acme/app", ticket="#7"), "assignment_id": "kept"}]
    jobs = {**status(), "interactive_jobs": [{**kept, "update": HELD}]}
    world.overview = answer(needs=needs if asked else [], dispatcher=jobs)
    if not asked:
        offering(world, monkeypatch)
    screen = world.screen()
    if not asked:
        unfold(world, screen)
    select(screen, "app #7" if asked else "✓ Triage")
    screen.press("enter")
    world.settle()
    said = " ".join(text(screen))
    assert "↳ Approve" not in said and "it needs your decision" in said
    assert ("Leave the issue as it is" in said) == asked
    assert ("once the triage queue is read" in said) == asked


@pytest.mark.spec("Issue update after triage")
def test_an_applied_proposal_says_so_and_offers_nothing_to_settle(world, monkeypatch):
    kept, terminal = over("kept", "completed", result=1)
    hc(monkeypatch, terminal, "words")
    done = {"state": "updated", "reason": "", "added": ["bug"], "next_step": True}
    world.overview = triage({**kept, "update": done})
    offering(world, monkeypatch)
    screen = world.screen()
    assert unfold(world, screen)[0].startswith("✓ Triage  updated · Claude")
    select(screen, "✓ Triage")
    screen.press("enter")
    world.settle()
    said = " ".join(text(screen))
    assert "added bug" in said and "↳ Approve" not in said and "Leave the issue" not in said


@pytest.mark.spec("Triage runs")
@pytest.mark.parametrize(
    ("left", "read"),
    [
        ("proposal", (0, "# kept", "markdown")),
        (
            "words",
            (
                0,
                "Launch denied: no quota.\n\nReview?\nagent-dispatcher: Launch denied: no quota.",
                "txt",
            ),
        ),
        ("nothing", (2, "that terminal is no longer this run's, so nothing was read", "txt")),
        ("running", (2, "This run is not over.", "txt")),
        ("unlisted", (2, "No triage run is listed as kept.", "txt")),
    ],
)
def test_a_run_opens_by_its_assignment_in_the_reader_alone(monkeypatch, left, read):
    phase = {"proposal": "completed", "running": "investigating"}.get(left, "failed")
    ended = {**job("kept", phase), "address": "t9", "result": int(left == "proposal")}
    name = "a-replacement" if left == "nothing" else triage_terminal.child_name(ended)
    hc(monkeypatch, {"name": name}, "Review?\nagent-dispatcher: Launch denied: no quota.")
    listed = [] if left == "unlisted" else [ended]
    monkeypatch.setattr(controls, "request", lambda _action: {"interactive_jobs": listed})
    monkeypatch.setattr(tui, "read_result", lambda assignment: f"# {assignment}")
    shown = []
    monkeypatch.setattr(
        reading, "show", lambda text, language, _room: shown.append((text, language))
    )

    code = cli.main(["triage-result", "kept", "--read"])
    assert [(code, *each) for each in shown] == [read]


@pytest.mark.spec("Text reader")
@pytest.mark.spec("TUI navigation")
def test_a_plan_opens_its_two_files_in_the_reader(world, tmp_path):
    at = tmp_path / "plan.yaml"
    at.write_text("schema: plan/2\n", encoding="utf-8")
    world.overview = answer(projects=[("alpha", [{**plan("plan-a"), "path": str(at)}])])
    screen = world.screen()
    select(screen, "plan-a")
    screen.press("enter")
    world.settle()

    select(screen, "↳ Read plan plan.yaml")
    screen.press("right")
    assert world.paged == [("schema: plan/2\n", "yaml")]

    # A brief that is not there says so, and the plan stays open.
    screen.press("up")
    assert selected(screen) == ["↳ Read brief brief.md"]
    screen.press("enter")
    assert "No such file" in " ".join(text(screen)) and len(world.paged) == 1
    (tmp_path / "brief.md").write_text("# Why\n", encoding="utf-8")
    screen.press("enter")
    assert world.paged[1] == ("# Why\n", "markdown")
    assert "No such file" not in " ".join(text(screen))


def open_job(assignment="a", phase="investigating", address="t9"):
    return {**job(assignment, phase), "address": address, "child": "claude-app-7-abc123"}


@pytest.mark.spec("Herdr triage visibility")
def test_a_running_triage_opens_and_offers_only_its_verified_session(world, monkeypatch):
    monkeypatch.setattr(tui, "foreground", lambda *args: world.ran.append(args))
    legacy = {**hold("old", number=8), "address": None}
    world.overview = triage({**open_job(), "title": "Taps are missed"}, holds=[legacy])
    screen = world.screen()
    select(screen, "app #7")
    screen.press("enter")
    world.settle()
    said = " ".join(text(screen))
    assert "Taps are missed" in said and "Needs you  nothing" in said
    select(screen, "↳ Open its conversation")
    screen.press("enter")
    assert world.ran == [("attach", "t9", "claude-app-7-abc123")]

    # Without its verified address there is nothing to open, and over it says how it went.
    refreshed(screen, world, triage(open_job(address=None), holds=[legacy]))
    assert "Open its conversation" not in " ".join(text(screen)) and shown(screen, "↳ Stop")
    refreshed(screen, world, triage(open_job(phase="completed", address=None), holds=[legacy]))
    assert shown(screen, "✓ completed") and "↳ Stop" not in " ".join(text(screen))
    refreshed(screen, world, triage(holds=[legacy]))
    assert shown(screen, "no longer listed")
    screen.press("escape")

    # A legacy hold without an address keeps its release, as before.
    world.ran.clear()
    select(screen, "app #8")
    screen.press("enter")
    world.settle()
    assert world.ran == [("reconcile", "old")]


@pytest.mark.spec("Quiet triage notifications")
def test_triage_progress_and_completion_never_report_blocked(world):
    screen = world.screen()
    for phase in ("preparing", "collecting", "investigating", "completed"):
        running = {**job("a", phase), "open_questions": ["is it a bug?"]}
        refreshed(screen, world, triage(running))

    assert world.written == [IDLE, WORKING, IDLE]


@pytest.mark.spec("Quiet triage notifications")
def test_a_triage_event_that_recurs_alerts_only_once(world):
    asked = job("a", "approval")
    approval = triage(asked, needs=[("approval", asked)])
    resumed = triage(job("a", "investigating"))
    stuck = job("a", "blocked")
    blocker = triage(stuck, needs=[("blocked", stuck)])
    unread = answer(dispatcher={"error": "storage is unavailable", "way_out": "check it"})
    world.overview = approval
    screen = world.screen()

    # The same event again says nothing new; another event of the same job does, once.
    for current in (resumed, approval, blocker, unread, blocker):
        refreshed(screen, world, current)

    assert world.written == [BLOCKED, WORKING, BLOCKED]

    # A proposal that waits is an event of its own, and alerts once too.
    world.written.clear()
    waits = {**need("triage_held", "acme/app", ticket="#7"), "assignment_id": "a"}
    kept = {**job("a", "completed"), "result": 1, "update": HELD}
    held = answer(needs=[waits], dispatcher={**status(), "interactive_jobs": [kept]})
    for current in (resumed, held, unread, held, resumed, held):
        refreshed(screen, world, current)
    assert world.written == [WORKING, DONE, WORKING, IDLE]

    # What else needs the operator still alerts.
    world.written.clear()
    refreshed(screen, world, resumed)
    refreshed(screen, world, answer(needs=[need("driver_gone", "alpha", "plan-a")]))
    assert world.written == [WORKING, BLOCKED]


@pytest.mark.spec("TUI program status")
def test_a_failed_overview_keeps_the_reported_state_and_a_change_is_reported(world):
    world.overview = answer(needs=[need("driver_gone", "alpha", "plan-a")])
    screen = world.screen()

    for current in (RuntimeError("unreadable"), answer()):
        world.overview = current
        screen.refresh()
        world.settle()

    assert world.written == [BLOCKED, IDLE]


PICKED = {"repository": "acme/app", "number": 7}
CHOSEN = "triage-" + "c" * 32


def offering(world, monkeypatch, *, triage=PICKED):
    """The triage queue shows an issue, and what Enter would start is written down instead."""
    world.queue = {"queue": {"workspace": "/plans", "next": None, "triage": triage, "by_step": {}}}

    def started(*args, opened=lambda assignment: None, any_open=False, asks=False):
        world.ran.append(args)
        world.any_open.append(any_open)
        opened(CHOSEN)

    monkeypatch.setattr(tui, "start_agent", started)
    monkeypatch.setattr(tui, "answer_choice", lambda start, over: world.chosen.append(start) or "")


def ready(**providers):
    """Both providers eligible, apart from the quotas given."""
    shown_status = status()
    for name, provider in shown_status["providers"].items():
        provider["quota"] = providers.get(
            name.replace("-", "_"), {"state": "eligible", "available": True, "reason": "eligible"}
        )
    return shown_status


STALE = {"state": "unknown", "available": False, "reason": "sample-stale"}


@pytest.mark.spec("Start and review in Dispatcher")
@pytest.mark.spec("Operator override")
@pytest.mark.parametrize("provider, agent", [("claude-code", "Claude"), ("pi-openai", "Pi")])
def test_an_agent_a_limit_holds_is_still_offered_anyway_and_enter_is_never_retargeted(
    world, monkeypatch, provider, agent
):
    offering(world, monkeypatch)
    held = ready(**{provider.replace("-", "_"): STALE})
    world.overview = answer(dispatcher=held)
    screen = world.screen(menu="Investigate")
    said = " ".join(text(screen))
    assert f"Review {agent} limit  Quota stale" in said
    assert "↳ Refresh quota  [u]" in text(screen)
    other = {"Claude": "Pi", "Pi": "Claude"}[agent]
    assert any(f"↳ Run {other}" in line for line in text(screen)), "the other agent is not held"

    select(screen, f"↳ Review {agent} limit")
    assert "Review only" in " ".join(text(screen)) and "one run" in " ".join(text(screen))
    # The limit is gone by the time Enter is pressed, so the row it was meant for is too.
    refreshed(screen, world, answer(dispatcher=ready()))
    screen.press("enter")
    world.settle()
    assert world.ran == []

    # Nor does a limit that comes up turn the plain row into the one that passes it.
    screen = world.screen(menu="Investigate")
    select(screen, f"↳ Run {agent}")
    refreshed(screen, world, answer(dispatcher=held))
    screen.press("enter")
    world.settle()
    assert world.ran == []

    screen = world.screen(menu="Investigate")
    select(screen, f"↳ Review {agent} limit")
    screen.press("enter")
    world.settle()
    assert world.ran == [(provider, "/plans", "acme/app#7")]


@pytest.mark.spec("Operator override")
@pytest.mark.parametrize(
    "held, reason",
    [
        ({"intent": "paused"}, "paused"),
        ({"intent": "draining"}, "draining"),
        ({"busy": True}, "another job runs"),
    ],
)
def test_a_pause_or_a_running_job_leaves_both_agents_offered_anyway(
    world, monkeypatch, held, reason
):
    offering(world, monkeypatch)
    now = ready()
    now["operator_intent"] = held.get("intent", "running")
    now["unresolved_operations"] = [hold("other", number=8)] if held.get("busy") else []
    world.overview = answer(dispatcher=now)

    for menu in ("Investigate", "Check"):
        lines = text(world.screen(debug=True, menu=menu), width=72)
        for agent in ("Claude", "Pi"):
            assert f"  ↳ Review {agent} limit  {reason}" in lines


MENUS = pytest.mark.spec("Agent menus")


@MENUS
def test_an_action_opens_to_the_installed_agents_and_folds_back(world, monkeypatch):
    offering(world, monkeypatch)
    world.overview = answer(dispatcher=ready())
    screen = world.screen()
    assert "▸ Investigate  app #7" in text(screen)
    assert not any("↳ Run Claude" in line or "↳ Run Pi" in line for line in text(screen))

    select(screen, "Investigate")
    screen.press("enter")
    lines = text(screen)
    at = lines.index("▾ Investigate  app #7")
    assert lines[at + 1 : at + 3] == ["  ↳ Run Claude  Anthropic", "  ↳ Run Pi  OpenAI"]

    select(screen, "↳ Run Pi")
    screen.press("left")
    assert "▸ Investigate  app #7" in text(screen)
    assert selected(screen) == ["▸ Investigate"], "the cursor is back on the action"
    assert world.ran == []


@MENUS
def test_only_installed_agents_are_listed(world, monkeypatch):
    offering(world, monkeypatch)
    world.overview = answer(dispatcher=ready())
    absent = "Triage attempt denied: guest-unprepared; no volume"
    world.agents = {"claude-code": "service-unavailable; start it", "pi-openai": absent}
    lines = text(world.screen(menu="Investigate"))
    assert "  ↳ Run Claude  Anthropic" in lines, (
        "one that cannot start right now is still installed"
    )
    assert not any("↳ Run Pi" in line for line in lines)

    world.agents = {"claude-code": absent, "pi-openai": absent}
    lines = text(world.screen())
    assert not any("Investigate" in line for line in lines)
    assert "--prepare-claude" in " ".join(lines), "it says how to install one"


@MENUS
def test_checks_are_shown_only_when_debugging(world, monkeypatch):
    offering(world, monkeypatch)
    world.overview = answer(dispatcher=ready())
    assert not any("Check" in line for line in text(world.screen()))

    screen = world.screen(debug=True, menu="Check")
    select(screen, "↳ Pi")
    screen.press("enter")
    world.settle()
    assert world.ran == [("pi-openai", "/plans", None)]


@MENUS
def test_the_tui_command_passes_its_debug_option_to_the_screen(monkeypatch):
    built = []
    monkeypatch.setattr(tui.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(tui.sys, "stdout", SimpleNamespace(isatty=lambda: True, fileno=lambda: 1))
    monkeypatch.setattr(tui.curses, "wrapper", lambda loop, screen, results: built.append(screen))
    assert [cli.main(["tui"]), cli.main(["tui", "--debug"])] == [0, 0]
    assert [screen.debug for screen in built] == [False, True]


@MENUS
def test_agents_that_cannot_be_read_are_all_listed_and_right_starts_none(world, monkeypatch):
    offering(world, monkeypatch)
    world.overview = answer(dispatcher=ready())

    def unread():
        raise controls.ControlError("no launcher")

    monkeypatch.setattr(controls, "agents", unread)
    screen = world.screen(menu="Investigate")
    for agent in ("Claude", "Pi"):
        select(screen, f"↳ Run {agent}")
        screen.press("right")
        world.settle()
    assert world.ran == []


@MENUS
def test_each_agent_is_asked_whether_its_own_guest_is_prepared(monkeypatch):
    for route, client in interactive_launch.CLIENTS.items():
        monkeypatch.setattr(client, "unavailable", lambda route=route: f"why {route}")
    assert controls.agents() == {r: f"why {r}" for r in ("claude-code", "pi-openai")}


@pytest.mark.spec("One conversation per agent")
def test_an_agent_with_an_open_conversation_is_not_offered_a_second_one(world, monkeypatch):
    offering(world, monkeypatch)
    now = ready()
    now["interactive_jobs"] = [dict(open_job(), route="claude-code")]
    world.overview = answer(dispatcher=now)

    screen = world.screen(menu="Investigate")

    assert "  ↳ Claude  conversation open" in text(screen)
    with pytest.raises(AssertionError, match="cannot be selected"):
        select(screen, "↳ Claude")
    select(world.screen(menu="Investigate"), "↳ Run Pi")


@pytest.mark.spec("Provider parity")
@pytest.mark.parametrize(
    "provider, route",
    [
        ("claude-code", "claude-code/claude-sonnet-5-6@high"),
        ("pi-openai", "pi-openai/openai-codex/gpt-6.1-sol@high"),
    ],
)
@pytest.mark.parametrize(
    "issue, step", [(None, ["--check"]), ("acme/app#7", ["--investigate", "--issue", "acme/app#7"])]
)
def test_each_agent_starts_on_its_own_named_route(monkeypatch, provider, route, issue, step):
    ran = []
    monkeypatch.setattr(tui, "run_command", lambda argv, _, cwd: ran.append((argv, cwd)) or "")

    tui.start_agent(provider, "/plans", issue)

    ((argv, cwd),) = ran
    assert argv[argv.index("triage-interactive") + 1 :] == [*step, "--route", route]
    assert cwd == "/plans"


@pytest.mark.spec("TUI actions")
@pytest.mark.spec("One start at a time")
def test_one_press_starts_one_assignment_until_its_job_is_listed(world, monkeypatch):
    offering(world, monkeypatch)
    world.overview = answer(dispatcher=ready())
    screen = world.screen(debug=True, menu="Check")
    select(screen, "↳ Pi")
    screen.press("enter")
    screen.press("enter")
    ((work, done), *others) = world.jobs
    assert not others, "a second press started another"

    # An overview already on its way when the command ends does not list its job either.
    world.jobs.clear()
    screen.refresh()
    early = world.jobs.pop()
    done(work(), None)
    early[1](early[0](), None)
    screen.press("enter")
    screen.press("p")
    assert world.ran == [("pi-openai", "/plans", None)]
    world.settle()
    assert world.ran[1:] == [("pause",)], "pausing is never held back"

    # The overview read since then lists what there is, so the next one may start.
    screen = world.screen(debug=True, menu="Check")
    select(screen, "↳ Claude")
    screen.press("enter")
    world.settle()
    assert world.ran[2:] == [("claude-code", "/plans", None)]


@pytest.mark.spec("TUI actions")
@pytest.mark.spec("Agent menus")
@pytest.mark.parametrize(
    "reason",
    [
        "`container system status` gave no answer",
        "`container system` did not answer",
        "start it with `container system start`",
    ],
)
def test_a_container_refusal_shows_the_fix_and_keeps_the_diagnostic(world, monkeypatch, reason):
    offering(world, monkeypatch)
    world.overview = answer(dispatcher=ready(pi_openai={"reason": "daily-discontinuity"}))
    refusal = (
        "agent-dispatcher: the pi-openai/long-model@high override is not eligible: "
        "pi-openai: route-closed (Pi interactive route unavailable: Triage attempt denied: "
        f"service-unavailable; {reason}) "
        "— nothing was started and no other route is tried."
    )

    def refused(*args, **kwargs):
        raise ValueError(refusal)

    monkeypatch.setattr(tui, "start_agent", refused)
    screen = world.screen(menu="Investigate")
    select(screen, "Review Pi limit")
    lines = text(screen, 42, 26)
    assert "Daily usage unknown" in " ".join(lines)
    assert "Usage unknown" in next(line for line in lines if "Review Pi limit" in line)
    screen.press("enter")
    world.settle()
    lines = text(screen, 42, 26)
    said = " ".join(lines)
    assert "Pi didn’t start" in said and "container system start" in said
    assert "[?] Details" in said and "long-model" not in said and "Check Container" in said
    screen.press("?")
    assert refusal in world.paged[-1][0] and not world.ran and not world.jobs


@pytest.mark.spec("TUI actions")
def test_a_long_unknown_failure_can_be_read_without_guessing_launch_state(world):
    world.refusal = "Check your active jobs. " + "more " * 50 + "end."
    screen = world.screen()
    screen.press("p")
    world.settle()
    said = " ".join(text(screen, 42, 26))
    assert "Check your active jobs" in said and "[?] Details" in said
    assert "didn’t start" not in said and said.count("more") < 10
    screen.press("?")
    assert world.refusal in world.paged[-1][0] and world.ran == [("pause",)]


@pytest.mark.spec("One start at a time")
def test_a_refused_start_says_why_and_may_be_tried_again(world, monkeypatch):
    offering(world, monkeypatch, triage=None)

    def refused(*args, **kwargs):
        world.ran.append("start")
        raise ValueError("agent-dispatcher: guest-unprepared")

    monkeypatch.setattr(tui, "start_agent", refused)
    world.overview = answer(dispatcher=ready())
    screen = world.screen(debug=True, menu="Check")
    for _ in range(2):
        select(screen, "↳ Claude")
        screen.press("enter")
        world.settle()
    assert world.ran == ["start", "start"]
    assert "guest-unprepared" in " ".join(text(screen, width=72))


@pytest.mark.spec("One start at a time")
def test_a_start_that_timed_out_may_have_opened_its_job_so_it_is_looked_for_first(
    world, monkeypatch
):
    offering(world, monkeypatch)

    def slow(*args, **kwargs):
        world.ran.append("start")
        raise subprocess.TimeoutExpired("agent-dispatcher", 120)

    monkeypatch.setattr(tui, "start_agent", slow)
    world.overview = answer(dispatcher=ready())
    screen = world.screen(debug=True, menu="Check")
    select(screen, "↳ Claude")
    screen.press("enter")
    work, done = world.jobs.pop()
    with pytest.raises(subprocess.TimeoutExpired) as late:
        work()
    done(None, late.value)
    screen.press("enter")
    assert world.ran == ["start"], "its job may be open and is not listed yet"
    world.settle()
    screen.press("enter")
    world.settle()
    assert world.ran == ["start", "start"]


@pytest.mark.spec("Guest client versions")
def test_an_agent_with_a_newer_version_is_offered_its_update_until_it_is_installed(
    world, monkeypatch
):
    offering(world, monkeypatch)
    monkeypatch.setattr(tui, "run_command", lambda command, seconds: world.ran.append(command[4:]))
    world.newest = {"claude-code": "2.1.100", "pi-openai": "1.11.0"}
    held = {"claude-code": "2.1.99", "pi-openai": "1.11.0"}
    world.overview = answer(dispatcher=ready() | {"guest_clients": held})
    screen = world.screen()
    assert "2.1.99 → 2.1.100" in shown(screen, "Update Claude")
    assert not any("Update Pi" in line for line in text(screen))

    select(screen, "Update Claude")
    screen.press("enter")
    screen.press("enter")
    world.overview = answer(
        dispatcher=ready() | {"guest_clients": held | {"claude-code": "2.1.100"}}
    )
    world.settle()

    assert world.ran == [["triage-interactive", "--prepare-claude", "2.1.100"]]
    assert not any("↳ Update" in line for line in text(screen))


@pytest.mark.spec("Guest client versions")
def test_an_update_that_runs_out_of_time_says_to_run_it_again(monkeypatch):
    def slow(command, seconds):
        raise subprocess.TimeoutExpired(command, seconds)

    monkeypatch.setattr(tui, "run_command", slow)
    with pytest.raises(ValueError, match="20 minutes.*update Pi again"):
        tui.update_client("pi-openai", "1.12.0")


@pytest.mark.spec("Guest client versions")
def test_one_publisher_that_does_not_answer_leaves_the_others_offer(monkeypatch):
    def latest(route):
        if route == "claude-code":
            raise managed_controls.ControlError("no answer")
        return "1.12.0"

    monkeypatch.setattr(guest_releases, "latest", latest)
    assert controls.newest_clients() == {"pi-openai": "1.12.0"}


@pytest.mark.spec("Guest client versions")
def test_a_newest_version_that_cannot_be_read_leaves_the_agents_usable(world, monkeypatch):
    offering(world, monkeypatch)
    world.newest = {}
    held = {"claude-code": "2.1.99", "pi-openai": None}
    world.overview = answer(dispatcher=ready() | {"guest_clients": held})
    said = text(world.screen(menu="Investigate"))
    assert "  ↳ Run Claude  Anthropic" in said and "  ↳ Run Pi  OpenAI" in said
    assert not any("Update" in line for line in said)


@pytest.mark.spec("Operator override lifetime")
@pytest.mark.parametrize("phase", ["investigating", "completed"])
def test_a_job_that_ran_past_a_limit_names_it(world, phase):
    limits = "operator-paused, sample-stale"
    world.overview = triage(dict(open_job(phase=phase), result=True, passed_limits=limits))
    screen = world.screen()
    if phase == "completed":  # a run that is over says so on its own card
        unfold(world, screen)
        select(screen, "Triage")
        screen.press("enter")
        world.settle()
    assert f"run past {limits}" in " ".join(text(screen, width=72))


@pytest.mark.spec("Start and review in Dispatcher")
def test_start_review_and_attach_are_bound_to_the_displayed_choice(world, monkeypatch):
    offering(world, monkeypatch)
    monkeypatch.setattr(tui, "foreground", lambda *args: world.ran.append(args))
    world.overview = answer(dispatcher=ready())
    for provider, agent in (("claude-code", "Claude"), ("pi-openai", "Pi")):
        for menu, issue in (("Check", None), ("Investigate", "acme/app#7")):
            world.ran.clear()
            screen = world.screen(debug=True, menu=menu)
            select(screen, f"↳ Run {agent}" if issue else f"↳ {agent}")
            screen.press("enter")
            world.settle()
            assert world.ran == [(provider, "/plans", issue)]
    # The queue moved on to another issue under the cursor: Enter does not follow it.
    screen = world.screen(menu="Investigate")
    select(screen, "↳ Run Claude")
    world.ran.clear()
    world.queue["queue"]["triage"] = {"repository": "acme/app", "number": 9}
    screen.refresh(queue=True)
    world.settle()
    screen.press("enter")
    world.settle()
    assert world.ran == []
    job_now = open_job()
    pending = dict(job_now, phase="approval", request="aaa123")
    # A check has no short form, so its whole text is answered on the terminal itself.
    monkeypatch.setattr(triage_approval, "read", lambda _request: {"text": "Check", "start": None})
    refreshed(screen, world, triage(pending))
    screen = world.screen()
    select(screen, "app #7")
    screen.press("enter")
    world.settle()
    select(screen, "↳ Review")
    refreshed(screen, world, triage(dict(pending, request="bbb234")))
    screen.press("enter")
    assert world.ran == []
    select(screen, "↳ Review")
    screen.press("enter")
    assert world.ran[-1] == ("approve", "bbb234")
    refreshed(screen, world, triage(job_now))
    assert "Ctrl+] back" in shown(screen, "Open its conversation")
    select(screen, "↳ Open its conversation")
    screen.press("enter")
    assert world.ran[-1] == ("attach", "t9", job_now["child"])


@pytest.mark.spec("Operate one investigation in Herdr")
def test_stop_names_the_assignment_it_stops(world, monkeypatch):
    monkeypatch.setattr(tui, "stop_job", lambda assignment: world.ran.append(assignment))
    world.overview = triage(open_job("selected"))
    screen = world.screen()
    select(screen, "app #7")
    screen.press("enter")
    select(screen, "↳ Stop")
    assert next(line for line in screen.frame(46, 60) if line.selected).style == "bad"
    screen.press("enter")
    world.settle()
    assert world.ran == ["selected"]


def start_of(provider="claude-code"):
    return {"assignment": CHOSEN, "issue": "acme/app#7", "provider": provider}


@pytest.mark.spec("Start and review in Dispatcher")
@pytest.mark.parametrize("provider, agent", [("claude-code", "Claude"), ("pi-openai", "Pi")])
def test_choosing_an_agent_for_an_issue_approves_that_run_and_says_so_first(
    world, monkeypatch, provider, agent
):
    offering(world, monkeypatch)
    world.overview = answer(dispatcher=ready())
    screen = world.screen(menu="Investigate")
    select(screen, f"↳ Run {agent}")
    said = " ".join(" ".join(text(screen, 42, 26)).split())
    company = "Anthropic" if agent == "Claude" else "OpenAI"
    assert f"Enter approves one {agent} run" in said and company in said
    assert "related issues" in said and "repo code" in said
    assert "type, Effort" in said and "Next step" in said and "labels" in said
    assert any(
        "labels, type, Effort" in line and "Next step" in line for line in text(screen, 42, 26)
    )
    assert "question" in said and "pause" in said
    assert ("personal ChatGPT" in said) is (agent == "Pi")
    assert world.chosen == [], "nothing is approved before Enter"
    screen.press("enter")
    world.settle()
    assert world.chosen == [start_of(provider)]


@pytest.mark.spec("Start and review in Dispatcher")
def test_an_issue_with_a_proposal_can_be_investigated_again(world, monkeypatch):
    kept, terminal = over("kept", "completed", result=1)
    hc(monkeypatch, terminal, "words")
    offering(world, monkeypatch, triage=None)  # the queue has passed it
    world.overview = answer(dispatcher={**ready(), "interactive_jobs": [kept]})
    screen = world.screen()
    unfold(world, screen)
    select(screen, "Triage")
    screen.press("enter")
    world.settle()
    select(screen, "Investigate again")
    screen.press("enter")
    select(screen, "↳ Run Pi")
    said = " ".join(" ".join(text(screen)).split())
    assert "Enter approves one Pi run" in said and "Paused or past triage" in said
    assert "unless you answered its question" in " ".join(said.split())
    screen.press("enter")
    world.settle()
    assert world.chosen == [start_of("pi-openai")]
    assert world.any_open == [True], "whatever its issue's state is by now"


@pytest.mark.spec("Start and review in Dispatcher")
def test_a_run_without_a_proposal_is_offered_again(world, monkeypatch):
    failed, terminal = over("bad", "failed")
    hc(monkeypatch, terminal, "words")
    offering(world, monkeypatch, triage=None)
    world.overview = answer(dispatcher={**ready(), "interactive_jobs": [failed]})
    screen = world.screen()
    unfold(world, screen)
    select(screen, "Triage")
    screen.press("enter")
    world.settle()
    assert "Investigate again" in " ".join(text(screen))


@pytest.mark.spec("Start and review in Dispatcher")
def test_the_next_issue_is_read_again_once_a_run_is_over(world, monkeypatch):
    offering(world, monkeypatch)
    world.overview = triage(job("a", "investigating"))
    screen = world.screen()
    world.queue = {"queue": {**world.queue["queue"], "triage": {**PICKED, "number": 8}}}
    refreshed(screen, world, triage(job("a", "investigating")))
    assert "app #7" in shown(screen, "Investigate")
    refreshed(screen, world, triage({**job("a", "completed"), "result": 1}))
    assert "app #8" in shown(screen, "Investigate")


@pytest.mark.spec("Start and review in Dispatcher")
def test_a_run_past_a_limit_and_a_check_still_ask_in_their_review(world, monkeypatch):
    offering(world, monkeypatch)
    world.overview = answer(dispatcher=ready(claude_code=STALE))
    screen = world.screen(menu="Investigate")
    select(screen, "↳ Review Claude limit")
    screen.press("enter")
    world.settle()
    screen = world.screen(debug=True, menu="Check")
    select(screen, "↳ Pi")
    screen.press("enter")
    world.settle()
    assert len(world.ran) == 2 and world.chosen == []


def choosing(world, monkeypatch):
    """A screen on which Claude was just chosen, and the job that answers for that choice."""
    offering(world, monkeypatch)
    world.overview = answer(dispatcher=ready())
    screen = world.screen(menu="Investigate")
    select(screen, "↳ Run Claude")
    screen.press("enter")
    work, done = world.jobs.pop(0)
    done(work(), None)
    answering = next(
        job for job in world.jobs if getattr(job[0], "func", None) is tui.answer_choice
    )
    world.jobs.remove(answering)
    return screen, answering


def waiting_for_approval():
    waits = {**open_job(CHOSEN, "approval"), "request": "aaa123"}
    return triage(waits, needs=[("approval", waits)])


def asks(screen):
    return [line for line in text(screen) if "NEEDS YOU" in line or "once you approve" in line]


@pytest.mark.spec("Start and review in Dispatcher")
@pytest.mark.parametrize("left", ["its limits need your approval", ValueError("not taken")])
def test_a_choice_that_could_not_answer_leaves_the_review_and_says_why(world, monkeypatch, left):
    screen, (_, done) = choosing(world, monkeypatch)
    refreshed(screen, world, waiting_for_approval())
    assert not asks(screen) and BLOCKED not in world.written

    failed = isinstance(left, Exception)
    done(None if failed else left, left if failed else None)
    world.settle()
    screen.press("down")
    said = " ".join(" ".join(text(screen)).split())
    assert str(left) in said and "starts by itself" not in said, "the next key does not hide it"
    assert "once you approve" in said or "Start this triage?" in said, "its own screen came up"
    screen.press("left")
    assert asks(screen)


@pytest.mark.spec("Start and review in Dispatcher")
def test_an_approved_choice_never_asks_again_while_its_status_lags(world, monkeypatch):
    screen, (_, done) = choosing(world, monkeypatch)
    world.overview = waiting_for_approval()
    done("", None)
    world.settle()
    assert not asks(screen) and BLOCKED not in world.written


@pytest.mark.spec("Start and review in Dispatcher")
@pytest.mark.parametrize("ends", ["the run is over", "Dispatcher closes"])
def test_a_choice_stops_waiting_with_its_run_and_with_dispatcher(world, monkeypatch, ends):
    screen, (work, _) = choosing(world, monkeypatch)
    refreshed(screen, world, triage(open_job(CHOSEN, "collecting")))
    _, over = work.args
    assert not over.is_set()
    if ends == "Dispatcher closes":
        screen.close()
    else:
        refreshed(screen, world, triage(open_job(CHOSEN, "failed", None)))
    assert over.is_set()


@pytest.mark.spec("Start and review in Dispatcher")
@pytest.mark.parametrize("leaves", [None, KeyboardInterrupt, tui.curses.error("no such terminal")])
def test_leaving_the_screen_ends_every_choice_first(monkeypatch, leaves):
    over = threading.Event()

    def wrapper(loop, screen, results):
        screen.chosen[CHOSEN] = over
        if leaves:
            raise leaves

    monkeypatch.setattr(tui.curses, "wrapper", wrapper)
    monkeypatch.setattr(tui.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(tui.sys, "stdout", SimpleNamespace(isatty=lambda: True, fileno=lambda: 1))
    tui.run()
    assert over.is_set()


@pytest.mark.spec("Start and review in Dispatcher")
def test_a_choice_that_is_over_answers_nothing_even_when_its_run_asks(monkeypatch):
    over = threading.Event()

    def status():
        over.set()  # Dispatcher is closed just as the request is read
        return {
            "interactive_jobs": [
                {"assignment_id": CHOSEN, "phase": "approval", "request": "aaa123"}
            ]
        }

    monkeypatch.setattr(interactive_triage.jobs, "status", status)
    monkeypatch.setattr(ssh_approval, "answer", lambda *question: pytest.fail("it answered"))
    assert tui.answer_choice(start_of(), over) is None


@pytest.mark.spec("Start and review in Dispatcher")
def test_approval_needs_room_for_the_selected_scope(world, monkeypatch):
    offering(world, monkeypatch)
    world.overview = answer(dispatcher=ready())
    screen = world.screen(menu="Investigate")
    select(screen, "Run Pi")
    # The notice goes away on Enter. Its space cannot count until the redraw.
    screen.notice = "Nothing was answered."
    assert "resize" in " ".join(text(screen, 42, 12)).lower()
    screen.press("enter")
    assert not world.jobs and not world.chosen
    assert "Enter approves one Pi run" in " ".join(text(screen, 42, 26))
    screen.press("enter")
    world.settle()
    assert world.chosen == [start_of("pi-openai")]


@pytest.mark.spec("Start and review in Dispatcher")
def test_the_menu_says_a_choice_approves_only_for_agents_it_does_approve(world, monkeypatch):
    offering(world, monkeypatch)
    world.overview = answer(dispatcher=ready(pi_openai=STALE))
    screen = world.screen(menu="Investigate")
    select(screen, "Run Claude")
    said = " ".join(text(screen))
    assert "Enter approves one Claude run" in said and "Anthropic" in said
    select(screen, "Review Pi limit")
    assert "Enter approves" not in " ".join(text(screen))
    assert "Review only" in " ".join(text(screen))

    world.overview = answer(dispatcher=ready(pi_openai=STALE, claude_code=STALE))
    assert "Run Claude" not in " ".join(text(world.screen(menu="Investigate")))


@pytest.mark.spec("Start and review in Dispatcher")
@pytest.mark.parametrize("taken", [True, False])
def test_the_choice_answers_once_its_own_run_asks(monkeypatch, taken):
    now = [
        {},
        {"phase": "collecting", "request": None},
        {"phase": "approval", "request": "aaa123"},
    ]
    other = {"assignment_id": "other", "phase": "approval", "request": "bbb234"}
    asked = []

    def status():
        mine = now.pop(0)
        return {"interactive_jobs": [other, *([{"assignment_id": CHOSEN, **mine}] if mine else [])]}

    monkeypatch.setattr(interactive_triage.jobs, "status", status)
    monkeypatch.setattr(tui, "ANSWER_SECONDS", 0)
    monkeypatch.setattr(ssh_approval, "answer", lambda *question: asked.append(question) or taken)
    said = tui.answer_choice(start_of(), threading.Event())
    assert asked == [("aaa123", start_of())]
    assert ("your approval" in (said or "")) is not taken


@pytest.mark.spec("Start and review in Dispatcher")
@pytest.mark.parametrize("phase", ["failed", "cancelled", "investigating"])
def test_a_choice_whose_run_no_longer_asks_answers_nothing(monkeypatch, phase):
    jobs = {"interactive_jobs": [{"assignment_id": CHOSEN, "phase": phase, "request": None}]}
    monkeypatch.setattr(interactive_triage.jobs, "status", lambda: jobs)
    approved = "" if phase == "investigating" else None
    assert tui.answer_choice(start_of(), threading.Event()) == approved


@pytest.mark.spec("Start and review in Dispatcher")
def test_a_started_investigation_tells_which_assignment_it_opened(monkeypatch):
    printed = f"Investigation of acme/app#7 opened: agent-dispatcher triage-result {CHOSEN} reopens"
    monkeypatch.setattr(tui, "run_command", lambda *args, **kwargs: printed)
    found = []
    tui.start_agent("claude-code", "/plans", "acme/app#7", opened=found.append)
    assert found == [CHOSEN]
