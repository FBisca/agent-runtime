"""The TUI's screen driven by its keys, with the overview, the controls and the other reads faked."""

import itertools

import pytest
from agent_dispatcher import controls, overview, quota, tui

pytestmark = pytest.mark.unit

BLOCKED = b"\x1b]7501;state=blocked:app=agent-dispatcher\x1b\\"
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
                "quota": {"state": "eligible"},
            },
            "pi-openai": {"available": False, "quota": {"state": "held"}},
        },
    }


def agent(name, address, *, live=True, state="working"):
    return {"name": name, "address": address, "live": live, "status": state, "ticket": "T1"}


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


def need(kind, project, slug=None, *, ticket=None, pr=None, reservation=None):
    return {
        "kind": kind,
        "project": project,
        "plan": slug,
        "ticket": ticket,
        "pr": pr,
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
        self.overview = answer()
        self.queue = {"queue": None, "way_out": "no workspace lists its repositories"}
        self.tickets = []
        self.output = ""
        self.refusal = None
        self.collected = "ok"
        self.report = {"candidate": None}
        self.ran = []
        self.read = []
        self.jobs = []
        self.written = []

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

    def screen(self):
        built = tui.Screen(self.start, self.written.append)
        built.refresh(queue=True)
        self.settle()
        return built


@pytest.fixture
def world(monkeypatch):
    built = World()
    monkeypatch.setattr(overview, "overview", built.answer_overview)
    monkeypatch.setattr(controls, "request", built.control)
    monkeypatch.setattr(controls, "reconcile", built.reconcile)
    monkeypatch.setattr(quota, "refresh", built.refresh_quota)
    monkeypatch.setattr(tui, "read_queue", lambda: built.queue)
    monkeypatch.setattr(tui, "read_triage", built.triage)
    monkeypatch.setattr(
        tui, "read_tickets", lambda path, repo: built.read.append((path, repo)) or built.tickets
    )
    monkeypatch.setattr(
        tui, "read_output", lambda address: built.read.append((address,)) or built.output
    )
    return built


def text(screen, width=46, height=60):
    """The screen as the lines a person reads, each row's state after two spaces."""
    return [f"{line.left}  {line.right}".rstrip() for line in screen.frame(width, height)]


def shown(screen, part, **size):
    found = [line for line in text(screen, **size) if part in line]
    assert found, f"no line holds {part!r} in:\n" + "\n".join(text(screen, **size))
    return found[0]


def selected(screen, **size):
    frame = screen.frame(size.get("width", 46), size.get("height", 60))
    return [line.left for line in frame if line.selected]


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
        needs=[need("merge", "alpha", "plan-a", ticket="T2", pr="https://github.com/a/b/pull/12")],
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
            shown(screen, "? Needs you"),
            shown(screen, "→ Next"),
            shown(screen, "Plans"),
            "▾ alpha",
            "! plan-a  1 to merge 1/2",
            "▾ beta",
            "○ plan-b  needs approval 0/2",
            shown(screen, "1 checkout can't be read"),
        )
    ]
    assert order == sorted(order), lines
    assert shown(screen, "Dispatcher") == "Dispatcher  disabled"
    assert "83% ok" in shown(screen, "Claude")
    assert shown(screen, "OpenAI").endswith("  no reading")
    assert shown(screen, "#986") == "app #986  verify"
    shown(screen, "8 verify · 32 triage")
    assert "merge #12" in shown(screen, "alpha · plan-a")


def borders(screen):
    return {line.style for line in screen.frame(46, 60) if line.left[:1] in ("╭", "╰")}


@pytest.mark.spec("Dispatcher TUI")
def test_the_card_is_amber_only_while_something_needs_the_operator(world):
    world.overview = answer(projects=[("alpha", [plan("plan-a")])])
    screen = world.screen()
    assert borders(screen) == {"dim"}
    assert not [line for line in text(screen) if "Needs you" in line]

    world.overview = answer(
        projects=[("alpha", [plan("plan-a")])], needs=[need("driver_gone", "alpha", "plan-a")]
    )
    screen.refresh()
    world.settle()

    assert borders(screen) == {"need"}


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

    shown(screen, "/repos/old: config: acceptance: unknown key", width=80)
    shown(screen, "/repos/older: config: runner: unknown key", width=80)
    screen.press("escape")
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
    assert "p pause" not in " ".join(text(screen))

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

    for _ in range(200):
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
    assert "r resume" in hints and "p pause" not in hints and "d drain" not in hints, hints
    screen.press("p")
    screen.press("d")
    world.settle()
    assert world.ran == []


@pytest.mark.spec("Offered actions")
def test_a_running_dispatcher_offers_pause_and_drain_and_no_resume(world):
    screen = world.screen()

    hints = " ".join(text(screen))
    assert "p pause" in hints and "d drain" in hints and "r resume" not in hints, hints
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
    assert selected(screen) == ["app · plan-a"]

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
@pytest.mark.parametrize("route, provider", [("claude-code", "Claude"), ("pi-openai", "OpenAI")])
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

        assert shown(screen, f"app #7 · {provider}").endswith(f"  {word}"), phase
        assert "release" not in " ".join(text(screen)).lower(), "no Release stands for a shutdown"
        assert not [line for line in text(screen) if "Needs you" in line], phase
        assert world.written[-1] == WORKING, phase

    waiting = job("b", "approval", number=8, route=route)
    refreshed(screen, world, triage(waiting, needs=[("approval", waiting)]))

    assert "? Needs you  1" in text(screen)
    assert shown(screen, "acme/app").endswith("  #8 needs approval")
    assert shown(screen, f"app #8 · {provider}").endswith("  needs approval")
    assert world.written[-1] == BLOCKED


@pytest.mark.spec("Herdr triage visibility")
def test_a_finished_triage_job_keeps_its_own_outcome_and_opens_nothing(world):
    outcomes = ("completed", "failed", "blocked", "cancelled")
    # The same issue again and again: every name is reused, each assignment keeps its own outcome.
    ended = [job(f"was-{phase}", phase) for phase in outcomes]
    again = job("now", "investigating")
    world.overview = triage(*ended, again)
    screen = world.screen()

    rows = [line.split("  ", 1)[1].strip() for line in text(screen) if "app #7 · Claude" in line]
    assert rows == [*outcomes, "investigating"], text(screen)
    for _ in range(6):
        screen.press("enter")
        screen.press("down")
    world.settle()
    assert world.ran == [] and world.read == [], "no terminal is opened or controlled"

    # A slot still held after the end is the operator's to reconcile, as before.
    held = {**hold("a"), "assignment_id": "was-failed"}
    refreshed(screen, world, triage(*ended, holds=[held]))
    assert shown(screen, "triage · release")
    select(screen, "app #7")
    screen.press("enter")
    world.settle()
    assert world.ran == [("reconcile", "a")]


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
