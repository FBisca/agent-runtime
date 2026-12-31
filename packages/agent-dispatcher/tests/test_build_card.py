"""A build, and what an agent asks while it works, read in seconds."""

import json
from typing import Any

import pytest
from agent_dispatcher import building, plan_card, planning, team_board, tui
from test_build_screen import BUILD, shows
from test_build_screen import build as built
from test_building import (  # noqa: F401
    BOTH,
    ONE,
    REPOSITORY,
    SKIP,
    STUCK,
    TWO,
    build,
    decides,
    home,
    owner,
    pulls,
)
from test_plan_card import ASK, CARD
from test_plan_check import PLAN
from test_team_screen import BOARD, opened
from test_tui import select, text, world  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.spec("A build is read in seconds"),
    pytest.mark.timeout(60),
]
NAMED: dict[str, Any] = {
    **{name: CARD[name] for name in plan_card.SAYS},
    "steps": {"T1": "Fee for a late book", "T2": "Fee on the receipt"},
    "asks": [],
}
QUESTION: dict[str, Any] = {**ASK, "id": "Q1", "by": "agent"}


def told(name=BUILD):
    run = planning.load(name)
    assert isinstance(run, building.Build)
    said = run.told(team_board.read(name))
    assert said is not None
    return said


# What it is based on ------------------------------------------------------------------------------


def test_a_finished_build_says_what_was_checked_and_its_pull_request_does_too(build):  # noqa: F811
    run = build(TWO, BOTH, card=NAMED)
    assert run.phase == "ready", run.note
    said = told()
    assert said["change"] == CARD["change"] and said["pull"] == run.pull
    assert [(each["name"], each["says"]) for each in said["steps"]] == [
        ("Fee for a late book", "done"),
        ("Fee on the receipt", "done"),
    ]
    assert [well for well, _ in said["checks"]] == [True, True, run.proof["tested"], False]
    assert said["checks"][0][1] == "All 2 steps are in"
    assert said["checks"][-1][1] == CARD["live"]
    body = list(pulls().values())[-1]["body"]
    assert body.startswith(f"{CARD['change']}\n") and "Another agent checked it" in body
    assert body.index(CARD["live"]) < body.index("For acme/app#7.")


def test_a_build_of_one_step_says_what_was_checked_of_it(build):  # noqa: F811
    run = build(PLAN, ONE, card={**NAMED, "steps": {"T1": "Fee for a late book"}})
    assert run.phase == "ready" and not run.trunk, run.note
    said = [text for _, text in told()["checks"]]
    assert said[0] == "The one step is in" and said[1].startswith("Another agent checked it")
    assert run.proof["done"] == 1 and run.proof["reviewed"]


@pytest.mark.parametrize(
    ("problems", "notes", "said"),
    [
        (0, 0, "no problem found"),
        (0, 1, "1 small remark left as it is"),
        (2, 3, "2 problems, all fixed, 3 small remarks left as they are"),
    ],
)
def test_what_a_review_left_is_not_said_to_be_nothing(tmp_path, monkeypatch, problems, notes, said):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    run = building.Build(BUILD, REPOSITORY, 7, "Fee", "pi", "ready")
    run.proof = {"done": 1, "left": [], "problems": problems, "notes": notes}
    run.proof |= {"reviewed": True, "tested": True}
    assert building.checks(run, {})[1] == [True, f"Another agent checked it: {said}"]


def test_a_build_that_stopped_does_not_say_that_all_its_steps_are_done(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    run = building.Build(BUILD, REPOSITORY, 7, "Fee", "pi", "failed")
    run.save()
    plan_card.keep(run.folder, NAMED)
    board = team_board.Board(BUILD)
    for name, doing in (("T1", "is built"), ("T2", "waits for T1")):
        state = "done" if name == "T1" else "waiting"
        board.tell({"tell": "agent", "name": name, "state": state, "doing": doing})
    (row,) = planning.listed("building")
    assert [each["state"] for each in row["told"]["steps"]] == ["done", "waiting"]


@pytest.mark.spec("A question is read in seconds")
def test_only_the_question_that_is_waited_for_is_asked(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(planning, "lives", lambda _run: True)
    run = building.Build(BUILD, REPOSITORY, 7, "Fee", "pi", "asking", waits="Q2")
    run.save()
    board = team_board.Board(BUILD)
    for name in ("Q1", "Q2"):
        row = plan_card.put(run.folder, ASK, name)
        board.tell({"tell": "question", "id": name, "agent": "lead", **row})

    def asked():
        (row,) = planning.listed("building")
        assert [x["id"] for x in row["open_asks"]] == [x["id"] for x in row["board"]["questions"]]
        return [each["id"] for each in row["open_asks"]]

    assert asked() == ["Q2"], "Q1 is of before it was stopped, and nobody reads its answer"
    run.enter("building")
    assert asked() == []
    run.waits = ""  # by an older Dispatcher, which did not say
    run.enter("asking")
    assert asked() == ["Q1", "Q2"]


@pytest.mark.spec("A question is read in seconds")
def test_a_question_that_cannot_be_shown_ends_no_build(build, owner):  # noqa: F811
    asked = owner("Go on.")
    poor = decides(question="The key is ghp_" + "a1B2" * 9)
    run = build(PLAN, STUCK, poor, poor, poor, decides(action="retry", reason="They said so."))
    assert run.phase == "ready", run.note
    assert asked == [building.UNSHOWN["question"]]


def test_what_was_left_out_is_not_said_to_be_in(build, owner):  # noqa: F811
    owner("Leave it out")
    apart = TWO.replace("    blocked_by: [T1]\n", "")
    run = build(apart, {**BOTH, "T1": STUCK["T1"]}, SKIP, card=NAMED)
    assert run.phase == "ready", run.note
    assert told()["checks"][:2] == [
        [True, "1 of 2 steps are in"],
        [False, "Left out: Fee for a late book"],
    ]


def test_reviews_and_tests_are_counted_from_what_the_orchestrator_kept(tmp_path, monkeypatch):
    rows = [
        {"kind": "review", "unit": "t1", "verdict": "block", "findings": [{}, {}]},
        {"kind": "review", "unit": "t1", "verdict": "pass", "findings": [{}]},
        {"kind": "review", "unit": "t2", "verdict": "block", "findings": [{}]},
    ]
    (tmp_path / "events.jsonl").write_text("\n".join(map(json.dumps, rows)))

    class Desk:
        kept = (tmp_path / "ledger.json", tmp_path)

    states = {"T1": ("COMPLETE", ""), "T2": ("SKIPPED", ""), "T3": ("COMPLETE", "")}
    monkeypatch.setattr(building, "_states", lambda *_: states)
    task = {"packet": {"unit": "t1"}, "ci_state": "green"}
    proof = building._proof(Desk, {"tasks": {"a": task}})  # ty: ignore[invalid-argument-type]
    assert proof == {
        "done": 2,
        "left": ["T2"],
        "problems": 2,
        "notes": 1,
        "reviewed": True,
        "tested": True,
    }
    states["T2"] = ("COMPLETE", "")
    tasks = {"a": task, "b": {"packet": {"unit": "t2"}, "ci_state": "none"}}
    proof = building._proof(Desk, {"tasks": tasks})  # ty: ignore[invalid-argument-type]
    assert (proof["problems"], proof["reviewed"], proof["tested"]) == (3, False, False)


# What an agent asks -------------------------------------------------------------------------------


@pytest.mark.spec("A question is read in seconds")
def test_a_question_nobody_could_follow_goes_back_twice_and_is_then_asked(build, owner):  # noqa: F811
    asked = owner("Try the other way.")
    poor = decides(question="Does `fee()` of T1 hold?", options=[{"says": "Yes"}])
    run = build(PLAN, STUCK, poor, poor, poor, decides(action="retry", reason="They said so."))
    assert run.phase == "ready", run.note
    assert asked == ["Does `fee()` of T1 hold?"]
    row = (team_board.read(BUILD) or {})["questions"][0]
    assert (row["recommendation"], row["why"]) == ("Yes", "It gave none.")
    assert plan_card.waiting(run.folder, ["Q1"]) == []


@pytest.mark.spec("A question is read in seconds")
def test_a_question_that_can_be_followed_is_shown_whole(build, owner):  # noqa: F811
    asked = owner("Yes, both.")
    run = build(PLAN, STUCK, decides(**ASK), decides(action="retry", reason="They said so."))
    assert run.phase == "ready", run.note
    assert asked == [ASK["question"]]
    assert plan_card.waiting(run.folder, ["Q1", "Q2"]) == [QUESTION]


@pytest.mark.spec("A question is read in seconds")
def test_leaving_a_step_out_is_asked_by_its_name_even_with_a_reason_in_code(build, owner):  # noqa: F811
    asked = owner("Keep it and try another way", "Leave it out")
    skip = decides(action="skip", reason="`fee.py` cannot be imported.")
    apart = TWO.replace("    blocked_by: [T1]\n", "")
    run = build(apart, {**BOTH, "T1": STUCK["T1"]}, skip, skip, card=NAMED)
    assert run.phase == "ready", run.note
    assert asked == ['Leave out "Fee for a late book"?'] * 2
    (each, _) = plan_card.waiting(run.folder, ["Q1", "Q2"])
    assert "no way to finish it" in each["options"][0]["why"]


def test_an_owner_is_asked_about_a_step_that_was_decided_too_often(build, owner, monkeypatch):  # noqa: F811
    monkeypatch.setattr(building, "DECIDES", 0)
    asked = owner("Go on.")
    retry = decides(action="retry", reason="Once more.")
    run = build(PLAN, STUCK, retry, retry)
    assert run.phase == "ready", run.note
    assert len(asked) == 1 and "does not get further" in asked[0]


# On the screen ------------------------------------------------------------------------------------

STEPS = [
    {"id": "T1", "name": "Fee for a late book", "state": "done", "says": "done"},
    {"id": "T2", "name": "Fee on the receipt", "state": "working", "says": "in review"},
    {"id": "T3", "name": "Fee in the yearly report", "state": "waiting", "says": "later"},
    {"id": "T4", "name": "Tell the readers", "state": "waiting", "says": "yours to do"},
]


def carded(phase="building", asks=(), **over):
    said = {name: CARD[name] for name in ("change", "today", "after")}
    told = {**said, "steps": STEPS, "checks": [], "pull": "", **over}
    return {**built(phase), "told": told, "open_asks": list(asks)}


def test_a_build_under_way_shows_its_steps_by_name_and_that_nothing_is_needed(world):  # noqa: F811
    screen = shows(world, builds=[carded()])
    said = opened(world, screen, "app #7")
    assert said.index(str(CARD["change"])) < said.index("1 of 4 done") < said.index("in review")
    assert "⣦⡀ Fee on the receipt" in said and "Needs you nothing" in said
    assert "T1" not in said, "no number of the plan"


@pytest.mark.spec("Every step in the agent's own session")
@pytest.mark.parametrize("phase", ["building", "asking"])
def test_a_step_under_way_opens_its_agent_and_so_does_the_lead(world, monkeypatch, phase):  # noqa: F811
    """Also while the build asks: an agent may wait at a prompt of its own then."""
    monkeypatch.setattr(tui, "foreground", lambda *args: world.ran.append(args))
    lead = {"name": "lead", "state": "waiting", "doing": "Watches.", "since": 1.0}
    run = {**carded(phase), "board": {**BOARD, "agents": [lead], "questions": []}}
    screen = shows(world, builds=[run])
    said = opened(world, screen, "app #7")
    assert "Enter opens the agent's session. Ctrl+] back." in said
    assert (
        said.index("◇ Leader watches") < said.index("└ ⣦⡀ Drive runs") < said.index("└ ✓ Fee for")
    )
    assert "Open its terminal" not in said, "that is the leader's"
    keys = [row.key for row in screen._planned_card(screen.views[-1], 60) if row.key]
    agents = [key[2] for key in keys if key[0] == "agent"]
    assert agents == ["lead", "drive", "T2"]
    select(screen, " Fee on the receipt")
    screen.press("enter")
    assert world.ran == [("agent", run["assignment_id"], "T2")]


@pytest.mark.parametrize("phase", list(tui.PLAN_LOOKS))
def test_a_build_opens_in_every_state_it_can_be_in(world, phase):  # noqa: F811
    run = {**carded(phase), "live": phase not in planning.OVER, "note": ""}
    screen = shows(world, builds=[run])
    over = phase in ("stopped", "set aside")  # it asks for nothing
    if over:
        opened(world, screen, "#7")
    assert "Fee for a late book" in opened(world, screen, "Build" if over else "app #7") or (
        phase == "ready"  # shows what was checked instead of its steps
    )


def test_a_finished_build_shows_its_case_its_checks_and_where_to_merge(world):  # noqa: F811
    url = "https://github.com/acme/app/pull/9"
    checks = [[True, "All 3 steps are in"], [False, "It is live once you merge it"]]
    screen = shows(world, builds=[carded("ready", checks=checks, pull=url)])
    said = opened(world, screen, "app #7")
    at = [said.index(x) for x in ("Today", "After", "✓ All 3", "! It is live", url)]
    assert at == sorted(at)


@pytest.mark.spec("A question is read in seconds")
def test_a_question_without_a_short_form_is_still_read_at_once(world):  # noqa: F811
    asked = {"id": "Q1", "agent": "lead", "question": "Does fee() hold?", "since": 1.0}
    asked = {**asked, "recommendation": "Yes", "why": "It gave none.", "answer": None}
    run = {**carded("asking"), "board": {**BOARD, "agents": [], "questions": [asked]}}
    said = opened(world, shows(world, builds=[run]), "app #7")
    assert "Does fee() hold?" in said and "Answer and continue" in said


@pytest.mark.spec("A question is read in seconds")
@pytest.mark.parametrize("own", [False, True], ids=["picked", "in their own words"])
def test_what_is_answered_reaches_the_agent_that_waits(world, monkeypatch, own):  # noqa: F811
    given = []
    monkeypatch.setattr(tui, "goes_on", lambda _run: True)
    monkeypatch.setattr(tui, "TWICE_SECONDS", 0)
    monkeypatch.setattr(tui, "ask_own", lambda *_: "Only the first.")
    monkeypatch.setattr(team_board, "answer", lambda *said: given.append(said))
    run = {**carded("asking", asks=[QUESTION]), "board": {**BOARD, "agents": []}}
    screen = shows(world, builds=[run])
    said = opened(world, screen, "app #7")
    assert said.index("1 question for you") < said.index(str(CARD["change"]))
    assert "it waits for you" in said and "Needs you nothing" not in said
    said = opened(world, screen, str(ASK["title"]))
    assert str(ASK["question"]) in said and "suggested" in said
    pick = "Write my own answer" if own else QUESTION["options"][0]["says"]
    select(screen, pick)
    screen.press("enter")
    world.settle()
    assert given == [(BUILD, "Q1", "Only the first." if own else pick)]
    assert "Your answer is with the agent." in " ".join(text(screen))


@pytest.mark.spec("A question is read in seconds")
def test_an_answer_to_a_run_that_is_over_is_not_said_to_be_sent(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tui, "goes_on", lambda _run: False)
    monkeypatch.setattr(tui, "TWICE_SECONDS", 0)
    screen = shows(world, builds=[carded("asking", asks=[QUESTION])])
    opened(world, screen, "app #7")
    opened(world, screen, str(ASK["title"]))
    said = opened(world, screen, QUESTION["options"][0]["says"])
    assert "was not sent" in said and str(ASK["question"]) in said


def test_the_main_screen_counts_the_steps_and_names_no_ticket(world):  # noqa: F811
    said = " ".join(text(shows(world, builds=[carded()])))
    assert "Build · step 2 of 4  ▰▰▱▱▱▱▱▱" in said and "T1" not in said
