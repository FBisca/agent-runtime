"""Plans on the operator's screen: how far each is, what waits, and how one starts."""

import pytest
from agent_dispatcher import overview, planning, team_board, tui
from test_team_screen import BOARD, opened
from test_tui import answer as answered
from test_tui import job, select, status, text, world  # noqa: F401

pytestmark = [pytest.mark.spec("Plans drawn in Dispatcher")]
RUN = "planning-0123456789ab"


def plan(phase="planning", **over):
    return {
        "assignment_id": RUN,
        "repository": "acme/app",
        "number": 7,
        "title": "The last row is lost",
        "route": "claude-code",
        "phase": phase,
        "note": "corrects the plan",
        "live": phase not in planning.OVER,
        "address": "t4",
        "began_at": 1_000_000.0,
        "ended_at": None if phase not in planning.OVER else 1_000_060.0,
        "plan": "2026-12-25-keep-last-row",
        "goal": "An export holds every row.",
        "tickets": 1,
        "board": BOARD,
        **over,
    }


def shows(world, *plans, jobs=()):  # noqa: F811
    said = {**status(), "planning": list(plans), "interactive_jobs": list(jobs)}
    world.queue = {"queue": {"workspace": "/work", "next": None, "triage": None, "by_step": {}}}
    world.agents = {"claude-code": None, "pi-openai": None}
    world.overview = answered(needs=overview.run_needs(said, {}), dispatcher=said)
    return world.screen()


def seen(screen):
    return " ".join(" ".join(text(screen, width=90, height=120)).replace("│", " ").split())


def test_a_plan_under_way_shows_its_team_and_its_question(world):  # noqa: F811
    said = seen(shows(world, plan("asking")))
    assert "#7" in said and "asks you" in said
    assert "● decision" in said and "2 decisions" in said


def test_an_answer_reaches_the_plan_that_waits(world, monkeypatch):  # noqa: F811
    given = []
    monkeypatch.setattr(
        planning, "load", lambda _name: planning.Run(RUN, "a/b", 7, "", "pi", "asking")
    )
    monkeypatch.setattr(planning, "lives", lambda _run: True)
    monkeypatch.setattr(tui, "ask_for", lambda job, question: "Keep it.")
    monkeypatch.setattr(team_board, "answer", lambda *said: given.append(said))
    screen = shows(world, plan("asking"))
    opened(world, screen, "acme/app")
    opened(world, screen, "Answer and continue")
    assert given == [(RUN, "Q1", "Keep it.")]


def test_a_whole_plan_waits_under_needs_you_and_is_read_there(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(planning, "brief", lambda name: f"the brief of {name}")
    screen = shows(world, plan("ready"))
    assert "plan waits" in seen(screen)
    said = opened(world, screen, "acme/app")
    assert "An export holds every row." in said and "1 ticket" in said
    assert "Answer and continue" not in said and "Stop" not in said
    opened(world, screen, "Read plan")
    assert world.paged == [(f"the brief of {RUN}", "markdown")]


@pytest.mark.parametrize("said", ["Count the rows first.", ""])
def test_a_whole_plan_is_sent_back_with_what_the_operator_types(world, monkeypatch, said):  # noqa: F811
    sent = []
    monkeypatch.setattr(tui, "ask_back", lambda _plan: said)
    monkeypatch.setattr(tui, "send_back", lambda *given: sent.append(given) or "opened")
    screen = shows(world, plan("ready"))
    opened(world, screen, "acme/app")
    shown = opened(world, screen, "Send back")
    assert sent == ([(RUN, said)] if said else [])
    assert said or "Nothing was sent back." in shown


@pytest.mark.parametrize(("phase", "word"), [("planning", "Stop"), ("failed", "Set aside")])
def test_a_plan_is_stopped_while_it_goes_on_and_set_aside_after(world, monkeypatch, phase, word):  # noqa: F811
    ended = []
    monkeypatch.setattr(planning, "stop", lambda name: ended.append(("Stop", name)) or "x")
    monkeypatch.setattr(
        planning, "set_aside", lambda name: ended.append(("Set aside", name)) or "x"
    )
    screen = shows(world, plan(phase))
    select(screen, "#7")
    opened(world, screen, "#7")
    opened(world, screen, word)
    assert ended == [(word, RUN)]


def triaged(**over):
    done = {"address": None, "child": None, "ran_at": None, "result": 1}
    times = {"ended_at": None, "began_at": None, "board": None}
    return {**job("triage-1", "completed"), **done, **times, **over}


def test_a_triaged_issue_is_planned_with_the_agent_the_operator_chooses(world, monkeypatch):  # noqa: F811
    ran = []
    monkeypatch.setattr(tui, "run_command", lambda argv, *_a, **k: ran.append((argv[4:], k)) or "")
    screen = shows(world, jobs=[triaged(plan_with=["claude-code", "pi-openai"])])
    opened(world, screen, "#7")
    opened(world, screen, "Plan")
    opened(world, screen, "↳ Pi")
    assert ran == [
        (["plan", "acme/app#7", "--agent", "pi", "--triage", "triage-1"], {"cwd": "/work"})
    ]


@pytest.mark.parametrize("over", [{"plan_with": []}, {}])
def test_nothing_is_planned_where_planning_has_no_place(world, over):  # noqa: F811
    screen = shows(world, jobs=[triaged(**over)])
    assert "Plan" not in opened(world, screen, "#7")


def test_a_second_plan_waits_for_the_first(world):  # noqa: F811
    screen = shows(world, plan(), jobs=[triaged(number=8, plan_with=["claude-code"])])
    opened(world, screen, "#8")
    assert "Another plan is being written." in opened(world, screen, "Plan")
