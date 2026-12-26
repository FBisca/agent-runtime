"""One triage from its row to its end: what the operator reads before it starts, and their one press."""

from typing import Any

import pytest
from agent_dispatcher import controls, interactive_result, overview, triage_approval, tui
from agent_runtime import ssh_approval
from test_interactive_result import state  # noqa: F401
from test_tui import (
    CHOSEN,
    STALE,
    answer,
    job,
    offering,
    open_job,
    ready,
    refreshed,
    run_rows,
    select,
    selected,
    shown,
    text,
    triage,
    world,  # noqa: F401
)

pytestmark = [pytest.mark.unit, pytest.mark.spec("Approval on the run's own screen")]
START = {"assignment": CHOSEN, "issue": "acme/app#7", "provider": "pi-openai"}
PAST = {**START, "limits": {"spending": "sample-stale", "capacity": "issue-slot-held"}}
SCOPE = "Interactive triage of one issue.\nAccount: owner"


def whole(screen, **size):
    return " ".join(" ".join(text(screen, **size)).replace("│", " ").split())


def pending(**more):
    return {**open_job(CHOSEN, "approval"), "route": "pi-openai", "request": "aaa123", **more}


@pytest.fixture
def asked(monkeypatch):
    """The question a run asks, and what was answered; `asked["start"]` is what it names."""
    now: dict[str, Any] = {"text": SCOPE, "start": PAST, "reads": [], "answers": []}

    def read(request):
        now["reads"].append(request)
        if isinstance(now["text"], Exception):
            raise now["text"]
        return {"text": now["text"], "start": now["start"]}

    monkeypatch.setattr(triage_approval, "read", read)
    monkeypatch.setattr(
        triage_approval, "answer", lambda *said: now["answers"].append(said) or "done"
    )
    return now


def waiting(world, *others, **more):  # noqa: F811
    """The screen of a run that asks, opened from its row."""
    run = pending(**more)
    world.overview = triage(run, *others, needs=[("approval", run)])
    screen = world.screen()
    select(screen, "app #7 · Pi")
    screen.press("enter")
    world.settle()
    return screen


def later(world):  # noqa: F811
    world.now += tui.TWICE_SECONDS


def test_the_run_that_asks_stands_first_and_opens_from_either_place(world, asked):  # noqa: F811
    run = pending(title="Taps are missed")
    world.overview = triage(job("b", "investigating", number=8), run, needs=[("approval", run)])
    screen = world.screen()
    rows = run_rows(screen)
    assert rows[:2] == ["! app #7 · Pi  start?", "  Taps are missed"]
    assert "Needs you" in text(screen) and "Running" in text(screen)
    assert not [line for line in text(screen) if "↳ Stop" in line or "↳ Review" in line]

    assert selected(screen)[0].startswith("acme/app"), "what needs the operator is under the cursor"
    screen.press("enter")
    world.settle()
    assert "Start this triage?" in whole(screen)


def test_it_says_what_is_read_sent_and_changed_and_each_limit(world, asked):  # noqa: F811
    screen = waiting(world, job("b", "investigating", number=8), title="Taps are missed")
    said = whole(screen)
    order = ["Start this triage?", "Taps are missed", "Reads", "Sends", "2 limits it goes past"]
    order += ["Approve and start", "Don't start", "all details"]
    at = [said.index(part) for part in order]
    assert at == sorted(at)
    assert "to OpenAI" in said and "your own ChatGPT, not a company's" in said
    assert "Pi's last quota reading is old" in said and "Nothing caps what it spends" in said
    assert "Another agent is at work app #8 · Claude" in said and "this run only" in said
    select(screen, "all details")
    screen.press("enter")
    assert world.paged == [(SCOPE, "txt")]
    assert asked["answers"] == [] and asked["reads"] == ["aaa123"], "read once, and not answered"


@pytest.mark.spec("Operator override")
@pytest.mark.parametrize(("verb", "yes"), [("Approve and start", True), ("Don't start", False)])
def test_one_press_answers_for_exactly_what_was_read(world, asked, verb, yes):  # noqa: F811
    screen = waiting(world)
    select(screen, verb)
    screen.press("enter")
    world.settle()
    assert asked["answers"] == [], "the Enter that opened it, pressed twice, approves nothing"

    later(world)
    screen.press("enter")
    screen.press("enter")
    world.settle()
    assert asked["answers"] == [("aaa123", PAST, yes)]
    assert verb not in whole(screen), "it is answered, though the run may not show it yet"


def test_a_question_that_changed_is_read_again_before_it_can_be_approved(world, asked):  # noqa: F811
    screen = waiting(world)
    later(world)
    select(screen, "Approve and start")
    asked["start"] = {**PAST, "limits": {"pause": "operator-paused"}}
    refreshed(screen, world, triage(pending(request="bbb234")))
    screen.press("enter")
    world.settle()
    assert asked["answers"] == [], "the press was meant for the other question"
    assert "Dispatcher is paused" in whole(screen) and asked["reads"] == ["aaa123", "bbb234"]


@pytest.mark.parametrize(
    "start",
    [
        None,
        {**PAST, "assignment": "triage-" + "f" * 32},
        {**PAST, "issue": "acme/app#8"},
        {**PAST, "provider": "claude-code"},
    ],
    ids=["whole-text-only", "other-run", "other-issue", "other-agent"],
)
def test_a_question_that_is_not_this_runs_is_only_answered_in_full(world, asked, start):  # noqa: F811
    asked["start"] = start
    said = whole(waiting(world))
    assert "Approve and start" not in said and "↳ Review" in said


def test_what_could_not_be_read_or_answered_is_said_and_asked_again(world, asked, monkeypatch):  # noqa: F811
    asked["text"] = ValueError("the question did not come")
    screen = waiting(world)
    said = whole(screen)
    assert "the question did not come" in said and "Approve and start" not in said
    screen.refresh()
    world.settle()
    assert len(asked["reads"]) == 1, "not at every look"
    asked["text"] = SCOPE
    screen.press("g")
    world.settle()
    assert "Approve and start" in whole(screen)

    def late(*_said):
        raise ValueError("it came too late")

    monkeypatch.setattr(triage_approval, "answer", late)
    later(world)
    select(screen, "Approve and start")
    screen.press("enter")
    world.settle()
    assert "it came too late" in whole(screen) and "Approve and start" in whole(screen)


@pytest.mark.spec("Operator override")
def test_a_start_past_a_limit_comes_up_to_be_approved(world, asked, monkeypatch):  # noqa: F811
    offering(world, monkeypatch)
    world.overview = answer(dispatcher=ready(pi_openai=STALE))
    screen = world.screen(menu="Investigate")
    select(screen, "Review Pi limit")
    screen.press("enter")
    run = pending()
    world.overview = triage(run, needs=[("approval", run)])
    world.settle()
    assert world.chosen == [] and "Approve and start" in whole(screen)
    assert asked["answers"] == []


def test_the_same_screen_follows_the_run_to_its_end(world, asked):  # noqa: F811
    screen = waiting(world)
    refreshed(screen, world, triage({**open_job(CHOSEN), "route": "pi-openai"}))
    assert "● investigating" in whole(screen) and shown(screen, "↳ Stop")
    refreshed(screen, world, triage(job(CHOSEN, "cancelled", route="pi-openai")))
    assert "cancelled" in whole(screen) and "↳ Stop" not in whole(screen)


def test_every_limit_is_named_also_one_without_words():
    def named(limits):
        found = triage_approval.limits({**START, "limits": limits}, "Pi", 91.4, [])
        return " | ".join(f"{name}: {means}" for name, means in found)

    said = named(
        {"spending": "daily-discontinuity, latest-read-failed (collector-timeout), new-one"}
    )
    assert "Pi's use of today is unknown" in said and "last quota reading failed" in said
    assert "new-one: 91% of the week is left. Nothing caps" in said
    assert "Dispatcher is draining" in named({"pause": "operator-draining"})
    assert "already being triaged" in named({"capacity": "logical-attempt-held"})
    assert "Another agent is at work" in named({"capacity": "worker-slots-held"})
    assert "a\\u202eb: c" in named({"a\u202eb": "c"})
    assert triage_approval.limits(START, "Pi", None, []) == []


def test_an_answer_the_run_did_not_take_is_an_error(monkeypatch):
    given = []
    monkeypatch.setattr(ssh_approval, "answer", lambda *said: given.append(said) or len(given) == 1)
    assert "starts by itself" in triage_approval.answer("aaa123", PAST, True)
    assert given == [("aaa123", PAST, True)]
    with pytest.raises(ValueError, match="nothing was answered"):
        triage_approval.answer("aaa123", PAST, True)


def test_a_run_shows_what_its_issue_is_called(state, monkeypatch):  # noqa: F811
    interactive_result.note_title(CHOSEN, "Taps are missed" + "x" * 400)
    kept = {"interactive_jobs": [job(CHOSEN, "approval"), job("triage-older", "failed")]}
    monkeypatch.setattr(controls, "request", lambda _what: kept)
    for part in ("building", "planning"):
        monkeypatch.setattr(overview, part, None, raising=False)
    named, unnamed = overview.dispatcher_status()["interactive_jobs"]
    assert named["title"].startswith("Taps are missed") and len(named["title"]) == 300
    assert unnamed["title"] == ""


def test_a_run_that_goes_on_says_for_how_long(world, monkeypatch):  # noqa: F811
    run, asked = {**open_job(address="t9"), "ran_at": None}, []
    listed = {"name": run["child"], "created_ms": (world.now - 400) * 1000}
    monkeypatch.setattr(overview, "terminal_at", lambda at: asked.append(at) or listed)
    timed = overview.with_times({"interactive_jobs": [run]})
    timed = overview.with_times({"interactive_jobs": [run]}, timed)
    assert asked == ["t9"], "asked once, not at every look"
    world.overview = triage(*timed["interactive_jobs"])
    screen = world.screen()
    assert run_rows(screen) == ["● app #7 · Claude  at work 6m"]
    assert "investigating" in run_rows(screen, width=72)[0]

    listed["name"] = "another"
    (job_now,) = overview.with_times({"interactive_jobs": [run]})["interactive_jobs"]
    assert job_now["opened_at"] is None, "another terminal's time is not this run's"
