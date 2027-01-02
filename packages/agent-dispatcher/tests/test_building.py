"""A whole build with stand-in agents and a made-up GitHub: the real driver, places and Git."""

import json
import os
import signal
import subprocess
import sys
import threading
import time

import pytest
import stand_ins
import yaml
from agent_dispatcher import (
    building,
    drive,
    leader,
    overview,
    places,
    plan_card,
    planning,
    run_place,
    team_board,
)
from test_plan_card import ASK
from test_plan_check import BRIEF, PLAN
from test_planning import HC, STAND_IN, home, quick  # noqa: F401 - the same repositories and settings

pytestmark = [
    pytest.mark.integration,
    pytest.mark.spec("A plan built by a team of agents"),
    pytest.mark.timeout(60),  # each turn starts a program, and a run has many
]
REPOSITORY, PLANNED = "acme/app", "planning-0123456789ab"
BUILD = "building-0123456789ab"
TWO = PLAN.replace("satisfies: [S1, S2]", "satisfies: [S1]").replace(
    "tests/test_export.py", "tests/test_one.py"
)
TWO += """\
  - id: T2
    delivers: An empty export with its header row.
    satisfies: [S2]
    paths: [src/export.py, tests/test_two.py]
    size: small
    difficulty: simple
    blocked_by: [T1]
"""
ONE = {"T1": {"satisfies": ["S1", "S2"], "test": "tests/test_export.py"}}
BOTH = {
    "T1": {"satisfies": ["S1"], "test": "tests/test_one.py"},
    "T2": {"satisfies": ["S2"], "test": "tests/test_two.py"},
}


CARDED = {
    **{name: "A late book costs a fee" for name in plan_card.SAYS},
    "pull_request": "feat(desk): charge a fee for a late book",
    "steps": {"T1": "Fee for a late book", "T2": "Fee on the receipt"},
    "asks": [],
}


# For a test of how the agents of a client are started. What a build is held to is the same for both.
either_client = pytest.mark.parametrize("build", ["claude", "pi"], indirect=True)


@pytest.fixture
def build(home, tmp_path, monkeypatch, request):  # noqa: F811
    """Hold a build of this plan, and return it as it ended."""
    client = getattr(request, "param", "claude")
    programs, world = tmp_path / "programs", tmp_path / "world"
    for each in (programs, world):
        each.mkdir()
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("STAND_INS", str(world))
    monkeypatch.delenv("AGENT_RUNTIME_HOME", raising=False)
    monkeypatch.setattr(building, "LOOK_SECONDS", 0.05)
    monkeypatch.setattr(leader, "SILENT_SECONDS", 0.3)
    monkeypatch.setattr(leader, "READY_SECONDS", 1)
    monkeypatch.setattr(planning, "WAIT_SECONDS", 0.1)
    monkeypatch.setattr(building, "WAITS", ("--idle-interval", "0", "--settle-seconds", "0"))
    (world / "origin").symlink_to(home / "work/app.git")
    listed = {
        "gh": stand_ins.program("gh", "github"),
        "agent-runtime": stand_ins.program("agent-runtime", "runtime"),
        "sandbox": '#!/bin/sh\nexec /bin/bash -c "$4"\n',  # --settings <file> -c <command>
        client: STAND_IN.format(python=sys.executable),
        "hc": HC.format(python=sys.executable, typed=programs / "typed"),
    }
    for name, text in listed.items():
        (programs / name).write_text(text)
        (programs / name).chmod(0o700)
    monkeypatch.setattr(run_place, "sandbox", lambda: [str(programs / "sandbox")])
    (home / ".gitconfig").write_text("[user]\n\tname = Ana\n\temail = ana@example.com\n")
    places.path().write_text(
        "steps:\n  planning: sandbox\n  building: sandbox\nsandbox:\n  app: {}\n"
    )
    for name in building.SKILLS:
        own = home / ".claude/skills" / name
        if not own.exists():
            own.mkdir()
            for file in ("SKILL.md", "rules.md"):
                (own / file).write_text(name)

    (home / ".claude.json").write_text("{}")

    def held(contract, tickets, *turns, name=BUILD, card=None):
        (world / "tickets.json").write_text(json.dumps(tickets))
        (programs / "turns.json").write_text(json.dumps(turns))
        run = building.Build(name, REPOSITORY, 7, "Last row", client)
        run.of, run.plan, run.goal = (
            PLANNED,
            "2026-12-25-keep-last-row",
            "An export holds every row.",
        )
        run.save()
        if card:
            (run.folder / "card.json").write_text(json.dumps(card))
        for file, text in (("plan.yaml", contract), ("brief.md", BRIEF)):
            (run.folder / file).write_text(text)
        issue = {"title": "Last row", "url": "https://example.com/7", "body": "", "comments": []}
        (run.folder / "issue.json").write_text(json.dumps(issue))
        (run.folder / "checkout").write_text(str(home / "work/app"))
        (run.folder / "terminal").write_text("t1")
        return again(name)

    return held


def again(name=BUILD):
    before = {each: signal.getsignal(each) for each in (signal.SIGTERM, signal.SIGHUP)}
    try:
        planning.hold(name)
    finally:
        for each, handler in before.items():
            signal.signal(each, handler)
    return planning.load(name)


@pytest.fixture
def goes_on(monkeypatch):
    """Go on with the build as the operator's press does, and return it as it ended."""
    monkeypatch.setattr(planning, "may_start", lambda *_step: None)
    monkeypatch.setattr(planning, "opened", lambda run: run)
    return lambda: again(building.again(BUILD).id)


def pulls():
    return stand_ins.read("pulls.json", {})


def on(branch):
    origin = stand_ins.world() / "origin"
    return stand_ins.git(origin, "ls-tree", "-r", "--name-only", branch).splitlines()


@either_client
def test_a_small_ticket_ends_in_one_pull_request_that_the_owner_merges(build):
    run = build(PLAN, ONE)
    assert (run.phase, run.note) == ("ready", "its pull request waits for you")
    (pull,) = pulls().values()
    assert (pull["baseRefName"], pull["state"], pull["isDraft"]) == ("main", "OPEN", False)
    assert run.pull == pull["url"]
    assert "For acme/app#7." in pull["body"] and "T1 is done" in pull["body"]
    assert "tests/test_export.py" not in on("main")
    kept = json.loads((run_place.Path.home() / ".claude.json").read_text()).get("projects", {})
    ours = [str(run.folder), str(run.folder / "desk/work/app")] if run.cli == "claude" else []
    assert [each for each in kept if kept[each]["hasTrustDialogAccepted"]] == ours


@pytest.mark.parametrize("said", ["go on", "Go on without it.", "leave it open", "open"])
def test_the_words_that_leave_a_step_to_its_owner(said):
    assert building.OPEN.fullmatch(said) and not building.DID.fullmatch(said)


@pytest.mark.spec("A decision written down with its plan")
def test_nothing_is_built_on_a_decision_that_was_not_merged(build, goes_on, monkeypatch):
    plan = planning.Run(PLANNED, REPOSITORY, 7, "Last row", "claude", phase="ready")
    plan.save()
    building.records.keep(plan.folder, {"decisions/a.md": "# A"})
    said = ["it was changed on GitHub", ""]
    monkeypatch.setattr(
        building.publishing, "approve", lambda run: run.github.update(approve=said.pop(0))
    )
    run = build(PLAN, ONE)
    assert run.phase == "failed" and "is not merged: it was changed on GitHub" in run.note
    assert not pulls()
    run = goes_on()
    assert (run.phase, len(pulls())) == ("ready", 1), run.note


def test_the_copy_does_not_get_from_github_what_it_has(home, tmp_path, monkeypatch):  # noqa: F811
    run = building.Build(BUILD, REPOSITORY, 7, "Last row", "claude")
    code = tmp_path / "code"
    run.revisions["code"] = planning._copied(home / "work/app", code, whole=True)
    other = tmp_path / "other"  # somebody's branch, with one commit the copy lacks
    planning._git("clone", "-q", str(home / "work/app.git"), str(other))
    who = ("-c", "user.name=Ana", "-c", "user.email=ana@example.com")
    planning._git(*who, "commit", "-q", "--allow-empty", "-m", "more", cwd=other)
    planning._git("push", "-q", "origin", "HEAD:refs/heads/more", cwd=other)
    told = tmp_path / "packets"
    monkeypatch.setenv("GIT_TRACE_PACKET", str(told))
    building._joined(run, home / "work/app", code)
    assert f"have {run.revisions['code']}" in told.read_text()
    assert planning._git("rev-parse", "origin/main", cwd=code) == run.revisions["code"]


@pytest.mark.spec("Every step in the agent's own session")
def test_a_step_opens_the_session_that_works_on_it(home, monkeypatch):  # noqa: F811
    """Its builder's or its reviewer's, by the names the orchestrator gives them."""
    run = building.Build(BUILD, REPOSITORY, 7, "Last row", "claude", phase="building")
    run.save()
    (run.folder / "terminal").write_text("t1")
    (run.folder / "plan.yaml").write_text(PLAN)
    live = [
        {"address": "t2", "name": "keep-last-row-t1", "status": "idle"},
        {"address": "t3", "name": "keep-last-row-t1-review", "status": "working"},
        {"address": "t4", "name": "keep-last-row-t10", "status": "working"},
    ]
    monkeypatch.setattr(planning, "_live", lambda: live)
    monkeypatch.setattr(planning, "_parent", lambda address: "t1" if address != "t1" else None)
    assert planning.where(run.id, "T1") == ("t3", "keep-last-row-t1-review")
    live[0]["status"], live[1]["status"] = "blocked", "done"
    assert planning.where(run.id, "T1") == ("t2", "keep-last-row-t1")
    with pytest.raises(places.Refused, match="No agent works on this step"):
        planning.where(run.id, "T2")


def test_the_lead_is_shown_the_prompt_an_agent_waits_at(home, monkeypatch):  # noqa: F811
    run = building.Build(BUILD, REPOSITORY, 7, "Last row", "claude")
    run.save()
    lead = building.Lead(run, team_board.Board(run.id), None)  # ty: ignore[invalid-argument-type]
    monkeypatch.setattr(planning, "where", lambda _run, ticket: ("t2", ticket))
    said = subprocess.CompletedProcess([], 0, "\n  Trust this?\x1b[31m\n\n> No\n", "")
    monkeypatch.setattr(building.subprocess, "run", lambda *_a, **_k: said)
    shown = lead._screen("T1")
    assert "Trust this?" in shown and "\n> No" in shown and "\x1b" not in shown
    monkeypatch.setattr(planning, "where", lambda *_a: (_ for _ in ()).throw(places.Refused("x")))
    assert "terminal is closed" in lead._screen("T1"), "a build that goes on has a new one"


def test_a_larger_plan_goes_through_a_trunk_into_one_pull_request(build):
    run = build(TWO, {**BOTH, "T1": {**BOTH["T1"], "cut": 9}})  # an agent may name its commit short
    assert run.phase == "ready", run.note
    one, two, last = pulls().values()
    trunk = "trunk/keep-last-row"
    assert [(each["baseRefName"], each["state"]) for each in (one, two, last)] == [
        (trunk, "MERGED"),
        (trunk, "MERGED"),
        ("main", "OPEN"),
    ]
    assert (last["head"], run.pull) == (trunk, last["url"])
    assert {"tests/test_one.py", "tests/test_two.py"} <= set(on(trunk))
    assert not {"tests/test_one.py", "tests/test_two.py"} & set(on("main"))
    assert one["url"] in last["body"] and two["url"] in last["body"]
    board = team_board.read(run.id)
    assert board is not None
    assert [(row["name"], row["state"]) for row in board["agents"]] == [
        ("lead", "done"),
        ("T1", "done"),
        ("T2", "done"),
    ]
    assert [row["state"] for row in board["pull_requests"]] == ["merged", "merged", "open"]


def decides(**answer):
    kind = "decision" if "action" in answer else "question"
    return {"hands": [kind, {"ticket": "T1"} | answer if kind == "decision" else answer]}


RETRY = decides(action="retry", reason="The checkout is sound.")
STUCK = {"T1": {**ONE["T1"], "blocked": [1]}}


@either_client
def test_the_lead_decides_for_a_ticket_that_is_stuck_and_says_why(build):
    run = build(PLAN, STUCK, RETRY)
    assert run.phase == "ready", run.note
    board = team_board.read(run.id)
    assert board is not None
    (row,) = board["decisions"]
    assert (row["choice"], row["why"]) == ("T1: retry", "The checkout is sound.")
    assert row["source"] == "the lead of the build"
    (pull,) = pulls().values()
    assert "T1: retry. Why: The checkout is sound." in pull["body"]
    place = json.loads((run_place.folder(f"{run.id}-lead") / "place" / "place.json").read_text())
    assert place["work"] == [str(run.folder / "lead")]
    assert (place["team"], place["hands_in"]) == (False, str(run.folder / "handed-in")), (
        "it hands in, and reaches no agent of the run"
    )
    assert str(run.folder / "desk/work/app") in place["read"], "it changes nothing it reads"


@pytest.fixture
def owner(monkeypatch):
    """Answer each question of the build, once it is asked."""
    monkeypatch.setattr(team_board, "_require_operator", lambda: None)
    asked, over = [], threading.Event()

    def answered(*answers):
        def work():
            left = list(answers)
            while left and not over.wait(0.05):
                for row in team_board.waiting(BUILD):
                    asked.append(row["question"])
                    team_board.answer(BUILD, row["id"], left.pop(0))

        threading.Thread(target=work, daemon=True).start()
        return asked

    yield answered
    over.set()


SKIP = decides(action="skip", reason="It cannot be built.")


def test_only_a_clear_yes_of_the_owner_leaves_a_ticket_out(build, owner):
    asked = owner("No, never leave it out.", "Yes.")
    apart = TWO.replace("    blocked_by: [T1]\n", "")
    run = build(apart, {**BOTH, "T1": STUCK["T1"]}, SKIP, SKIP)
    assert asked == ['Leave out "Step 1"?'] * 2
    assert run.phase == "ready", run.note
    board = team_board.read(run.id)
    assert board is not None
    assert [(row["choice"], row["source"]) for row in board["decisions"]] == [("T1: skip", "you")]
    assert "left out" in pulls()["2"]["body"]


@pytest.mark.parametrize(
    ("contract", "note"),
    [(PLAN, "nothing was built"), (TWO, "T1 was left out, and T2 cannot be built without it")],
)
def test_a_build_without_what_was_left_out_says_so(build, owner, contract, note):
    owner("yes")
    run = build(contract, {**BOTH, **STUCK}, SKIP)
    assert run.phase == "failed" and note in run.note, run.note


def test_a_ticket_of_a_person_waits_for_them_and_the_build_goes_on(build, owner):
    asked = owner("Do it", "Yes", "I did it in src/key.ts", "Done.")
    mine = TWO.replace("    size: small\n    difficulty: simple\n", "    owner: Ana\n", 1)
    run = build(mine, BOTH)
    assert run.phase == "ready", run.note
    plain, told = 'Have you done "Step 1" already?', "No agent here can do it for you. "
    assert asked == [plain, *[told + plain] * 3], "neither an order nor a yes to the advice counts"
    kept = json.loads((run.folder / "asks.json").read_text())
    assert [each["short"] for each in kept["Q2"]["options"]] == ["go on", "done"]
    assert "steps after it" in kept["Q2"]["options"][0]["why"]
    assert kept["Q2"]["example"][-1] == "You said: Do it"
    typed = (stand_ins.world().parent / "programs/typed").read_text()
    assert f"asked on its page in Dispatcher: {plain}" in typed, "its session says where to answer"
    assert kept["Q4"]["example"] == [
        *kept["Q1"]["example"],
        "What you wrote is neither of the two",
    ]
    assert run.own == {"T1": "done"} and building.checks(run, {})[0] == [True, "All 2 steps are in"]
    body = list(pulls().values())[-1]["body"]
    assert "(done by its owner)" in body and "passed on each step an agent built" in body
    assert [each["baseRefName"] for each in pulls().values()] == ["trunk/keep-last-row", "main"]


def test_a_step_its_owner_leaves_open_is_nowhere_said_to_be_built(build, owner):
    owner("Go on without it")
    mine = TWO.replace("    blocked_by: [T1]\n", "    blocked_by: [T1]\n    owner: Ana\n")
    head, tail = mine.split("    owner: Ana\n")
    mine = (
        head + "    owner: Ana\n" + tail.replace("    size: small\n    difficulty: simple\n", "", 1)
    )
    run = build(mine, BOTH, card=CARDED)
    assert run.phase == "ready", run.note
    kept = json.loads((run.folder / "asks.json").read_text())
    assert [each["short"] for each in kept["Q1"]["options"]] == ["go on", "done"]
    assert building.checks(run, {"steps": CARDED["steps"]})[:2] == [
        [True, "1 of 2 steps are in"],
        [False, "Not built here: Fee on the receipt"],
    ]
    said = run.told(team_board.read(run.id))
    assert [each["says"] for each in said["steps"]] == ["done", "left open"]
    last = list(pulls().values())[-1]
    changed, _, rest = last["body"].partition("## Not in this pull request")
    assert "Fee for a late book" in changed and "Fee on the receipt" not in changed
    assert "**Fee on the receipt:**" in rest and "(not built here)" in rest


@pytest.mark.parametrize(
    ("card", "title"),
    [
        (CARDED, "feat(desk): charge a fee for a late book"),
        ({**CARDED, "pull_request": "Something else"}, "feat: an export holds every row"),
        (None, "feat: an export holds every row"),
    ],
)
def test_the_last_pull_request_has_the_title_and_the_parts_its_owner_wants(build, card, title):
    run = build(TWO, BOTH, card=card)
    assert run.phase == "ready", run.note
    last = list(pulls().values())[-1]
    assert last["title"] == title
    parts = [line for line in last["body"].splitlines() if line.startswith("## ")]
    whole = ["## Why", "## What changed", "## When it is merged", "## How it was checked"]
    assert parts == (whole if card else [whole[1], whole[3]])


def test_a_long_goal_ends_at_a_word_in_a_title():
    run = building.Build(BUILD, REPOSITORY, 7, "Last row", "claude")
    run.goal = "Every export holds each of its rows, the last one too, and says how many it has."
    assert building._title(run) == (
        "feat: every export holds each of its rows, the last one too, and says how many"
    )
    run.goal = "CSV exports hold every row."
    assert building._title(run) == "feat: CSV exports hold every row"
    run.goal = "Fixes #12 for @ana."
    assert building._title(run) == "feat: build what issue 7 asks for"


def test_a_step_with_words_only_its_planner_follows_is_still_asked():
    said = building._whether("Key", "`src/key.ts` holds it", False, "")
    assert said["example"] == ["Step: Key", "The plan leaves it to you"]
    plan_card.ask(said, "Q1", "agent")


def test_the_one_pull_request_of_a_small_plan_has_its_title_and_text_once(build):
    run = build(PLAN, ONE, card={**CARDED, "steps": {"T1": "Fee for a late book"}})
    (pull,) = pulls().values()
    assert pull["title"] == CARDED["pull_request"] and pull["body"].count("## What changed") == 1
    building._introduced(run, None)  # ty: ignore[invalid-argument-type]
    assert list(pulls().values()) == [pull]


def test_a_step_that_an_earlier_version_took_for_done_is_asked_about(
    build, owner, goes_on, monkeypatch
):
    def refuses(*_given):
        raise planning.Failed("GitHub did not answer")

    owner("Done.", "Leave it open")
    mine = TWO.replace("    size: small\n    difficulty: simple\n", "    owner: Ana\n", 1)
    with monkeypatch.context() as now:
        now.setattr(building, "_opened", refuses)
        run = build(mine, BOTH, card=CARDED)
    assert run.phase == "failed"
    run.own = {}
    run.save()
    assert building.checks(run, CARDED)[:2] == [
        [True, "1 of 2 steps are in"],
        [False, "Not confirmed: Fee for a late book"],
    ]
    run = goes_on()
    assert run.phase == "ready" and run.own == {"T1": "open"}, run.note
    assert building.checks(run, CARDED)[1] == [False, "Not built here: Fee for a late book"]


def test_what_the_owner_merged_waits_for_them_no_more(build, monkeypatch):
    run = build(TWO, BOTH)

    def needs():
        return overview.run_needs({"building": planning.listed("building")}, {})

    def merged():
        (each,) = planning.listed("building")
        return each["became"], each["told"]["checks"][-1]

    def became(state):
        kept = pulls()
        list(kept.values())[-1]["state"] = state
        (stand_ins.world() / "pulls.json").write_text(json.dumps(kept))

    building.notice_ended()
    assert len(needs()) == 1 and merged() == ("", [False, "Nothing is live until you merge it"])
    became("MERGED")
    with monkeypatch.context() as now:
        now.setenv("PATH", "/nowhere")  # no `gh`
        building.notice_ended()
    with monkeypatch.context() as now:
        now.setattr(building, "_said", lambda *_a, **_k: "not now")
        building.notice_ended()
    assert len(needs()) == 1
    overview.overview()
    assert not needs() and merged() == ("merged", [True, "You merged it"])
    assert planning.load(run.id).phase == "ready"
    board = team_board.read(run.id)
    assert board is not None and board["pull_requests"][-1]["state"] == "merged"
    became("CLOSED")
    building.notice_ended()
    assert merged()[0] == "merged", "one that ended is not asked about again"


@pytest.mark.parametrize("phase", ["failed", "stopped", "set aside"])
def test_only_a_build_that_waits_is_looked_up(build, monkeypatch, phase):
    run = build(PLAN, ONE)
    looked = []
    monkeypatch.setattr(building, "_said", lambda *said, **_k: looked.append(said) or "{}")
    run.enter(phase)
    building.notice_ended()
    assert not looked


def test_a_build_set_aside_while_github_answers_stays_aside(build, monkeypatch):
    run = build(PLAN, ONE)

    def answers(*_said, **_more):
        planning._aside(planning.load(run.id))
        return '{"state": "MERGED"}'

    monkeypatch.setattr(building, "_said", answers)
    building.notice_ended()
    now = planning.load(run.id)
    assert isinstance(now, building.Build) and (now.phase, now.became) == ("set aside", "")


def test_a_plan_goes_aside_with_its_merged_build_and_only_then(build):
    run = build(PLAN, ONE)
    plan = planning.Run(PLANNED, REPOSITORY, 7, "Last row", "claude", "ready")
    plan.save()
    (plan.folder / "checkout").write_text((run.folder / "checkout").read_text())
    kept = pulls()
    for state, left in (("CLOSED", "ready"), ("MERGED", "set aside")):
        run.became, run.phase = "", "ready"
        run.save()
        kept["1"]["state"] = state
        (stand_ins.world() / "pulls.json").write_text(json.dumps(kept))
        planning.set_aside(run.id)
        assert planning.load(PLANNED).phase == left


@pytest.mark.spec("A plan sent back goes on where it was")
def test_a_build_that_failed_goes_on_from_where_it_stood(build, goes_on, tmp_path, home):  # noqa: F811
    said = {"said": "I cannot say."}
    again_t2 = decides(ticket="T2", action="retry", reason="The checkout is sound.")
    run = build(TWO, {**BOTH, "T2": {**BOTH["T2"], "blocked": [1]}}, *[said] * 4, again_t2)
    assert (run.phase, run.note) == ("failed", "the leader handed nothing in")
    assert [each["state"] for each in pulls().values()] == ["MERGED"]
    moved_on(home)
    run = goes_on()
    assert run.phase == "ready", run.note
    assert len(pulls()) == 3 and pulls()["3"]["baseRefName"] == "main"
    first, second = map(json.loads, (tmp_path / "programs/opened").read_text().splitlines())
    told = "# Answer what the build of a plan asks"
    assert told in first[-1] and told not in second[-1], "it knows its task"
    assert first[first.index("--session-id") + 1] in second, "in the conversation it had"


@either_client
@pytest.mark.spec("Every step in the agent's own session")
def test_the_leader_stays_open_and_its_drive_stands_under_it(build, owner, monkeypatch, tmp_path):
    """From the start, while a question waits for the owner, and after each decision."""
    opened = []

    def under(name, program, cwd):
        opened.append(name)
        subprocess.Popen(program, cwd=cwd, stdout=subprocess.DEVNULL, start_new_session=True)
        return "t5"

    monkeypatch.setattr(building.triage_terminal, "lead", under)
    owner("Go on.")
    run = build(PLAN, STUCK, decides(**ASK), RETRY)
    assert run.phase == "ready", run.note
    assert opened == [run.drive] == run.sessions("drive") and run.drive.startswith("drive-app-7-")
    (session,) = (tmp_path / "programs/opened").read_text().splitlines()
    assert "nothing needs a decision yet" in session, "it is opened once, before anything is asked"
    asked, answered = (tmp_path / "programs/typed").read_text().splitlines()
    assert "T1 asks for a decision: read " in asked and "The owner answered: Go on." in answered
    kept = [json.loads(e) for e in (tmp_path / "programs/replies").read_text().splitlines()]
    assert [each["kept"] for each in kept] == [True, True]
    assert "their answer comes here" in kept[0]["says"]
    log = (run.folder / "driver.log").read_text()
    drives = json.loads((run.folder / "driver.json").read_bytes())
    assert "T1" in log and drive.began(drives["pid"]) != drives["began"], "it ends with the build"


def test_a_driver_that_just_ended_has_a_moment_to_say_how(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    run = building.Build(BUILD, REPOSITORY, 7, "", "pi")
    run.folder.mkdir(parents=True)
    file, over = run.folder / drive.KEPT, {"pid": os.getpid(), "began": "another day"}
    file.write_text(json.dumps(over))
    driver = building.Driver(run, None)
    word = threading.Timer(0.3, file.write_text, [json.dumps({**over, "code": 0})])
    word.start()
    assert driver.poll() == 0
    word.join()
    file.write_text(json.dumps(over))
    monkeypatch.setattr(building, "GONE_SECONDS", 0)
    assert driver.poll() == -1, "nobody is left who could"


def kept(tmp_path, name):
    file = tmp_path / "programs" / name
    return file.read_text().splitlines() if file.exists() else []


@either_client
@pytest.mark.spec("Every step in the agent's own session")
def test_a_leader_that_dies_is_opened_once_more_in_its_conversation(build, tmp_path):
    run = build(PLAN, STUCK, {"dies": True}, RETRY)
    assert run.phase == "ready", run.note
    first, second = map(json.loads, kept(tmp_path, "opened"))
    assert first[first.index("--session-id") + 1] in second
    assert "T1 asks for a decision" in second[-1], "what it was asked is asked again"


@pytest.mark.spec("Every step in the agent's own session")
def test_a_leader_that_dies_again_stops_the_build(build, goes_on, tmp_path):
    run = build(PLAN, STUCK, {"dies": True}, {"dies": True}, RETRY)
    assert run.phase == "failed" and "session closed twice" in run.note
    assert len(kept(tmp_path, "opened")) == 2
    assert goes_on().phase == "ready", "and it goes on from there"


@pytest.mark.spec("Every step in the agent's own session")
def test_a_build_of_an_earlier_version_goes_on_with_a_leader_that_can_hand_in(
    build, goes_on, tmp_path
):
    said = {"said": "I cannot say."}
    run = build(PLAN, STUCK, *[said] * 4, RETRY)
    assert run.phase == "failed"
    file = run_place.folder(f"{run.id}-lead") / "place" / "place.json"
    place = json.loads(file.read_text())
    file.chmod(0o600)
    file.write_text(json.dumps({**place, "hands_in": "", "servers": {}}))
    assert goes_on().phase == "ready"
    assert json.loads(file.read_text())["hands_in"] == str(run.folder / "handed-in")
    last = json.loads(kept(tmp_path, "opened")[-1])
    assert "# Answer what the build of a plan asks" in last[-1], "it is told the new way"


@pytest.mark.spec("Every step in the agent's own session")
def test_no_request_is_written_where_its_leader_could_leave_a_link(build):
    run = build(PLAN, STUCK, RETRY)
    assert (run.folder / "given" / "T1-1.md").is_file()
    assert not [each for each in (run.folder / "lead").rglob("*") if each.suffix == ".md"]


@pytest.mark.spec("Every step in the agent's own session")
def test_a_line_that_never_reached_the_leader_is_typed_again(build, tmp_path, monkeypatch):
    monkeypatch.setattr(leader, "UNHEARD_SECONDS", 0.5)
    typed, lost = leader.Leader._type, []

    def loses(agent):
        if lost:
            return typed(agent)
        lost.append(agent._said)
        agent._due = leader.math.inf

    monkeypatch.setattr(leader.Leader, "_type", loses)
    run = build(PLAN, STUCK, RETRY)
    assert run.phase == "ready", run.note
    assert kept(tmp_path, "typed") == lost, "the request itself, not a reminder of it"


@pytest.mark.spec("Every step in the agent's own session")
def test_an_answer_about_another_step_is_not_taken(build, tmp_path):
    late = decides(ticket="T2", action="skip", reason="It was about the other one.")
    run = build(PLAN, STUCK, late, RETRY)
    assert run.phase == "ready", run.note
    said = [json.loads(each) for each in kept(tmp_path, "replies")]
    assert [each["kept"] for each in said] == [False, True] and "about T1" in said[0]["says"]


@pytest.mark.parametrize(
    ("paths", "over", "behind"),
    [
        ("src/export.py", {}, [7]),
        ("src/", {}, [7]),
        ("src/other.py", {}, []),
        ("src/export.py", {"became": "merged"}, []),
        ("src/export.py", {"phase": "set aside"}, []),
        ("src/export.py", {"repository": "acme/web"}, []),
        ("src/export.py", {"of": "planning-00000000000a"}, []),
    ],
)
def test_a_plan_is_behind_an_unmerged_build_of_the_same_files(home, paths, over, behind):  # noqa: F811
    run = building.Build(BUILD, REPOSITORY, 7, "Last row", "pi", phase="ready", of=PLANNED)
    for name, said in over.items():
        setattr(run, name, said)
    plan = planning.Run("planning-00000000000a", "acme/app", 8, "", "pi", phase="ready")
    for each, names in ((run, "src/export.py"), (plan, paths)):
        each.save()
        contract = PLAN.replace("src/export.py, tests/test_export.py", names)
        (each.folder / "plan.yaml").write_text(contract)
    assert building.behind(plan.id) == behind


def moved_on(home):  # noqa: F811
    """Something else is merged into the default branch meanwhile."""
    origin = home / "work/app.git"
    tree = stand_ins.git(origin, "rev-parse", "main^{tree}")
    made = stand_ins.git(origin, "commit-tree", tree, "-p", "main", "-m", "the other fix")
    stand_ins.git(origin, "update-ref", "refs/heads/main", made)
    return made


@pytest.mark.parametrize("contract, tickets", [(PLAN, ONE), (TWO, BOTH)])
def test_a_build_with_nothing_built_goes_on_from_what_is_published_now(
    build,
    goes_on,
    home,  # noqa: F811
    contract,
    tickets,
):
    stuck = {**tickets, "T1": {**tickets["T1"], "blocked": [1]}}
    run = build(contract, stuck, *[{"said": "I cannot say."}] * 4, RETRY)
    assert run.phase == "failed" and not pulls(), run.note
    now = moved_on(home)
    run = goes_on()
    assert run.phase == "ready", run.note
    assert run.revisions["code"] == now
    origin = stand_ins.world() / "origin"
    for pull in pulls().values():
        assert stand_ins.git(origin, "merge-base", pull["head"], now) == now


@pytest.mark.parametrize("where", ["committed", "written"])
def test_work_that_no_pull_request_has_yet_is_kept_when_a_build_goes_on(
    build,
    goes_on,
    home,  # noqa: F811
    where,
):
    run = build(PLAN, STUCK, *[{"said": "I cannot say."}] * 4, RETRY)
    before = run.revisions["code"]
    (tree,) = run.folder.glob("desk/**/app.worktrees/keep-last-row-t1")
    (tree / "half.py").write_text("half = 1\n")
    if where == "committed":
        stand_ins.git(tree, "add", "half.py")
        stand_ins.git(tree, "commit", "-q", "-m", "half")
    moved_on(home)
    run = goes_on()
    assert run.revisions["code"] == before
    assert (tree / "half.py").exists() or "half.py" in on(pulls()["1"]["head"])


def test_a_trunk_left_by_an_earlier_build_is_used_where_it_holds_nothing_new(build, home):  # noqa: F811
    origin = home / "work/app.git"
    stand_ins.git(origin, "update-ref", "refs/heads/trunk/keep-last-row", "main")
    now = moved_on(home)
    run = build(TWO, BOTH)
    assert run.phase == "ready", run.note
    assert run.revisions["trunk"] == now
    assert stand_ins.git(origin, "merge-base", "trunk/keep-last-row", now) == now


def test_a_trunk_that_holds_other_work_is_left_alone(build, home):  # noqa: F811
    origin = home / "work/app.git"
    tree = stand_ins.git(origin, "rev-parse", "main^{tree}")
    theirs = stand_ins.git(origin, "commit-tree", tree, "-p", "main", "-m", "theirs")
    stand_ins.git(origin, "update-ref", "refs/heads/trunk/keep-last-row", theirs)
    run = build(TWO, BOTH)
    assert run.phase == "failed" and "with other work" in run.note
    assert stand_ins.git(origin, "rev-parse", "trunk/keep-last-row") == theirs


@pytest.mark.parametrize(
    ("setup", "phase"),
    [
        ("git sparse-checkout set --no-cone '/*' '!/a.png' && test ! -e a.png", "ready"),
        ("echo no network; exit 3", "failed"),
    ],
    ids=["chooses its files", "fails"],
)
def test_a_checkout_is_set_up_in_the_sandbox(build, home, setup, phase):  # noqa: F811
    settings = home / "work/app/.orchestrate/config.yaml"
    settings.write_text(settings.read_text() + f"worktree:\n  setup: {json.dumps(setup)}\n")
    run = build(PLAN, ONE)
    assert run.phase == phase, run.note


@pytest.mark.parametrize(
    "check",
    [
        'export PATH="$HOME/bin":$PATH && ./all PATH=x',
        "PATH=~/a:$PATH ./all PATH=x",
        "export PATH='/a b':$PATH; export PATH=/c && ./all PATH=x",
    ],
)
def test_only_the_changes_of_path_that_a_check_begins_with_go(check):
    assert building._pathless(check) == "./all PATH=x"


def test_a_check_that_asks_a_program_for_its_path_stays_as_it_is():
    for check in ("export PATH=$(npm bin):$PATH && ./all", "PATH=`npm bin`:$PATH ./all"):
        assert building._pathless(check) == check


@pytest.mark.spec("A plan built by a team of agents")
def test_a_builder_is_told_no_check_that_its_session_refuses(build, home):  # noqa: F811
    settings = home / "work/app/.orchestrate/config.yaml"
    said = yaml.safe_load(settings.read_text())
    path = 'export PATH="$HOME/.tools/shims:$PATH" && '
    said["checks"] = {
        "fast": f"{path}./lint . && (cd api && ./types)",
        "affected": f"  export PATH=~/.tools:$PATH && {path}./tests {{base}}",
        "full": {"run": f"{path}./all"},
    }
    settings.write_text(yaml.safe_dump(said))
    run = build(PLAN, ONE)
    assert run.phase == "ready", run.note
    kept = yaml.safe_load(next(run.folder.glob("desk/**/.orchestrate/config.yaml")).read_text())
    assert kept["checks"] == {
        "fast": "./lint . && (cd api && ./types)",
        "affected": "./tests {base}",
        "full": {"run": "./all"},
    }
    assert yaml.safe_load(settings.read_text()) == said, "the owner's own stay as they are"


def test_a_setup_that_was_cut_short_is_done_again(build, home, goes_on, tmp_path):  # noqa: F811
    settings, once = home / "work/app/.orchestrate/config.yaml", tmp_path / "once"
    setup = f"test -e {once} || {{ touch {once}; sleep 60; }}; touch made-by-setup"
    settings.write_text(settings.read_text() + f"worktree:\n  setup: {json.dumps(setup)}\n")

    def stop():
        while not once.exists():
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=stop, daemon=True).start()
    run = build(PLAN, ONE)
    assert run.phase == "stopped", run.note
    run = goes_on()
    assert run.phase == "ready", run.note
    assert list(run.folder.glob("desk/**/keep-last-row-t1/made-by-setup"))


def test_a_build_whose_last_step_failed_goes_on_with_that_step(build, goes_on, monkeypatch):
    real, refused = building._said, []

    def said(*args, cwd=None):
        if args[:2] == ("pr", "create") and not refused:
            refused.append(args)
            raise building.Failed("GitHub refused pr create: no connection")
        return real(*args, cwd=cwd)

    monkeypatch.setattr(building, "_said", said)
    run = build(TWO, BOTH)
    assert (run.phase, len(pulls())) == ("failed", 2)
    run = goes_on()
    assert run.phase == "ready", run.note
    assert pulls()["3"]["baseRefName"] == "main"


def test_a_lost_connection_to_github_only_delays_a_merge(build, monkeypatch):
    real, lost = building._said, []

    def said(*args, cwd=None):
        if len(lost) < 3:
            lost.append(args)
            raise building.Failed("GitHub did not answer pr view")
        return real(*args, cwd=cwd)

    monkeypatch.setattr(building, "_said", said)
    run = build(TWO, BOTH)
    assert run.phase == "ready", run.note


def test_nothing_built_is_no_pull_request_even_where_one_was_opened(build, owner, monkeypatch):
    owner("yes")
    monkeypatch.setattr(building, "_pulls", lambda _ledger: {"T1": stand_ins.URL + "1"})
    run = build(PLAN, STUCK, SKIP)
    assert run.phase == "failed" and "nothing was built" in run.note, run.note


@pytest.fixture
def lead(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(planning, "WAIT_SECONDS", 0.01)
    monkeypatch.setattr(team_board, "_require_operator", lambda: None)
    run = building.Build(BUILD, REPOSITORY, 7, "", "pi")
    return building.Lead(run, team_board.Board(BUILD), None)  # ty: ignore[invalid-argument-type]


def test_a_question_left_open_by_a_stopped_build_is_asked_once(lead):
    asked = {"question": "Is the key there?", "recommendation": "Look.", "why": "It is needed."}
    row = {"tell": "question", "id": "Q1", "agent": "lead", **asked}
    assert team_board.Board(BUILD).tell(row)["kept"]
    threading.Timer(0.1, team_board.answer, (BUILD, "Q1", "Yes, it is.")).start()
    assert lead.ask(asked) == "Yes, it is."


def test_a_decision_whose_reason_cannot_be_shown_is_still_listed(lead):
    secret = "ghp_" + "a1B2" * 9
    lead._noted("T1", ["retry"], {"action": "retry", "reason": f"The key is {secret}."}, "x")
    board = team_board.read(BUILD)
    assert board is not None
    (row,) = board["decisions"]
    assert row["choice"] == "T1: retry" and row["why"].startswith("not shown: ")


def test_a_ticket_that_its_owner_merged_early_is_a_build_that_is_done(build, monkeypatch):
    real = building._supervised

    def merged(run, *looked):
        whole = real(run, *looked)
        run.pull = ""  # the driver saw it merged before this program looked
        return whole

    monkeypatch.setattr(building, "_supervised", merged)
    monkeypatch.setattr(building, "_done", lambda _desk, ledger: bool(ledger.get("tasks")))
    monkeypatch.setattr(building, "_states", lambda _desk, _ledger: {"T1": ("COMPLETE", "")})
    run = build(PLAN, ONE)
    assert run.phase == "ready" and run.pull.endswith("/pull/1"), run.note


def test_a_driver_that_outlived_its_run_is_ended_and_no_other_program(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    run = building.Build(BUILD, REPOSITORY, 7, "", "pi")
    run.save()
    program = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        kept = {"pid": program.pid, "began": "another moment"}
        (run.folder / "driver.json").write_text(json.dumps(kept))
        building._left(run)
        (run.folder / "driver.json").write_text('{"pid": 1')
        building._left(run)
        assert program.poll() is None, "the number is another program's by now"
        kept["began"] = building.drive.began(program.pid)
        (run.folder / "driver.json").write_text(json.dumps(kept))
        threading.Thread(target=program.wait, daemon=True).start()  # as its new parent does
        building._left(run)
        assert program.wait(5) == -signal.SIGTERM
    finally:
        program.kill()


def test_a_merge_that_stays_due_ends_the_build(build, monkeypatch):
    monkeypatch.setattr(building, "merge", lambda *_ticket: False)
    monkeypatch.setattr(building, "MERGE_SECONDS", 1)
    run = build(TWO, BOTH)
    assert run.phase == "failed" and "GitHub does not merge" in run.note


def test_a_ticket_that_went_on_by_itself_needs_no_decision(tmp_path, monkeypatch):
    file, told = tmp_path / "request.json", []
    request = {"status": "open", "reason": "stuck", "menu": ["retry"], "kind": "blocked"}
    file.write_text(json.dumps(request))

    class Agent:
        ask = settled = lambda _agent, says: told.append(says)

        def handed(self):
            file.write_text(json.dumps(request | {"status": "resolved"}))  # as the driver closes it
            return RETRY["hands"]

    def refused(*_decision):
        raise building.Failed("t1 has no open request")

    monkeypatch.setattr(building.Lead, "open", lambda _lead: Agent())
    monkeypatch.setattr(building.Lead, "_decide", refused)
    monkeypatch.setattr(building.contracts, "menu_actions", lambda _request: ["retry"])
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    run = building.Build(BUILD, REPOSITORY, 7, "", "pi")
    (run.folder / "lead").mkdir(parents=True)
    (run.folder / "given").mkdir()
    desk = building.Desk(tmp_path, tmp_path, tmp_path, run.folder / "given", None)  # ty: ignore[invalid-argument-type]
    lead = building.Lead(run, team_board.Board(BUILD), desk)
    lead.settle("t1", {"request": {"path": str(file)}, "packet": {"unit": "t1"}})
    asked, settled = told
    assert "T1 asks for a decision" in asked and "nothing is decided" in settled
    assert run.phase == "building"


@pytest.fixture
def ticket(monkeypatch):
    """A pull request as GitHub describes it, and what was asked of GitHub."""
    calls = []
    seen = {"baseRefName": "trunk/one", "headRefOid": "abc", "state": "OPEN", "isDraft": False}

    def said(*args, cwd=None):
        calls.append(args)
        return json.dumps(seen | {"defaultBranchRef": {"name": seen.get("default", "main")}})

    monkeypatch.setattr(building, "_said", said)
    return seen, calls


def merged(run_base, head="abc"):
    run = building.Build(BUILD, REPOSITORY, 7, "", "pi", base=run_base, main="main")
    return building.merge(run, stand_ins.URL + "1", head)


@pytest.mark.parametrize(
    ("into", "base", "default"),
    [
        ("main", "main", "main"),
        ("main", "trunk/one", "main"),
        ("trunk/one", "trunk/one", "trunk/one"),
        ("production", "production", "main"),
        ("trunk/two", "trunk/one", "main"),
        ("feat/one", "feat/one", "main"),
    ],
)
def test_nothing_but_the_runs_own_trunk_is_merged_into(ticket, into, base, default):
    seen, calls = ticket
    seen |= {"baseRefName": into, "default": default}
    with pytest.raises(places.Refused, match="only you merge that"):
        merged(base)
    assert not [call for call in calls if call[:2] == ("pr", "merge")]


@pytest.mark.parametrize("over", [{"headRefOid": "new"}, {"isDraft": True}, {"state": "CLOSED"}])
def test_only_the_commit_that_was_reviewed_is_merged(ticket, over):
    seen, calls = ticket
    assert merged("trunk/one")
    assert calls[-1][:2] == ("pr", "merge") and calls[-1][-2:] == ("--match-head-commit", "abc")
    del calls[:]
    seen |= over
    assert not merged("trunk/one")
    assert not [call for call in calls if call[:2] == ("pr", "merge")]


def test_a_plan_is_built_once_and_only_when_it_waits_for_the_owner(home, monkeypatch):  # noqa: F811
    opened = []
    monkeypatch.setattr(planning, "may_start", lambda *step: opened.append(step))
    monkeypatch.setattr(planning, "opened", lambda run: opened.append(run.id) or run)
    plan = planning.Run(PLANNED, REPOSITORY, 7, "Last row", "pi", "planning")
    plan.save()
    with pytest.raises(places.Refused, match="waits for you"):
        building.start(PLANNED)
    for name in ("plan.yaml", "brief.md", "issue.json", "checkout"):
        (plan.folder / name).write_text(name)
    plan.enter("ready")
    run = building.start(PLANNED)
    assert opened == [("building", REPOSITORY, "pi"), run.id]
    assert (run.folder / "plan.yaml").read_text() == "plan.yaml"
    with pytest.raises(places.Refused, match="has a build already"):
        building.start(PLANNED)
    run.enter("failed", "x")
    assert building.again(run.id).phase == "starting"
    run.began = 1.0
    run.enter("building")
    monkeypatch.setattr(planning, "lives", lambda _run: True)
    with pytest.raises(places.Refused, match="can go on"):
        building.again(run.id)
    monkeypatch.setattr(planning, "lives", lambda _run: False)
    assert building.again(run.id).phase == "starting", "its terminal vanished"
