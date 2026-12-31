"""Plans on the operator's screen: how far each is, what waits, and how one starts."""

import contextlib
import copy
import json

import pytest
from agent_dispatcher import (
    controls,
    following,
    interactive_result,
    overview,
    plan_concerns,
    planning,
    team_board,
    triage_terminal,
    tui,
    writing,
)
from test_team_screen import BOARD, opened
from test_tui import BLOCKED, DONE, IDLE, WORKING, job, refreshed, select, status, text, world  # noqa: F401
from test_tui import answer as answered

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
        "child": "plan-app-7-claude-0a",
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
    assert "NEEDS YOU 1 app #7 Plan" in said and "May the old column be deleted?" in said
    screen = shows(world, plan("asking"))
    opened(world, screen, "app #7")
    said = opened(world, screen, "Open the run")
    assert "⣦⡀ decision" in said and "Stop" in said and "Read decisions" in said


@pytest.mark.spec("Every step in the agent's own session")
def test_an_agent_at_work_opens_as_it_is_and_one_that_is_done_does_not(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tui, "foreground", lambda *args: world.ran.append(args))
    team = [
        {"name": "lead", "state": "working", "doing": "Reads.", "since": 999_940.0},
        {"name": "gather", "state": "waiting", "doing": "for lead", "since": 999_940.0},
        {"name": "decision", "state": "done", "doing": "for lead", "since": 999_940.0},
    ]
    screen = shows(world, plan(board={**BOARD, "agents": team}))
    opened(world, screen, "app #7")
    said = opened(world, screen, "Open the run")
    assert "Enter to open" in said and "Open its terminal" not in said
    for name in ("lead", "gather"):
        select(screen, f" {name}")
        screen.press("enter")
    assert world.ran == [("agent", RUN, "lead"), ("agent", RUN, "gather")]
    keys = {row.key for row in screen._planned_card(screen.views[-1], 60) if row.key}
    assert ("agent", RUN, "decision") not in keys


@pytest.mark.spec("Every step in the agent's own session")
def test_the_session_that_opens_is_the_one_found_for_that_agent(monkeypatch):
    live = {"t4": "plan-app-7-claude-0a", "t5": "gather", "t6": None, "t7": "another's"}
    found = {
        "lead": ("t4", "plan-app-7-claude-0a"),
        "gather": ("t5", "gather"),
        "t6": ("t6", "t6"),
        "deep": ("t7", "deep"),  # its address has gone to another terminal meanwhile
    }

    def get(command, _seconds):
        return json.dumps({"address": command[2], "name": live[command[2]], "state": "live"})

    seen = []
    monkeypatch.setattr(tui, "run_command", get)
    monkeypatch.setattr(tui, "lent", contextlib.nullcontext)
    monkeypatch.setattr(planning, "where", lambda run, name: found[name])
    monkeypatch.setattr(triage_terminal, "attach", seen.append)
    for name in ("lead", "gather", "t6"):
        tui.foreground("agent", RUN, name)
    assert seen == ["t4", "t5", "t6"]
    with pytest.raises(ValueError, match="no longer there"):
        tui.foreground("agent", RUN, "deep")
    assert len(seen) == 3


@pytest.mark.spec("Every step in the agent's own session")
def test_the_agents_can_be_opened_while_a_question_waits(world):  # noqa: F811
    """Whoever is asked can talk to the one that asks before they answer."""
    team = [
        {"name": "lead", "state": "waiting", "doing": "asks", "since": 999_940.0},
        {"name": "reviewer", "state": "waiting", "doing": "has read the plan", "since": 999_940.0},
    ]
    screen = shows(world, plan("asking", board={**BOARD, "agents": team}))
    view = tui.View("planned", ("app #7", RUN))
    keys = {row.key for row in screen._planned_card(view, 60) if row.key}
    assert {("agent", RUN, "lead"), ("agent", RUN, "reviewer")} <= keys


@pytest.mark.spec("Every step in the agent's own session")
@pytest.mark.parametrize("name", [RUN, "building-0123456789ab"])
def test_a_terminal_without_an_agent_to_choose_opens_by_the_name_it_was_given(
    world,  # noqa: F811
    monkeypatch,
    name,
):
    monkeypatch.setattr(tui, "foreground", lambda *args: world.ran.append(args))
    screen = shows(world, plan(assignment_id=name, board=None))
    opened(world, screen, "app #7")
    assert "Ctrl+] back" in seen(screen)
    opened(world, screen, "Open its terminal")
    assert world.ran == [("attach", "t4", "plan-app-7-claude-0a")]


def test_an_answer_reaches_the_plan_that_waits(world, monkeypatch):  # noqa: F811
    given = []
    monkeypatch.setattr(
        planning, "load", lambda _name: planning.Run(RUN, "a/b", 7, "", "pi", "asking")
    )
    monkeypatch.setattr(planning, "lives", lambda _run: True)
    monkeypatch.setattr(tui, "ask_for", lambda job, question: "Keep it.")
    monkeypatch.setattr(team_board, "answer", lambda *said: given.append(said))
    screen = shows(world, plan("asking"))
    opened(world, screen, "app #7")
    opened(world, screen, "Answer and continue")
    assert given == [(RUN, "Q1", "Keep it.")]


def test_a_whole_plan_waits_under_needs_you_and_is_read_there(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(planning, "brief", lambda name: f"the brief of {name}")
    screen = shows(world, plan("ready"))
    assert "Plan" in seen(screen) and "leaves something for you to decide" in seen(screen)
    said = opened(world, screen, "app #7")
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
    opened(world, screen, "app #7")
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
    opened(world, screen, "app #7")
    if phase == "planning":  # its question came first
        opened(world, screen, "Open the run")
    opened(world, screen, word)
    assert ended == [(word, RUN)]


@pytest.mark.parametrize("phase", ["failed", "stopped"])
def test_a_plan_that_ended_early_goes_on(world, monkeypatch, phase):  # noqa: F811
    ran = []
    monkeypatch.setattr(tui, "run_command", lambda argv, *_a, **_k: ran.append(argv[4:]) or "")
    screen = shows(world, plan(phase))
    if phase == "stopped":  # by the operator, so it asks for nothing
        opened(world, screen, "#7")
    opened(world, screen, "○ Plan" if phase == "stopped" else "app #7")
    opened(world, screen, "Go on")
    assert ran == [["plan", "--go-on", RUN]]


def triaged(**over):
    done = {"address": None, "child": None, "ran_at": None, "result": 1}
    times = {"ended_at": None, "began_at": None, "board": None}
    return {**job("triage-1", "completed"), **done, **times, **over}


def test_a_triaged_issue_is_planned_with_the_agent_the_operator_chooses(world, monkeypatch):  # noqa: F811
    ran = []
    monkeypatch.setattr(tui, "run_command", lambda argv, *_a, **k: ran.append((argv[4:], k)) or "")
    screen = shows(world, jobs=[triaged(plan_with=["claude-code", "pi-openai"])])
    opened(world, screen, "#7")
    opened(world, screen, "✓ Triage")
    opened(world, screen, "Plan")
    opened(world, screen, "↳ Pi")
    assert ran == [
        (["plan", "acme/app#7", "--agent", "pi", "--triage", "triage-1"], {"cwd": "/work"})
    ]


@pytest.mark.parametrize("over", [{"plan_with": []}, {}])
def test_nothing_is_planned_where_planning_has_no_place(world, over):  # noqa: F811
    screen = shows(world, jobs=[triaged(**over)])
    opened(world, screen, "#7")
    assert "Plan" not in opened(world, screen, "✓ Triage")


@pytest.mark.parametrize("labels", [["bug", "status:verify"], ["bug", "status:ready-to-plan"]])
def test_work_that_is_done_is_offered_no_plan(monkeypatch, labels):
    kept = {"labels": labels, "next_step": "", "issue": {}, "open_questions": []}
    monkeypatch.setattr(interactive_result, "reopen", lambda _assignment: kept)
    monkeypatch.setattr(planning, "offered", lambda _repository, *_step: ["claude-code"])
    monkeypatch.setattr(planning, "listed", lambda *_kind: [])
    monkeypatch.setattr(following, "due", list)
    monkeypatch.setattr(
        controls, "request", lambda _asked: {"interactive_jobs": [triaged(repository="acme/app")]}
    )
    (found,) = overview.dispatcher_status()["interactive_jobs"]
    assert found["plan_with"] == ([] if "status:verify" in labels else ["claude-code"])


def test_a_second_plan_waits_for_the_first(world):  # noqa: F811
    screen = shows(world, plan(), jobs=[triaged(number=8, plan_with=["claude-code"])])
    opened(world, screen, "#8")
    opened(world, screen, "✓ Triage")
    assert "Another plan is being written." in opened(world, screen, "Plan")


HELP = {
    "id": "D14",
    "by": "plan",
    "title": "Two books late",
    "example": ["Last week: Ana borrows 3 books", "This week: 2 of them are late"],
    "question": "Does she pay for both?",
    "options": [
        {
            "short": "yes",
            "says": "Yes, charge both books",
            "why": "The desk already does it when one is late and one is lost for good.",
        },
        {
            "short": "no",
            "says": "No, leave it out",
            "why": "Your rule for readers: a visit costs them no more than one fee.",
        },
    ],
}
WARNS = {**HELP, "id": "C1", "by": "reviewer", "title": "A book lost abroad"}


def carded(answers=None, asks=(HELP, WARNS), concerns=("C1",)):
    rows = [{**BOARD["concerns"][0], "id": name} for name in concerns]
    said = {
        "change": "A late book costs its reader a fee.",
        "today": "2 late books cost nothing",
        "after": "2 late books cost 4 euros",
        "affects": "31 readers with a late book",
        "asks": list(asks),
        "answers": dict(answers or {}),
    }
    return plan("ready", card=said, can_build=True, board={**BOARD, "concerns": rows})


NOTED = {"settled": False, "how": "", "why": plan_concerns.NOTE}


def picked(world, screen, part):  # noqa: F811
    """Choose an answer once its question was there long enough to be read."""
    screen.asked_at -= tui.TWICE_SECONDS
    return opened(world, screen, part)


@pytest.mark.spec("A plan is read in seconds")
def test_a_plan_opens_with_what_changes_and_what_it_asks(world):  # noqa: F811
    screen = shows(world, carded())
    opened(world, screen, "app #7")
    lines = [line.strip("│ ").rstrip() for line in text(screen, width=46, height=60)]
    said = "\n".join(lines)
    assert "Today    2 late books cost nothing" in lines
    assert said.index("A late book costs") < said.index("1 question for you")
    assert said.index("1 question for you") < said.index("1 warning from the reviewer")
    assert said.index("1 warning from") < said.index("Approve and build") < said.index("Send back")
    assert "D14" not in said and "C1" not in said and "● " not in said, "no number, and no team"


@pytest.mark.spec("A plan is read in seconds")
def test_each_question_leads_to_the_next_and_an_answer_changes_what_stands_first(
    world,  # noqa: F811
    monkeypatch,
):
    kept = []
    monkeypatch.setattr(planning, "answer", lambda *said: kept.append(said))
    screen = shows(world, carded())
    opened(world, screen, "app #7")
    said = opened(world, screen, "Two books")
    assert "Last week: Ana borrows 3 books" in said and "Does she pay for both?" in said
    assert said.index("for good.") < said.index("No, leave it out")
    said = picked(world, screen, "No, leave it out")
    assert "The reviewer warns" in said, "the next one is there at once"
    said = opened(world, screen, "Yes, charge both books")
    assert "The reviewer warns" in said and len(kept) == 1, "a key pressed twice answers once"
    said = picked(world, screen, "Yes, charge both books")
    assert kept == [(RUN, "D14", 1), (RUN, "C1", 0)]
    assert "✓ no" in said and "✓ yes" in said
    assert said.index("Send back with your answers") < said.index("Build it anyway")


@pytest.mark.spec("A plan is read in seconds")
def test_an_answer_in_ones_own_words_is_kept_and_one_not_given_changes_nothing(world, monkeypatch):  # noqa: F811
    kept, said = [], ["", "Only after 5 days."]
    monkeypatch.setattr(planning, "answer", lambda *given: kept.append(given))
    monkeypatch.setattr(tui, "ask_own", lambda _plan, _each: said.pop(0))
    screen = shows(world, carded(asks=(HELP,)))
    opened(world, screen, "app #7")
    opened(world, screen, "Two books")
    assert "Does she pay for both?" in opened(world, screen, "Write my own") and not kept
    assert "✓ your own" in opened(world, screen, "Write my own")
    assert kept == [(RUN, "D14", "Only after 5 days.")]


@pytest.mark.spec("A plan is read in seconds")
def test_a_gap_the_planner_can_close_puts_sending_back_first(world):  # noqa: F811
    screen = shows(world, carded(concerns=("C1", "C2")))
    said = opened(world, screen, "app #7")
    assert said.index("Send back 1 concern to settle") < said.index("Approve and build")


@pytest.mark.spec("Concerns settled before the owner reads the plan")
@pytest.mark.parametrize(
    ("settled", "says", "counts"),
    [
        (
            (True, True),
            "Another agent raised 2 concerns: all settled.",
            "2 decisions · 1 yours · 1 PR",
        ),
        (
            (True, False),
            "2 concerns: 1 still open. The agents that build it are told.",
            "1 concern open",
        ),
        ((False,), "1 concern: still open. The agents that build it are told.", "1 concern"),
    ],
    ids=["all", "one is open", "none"],
)
def test_what_became_of_the_concerns_is_one_line_and_a_build_stands_first(
    world,  # noqa: F811
    settled,
    says,
    counts,
):
    run = carded(asks=(HELP,), concerns=[f"C{at}" for at, _ in enumerate(settled, 1)])
    for row, well in zip(run["board"]["concerns"], settled, strict=True):
        row["came"] = {"settled": well, "how": "A scenario covers it.", "why": "It does not."}
    screen = shows(world, run)
    said = opened(world, screen, "app #7")
    assert says in said
    assert said.index("Approve and build") < said.index("Send back")
    said = opened(world, screen, "Read decisions")
    assert counts in said
    assert ("Settled" in said, "Still open" in said) == (True in settled, False in settled)


@pytest.mark.spec("Concerns settled before the owner reads the plan")
@pytest.mark.parametrize(
    ("settled", "says", "counts"),
    [
        ((), "Another agent found nothing that stops this plan", "2 decisions · 1 yours · 1 PR"),
        ((True,), "Another agent raised 1 concern: settled.", "2 decisions · 1 yours · 1 PR"),
        ((False,), "1 concern: still open. The agents that build it are told.", "1 concern"),
    ],
    ids=["alone", "beside a settled one", "beside an open one"],
)
def test_a_note_is_not_counted_as_open(world, monkeypatch, settled, says, counts):  # noqa: F811
    run = carded(asks=(HELP,), concerns=[f"C{at}" for at in range(1, len(settled) + 2)])
    first, *others = run["board"]["concerns"]
    first["came"] = {"settled": False, "how": "", "why": plan_concerns.NOTE}
    for row, well in zip(others, settled, strict=True):
        row["came"] = {"settled": well, "how": "x", "why": "y"}
    screen = shows(world, run)
    said = opened(world, screen, "app #7")
    assert says in said and "1 note for the agents that build it." in said
    said = opened(world, screen, "Read decisions")
    assert counts in said and "2 concerns" not in said
    assert "Note" in said and ("Still open" in said) == (False in settled)
    given = []
    monkeypatch.setattr(tui, "write", lambda *words: given.append(words) or "x")
    tui.ask_back(run)
    assert ("Settle the reviewer's" in given[0][2]) == (False in settled)


@pytest.mark.spec("Concerns settled before the owner reads the plan")
def test_only_what_is_open_goes_along_when_a_plan_is_sent_back(monkeypatch):
    given = []
    monkeypatch.setattr(tui, "write", lambda *said: given.append(said) or "x")
    for well in (True, False):
        run = carded(asks=(HELP,))
        run["board"]["concerns"][0]["came"] = {"settled": well, "how": "x", "why": "y"}
        tui.ask_back(run)
    assert [("Settle the reviewer's" in begins) for _, _, begins in given] == [False, True]


@pytest.mark.spec("A plan is read in seconds")
def test_the_answers_are_what_the_plan_is_sent_back_with(monkeypatch):
    given = []
    monkeypatch.setattr(tui, "write", lambda *said: given.append(said) or "x")
    tui.ask_back(carded({"D14": 1}))
    tui.ask_back(carded())
    (_, first, begins), (_, second, nothing) = given
    assert "My answer: No, leave it out" in begins and nothing == "" and first != second


@pytest.mark.spec("A plan is read in seconds")
def test_a_read_that_began_before_an_answer_does_not_undo_it(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(planning, "answer", lambda *_said: None)
    screen = shows(world, carded(asks=(HELP,)))
    before = copy.deepcopy(world.overview)
    opened(world, screen, "app #7")
    opened(world, screen, "Two books")
    world.overview = before
    screen.refresh()  # begins, and lands after the answer
    _, finish = world.jobs.pop()
    picked(world, screen, "No, leave it out")
    screen._runs()  # starts after the answer, has not yet returned
    finish(before, None)
    assert "✓ no" in seen(screen) and "Build it anyway" in seen(screen)


@pytest.mark.spec("A plan is read in seconds")
@pytest.mark.parametrize("how", ["built", "replaced"])
def test_a_plan_that_went_on_takes_no_answer(world, monkeypatch, how):  # noqa: F811
    kept = []
    monkeypatch.setattr(planning, "answer", lambda *said: kept.append(said))
    if how == "built":
        made = plan(assignment_id="building-0123456789ab")
        said = {**carded(asks=(HELP,)), "build": made["assignment_id"], "can_build": False}
        screen = shows(world, said, made)
    else:
        screen = shows(world, {**carded({"D14": 1}, asks=(HELP,)), "replaced": True})
    screen._open(tui.View("planned", ("x", RUN)))
    assert "Send back" not in seen(screen) and "Build it anyway" not in seen(screen)
    said = opened(world, screen, "Two books")
    assert "would change nothing" in said or "planned again" in said
    screen.press("enter")
    assert not kept


@pytest.mark.spec("A plan is read in seconds")
def test_what_was_added_to_the_answers_goes_along_when_one_changes(monkeypatch):
    monkeypatch.setattr(writing, "drafts", {})
    monkeypatch.setattr(tui, "_began", {})
    first = tui._carried(RUN, "My answer: yes")
    writing.drafts[first] = "My answer: yes\nAnd keep it small."
    second = tui._carried(RUN, "My answer: no")
    assert writing.drafts[second] == "My answer: no\nAnd keep it small."
    writing.drafts[second] += "\nTest it."
    assert writing.drafts[tui._carried(RUN, "My answer: yes")].endswith("small.\nTest it.")


@pytest.mark.spec("A plan is read in seconds")
def test_what_is_not_asked_is_said(world):  # noqa: F811
    left = {**BOARD["decisions"][0], "id": "D9", "yours": True}
    said = carded(asks=(HELP,))
    said["board"] = {**said["board"], "decisions": [left]}
    assert "1 more in Read decisions" in opened(world, shows(world, said), "app #7")


@pytest.mark.spec("Only a plan with a decision alerts")
def test_a_whole_plan_that_asks_nothing_waits_without_an_alert(world):  # noqa: F811
    run = carded(asks=())
    run["board"]["decisions"] = [BOARD["decisions"][1]]
    for came in ({"settled": True, "how": "x", "why": "y"}, NOTED):
        run["board"]["concerns"][0]["came"] = came
        world.written.clear()
        assert "Ready for you 1 ◆ app #7" in seen(shows(world, run)), "it is still listed"
        assert world.written == [DONE]


def undecided(what):
    run = carded(asks=(HELP,) if what == "a question" else ())
    run["board"]["decisions"] = [{**BOARD["decisions"][0], "yours": what == "a call not asked"}]
    settled = {"settled": what != "an open concern", "how": "x", "why": "y"}
    run["board"]["concerns"][0]["came"] = settled
    return {**run, **{"no card": {"card": None}, "no board": {"board": None}}.get(what, {})}


@pytest.mark.spec("Only a plan with a decision alerts")
@pytest.mark.parametrize(
    "what", ["a question", "a call not asked", "an open concern", "no card", "no board"]
)
def test_a_whole_plan_alerts_while_something_is_left_to_decide(world, what):  # noqa: F811
    shows(world, undecided(what))
    assert world.written == [BLOCKED]


@pytest.mark.spec("Only a plan with a decision alerts")
def test_the_alert_ends_with_the_last_answer(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(planning, "answer", lambda *_said: None)
    run = undecided("a question")
    run["card"]["asks"].append({**WARNS, "id": "C1"})  # a warning is answered like a question
    run["board"]["concerns"][0]["came"] = {"settled": False, "how": "", "why": plan_concerns.CHOICE}
    screen = shows(world, run)
    opened(world, screen, "app #7")
    opened(world, screen, "Two books")
    picked(world, screen, "Yes, charge both books")
    assert world.written == [BLOCKED], "the warning still waits"
    picked(world, screen, "No, leave it out")
    assert world.written == [BLOCKED, IDLE]


@pytest.mark.spec("Only a plan with a decision alerts")
def test_a_plan_written_again_alerts_only_once_that_ended_without_a_new_one(world):  # noqa: F811
    old = undecided("a question")
    again = {"assignment_id": "planning-ba9876543210", "board": {**BOARD, "questions": []}}
    screen = shows(world, old)
    for plans in (
        ({**old, "replaced": True}, plan("planning", **again)),
        (plan("failed", **again), old),
    ):
        said = {**status(), "planning": list(plans), "interactive_jobs": []}
        refreshed(screen, world, answered(needs=overview.run_needs(said, {}), dispatcher=said))
    assert world.written == [BLOCKED, WORKING, BLOCKED]


@pytest.mark.spec("Plans and status on GitHub")
def test_a_plan_says_where_it_is_on_github_and_what_is_missing_there(world):  # noqa: F811
    said = {**carded(), "proposal": "https://github.com/acme/plans/pull/3"}
    screen = shows(world, {**said, "github": "GitHub refused pr merge"})
    shown = opened(world, screen, "app #7")
    assert "github.com/acme/plans/pull/3" in shown
    assert "GitHub does not show all of this: GitHub refused pr merge" in shown
