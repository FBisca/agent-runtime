"""A run's team on the operator's screen: who does what, what was decided and why, what waits."""

import pytest
from agent_dispatcher import overview, team_board, tui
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
