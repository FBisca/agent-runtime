"""How loudly each thing asks for the operator: the rule, the main screen, and what Herdr is told."""

import pytest
from agent_dispatcher import attention, overview, planning, tui
from test_build_screen import BUILD, build
from test_plan_screen import HELP, RUN, carded, plan
from test_team_screen import BOARD, opened
from test_tui import (  # noqa: F401
    BLOCKED,
    HELD,
    IDLE,
    NOW,
    WORKING,
    answer,
    job,
    need,
    refreshed,
    status,
    text,
    world,
)

DONE = b"\x1b]7501;state=done:app=agent-dispatcher\x1b\\"
ASKED = {"id": "Q1", "question": "Does she pay for both?", "answer": None, "since": NOW - 240,
         "recommendation": "Yes.", "why": "The desk does.", "agent": "T1"}  # fmt: skip


def said(jobs=(), plans=(), builds=()):
    dispatcher = {
        **status(),
        "interactive_jobs": list(jobs),
        "planning": list(plans),
        "building": list(builds),
    }
    return answer(needs=overview.run_needs(dispatcher, {}), dispatcher=dispatcher)


def asks_nothing(**over):
    board = {**BOARD, "decisions": [], "concerns": [], "questions": []}
    return {**carded(asks=(), concerns=()), "board": board, **over}


def another(**over):
    return build("ready", **over) | {"assignment_id": BUILD + "2"}


def asking(**over):
    return build("asking", **over) | {"board": {**BOARD, "questions": [ASKED]}}


def rated(**runs):
    found = said(**runs)
    return attention.rated(found["needs_you"], found["dispatcher"])


CASES = {
    "an agent asks": ({"builds": [asking()]}, "urgent", "asks you", "Does she pay for both?"),
    "a plan failed": ({"plans": [plan("failed", note="its terminal is gone")]}, "urgent", "failed",
                      "Its terminal is gone. Go on, or set it aside."),
    "a build failed": ({"builds": [build("failed")]}, "urgent", "failed",
                       "It ended early. Go on, or set it aside."),
    "a triage failed": ({"jobs": [job("triage-a", "failed")]}, "urgent", "failed",
                        "It ended without a result. Investigate again, or set it aside."),
    "a plan asks": ({"plans": [carded(asks=(HELP,))]}, "urgent", "asks you",
                    "Does she pay for both?"),
    "a plan is ready": ({"plans": [asks_nothing()]}, "high", "plan to approve", ""),
    "a result asks": ({"jobs": [{**job("a", "completed"), "result": 1, "update": HELD, "asks": 1}]},
                      "urgent", "asks you", "Its result needs your decision."),
    "a result is ready": ({"jobs": [{**job("a", "completed"), "result": 1, "update": HELD}]},
                          "high", "result to approve", ""),
    "a pull request": ({"builds": [build("ready")]}, "high", "PR to merge", ""),
    "a conflict": ({"builds": [build("ready", clash=True)]}, "high", "PR conflicts", ""),
    "it is live": ({"builds": [build("ready", became="merged", after={"moved": 1, "live": "yes"})]},
                   "high", "check it live", ""),
    "it did not go live": (
        {"builds": [build("ready", became="merged", after={"moved": 1, "live": "failed"})]},
        "urgent", "not live", "It was merged, but GitHub says that it did not go live."),
}  # fmt: skip


@pytest.mark.spec("Levels of attention")
@pytest.mark.parametrize("what", CASES)
def test_each_thing_has_one_level_a_word_and_a_sentence(what):
    runs, level, word, says = CASES[what]
    (found,) = rated(**runs)
    assert (found["level"], found["word"], found["says"]) == (level, word, says)
    assert found["run"] in ("Triage", "Plan", "Build") and found["event"]


@pytest.mark.spec("Levels of attention")
def test_what_the_operator_ended_or_what_goes_on_asks_for_nothing():
    old = {**carded(asks=(HELP,)), "replaced": True}
    going = plan("planning", assignment_id="planning-ba9876543210", board=None)
    again = job("triage-new", "investigating")
    assert not rated(
        jobs=[again, job("triage-old", "failed"), job("check-a", "failed", number=8)],
        plans=[going, old],
        builds=[build("stopped", number=9)],
    )
    assert not rated(jobs=[job("triage-a", "cancelled")])
    assert not rated(jobs=[job("triage-a", "failed")], plans=[plan("planning", board=None)])
    failed = said(jobs=[job("triage-a", "failed")])
    cleared = {attention.CLEARED + "triage-a"}
    assert not attention.rated(failed["needs_you"], failed["dispatcher"], cleared=cleared)


@pytest.mark.spec("Levels of attention")
def test_the_urgent_come_first_and_the_oldest_of_each_level():
    older, newer = build("ready", number=1), another(number=2)
    older["ended_at"], newer["ended_at"] = NOW - 600, NOW - 60
    found = rated(plans=[plan("failed", number=3)], builds=[newer, older, asking(number=4)])
    assert [(each["level"], each["ticket"]) for each in found] == [
        ("urgent", "#3"), ("urgent", "#4"), ("high", "#1"), ("high", "#2")
    ]  # fmt: skip


@pytest.mark.spec("Levels of attention")
def test_an_event_keeps_its_name_until_something_new_happens():
    name = lambda **runs: rated(**runs)[0]["event"]  # noqa: E731
    assert name(builds=[build("ready")]) == name(builds=[{**build("ready"), "note": "x"}])
    live = build("ready", became="merged", after={"moved": 1, "live": "yes"})
    failed_again = build("failed") | {"ended_at": NOW}
    events = [
        name(builds=[one])
        for one in (build("ready"), build("ready", clash=True), live, build("failed"), failed_again)
    ]
    assert len(set(events)) == 5


@pytest.mark.spec("Levels of attention")
def test_a_paused_issue_is_urgent_unless_a_run_of_it_speaks_for_it():
    paused = [{"repository": "acme/app", "number": 7}, {"repository": "acme/app", "number": 9}]
    found = said(builds=[build("building")])
    (only,) = attention.rated(found["needs_you"], found["dispatcher"], paused=paused)
    assert (only["level"], only["ticket"], only["word"]) == ("urgent", "#9", "your decision")


def lines(screen):
    return [line.strip("│ ").replace("  ", " ") for line in text(screen)]


def shows(world, **runs):  # noqa: F811
    world.queue = {"queue": {"workspace": "/work", "next": None, "triage": None, "by_step": {}}}
    world.overview = said(**runs)
    return world.screen()


@pytest.mark.spec("One list by level")
def test_the_main_screen_is_one_list_by_level_and_names_each_thing_once(world):  # noqa: F811
    screen = shows(
        world,
        jobs=[job("triage-n", "investigating", number=3), {**job("kept", "completed", number=4)}],
        plans=[asks_nothing(number=2)],
        builds=[asking(number=1)],
    )
    seen = lines(screen)
    order = [next(i for i, line in enumerate(seen) if part in line) for part in (
        "! NEEDS YOU", "app #1", "Does she pay for both?", "Ready for you", "app #2",
        "Plan · plan to approve", "Working", "app #3", "Triage · investigating", "▸ 1 done",
    )]  # fmt: skip
    assert order == sorted(order)
    assert all(sum(f"app #{n}" in line for line in seen) == 1 for n in (1, 2, 3))
    assert "app #4" not in " ".join(seen), "what is done is one line until it is opened"
    assert "Nothing needs you" not in " ".join(seen)
    assert "Triage runs" not in " ".join(seen)


@pytest.mark.spec("One list by level")
@pytest.mark.parametrize(
    ("runs", "edge"),
    [
        ({"builds": [asking()], "plans": [asks_nothing(number=2)]}, "bad"),
        ({"plans": [asks_nothing()]}, "need"),
        ({"builds": [build("building")]}, "dim"),
    ],
)
def test_the_border_has_the_colour_of_the_loudest(world, runs, edge):  # noqa: F811
    screen = shows(world, **runs)
    assert {line.style for line in screen.frame(46, 60) if line.left[:1] in "╭╰" and line.left} == {
        edge
    }
    assert ("✓ Nothing needs you" in lines(screen)) == (edge == "dim")


@pytest.mark.spec("Work moves while an agent works")
def test_what_an_agent_works_on_moves_and_what_waits_for_a_machine_stands_still(world):  # noqa: F811
    screen = shows(
        world,
        jobs=[job("triage-n", "investigating", number=3)],
        plans=[plan("planning", number=4, board=None)],
        builds=[
            build("building", number=5),
            build("ready", number=6, became="merged", after={"moved": 1, "live": "no"}),
        ],
    )
    before = {n: next(x for x in lines(screen) if f"app #{n}" in x) for n in (3, 4, 5, 6)}
    world.now += tui.STEP_SECONDS
    after = {n: next(x for x in lines(screen) if f"app #{n}" in x) for n in (3, 4, 5, 6)}
    assert [n for n in before if before[n][:2] != after[n][:2]] == [3, 4, 5]
    assert "Build · going live Claude" in lines(screen)


@pytest.mark.spec("One list by level")
def test_a_failed_triage_leaves_once_it_is_set_aside(world, tmp_path):  # noqa: F811
    world.overview = said(jobs=[job("triage-a", "failed")])
    screen = world.screen(folds=tmp_path / "folds.json")
    opened(world, screen, "app #7")
    opened(world, screen, "Set aside")
    assert len(screen.views) == 1
    seen = " ".join(lines(screen))
    assert "Nothing needs you" in seen and "1 earlier" in seen
    assert attention.cleared(tmp_path / "folds.json") == {attention.CLEARED + "triage-a"}


@pytest.mark.spec("One list by level")
def test_a_paused_issue_opens_the_list_at_that_issue(world):  # noqa: F811
    world.queue = {"queue": {"workspace": "/work", "next": None, "triage": None, "by_step": {},
                             "paused": [{"repository": "acme/app", "number": 9}]}}  # fmt: skip
    screen = world.screen()
    assert "your decision" in " ".join(lines(screen)) and world.written[-1] == BLOCKED
    tui_select(screen, "app #9")
    screen.press("enter")
    assert screen.views[-1].kind == "issues"
    assert screen.views[-1].selected == ("issue", "acme/app", 9)


def tui_select(screen, part):
    from test_tui import select

    select(screen, part)


def looks(screen, world, seconds=1.0):  # noqa: F811
    """What the terminal is told while the screen is looked at for a moment."""
    screen.due = screen.runs_due = float("inf")
    for _ in range(3):
        screen.tick(seconds)
        world.settle()


@pytest.mark.spec("TUI program status")
def test_herdr_hears_each_level_by_its_own_word(world):  # noqa: F811
    screen = shows(world, builds=[build("building")])
    for runs in ({"builds": [build("ready")]}, {"builds": [asking()]}, {}):
        refreshed(screen, world, said(**runs))
    assert world.written == [WORKING, DONE, BLOCKED, IDLE]


@pytest.mark.spec("TUI program status")
@pytest.mark.parametrize("word, one, two", [
    (BLOCKED, asking(number=1), {**asking(number=2), "assignment_id": BUILD + "2"}),
    (DONE, build("ready", number=1), another(number=2)),
])  # fmt: skip
def test_a_second_event_is_heard_while_the_first_still_waits(world, word, one, two):  # noqa: F811
    screen = shows(world, builds=[one])
    refreshed(screen, world, said(builds=[one, two]))
    looks(screen, world)
    refreshed(screen, world, said(builds=[one, two]))
    looks(screen, world)
    assert world.written == [word, WORKING, word], "once more for the second, and never again"


@pytest.mark.spec("TUI program status")
def test_what_got_ready_during_something_urgent_is_heard_after_it(world):  # noqa: F811
    screen = shows(world, plans=[plan("failed", number=3)])
    refreshed(screen, world, said(plans=[plan("failed", number=3)], builds=[build("ready")]))
    refreshed(screen, world, said(builds=[build("ready")]))
    later = {**plan("failed", number=4), "ended_at": NOW}
    refreshed(screen, world, said(plans=[later], builds=[build("ready")]))
    refreshed(screen, world, said(builds=[build("ready")]))
    assert world.written == [BLOCKED, DONE, BLOCKED, IDLE], "what was heard is not said again"


@pytest.mark.spec("TUI program status")
def test_the_last_answer_ends_the_alert_without_another(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(planning, "answer", lambda *_said: None)
    run = {**asks_nothing(), "card": carded(asks=(HELP,))["card"]}
    screen = shows(world, plans=[run])
    opened(world, screen, "app #7")
    opened(world, screen, "Two books")
    world.now += tui.TWICE_SECONDS
    tui_select(screen, "Yes, charge both books")
    screen.press("enter")
    looks(screen, world)
    assert world.written == [BLOCKED, IDLE] and RUN == run["assignment_id"]


@pytest.mark.spec("TUI program status")
def test_what_was_heard_is_not_said_again_after_a_restart(world, tmp_path):  # noqa: F811
    folds, ready = tmp_path / "folds.json", said(builds=[build("ready")])
    for expected in ([DONE], [IDLE]):
        world.written.clear()
        world.overview, world.queue = ready, {"queue": {"workspace": "/w", "by_step": {}}}
        screen = world.screen(folds=folds)
        looks(screen, world)
        assert world.written == expected
    refreshed(screen, world, said(builds=[another(number=2)]))
    assert world.written == [IDLE, DONE], "what is new is said"
    (tmp_path / "tui-told.json").write_text("[1", encoding="utf-8")
    world.written.clear()
    looks(world.screen(folds=folds), world)
    assert world.written == [DONE], "a damaged record says it again rather than not at all"


@pytest.mark.spec("Levels of attention")
def test_a_card_says_its_level_first(world):  # noqa: F811
    for runs, first in (
        ({"builds": [asking()]}, "! NEEDS YOU"),  # what it asks
        ({"builds": [build("ready")]}, "◆ PR to merge"),
        ({"plans": [plan("failed")]}, "! NEEDS YOU"),
    ):
        screen = shows(world, **runs)
        tui_select(screen, "app #7")
        screen.press("right")
        assert any(line.startswith(first) for line in lines(screen)[:5])
