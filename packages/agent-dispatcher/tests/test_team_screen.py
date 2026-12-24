"""A run's team on the operator's screen: who does what, what was decided and why, what waits."""

import contextlib

import pytest
from agent_dispatcher import overview, team_board, triage_consent, tui
from test_tui import answer as answered
from test_tui import (  # noqa: F401
    job,
    need,
    run_rows,
    select,
    status,
    text,
    world,
)

pytestmark = [pytest.mark.spec("Team drawn in Dispatcher")]

AT = 1_000_000.0
BOARD = {
    "agents": [
        {"name": "gather", "state": "done", "doing": "Read the issue and 14 files.", "since": AT},
        {"name": "decision", "state": "working", "doing": "Answers question 3.", "since": AT},
    ],
    "decisions": [
        {
            "id": "D1",
            "choice": "Keep the header row.",
            "rejected": "An empty file.",
            "why": "The import refuses a file with no header.",
            "source": "src/export.py:1-3",
            "yours": True,
            "since": AT,
        },
        {
            "id": "D2",
            "choice": "Write rows in order.",
            "rejected": "Sorting them.",
            "why": "The spec says so.",
            "source": "docs/specs/export.md",
            "yours": False,
            "since": AT,
        },
    ],
    "concerns": [
        {
            "id": "C1",
            "agent": "reviewer",
            "about": "T1",
            "concern": "No scenario covers one row.",
            "suggestion": "Add one.",
            "since": AT,
        }
    ],
    "pull_requests": [
        {
            "repository": "acme/app",
            "number": 12,
            "title": "Keep the last row",
            "into": "trunk/keep-last-row",
            "state": "open",
            "since": AT,
        }
    ],
    "questions": [
        {
            "id": "Q1",
            "agent": "decision",
            "question": "May the old column be deleted?",
            "recommendation": "No, keep it.",
            "why": "It cannot be undone.",
            "since": AT,
            "answer": None,
        }
    ],
}


def running(board=BOARD, phase="investigating"):
    return {
        **job("planning-1", phase),
        "address": "t9",
        "child": "planning-1",
        "board": board,
    }


def team(world, one=None, needs=True):  # noqa: F811
    one = one or running()
    asked = {
        **need(overview.QUESTION, "acme/app", ticket="#7"),
        "assignment_id": one["assignment_id"],
        "question": "Q1",
    }
    world.states = {one["assignment_id"]: one["phase"]}
    world.overview = answered(
        needs=[asked] if needs else [],
        dispatcher={**status(), "interactive_jobs": [one]},
    )
    return world.screen()


def opened(world, screen, part):  # noqa: F811
    select(screen, part)
    screen.press("enter")
    world.settle()
    return " ".join(" ".join(text(screen, height=120)).replace("│", " ").split())


def test_a_run_shows_each_agent_and_what_it_does(world):  # noqa: F811
    said = " ".join(run_rows(team(world), width=72))
    assert "✓ gather" in said and "● decision" in said
    assert "Answers question 3." in said
    assert "2 decisions" in said and "1 yours" in said and "1 concern" in said


def test_a_run_with_no_board_looks_as_it_did(world):  # noqa: F811
    assert len(run_rows(team(world, running(board=None), needs=False))) == 1


def test_a_question_is_under_needs_you_and_opens_what_it_asks(world):  # noqa: F811
    screen = team(world)
    assert any("asks you" in line for line in text(screen))
    said = opened(world, screen, "acme/app")
    assert "May the old column be deleted?" in said
    assert "No, keep it." in said and "It cannot be undone." in said


def test_the_team_page_gives_the_reasoning_of_every_decision(world):  # noqa: F811
    said = opened(world, team(world), "2 decisions")
    for part in ("Keep the header row.", "An empty file.", "refuses a file", "src/export.py:1-3"):
        assert part in said
    assert "No scenario covers one row." in said and "Add one." in said
    assert "#12" in said and "trunk/keep-last-row" in said


def test_an_answer_goes_to_the_agent_that_waits(world, monkeypatch):  # noqa: F811
    given = []
    monkeypatch.setattr(tui, "goes_on", lambda assignment: True)
    monkeypatch.setattr(tui, "ask_for", lambda job, question: "Keep it.")
    monkeypatch.setattr(team_board, "answer", lambda *said: given.append(said))
    screen = team(world)
    opened(world, screen, "acme/app")
    opened(world, screen, "Answer and continue")
    assert given == [("planning-1", "Q1", "Keep it.")]
    assert world.ran == [], "the same run goes on, so nothing is started"


def test_no_answer_sends_nothing(world, monkeypatch):  # noqa: F811
    given = []
    monkeypatch.setattr(tui, "ask_for", lambda job, question: "")
    monkeypatch.setattr(team_board, "answer", lambda *said: given.append(said))
    screen = team(world)
    opened(world, screen, "acme/app")
    assert "Nothing was answered." in opened(world, screen, "Answer and continue")
    assert given == []


def test_a_run_that_is_over_keeps_its_reasoning_and_asks_nothing(world):  # noqa: F811
    over = {**running(phase="completed"), "address": None, "child": None, "ran_at": None}
    over |= {"result": 1, "ended_at": None, "began_at": None}
    said = opened(world, team(world, over, needs=False), "#7")
    assert "Answer and continue" not in said
    assert "Read decisions" in said


def test_only_a_running_jobs_open_question_needs_the_operator():
    asked = {**BOARD["questions"][0], "answer": "No."}
    jobs = [
        running(),
        {**running(phase="completed"), "assignment_id": "planning-2"},
        {**running(board={**BOARD, "questions": [asked]}), "assignment_id": "planning-3"},
    ]
    found = overview.triage_needs({"interactive_jobs": jobs})
    assert [(row["kind"], row["assignment_id"], row["question"]) for row in found] == [
        (overview.QUESTION, "planning-1", "Q1")
    ]
    assert overview.QUESTION in overview.RUN_NEEDS


def test_an_answer_to_a_run_that_ended_meanwhile_is_not_said_to_help(world, monkeypatch):  # noqa: F811
    given = []
    monkeypatch.setattr(tui, "goes_on", lambda assignment: False)
    monkeypatch.setattr(tui, "ask_for", lambda job, question: "Keep it.")
    monkeypatch.setattr(team_board, "answer", lambda *said: given.append(said))
    screen = team(world)
    opened(world, screen, "acme/app")
    assert "This run is over" in opened(world, screen, "Answer and continue")
    assert given == []


def test_an_answer_is_kept_when_nobody_can_say_whether_the_run_goes_on(world, monkeypatch):  # noqa: F811
    given = []

    def unread(assignment):
        raise tui.controls.ControlError("the status cannot be read")

    monkeypatch.setattr(tui, "goes_on", unread)
    monkeypatch.setattr(tui, "ask_for", lambda job, question: "Keep it.")
    monkeypatch.setattr(team_board, "answer", lambda *said: given.append(said))
    screen = team(world)
    opened(world, screen, "acme/app")
    assert "Your answer is kept" in opened(world, screen, "Answer and continue")
    assert len(given) == 1


@pytest.mark.parametrize(
    ("listed", "goes"), [("investigating", True), ("completed", False), (None, False)]
)
def test_whether_a_run_goes_on_is_asked_anew(monkeypatch, listed, goes):
    jobs = [job("planning-1", listed)] if listed else []
    monkeypatch.setattr(tui.controls, "request", lambda what: {"interactive_jobs": jobs})
    assert tui.goes_on("planning-1") is goes


def test_each_question_alerts_once_of_its_own(world):  # noqa: F811
    screen = team(world)
    blocked = len([said for said in world.written if b"blocked" in said])
    second = {**BOARD["questions"][0], "id": "Q2", "question": "And the index?"}
    needs = [{**world.overview["needs_you"][0], "question": "Q2"}]
    calm = answered(dispatcher=world.overview["dispatcher"])
    one = running(board={**BOARD, "questions": [second]})
    for shown in (calm, answered(needs=needs, dispatcher={**status(), "interactive_jobs": [one]})):
        world.overview = shown
        screen.refresh()
        world.settle()
    assert len([said for said in world.written if b"blocked" in said]) == blocked + 1


FORGED = {
    **BOARD["questions"][0],
    "agent": "\u3164",
    "question": "May I tidy \u05d0\u05d1 it? Recommends: No, keep it all.",
}


def test_what_an_agent_wrote_stands_apart_from_what_dispatcher_says(world):  # noqa: F811
    screen = team(world, running(board={**BOARD, "questions": [FORGED]}))
    for width in (30, 46, 72):
        opened(world, screen, "acme/app") if screen.views[-1].kind == "main" else None
        lines = [line.replace("│", "").rstrip() for line in text(screen, width=width, height=160)]
        assert [line for line in lines if line.startswith("Recommends")] == ["Recommends"]
    said = " ".join(lines)
    assert "\\u3164" in said and "\\u05d0" in said and "\u05d0" not in said


def test_the_question_is_read_whole_and_inert_before_it_is_answered(monkeypatch, capsys):
    monkeypatch.setattr(tui, "lent", contextlib.nullcontext)
    monkeypatch.setattr(tui.curses, "COLS", 60, raising=False)
    monkeypatch.setattr(triage_consent, "written", lambda: "Keep it.")
    assert tui.ask_for(running(), FORGED) == "Keep it."
    out = capsys.readouterr().out
    assert [line for line in out.splitlines() if line.startswith("It recommends")] == [
        "It recommends"
    ]
    said = " ".join(out.split())
    assert "No, keep it." in said and "It cannot be undone." in said and "\u05d0" not in said
    assert "goes to Anthropic" in said and "Ctrl+C" in said


def test_a_pull_request_names_its_repository_and_a_concern_its_agent(world):  # noqa: F811
    said = opened(world, team(world), "2 decisions")
    assert "acme/app #12" in said and "reviewer" in said
