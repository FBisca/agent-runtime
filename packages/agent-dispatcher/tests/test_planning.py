"""A whole planning run with stand-in agents: real repositories, places, launcher and plan checker."""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from agent_dispatcher import (
    building,
    cli,
    controls,
    leader,
    places,
    plan_card,
    plan_concerns,
    planning,
    records,
    run_place,
    seat,
    team_board,
)
from agent_dispatcher.discovery import PreviewError
from agent_runtime import agent_runtime
from test_plan_check import BRIEF, PLAN

pytestmark = [
    pytest.mark.integration,
    pytest.mark.spec("A plan by a team of agents"),
    pytest.mark.timeout(60),  # each turn starts a program, and a run has many
]
REPOSITORY = "acme/app"
SLUG = "2026-12-25-keep-last-row"
CONCERN = {
    "about": "S2",
    "concern": "Nobody asked for the header row.",
    "suggestion": "Leave it out.",
}

# One turn a line of `turns.json`: what the agent writes, what it hands in and what it says last. As the
# real ones do, it keeps the conversation in its session file and stays open when it has answered.
STAND_IN = """\
#!{python}
import json, os, pathlib, sys, time
here = pathlib.Path(__file__).parent
who = pathlib.Path(__file__).name
place = pathlib.Path(os.environ.get("AGENT_RUNTIME_PLACE", "/nothing"))
into = json.loads(place.read_text()).get("hands_in") if place.exists() else ""  # a leader has it
turns = json.loads((here / "turns.json").read_text())

def taken(argv):
    at = len(list(here.glob("turn-*")))
    (here / f"turn-{{at}}").write_text(json.dumps([argv, dict(os.environ), os.getcwd()]))
    return turns[at]

home = pathlib.Path(os.getcwd())
given = lambda *names: next(sys.argv[sys.argv.index(n) + 1] for n in names if n in sys.argv)
if who == "claude":
    folder = pathlib.Path(os.environ["HOME"], ".claude/projects/desk")
    session = folder / (given("--session-id", "--resume") + ".jsonl")
else:
    folder = pathlib.Path(given("--session-dir"))
    session = folder / ("2026-12-25_" + given("--session-id") + ".jsonl")
folder.mkdir(parents=True, exist_ok=True)

def keep(role, content, stop=None, why=None, **more):
    kind = role if who == "claude" else "message"
    message = {{"role": role, "content": content}}
    if stop:
        message["stop_reason" if who == "claude" else "stopReason"] = stop
    if why:
        message["errorMessage"] = why
    with open(session, "a") as file:
        file.write(json.dumps({{"type": kind, "message": message, **more}}) + "\\n")

def text(said):
    return [{{"type": "text", "text": said}}]

def answer(said):
    call = {{"type": "tool_use", "name": "Read", "input": {{"file_path": "src/export.py"}}}}
    if who == "claude":
        keep("assistant", [call], "tool_use")
        keep("user", [{{"type": "tool_result", "content": "x = 1"}}])
        keep("assistant", text(said), "end_turn")
    else:
        call = {{"type": "toolCall", "name": "read", "arguments": {{"path": "src/export.py"}}}}
        keep("assistant", [call], "toolUse")
        keep("toolResult", text("x = 1"))
        keep("assistant", text(said), "stop")

def written(files):
    for name, words in files.items():
        file = home / name
        file.parent.mkdir(parents=True, exist_ok=True)
        if words == "|":
            os.mkfifo(file)
        elif words.startswith("->"):
            file.symlink_to(words[2:])
        else:
            file.write_text(words)

def leads():  # stays open, and does one turn for each line that is typed
    with open(here / "opened", "a") as file:
        file.write(json.dumps(sys.argv[1:]) + "\\n")
    at = os.environ.get("HC_TERMINAL_ID", "t1")
    typed = here / ("typed" if at == "t1" else f"typed-{{at}}")
    typed.touch()
    read = len(typed.read_text().splitlines())
    last = "" if sys.argv[-2] in ("--session-id", "--resume") else sys.argv[-1]
    began = sys.argv[1:-1] if last else sys.argv[1:]
    if "nothing needs a decision yet" in last:
        keep("user", last if who == "claude" else text(last))
        answer("It begins.")
        last = ""
    while True:
        lines = typed.read_text().splitlines()
        fresh, read = ([last] if last else []) + lines[read:], len(lines)
        last = ""
        for line in fresh:
            told = line
            if line.startswith("Read ") and " and do what it says" in line:
                told += "\\n" + pathlib.Path(line[5:].partition(" and do")[0]).read_text()
            does([*began, told], line)
        time.sleep(0.02)

def does(argv, line):
    if line.startswith("The run now waits for its owner"):
        keep("user", line if who == "claude" else text(line))
        return answer("It is asked in Dispatcher.")
    turn = taken(argv)
    if turn.get("mute"):
        sys.exit(turn["code"]) if "code" in turn else time.sleep(60)
    if turn.get("deaf"):
        import signal
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    keep("user", line if who == "claude" else text(line))
    while True:
        written(turn.get("files", {{}}))
        for name in turn.get("gone", ()):
            (home / name).unlink()
        if turn.get("dies"):
            sys.exit(1)
        if turn.get("error") and who == "claude":
            return keep("assistant", text(turn["said"]), "stop_sequence", isApiErrorMessage=True)
        if turn.get("error"):
            return keep("assistant", [], "error", turn["said"])
        said = hands(*turn["hands"]) if "hands" in turn else {{"kept": True}}
        if said["kept"]:
            break
        turn = taken([*argv[:-1], said["says"]])
    answer(turn.get("said", "Done."))
    if "code" in turn:
        sys.exit(turn["code"])

def hands(what, content):
    at = f"{{time.time_ns()}}"
    asked, reply = (pathlib.Path(into, at + end) for end in (".call.json", ".reply.json"))
    asked.with_suffix(".new").write_text(json.dumps({{"what": what, "content": content}}))
    asked.with_suffix(".new").rename(asked)
    while not reply.exists():
        time.sleep(0.02)
    said = json.loads(reply.read_text())
    asked.unlink(), reply.unlink()
    with open(here / "replies", "a") as file:
        file.write(json.dumps(said) + "\\n")
    return said

leads()
"""


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    """The stand-ins need no time to be sure that they are done."""
    for name, seconds in (("ERROR_SECONDS", 0.3), ("LOOK_SECONDS", 0.02)):
        monkeypatch.setattr(planning, name, seconds)
    monkeypatch.setattr(leader, "SILENT_SECONDS", 0.3)
    monkeypatch.setattr(leader, "READY_SECONDS", 1)


# The terminals: none is listed, and what is typed into one is kept for the stand-in in it.
HC = """\
#!{python}
import json, sys
if sys.argv[1] == "send":
    with open("{typed}" + ("" if sys.argv[2] == "t1" else "-" + sys.argv[2]), "a") as file:
        file.write(sys.argv[3] + "\\n")
else:
    print(json.dumps({{"terminals": []}}))
"""


def git(folder, *args):
    named = ("-c", "user.name=x", "-c", "user.email=x@example.com")
    subprocess.run(["git", *named, *args], cwd=folder, check=True, capture_output=True)


def published(folder: Path, files: dict[str, str]) -> Path:
    """A repository of the operator's, with what is published in another one behind it."""
    behind = folder.parent / f"{folder.name}.git"
    folder.mkdir(parents=True)
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    git(folder, "init", "-q", "-b", "main")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "start")
    git(folder.parent, "clone", "-q", "--bare", str(folder), str(behind))
    git(folder, "remote", "add", "origin", str(behind))
    return folder


BUILT: list[Path] = []


def built(tmp_path_factory):
    """The operator's repositories, made once: each test starts from a copy. No fixture, so that a file
    which borrows `home` needs no other name."""
    if BUILT:
        return BUILT[0]
    home = (tmp_path_factory.mktemp("built") / "home").resolve()
    published(home / "work/app", {"src/export.py": "x = 1\n", "a.png": "picture"})
    config = "repos:\n  app: ../app\n"
    published(home / "work/plans", {".orchestrate/config.yaml": config, "app/old/plan.yaml": "x\n"})
    skills = {f"skills/{name}/SKILL.md": name for name in planning.SKILLS}
    published(home / "work/skills", skills)
    BUILT.append(home)
    return home


@pytest.fixture
def home(tmp_path_factory, tmp_path, monkeypatch):
    home = (tmp_path / "home").resolve()
    made = built(tmp_path_factory)
    shutil.copytree(made, home, symlinks=True)
    for kept in home.glob("work/*/.git/config"):  # each names the one behind it by its path
        kept.write_text(kept.read_text().replace(str(made), str(home)))
    monkeypatch.setenv("HOME", str(home))
    for name in ("STATE", "DATA", "CONFIG"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(home / name.lower()))
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    for name in ("CLAUDE_CONFIG_DIR", "PI_CODING_AGENT_DIR"):
        monkeypatch.delenv(name, raising=False)
    settings = home / "work/app/.orchestrate/config.yaml"  # on this Mac alone, not published
    settings.parent.mkdir()
    settings.write_text("plans:\n  dir: ~/work/plans/app\narchive:\n  mode: discard\n")
    (home / ".claude/skills").mkdir(parents=True)
    for name in planning.SKILLS:
        (home / ".claude/skills" / name).symlink_to(home / "work/skills/skills" / name)
    places.path().parent.mkdir(parents=True)
    places.path().write_text("steps:\n  planning: sandbox\nsandbox:\n  app: {}\n")
    monkeypatch.setattr(run_place, "sandbox", lambda: ["sandbox"])
    return home


# For a test of how a client's session is started or read. What a plan is held to is the same for both.
either_client = pytest.mark.parametrize("plan", ["claude", "pi"], indirect=True)


def terminals_beneath(monkeypatch):
    """Give a run's reviewer a terminal of its own, and return the programs opened in one."""
    beside = []

    def beneath(_name, program, cwd):
        env = {**os.environ, "HC_TERMINAL_ID": "t9"}
        beside.append(subprocess.Popen(program, cwd=cwd, env=env, start_new_session=True))
        threading.Thread(target=beside[-1].wait, daemon=True).start()  # as a terminal does
        return "t9"

    monkeypatch.setattr(seat.triage_terminal, "beside", beneath)
    return beside


@pytest.fixture
def plan(home, tmp_path, monkeypatch, request):
    """Hold a run whose agents take these turns, and return it with what each turn was given."""
    client = getattr(request, "param", "claude")
    programs = tmp_path / "programs"
    programs.mkdir()
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    (programs / "hc").write_text(HC.format(python=sys.executable, typed=programs / "typed"))
    (programs / "hc").chmod(0o700)
    beside = terminals_beneath(monkeypatch)

    def order(turn):
        return int(turn.name.removeprefix("turn-"))

    def held(*turns, held=None):
        (programs / "turns.json").write_text(json.dumps(turns))
        for each in (*programs.glob("turn-*"), *programs.glob("typed*"), *programs.glob("opened")):
            each.unlink()
        program = programs / client
        program.write_text(STAND_IN.format(python=sys.executable))
        program.chmod(0o700)
        run = planning.Run("planning-0123456789ab", REPOSITORY, 7, "Last row", client)
        run = held or run
        run.save()
        issue = {"title": "Last row", "url": "https://example.com/7", "body": "It is lost."}
        issue["comments"] = [{"author": {"login": "ana"}, "body": "Mine too."}]
        (run.folder / "issue.json").write_text(json.dumps(issue))
        (run.folder / "checkout").write_text(str(home / "work/app"))
        (run.folder / "terminal").write_text("t1")
        before = {each: signal.getsignal(each) for each in (signal.SIGTERM, signal.SIGHUP)}
        try:
            planning.hold(run.id)
        finally:
            for each, handler in before.items():
                signal.signal(each, handler)
        for each in beside:  # ended with its run, whatever came of that
            assert each.wait(5) is not None
        given = [json.loads(p.read_text()) for p in sorted(programs.glob("turn-*"), key=order)]
        return planning.load(run.id), given

    return held


OPTIONS = [
    {"short": "yes", "says": "Yes, keep the last row", "why": "Nobody loses what they wrote."},
    {"short": "no", "says": "No, leave it out", "why": "It is often empty."},
]
ASK = {
    "title": "A row without an end",
    "example": ["Ana exports 12 rows, the last one unfinished"],
    "question": "Are there 12 in the file?",
    "options": OPTIONS,
}
CARD = {
    "change": "An export holds every row.",
    "today": "12 rows give 11",
    "after": "12 rows give 12",
    "affects": "everyone who exports",
    "live": "with the next export",
    "pull_request": "fix(export): keep the last row",
    "steps": {"T1": "Keep the last row"},
    "asks": [{"about": "D1", **ASK}],
}


def files(brief=BRIEF, contract=PLAN, card=CARD):
    folder = f"work/plans/app/{SLUG}"
    texts = {f"{folder}/plan.yaml": contract, f"{folder}/brief.md": brief}
    return {**texts, "card.json": json.dumps(card)}


PLANNED = {"hands": ["plan", {"name": SLUG}]}
WRITTEN = {"files": files(), **PLANNED}


def raises(*concerns):
    """What the reviewer hands in."""
    return {"hands": ["concerns", {"concerns": [*concerns]}]}


REVIEWED, SOUND = raises(CONCERN), raises()


def settles(brief=BRIEF, how=None, **more):
    said = {"C1": "A scenario covers it now."} if how is None else how
    return {
        "files": files(brief, **more),
        "hands": ["plan", {"name": SLUG, "settled": said}],
    }


def told(run, folder=None):
    """The brief as its planner wrote it, without what Dispatcher says is open."""
    said = ((folder or run.folder) / "brief.md").read_text()
    return plan_concerns.SECTION.sub("", said)


def judges(settled=True, why="S2 covers it."):
    return {"hands": ["settled", {"settled": [{"id": "C1", "settled": settled, "why": why}]}]}


@either_client
def test_only_the_copies_of_a_plan_are_trusted_and_only_for_claude(plan, home):
    (home / ".claude.json").write_text("{}")
    run, _given = plan(*[{"said": "I give up."}] * 4)
    kept = json.loads((home / ".claude.json").read_text()).get("projects", {})
    ours = {str(run.room / each) for each in ("", "desk/work/app", "desk/work/plans")}
    assert set(kept) == (ours if run.cli == "claude" else set())


@either_client
def test_a_plan_is_corrected_reviewed_and_waits_for_the_owner(plan):
    unsaid = BRIEF.replace("Rejected: an empty file. ", "")
    run, given = plan({"files": files(unsaid), **PLANNED}, WRITTEN, REVIEWED, settles(), judges())
    assert (run.phase, run.note) == ("ready", "waits for you")
    assert (run.plan, run.tickets) == (SLUG, 1)
    assert told(run) == BRIEF
    board = team_board.read(run.id)
    assert board is not None
    assert [(row["name"], row["state"]) for row in board["agents"]] == [
        ("lead", "done"),
        ("reviewer", "done"),
    ]
    assert [(row["id"], row["yours"]) for row in board["decisions"]] == [("D1", True)]
    assert [(row["about"], row["agent"]) for row in board["concerns"]] == [("S2", "reviewer")]
    corrected = given[1][0]
    assert "D1 does not give its reasoning" in corrected[-1]
    first, read = given[0][0], given[2]
    assert "-p" not in first, "it can be talked to"
    asked, judged = given[3], given[4]
    assert (first[:-1], read[0][:-1]) == (asked[0][:-1], judged[0][:-1]), "nobody closed a session"
    assert (first[-1] in corrected, read[1]["HC_TERMINAL_ID"]) == (False, "t9")
    left = {each.name for each in run.folder.iterdir()}
    assert not left & set(planning.COPIES), "the copies are gone"
    assert not run_place.folder(run.id).joinpath("home").exists()


@pytest.mark.spec("A plan is read in seconds")
def test_a_card_that_cannot_be_followed_goes_back_and_the_reviewer_can_ask_too(plan):
    unclear = {**CARD, "change": "As D1 says, src/export.py keeps the last row."}
    asks = [{**CONCERN, "ask": ASK}, CONCERN]
    unasked = [{**CONCERN, "ask": {**ASK, "title": "See S2"}}, CONCERN]
    run, given = plan(
        {"files": files(card=unclear), **PLANNED},
        WRITTEN,
        raises(*unasked),
        raises(*asks),
    )
    assert run.phase == "ready", run.note
    assert "the owner cannot follow" in given[1][0][-1] and "'S2'" in given[3][0][-1]
    (shown,) = planning.listed()
    assert [(ask["id"], ask["by"]) for ask in shown["card"]["asks"]] == [
        ("D1", "plan"),
        ("C1", "reviewer"),
    ]
    assert [row["id"] for row in shown["board"]["concerns"]] == ["C1", "C2"]


@pytest.mark.spec("A plan is read in seconds")
def test_a_whole_plan_is_not_lost_for_its_card_or_a_question(plan):
    bad = {"files": files(card={}), **PLANNED}
    unclear = raises({**CONCERN, "ask": {"title": "x"}})
    run, _ = plan(*[bad] * planning.ROUNDS, unclear, unclear)
    assert run.phase == "ready", run.note
    (shown,) = planning.listed()
    assert shown["card"] is None and len(shown["board"]["concerns"]) == 1


@pytest.mark.spec("A plan is read in seconds")
def test_a_plan_that_was_whole_is_not_lost_while_its_card_is_corrected(plan):
    bad = {"files": files(card={}), **PLANNED}
    broken = {"files": files("# Nothing\n", card={}), **PLANNED}
    run, _ = plan(*[bad] * (planning.ROUNDS - 1), broken, REVIEWED)
    assert run.phase == "ready", run.note
    assert told(run) == BRIEF


@pytest.mark.spec("A plan is read in seconds")
def test_a_whole_plan_is_not_lost_when_its_planner_cannot_go_on(plan):
    bad = {"files": files(card={}), **PLANNED}
    run, _ = plan(bad, {"said": "usage limit", "error": True}, REVIEWED)
    assert run.phase == "ready", run.note
    assert told(run) == BRIEF


@pytest.mark.spec("A plan is read in seconds")
def test_no_concern_is_lost_when_only_the_corrected_one_comes_back(plan):
    first = [{**CONCERN, "about": "S1"}, {**CONCERN, "ask": {"title": "x"}}]
    run, _ = plan(WRITTEN, raises(*first), raises({**CONCERN, "ask": ASK}))
    assert run.phase == "ready", run.note
    (shown,) = planning.listed()
    assert [row["about"] for row in shown["board"]["concerns"]] == ["S1", "S2"]
    assert [ask["id"] for ask in shown["card"]["asks"]] == ["D1"]


@pytest.mark.spec("A plan is read in seconds")
def test_a_plan_takes_answers_only_while_it_waits_for_them(plan, monkeypatch):
    run, _ = plan(WRITTEN, REVIEWED)
    runtime = controls.runtime_boundary()

    def refuse():
        raise runtime.ControlError("not the operator")

    monkeypatch.setattr(runtime, "require_operator", refuse)
    with pytest.raises(planning.Refused, match="not the operator"):
        planning.answer(run.id, "D1", 1)
    monkeypatch.setattr(runtime, "require_operator", lambda: None)
    planning.answer(run.id, "D1", 1)
    (shown,) = planning.listed()
    assert shown["card"]["answers"] == {"D1": 1} and not shown["replaced"]
    monkeypatch.setattr(planning, "replaced", lambda _name: True)
    with pytest.raises(planning.Refused, match="any more"):
        planning.answer(run.id, "D1", 0)


@pytest.mark.spec("Every step in the agent's own session")
def test_the_planners_helpers_are_shown_and_ended_and_its_reviewer_is_not_one(plan, monkeypatch):
    monkeypatch.setattr(planning, "HELPER_SECONDS", 0.05)
    monkeypatch.setenv("HC_TERMINAL_ID", "t1")
    seen, ended, looked = [], [], []

    def started(_known, apart=()):
        seen.append(apart)
        return [{"name": "gather", "address": "t5", "status": "working"}]

    look = leader.Leader.look
    monkeypatch.setattr(planning, "_started", started)
    monkeypatch.setattr(planning, "_dismissed", lambda apart=(): ended.append(apart))
    monkeypatch.setattr(planning, "WAKE_SECONDS", 0)
    monkeypatch.setattr(leader.Leader, "look", lambda self: looked.append(self._name) or look(self))
    run, _ = plan(WRITTEN, REVIEWED, settles(BETTER), judges())
    assert run.phase == "ready", run.note
    assert set(seen) == {(run.reviewer,)}
    assert ended == [(run.reviewer,)] * 2 + [()], "after each plan that is kept, and all at the end"
    board = team_board.read(run.id)
    assert board is not None
    assert "gather" in [each["name"] for each in board["agents"]]
    assert set(looked) == {"lead", "reviewer"}, "each while the other one works"


@pytest.mark.spec("Every step in the agent's own session")
def test_a_plan_that_is_kept_despite_its_card_asks_nothing_more_of_its_planner(plan, monkeypatch):
    left = []
    review = planning._reviewer
    monkeypatch.setattr(
        planning, "_reviewer", lambda *given: left.append(leads[0]._line) or review(*given)
    )
    leads, start = [], leader.Leader.start
    monkeypatch.setattr(
        leader.Leader, "start", lambda self, *told: leads.append(self) or start(self, *told)
    )
    bad = {"files": files(card={}), **PLANNED}
    run, _ = plan(bad, {"said": "usage limit", "error": True}, REVIEWED)
    assert (run.phase, left) == ("ready", [""]), run.note


@pytest.mark.parametrize("mark", ["isMeta", "isCompactSummary", "isSidechain"])
def test_what_the_client_itself_writes_is_no_person(mark):
    """Claude keeps the summary of a long conversation as a prompt, and goes on with its turn."""
    kept = {"type": "user", "message": {"role": "user", "content": "This session goes on."}}
    assert planning._heard(json.dumps(kept)).prompt
    assert planning._heard(json.dumps(kept | {mark: True})) == planning.Heard()


def test_a_hook_that_sends_the_agent_back_to_work_ends_no_turn():
    said = "Stop hook feedback:\n- wait for gather"
    kept = {"type": "user", "isMeta": True, "message": {"role": "user", "content": said}}
    assert planning._heard(json.dumps(kept)).prompt.startswith(planning.PROGRAMS)


def test_an_answer_with_an_odd_line_end_is_one_line_of_the_session(home):
    run = waiting()
    agent = planning.Agent(run, team_board.Board(run.id), "lead", home, home)
    agent._sessions().mkdir(parents=True)
    file = agent._sessions() / f"2026_{agent._session}.jsonl"
    file.write_text('{"a": "one\u2028two\u0085three"}\n{"b": "cut', encoding="utf-8")
    assert agent._lines() == ['{"a": "one\u2028two\u0085three"}']
    with open(file, "a") as more:
        more.write(' off"}\n')
    assert agent._lines() == ['{"b": "cut off"}'] and agent._lines() == []


def test_a_session_that_is_closed_before_it_hands_in_is_opened_once_more(plan):
    run, given = plan({"said": "I am still reading.", "code": 0}, WRITTEN, SOUND)
    assert (run.phase, len(given)) == ("ready", 3), run.note


def test_the_lead_works_on_copies_of_what_is_published(plan, home):
    (home / "work/app/src/export.py").write_text("not published\n")
    run, given = plan(WRITTEN, REVIEWED)
    message, env, cwd = given[0][0][-1], given[0][1], Path(given[0][2])
    assert cwd == run.folder.resolve() / "desk"
    for said in (f"{REPOSITORY}#7", str(cwd / "work/plans/app"), str(cwd.parent / "given/skills")):
        assert said in message
    assert not re.search(r"\{\w+\}", message), "every word of the instructions is filled in"
    assert set(run.revisions) == {"app", "plans", "code", "skills"}
    assert env["AGENT_RUNTIME_PLACE"].startswith(str(run_place.folder(run.id)))


def test_the_reviewer_cannot_write_the_plan(plan):
    run, given = plan(WRITTEN, SOUND)
    lead, reviewer = (json.loads(Path(g[1]["AGENT_RUNTIME_PLACE"]).read_text()) for g in given)
    assert lead["hands_in"] != reviewer["hands_in"]
    assert (lead["team"], reviewer["team"]) == (True, False), "only the lead starts others"
    desk = str(run.folder.resolve() / "desk")
    assert lead["work"] == [desk] and f"{desk}/work/app" in lead["read"]
    assert f"{desk}/work/plans" not in lead["read"], "the plan is written there"
    assert not any(desk.startswith(folder) for folder in reviewer["write"])
    assert desk in reviewer["read"]


@pytest.mark.parametrize("said_more", [False, True])
def test_a_question_waits_for_the_owner_and_the_answer_goes_on(plan, monkeypatch, said_more):
    asked: dict[str, Any] = {**ASK, "question": "Delete the old column?"}
    monkeypatch.setattr(team_board, "_require_operator", lambda: None)
    seen = []

    def owner():
        while len(seen) <= planning.ROUNDS:
            for row in team_board.waiting("planning-0123456789ab"):
                seen.append((row["question"], planning.load("planning-0123456789ab").phase))
                team_board.answer("planning-0123456789ab", row["id"], "Keep it.")
            time.sleep(0.02)

    monkeypatch.setattr(planning, "WAIT_SECONDS", 0.05)
    threading.Thread(target=owner, daemon=True).start()
    # What an agent calls its question never decides which answer it waits for.
    asked |= {"id": "x", "tell": "agent"} if said_more else {}
    stopped = {"hands": ["question", asked]}
    refused = plan_card.TRIES if said_more else 0  # then it is asked as it is
    run, given = plan(*[stopped] * (planning.ROUNDS + 1 + refused), WRITTEN, REVIEWED)
    assert run.phase == "ready", "a question uses up no round"
    assert [row[0] for row in seen] == ["Delete the old column?"] * (planning.ROUNDS + 1)
    assert "The owner answered your question: Keep it." in given[1 + refused][0][-1]
    assert ("was not passed on" in given[1][0][-1]) is bool(refused)


OVERLOADED = [{"said": "The model is overloaded", "error": True}]


@pytest.mark.parametrize(
    ("plan", "turns", "why"),
    [
        ("claude", OVERLOADED, "The model is overloaded"),
        ("pi", OVERLOADED, "The model is overloaded"),
        ("claude", [{"said": "x", "code": 3}] * 2, "the leader's session closed twice"),
        ("claude", [{"said": "I am done."}] * 4, "the leader handed nothing in"),
        ("claude", [{"hands": ["plan", {}]}] * planning.ROUNDS, "must be the name of the plan's"),
        (
            "claude",
            [{"hands": ["plan", {"name": "2026-12-25-nothing"}]}] * planning.ROUNDS,
            "is no folder in",
        ),
        ("claude", [WRITTEN, *[{"said": "Fine."}] * 4], "the reviewer handed nothing in"),
        ("claude", [WRITTEN, *[{"hands": ["pass", {}]}] * 2], "its review could not be read"),
        ("claude", [{"said": "x", "deaf": True}], "has said nothing for too long"),
    ],
    ids=[
        "model",
        "model-pi",
        "code",
        "no-plan",
        "no-name",
        "no-folder",
        "no-review",
        "no-concerns",
        "deaf",
    ],
    indirect=["plan"],
)
def test_a_run_that_fails_says_why_and_keeps_no_plan_as_ready(plan, turns, why, monkeypatch):
    late = "too long" in why
    monkeypatch.setattr(planning, "TURN_SECONDS", 1 if late else 60)
    monkeypatch.setattr(leader, "SILENT_SECONDS", 60 if late else 0.3)
    monkeypatch.setattr(planning, "END_SECONDS", 0.2)
    run, _ = plan(*turns)
    assert run.phase == "failed" and why in run.note
    assert run.ended is not None


@pytest.mark.parametrize(
    ("kind", "why"),
    [("->", "no plain text"), ("|", "no plain text"), ("folder", "is no folder in")],
)
def test_what_is_no_file_of_the_plans_own_is_not_read(plan, home, kind, why):
    folder = f"work/plans/app/{SLUG}"
    published(home / "private", {"plan.yaml": PLAN, "brief.md": BRIEF})
    odd = f"->{home}/private/plan.yaml" if kind == "->" else kind
    linked = {f"{folder}/plan.yaml": odd, f"{folder}/brief.md": BRIEF}
    if kind == "folder":
        linked = {folder: f"->{home}/private"}
    run, given = plan({"files": linked, **PLANNED}, *[PLANNED] * (planning.ROUNDS - 1))
    assert run.phase == "failed"
    assert why in given[1][0][-1]


def test_a_plan_is_checked_against_what_is_published_now(plan, home):
    """The operator's checkout may not have it yet."""
    contract = PLAN.replace("requirements:", "spec: docs/specs/export.md\nrequirements:")
    other = home / "work/other"
    git(home / "work", "clone", "-q", str(home / "work/app.git"), str(other))
    (other / "docs/specs").mkdir(parents=True)
    (other / "docs/specs/export.md").write_text("# Export\n")
    git(other, "add", "-A")
    git(other, "commit", "-q", "-m", "a spec")
    git(other, "push", "-q", "origin", "HEAD:main")
    run, _ = plan({"files": files(contract=contract), **PLANNED}, REVIEWED)
    assert (run.phase, run.note) == ("ready", "waits for you")


def test_the_copies_hold_only_what_is_published_and_share_no_file(plan, home, monkeypatch):
    app = home / "work/app"
    git(app, "checkout", "-q", "-b", "private")
    (app / "mine.txt").write_text("not published")
    git(app, "add", "mine.txt")
    git(app, "commit", "-q", "-m", "mine")
    mine = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=app, capture_output=True, text=True
    ).stdout.strip()
    seen = {}
    looked = leader.Leader.start

    def start(self, *told):
        copy = self._run.folder / "desk/work/app"
        seen["mine"] = subprocess.run(["git", "cat-file", "-e", mine], cwd=copy).returncode
        packed = copy.glob(".git/objects/**/*")
        seen["links"] = {file.stat().st_nlink for file in packed if file.is_file()}
        return looked(self, *told)

    monkeypatch.setattr(leader.Leader, "start", start)
    run, _ = plan(WRITTEN, REVIEWED)
    assert run.phase == "ready"
    assert seen == {"mine": 1, "links": {1}}


def test_the_reviewer_reads_the_very_plan_that_was_checked(plan):
    later = {"files": {f"../desk/work/plans/app/{SLUG}/brief.md": "changed"}, **REVIEWED}
    run, given = plan(WRITTEN, later)
    message = given[1][0][-1]
    assert (run.phase, told(run)) == ("ready", BRIEF)
    assert str(run.folder.resolve() / "given/plan/plan.yaml") in message


def test_a_concern_about_something_with_a_long_name_is_kept(plan):
    run, _ = plan(WRITTEN, raises(CONCERN | {"about": "the plan " * 40}))
    board = team_board.read(run.id)
    assert run.phase == "ready" and board is not None
    assert [row["concern"] for row in board["concerns"]] == [CONCERN["concern"]]


class Terminals:
    """The operator's terminals as hc lists them: each address with the one that started it."""

    def __init__(self, monkeypatch, parents, broken=()):
        self.parents, self.broken, self.ended = parents, broken, []
        monkeypatch.setenv("HC_TERMINAL_ID", "t0")
        monkeypatch.setattr(planning.subprocess, "run", self)

    def __call__(self, command, **_options):
        if command[1] == "ls":
            rows = [{"address": a, "name": a, "state": "live"} for a in self.parents]
            said = {"terminals": rows}
        elif (command[1], command[2]) in self.broken:
            raise subprocess.TimeoutExpired(command, 15)
        elif command[2] not in self.parents:
            return subprocess.CompletedProcess(command, 3, "", '{"error": {"kind": "not_found"}}')
        else:
            said = {"parent": self.parents[command[2]]}
            self.ended.extend([command[2]] if command[1] == "kill" else [])
        return subprocess.CompletedProcess(command, 0, json.dumps(said), "")


@pytest.mark.parametrize(
    ("broken", "ended"),
    [((), ["t1", "t2"]), ((("get", "t9"),), ["t1", "t2"]), ((("kill", "t1"),), ["t2"])],
    ids=["all answer", "another's is unclear", "one does not end"],
)
def test_no_helper_outlives_the_turn_that_started_it(home, monkeypatch, broken, ended):
    """`gather` is the lead's, `deep` is gather's, and the operator's own terminal stays."""
    hc = Terminals(monkeypatch, {"t9": None, "t1": "t0", "t2": "t1"}, broken)
    planning._dismissed()
    assert sorted(hc.ended) == ended


def test_a_terminal_that_got_a_helpers_old_address_is_not_ended(home, monkeypatch):
    hc = Terminals(monkeypatch, {"t1": "t0"})
    known = {}
    assert [each["address"] for each in planning._started(known)] == ["t1"]
    hc.parents["t1"] = None  # the helper ended, and the operator opened a terminal
    planning._dismissed()
    assert not hc.ended


def test_the_reviewer_is_no_helper_of_the_planner(home, monkeypatch):
    hc = Terminals(monkeypatch, {"review-app-7": "t0", "t1": "t0", "t2": "t1"})
    apart = ("review-app-7",)
    assert [each["address"] for each in planning._started({}, apart)] == ["t1", "t2"]
    planning._dismissed(apart)
    assert sorted(hc.ended) == ["t1", "t2"]


@pytest.mark.spec("Every step in the agent's own session")
def test_each_agent_is_found_in_the_terminal_it_works_in(home, monkeypatch):
    """The lead is in the run's own; its reviewer and `gather` are under it, and the one of another run
    is not."""
    run = waiting("planning")
    (run.folder / "name").write_text("plan-app-7-claude-0a")
    (run.folder / "terminal").write_text("t1")
    parents = {"t9": None, "t1": "t0", "t2": "t1", "t3": "t2", run.reviewer: "t1"}
    Terminals(monkeypatch, parents)
    monkeypatch.setattr(planning, "lives", lambda _run: True)
    (row,) = planning.listed()
    assert (row["address"], row["child"]) == ("t1", "plan-app-7-claude-0a")
    assert planning.where(run.id, "lead") == ("t1", "plan-app-7-claude-0a")
    assert planning.where(run.id, "reviewer") == (run.reviewer, run.reviewer)
    assert run.reviewer.startswith("review-app-7-") and len(run.reviewer) <= 32
    assert planning.where(run.id, "t3") == ("t3", "t3")
    for name in ("t9", "gather"):
        with pytest.raises(planning.Refused, match=f"{name} has finished"):
            planning.where(run.id, name)


@pytest.fixture
def signals():
    both = (signal.SIGTERM, signal.SIGHUP)
    before = [signal.getsignal(each) for each in both]
    yield both
    for each, handler in zip(both, before, strict=True):
        signal.signal(each, handler)


def test_the_second_signal_does_not_cut_the_clean_up_short(signals):
    """hc says hangup, then terminate; the first one already ends the agents."""
    for each in signals:
        signal.signal(each, planning._stopped)
    with pytest.raises(SystemExit):
        signal.raise_signal(signal.SIGHUP)
    signal.raise_signal(signal.SIGTERM)
    signal.raise_signal(signal.SIGHUP)


@pytest.mark.parametrize(
    ("said", "live"),
    [
        ((0, '{"name": "planning-0123456789ab", "state": "live"}'), True),
        ((0, '{"name": "planning-0123456789ab", "state": "exited"}'), False),
        ((3, '{"error": {"kind": "not_found"}}'), False),
        ((1, "busy"), True),
        (subprocess.TimeoutExpired("hc", 15), True),
    ],
    ids=["live", "over", "gone", "broken", "late"],
)
def test_only_a_clear_answer_says_that_a_run_is_dead(home, monkeypatch, said, live):
    run = waiting()

    def hc(command, **_options):
        if isinstance(said, Exception):
            raise said
        return subprocess.CompletedProcess(command, said[0], said[1], "")

    monkeypatch.setattr(planning.subprocess, "run", hc)
    assert planning.lives(run) is live


def test_what_triage_found_is_part_of_the_issue(home):
    run = waiting()
    issue = {"title": "Last row", "url": "https://example.com/7", "body": "", "comments": []}
    (run.folder / "issue.json").write_text(json.dumps(issue))
    assert "What triage found" not in planning._issue(run)
    (run.folder / "triage.md").write_text("The loop stops one row early.")
    assert "## What triage found\n\nThe loop stops" in planning._issue(run)


def test_a_run_that_is_over_shows_nobody_at_work(home):
    run = waiting("stopped")
    told = {"tell": "agent", "name": "decision", "state": "working", "doing": "Answers."}
    assert team_board.Board(run.id).tell(told)["kept"]
    (row,) = planning.listed()
    assert [agent["state"] for agent in row["board"]["agents"]] == ["done"]


def test_a_run_and_not_the_press_removes_the_copies_a_killed_run_left(home, monkeypatch):
    left = waiting("stopped")
    (left.folder / "desk").mkdir()
    run = planning.Run("planning-00000000000a", REPOSITORY, 7, "Last row", "pi")
    planning._kept(run)
    assert (left.folder / "desk").exists(), "the press has little time"
    monkeypatch.setattr(planning.Run, "work", lambda _self: None)
    monkeypatch.setattr(planning.signal, "signal", lambda *_said: None)
    monkeypatch.setattr(planning.publishing, "move", lambda *_said: None)
    planning.hold(run.id)
    assert not (left.folder / "desk").exists()
    assert planning.load(run.id).note == "clears what earlier runs left"


@pytest.mark.parametrize("phase", ["ready", "planning"])
def test_a_run_is_held_once(home, phase):
    run = planning.Run("planning-0123456789ab", REPOSITORY, 7, "Last row", "pi", phase=phase)
    run.save()
    with pytest.raises(planning.Refused, match="started already"):
        planning.hold(run.id)


def test_only_the_operator_starts_a_run_and_one_at_a_time(home, monkeypatch, capsys):
    ran = []
    monkeypatch.chdir(home / "work/plans")
    on_github(home)
    monkeypatch.setattr(planning.shutil, "which", lambda _name: "/x")
    monkeypatch.setattr(planning, "_gh", lambda *_a: {"title": "Last row"})
    monkeypatch.setattr(planning, "_signed_in", lambda _provider: True)  # whoever runs this
    boundary = controls.runtime_boundary()
    with monkeypatch.context() as under_an_agent:
        under_an_agent.setattr(agent_runtime, "ps_entry", lambda _pid: (1, "claude"))
        assert cli.main(["plan", "acme/app#7"]) == 2, "no person is at this terminal"
    assert not planning.runs()
    monkeypatch.setattr(boundary, "require_operator", lambda: None)
    real = subprocess.run

    def run(command, **options):
        if command[0] != "hc":
            return real(command, **options)
        ran.append(command)
        said = {"address": "t1", "name": planning.runs()[0].terminal, "state": "live"}
        return subprocess.CompletedProcess(command, 0, json.dumps(said), "")

    monkeypatch.setattr(planning.subprocess, "run", run)
    assert cli.main(["plan", "acme/app#7", "--agent", "pi"]) == 0
    (started,) = planning.runs()
    assert ran[0][-2:] == ["--run", started.id]
    name = ran[0][ran[0].index("--name") + 1]
    assert re.fullmatch("plan-app-7-pi-[0-9a-f]{2}", name)
    assert (started.folder / "name").read_text() == name
    assert "hc attach t1" in capsys.readouterr().out
    assert cli.main(["plan", "acme/app#8"]) == 2
    assert "one runs at a time" in capsys.readouterr().err
    assert len(planning.runs()) == 1


@pytest.mark.parametrize(
    ("said", "starts"), [("ready", True), ("not_ready", False), ("invalid", False), ("", True)]
)
def test_pi_plans_only_where_it_is_signed_in(home, monkeypatch, said, starts):
    monkeypatch.setattr(controls.runtime_boundary(), "require_operator", lambda: None)
    monkeypatch.setattr(planning.shutil, "which", lambda _name: "/x")
    done = subprocess.CompletedProcess([], 0 if starts else 1, f"{said}\n", "")
    monkeypatch.setattr(planning.subprocess, "run", lambda *_said, **_how: done)
    if starts:
        planning.may_start("planning", REPOSITORY, "pi")
    else:
        with pytest.raises(planning.Refused, match="pi auth login openai-codex"):
            planning.may_start("planning", REPOSITORY, "pi")
    planning.may_start("planning", REPOSITORY, "claude")


def test_a_session_that_shows_nothing_says_that_it_may_need_somebody(plan, monkeypatch):
    monkeypatch.setattr(planning, "SILENT_SECONDS", 0.3)
    monkeypatch.setattr(planning, "TURN_SECONDS", 1)
    monkeypatch.setattr(planning, "END_SECONDS", 0.2)
    seen, tell = [], team_board.Board.tell
    monkeypatch.setattr(
        team_board.Board, "tell", lambda self, told: seen.append(told) or tell(self, told)
    )
    plan({"said": "x", "mute": True})
    assert (planning.SILENT, "waiting") in [(each["doing"], each["state"]) for each in seen]


@pytest.fixture
def sent_back(plan, home, monkeypatch):
    """A whole plan with a concern, and what sending it back opens."""
    old, _ = plan(WRITTEN, REVIEWED)
    (old.folder / "triage.md").write_text("The loop stops one row early.")
    monkeypatch.setattr(controls.runtime_boundary(), "require_operator", lambda: None)
    monkeypatch.setattr(planning.shutil, "which", lambda _name: "/x")
    monkeypatch.setattr(planning, "_signed_in", lambda _provider: True)
    issue = {"title": "Last row", "url": "https://example.com/7", "body": "", "comments": []}
    monkeypatch.setattr(planning, "_gh", lambda *_args: issue)
    monkeypatch.setattr(planning, "opened", lambda run: run)
    return old


def test_a_plan_sent_back_is_planned_again_with_what_the_owner_said(sent_back, home):
    old = sent_back
    run = planning.again(old.id, "Count the rows first.")
    assert (run.repository, run.number, run.cli) == (old.repository, old.number, old.cli)
    assert run.id != old.id and planning.load(old.id).phase == "ready", "until this one is whole"
    desk = planning._desk(run, home / "work/app")
    said = planning._prompt("plan-lead.md", desk.words)
    before = run.room / "given" / "before"
    assert str(before) in said and not re.search(r"\{\w+\}", said)
    assert told(run, before) == BRIEF and (before / "plan.yaml").read_text() == PLAN
    remarks = (before / "remarks.md").read_text()
    assert "Count the rows first." in remarks and CONCERN["concern"] in remarks
    assert before.parent in desk.read, "the lead cannot change what the owner said"
    assert "The loop stops" in (run.room / "given/issue.md").read_text()


def test_a_first_plan_is_told_of_no_other(plan):
    _, given = plan(WRITTEN, REVIEWED)
    assert "sent back" not in given[0][0][-1]


@pytest.mark.parametrize(
    ("phase", "said", "why"),
    [
        ("planning", "Count.", "only a plan that waits"),
        ("set aside", "Count.", "only a plan that waits"),
        ("ready", "  ", "is empty"),
        ("ready", "The key is ghp_" + "a1B2" * 9, "may hold a secret"),
    ],
)
def test_only_a_plan_that_waits_is_sent_back_and_with_words(sent_back, phase, said, why):
    sent_back.phase = phase
    sent_back.save()
    with pytest.raises(PreviewError, match=why):
        planning.again(sent_back.id, said)
    assert len(planning.runs()) == 1 and planning.load(sent_back.id).phase == phase


def test_a_plan_that_is_being_built_is_not_sent_back(sent_back):
    build = building.Build("building-0123456789ab", REPOSITORY, 7, "Last row", "pi")
    build.of = sent_back.id
    build.save()
    with pytest.raises(planning.Refused, match="has a build"):
        planning.again(sent_back.id, "Count.")


@pytest.mark.parametrize(
    ("turns", "phases"),
    [
        ([WRITTEN, REVIEWED], ("set aside", "ready")),
        (OVERLOADED, ("ready", "failed")),
    ],
    ids=["whole", "failed"],
)
def test_a_plan_goes_only_once_its_successor_is_whole(plan, sent_back, monkeypatch, turns, phases):
    old, run = sent_back, planning.again(sent_back.id, "Count the rows first.")
    with monkeypatch.context() as open_now:
        open_now.setattr(planning, "lives", lambda _run: True)
        with pytest.raises(planning.Refused, match="is being planned again"):
            building.start(old.id)
    plan(*turns, held=run)
    assert (planning.load(old.id).phase, planning.load(run.id).phase) == phases
    if phases[0] == "ready":  # so it can be sent back again, or built
        assert planning.again(old.id, "Try once more.").id not in (old.id, run.id)


def test_a_plan_stays_where_the_new_one_could_not_open(sent_back, monkeypatch):
    def refused(_run):
        raise planning.Failed("no terminal")

    monkeypatch.setattr(planning, "opened", refused)
    with pytest.raises(planning.Failed):
        planning.again(sent_back.id, "Count.")
    assert planning.load(sent_back.id).phase == "ready"


def on_github(home):
    for name in ("app", "plans"):
        url = f"https://github.com/acme/{name}.git"
        git(home / "work" / name, "remote", "set-url", "origin", url)


def waiting(phase="planning", terminal="t1"):
    run = planning.Run("planning-0123456789ab", REPOSITORY, 7, "Last row", "pi", phase=phase)
    run.began -= 2 * planning.OPEN_SECONDS
    run.save()
    (run.folder / "terminal").write_text(terminal)
    return run


@pytest.mark.parametrize("kept", ["plan-app-7-pi-3f", None], ids=["named", "from-before"])
def test_a_run_is_known_by_the_name_its_terminal_was_opened_with(home, monkeypatch, kept):
    run = waiting()
    if kept:
        (run.folder / "name").write_text(kept)
    listed = json.dumps({"name": kept or run.id, "state": "live"})
    done = subprocess.CompletedProcess([], 0, listed, "")
    monkeypatch.setattr(planning.subprocess, "run", lambda *_said, **_how: done)
    assert planning.lives(run)


def test_a_run_whose_terminal_is_gone_is_shown_as_failed_and_can_be_set_aside(home, monkeypatch):
    run = waiting()
    monkeypatch.setattr(planning, "lives", lambda _run: True)
    assert [(row["phase"], row["live"], row["address"]) for row in planning.listed()] == [
        ("planning", True, "t1")
    ]
    with pytest.raises(planning.Refused, match="still goes on"):
        planning.set_aside(run.id)
    monkeypatch.setattr(planning, "lives", lambda _run: False)
    (row,) = planning.listed()
    assert (row["phase"], row["note"], row["live"]) == ("failed", "its terminal is gone", False)
    planning.set_aside(run.id)
    assert planning.listed() == [] and len(planning.runs()) == 1


def test_only_a_whole_plan_is_read_as_one(home):
    run = waiting()
    with pytest.raises(planning.Refused, match="no whole plan"):
        planning.brief(run.id)
    for name, text in (("plan.yaml", PLAN), ("brief.md", BRIEF)):
        (run.folder / name).write_text(text)
    run.enter("ready")
    assert BRIEF in planning.brief(run.id) and PLAN in planning.brief(run.id)


@pytest.mark.parametrize(
    ("settings", "agents"),
    [
        ("steps:\n  planning: sandbox\nsandbox:\n  app: {}\n", ["claude-code", "pi-openai"]),
        ("steps:\n  building: sandbox\nsandbox:\n  app: {}\n", []),
        ("steps: nonsense\n", []),
    ],
)
def test_planning_is_offered_only_where_it_has_a_sandbox(home, monkeypatch, settings, agents):
    monkeypatch.setattr(planning.shutil, "which", lambda _name: "/x")
    places.path().write_text(settings)
    assert planning.offered(REPOSITORY) == agents


def test_planning_without_a_place_starts_nothing(home, monkeypatch, capsys):
    monkeypatch.setattr(controls.runtime_boundary(), "require_operator", lambda: None)
    monkeypatch.setattr(planning.shutil, "which", lambda _name: "/x")
    monkeypatch.chdir(home / "work/plans")
    on_github(home)
    places.path().write_text("sandbox:\n  app: {}\n")
    assert cli.main(["plan", "acme/app#7"]) == 2
    said = capsys.readouterr().err
    assert "planning has no place yet" in said and "not there" not in said
    places.path().unlink()
    assert cli.main(["plan", "acme/app#7"]) == 2
    assert "the file is not there yet and planning has no place yet" in capsys.readouterr().err
    assert planning.runs() == []


# What the reviewer raised, settled before the owner reads it ----------------------------------------

BETTER = BRIEF.replace("The export drops", "Every export drops")
SETTLES = pytest.mark.spec("Concerns settled before the owner reads the plan")


def came(run):
    (shown,) = [each for each in planning.listed() if each["assignment_id"] == run.id]
    return [(row["id"], row["came"]) for row in shown["board"]["concerns"]]


@SETTLES
@either_client
def test_the_planner_settles_a_concern_and_the_reviewer_says_whether_it_did(plan):
    run, given = plan(WRITTEN, REVIEWED, settles(BETTER), judges())
    assert run.phase == "ready", run.note
    ((_, said),) = came(run)
    assert said == {"settled": True, "how": "A scenario covers it now.", "why": "S2 covers it."}
    assert (run.folder / "brief.md").read_text() == BETTER, "nothing is open, so nothing is added"
    asked, judged = given[2][0], given[3][0]
    assert CONCERN["concern"] in asked[-1] and "A scenario covers it now." in judged[-1]
    named = given[0][0][given[0][0].index("--session-id") + 1]
    assert named in asked and named not in judged, "each goes on in its own conversation"
    assert not re.search(r"\{\w+\}", asked[-1] + judged[-1])


@SETTLES
@pytest.mark.parametrize(
    ("turns", "brief", "why"),
    [
        ([settles(BETTER), judges(False, "S2 is about another case.")], BETTER, "another case"),
        (
            [settles(BETTER), {"hands": ["settled", {}]}, {"hands": ["concerns", {}]}],
            BETTER,
            "Nobody",
        ),
        ([settles("# Nothing\n")] * planning.ROUNDS, BRIEF, "could not settle"),
        ([settles(BETTER, how={"C2": "x"})] * planning.ROUNDS, BRIEF, "could not settle"),
        ([settles(BETTER, card={})] * planning.ROUNDS, BRIEF, "could not settle"),
        ([{"said": "usage limit", "error": True}], BRIEF, "could not settle"),
    ],
    ids=["not settled", "not judged", "no plan", "not said", "no card", "no planner"],
)
def test_what_is_not_settled_goes_into_the_brief_and_the_plan_still_waits(plan, turns, brief, why):
    run, _ = plan(WRITTEN, REVIEWED, *turns)
    assert run.phase == "ready", run.note
    ((_, said),) = came(run)
    assert not said["settled"] and why in said["why"]
    kept = (run.folder / "brief.md").read_text()
    before, section, after = kept.partition("## Open concerns\n" + plan_concerns.OPEN)
    assert before + after[after.index("## Decision log") :] == brief
    assert CONCERN["concern"] in after[: after.index("## Decision log")] and section
    (shown,) = planning.listed()
    assert shown["card"] is not None


@SETTLES
def test_a_decision_does_not_leave_the_log_while_concerns_are_settled(plan):
    gone = BRIEF.replace("D1", "D2")
    card = {**CARD, "asks": [{"about": "D2", **ASK}]}
    run, given = plan(WRITTEN, REVIEWED, settles(gone, card=card), settles(BETTER), judges())
    assert run.phase == "ready", run.note
    assert "D1 left the log" in given[3][0][-1]
    assert [row["id"] for row in (team_board.read(run.id) or {})["decisions"]] == ["D1"]


@SETTLES
def test_what_the_owner_has_to_choose_is_asked_and_not_settled_for_them(plan):
    run, given = plan(WRITTEN, raises({**CONCERN, "ask": ASK}))
    assert run.phase == "ready" and len(given) == 2
    assert plan_concerns.ASKED in (run.folder / "brief.md").read_text()
    (shown,) = planning.listed()
    assert plan_card.gaps(shown["card"], shown["board"]["concerns"]) == 0
    remarks = planning._remarks(run.id, "Rename the title.")
    assert "Only the owner may choose here" in remarks
    plan_card.pick(run.folder / "answers.json", "C1", 1)
    assert "Only the owner may choose" not in planning._remarks(run.id, "As I answered.")


def weighed(*severities, **more):
    """What the reviewer says when it raises one of each of these."""
    said = [{**CONCERN, "concern": f"{each} here.", "severity": each} for each in severities]
    return raises(*({**each, **more} for each in said))


@SETTLES
def test_a_plan_with_notes_alone_waits_without_another_round(plan):
    run, given = plan(WRITTEN, weighed("note", "note"))
    assert run.phase == "ready" and len(given) == 2, run.note
    brief = (run.folder / "brief.md").read_text()
    section = brief[brief.index(plan_concerns.NOTED) : brief.index("## Decision log")]
    assert section.count("note here.") == 2 and plan_concerns.OPEN not in brief
    (shown,) = planning.listed()
    assert [each["id"] for each in shown["card"]["asks"]] == ["D1"]
    assert plan_card.gaps(shown["card"], shown["board"]["concerns"]) == 0
    assert "note here." not in planning._remarks(run.id, "Rename the title.")


@SETTLES
def test_only_what_blocks_the_plan_goes_back_to_its_planner(plan):
    raised = weighed("note", "choice", "blocker")
    how = {"C3": "A scenario covers it now."}
    settled = [{"id": "C3", "settled": True, "why": "S2 covers it."}]
    judged = {"hands": ["settled", {"settled": settled}]}
    run, given = plan(WRITTEN, raised, settles(BETTER, how=how), judged)
    assert run.phase == "ready", run.note
    asked = given[2][0][-1]
    assert "blocker here." in asked
    assert "note here." not in asked and "choice here." not in asked
    assert [(name, said["settled"], said["why"]) for name, said in came(run)] == [
        ("C1", False, plan_concerns.NOTE),
        ("C2", False, plan_concerns.CHOICE),
        ("C3", True, "S2 covers it."),
    ]


@SETTLES
def test_a_concern_that_ends_the_round_in_an_unknown_way_costs_no_plan(plan, monkeypatch):
    def broken(*_said):
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(planning, "_rechecked", broken)
    run, _ = plan(WRITTEN, REVIEWED, settles(BETTER))
    assert run.phase == "ready", run.note
    assert [each["settled"] for _, each in came(run)] == [False]


@pytest.mark.parametrize("level", ["##", "###"])
def test_the_decision_log_stays_whatever_its_heading(level):
    brief = f"# A\n\n## What\nx\n\n{level} Decision log\n- **D1 Keep it.**\n"
    row = {"id": "C1", "about": "S1", "concern": "x.", "suggestion": "y.", "came": None}
    once = plan_concerns.in_brief(brief, [row], None)
    assert once.index("## Open concerns") < once.index("Decision log")
    assert plan_concerns.in_brief(once, [row], None) == once
    assert plan_concerns.without(once) == brief


# A plan that was sent back goes on in the same conversation -------------------------------------------

GOES_ON = pytest.mark.spec("A plan sent back goes on where it was")


@GOES_ON
@either_client
def test_a_plan_sent_back_goes_on_in_the_same_conversations(plan, sent_back):
    old, first = sent_back, json.loads((sent_back.folder / "sessions.json").read_bytes())
    run = planning.again(old.id, "Count the rows first.")
    run, given = plan(settles(BETTER), SOUND, held=run)
    assert run.phase == "ready", run.note
    lead, reviewer = given[0], given[1]
    assert first[run.cli]["lead"] in lead[0] and first[run.cli]["reviewer"] in reviewer[0]
    if run.cli == "claude":
        assert "--resume" in lead[0] and "--resume" in reviewer[0]
    assert "This is the same conversation" in lead[0][-1]
    assert "start-planning/SKILL.md" not in lead[0][-1], "it is not told the whole process again"
    assert not re.search(r"\{\w+\}", lead[0][-1] + reviewer[0][-1])
    assert Path(lead[2]).parent == old.folder.resolve(), "the paths it knows still hold"
    assert (run.folder / "brief.md").read_text() == BETTER
    assert (old.folder / "brief.md").read_text() != BETTER
    assert not {each.name for each in old.folder.iterdir()} & set(planning.COPIES)
    assert "## Open concerns" not in (run.folder / "brief.md").read_text()
    third = planning.again(run.id, "And the header.")
    assert third.root == old.id


@GOES_ON
def test_the_planner_finds_its_plan_and_card_where_it_left_them(plan, sent_back):
    run = planning.again(sent_back.id, "Leave it as it is.")
    run, _ = plan(PLANNED, SOUND, held=run)
    assert run.phase == "ready", run.note
    assert (run.folder / "brief.md").read_text() == BRIEF, "without what was open before"
    (shown,) = [each for each in planning.listed() if each["assignment_id"] == run.id]
    assert [ask["id"] for ask in shown["card"]["asks"]] == ["D1"]


@GOES_ON
@pytest.mark.parametrize("gone", [True, False], ids=["gone", "cannot be opened"])
@either_client
def test_a_conversation_that_is_lost_begins_anew(plan, sent_back, home, gone):
    turns = [WRITTEN, SOUND]
    if gone:
        for each in [*home.rglob("*.jsonl")]:
            each.unlink()
    else:
        turns = [*[{"mute": True, "code": 1}] * 2, WRITTEN, SOUND]
    run = planning.again(sent_back.id, "Count the rows first.")
    run, given = plan(*turns, held=run)
    assert run.phase == "ready", run.note
    told = given[-2][0]
    assert "start-planning/SKILL.md" in told[-1] and "**Sent back.**" in told[-1]


@pytest.fixture
def goes_on(monkeypatch):
    """What the operator's press on Go on opens."""
    monkeypatch.setattr(controls.runtime_boundary(), "require_operator", lambda: None)
    monkeypatch.setattr(team_board, "_require_operator", lambda: None)
    monkeypatch.setattr(planning.shutil, "which", lambda _name: "/x")
    monkeypatch.setattr(planning, "_signed_in", lambda _provider: True)
    monkeypatch.setattr(planning, "opened", lambda run: run)
    issue = {"title": "Last row", "url": "https://example.com/7", "body": "", "comments": []}
    monkeypatch.setattr(planning, "_gh", lambda *_args: issue)
    return planning.go_on


DIES = {"dies": True}


@GOES_ON
@either_client
def test_a_plan_that_failed_goes_on_with_what_was_written(plan, goes_on):
    run, first = plan({**DIES, "files": files(BETTER)}, DIES)
    assert run.phase == "failed" and not (run.folder / "desk").exists(), run.note
    kept = json.loads((run.folder / "sessions.json").read_bytes())[run.cli]["lead"]
    again, given = plan(PLANNED, SOUND, held=goes_on(run.id))
    assert (again.id, again.phase) == (run.id, "ready"), again.note
    assert kept in given[0][0] and given[0][2] == first[0][2], "the same conversation and paths"
    said = given[0][0][-1]
    assert "Go on with your plan" in said and "start-planning/SKILL.md" not in said
    assert not re.search(r"\{\w+\}", said) and "The code is the same" in said
    assert told(again) == BETTER, "it had written that before it ended"
    assert not (again.folder / "draft").exists(), "the plan is whole"
    (shown,) = planning.listed()
    assert [ask["id"] for ask in shown["card"]["asks"]] == ["D1"]


@GOES_ON
@pytest.mark.parametrize("answered", [True, False])
def test_a_plan_that_goes_on_knows_what_became_of_its_question(
    plan, goes_on, monkeypatch, answered
):
    def stopped(run, _board, name, *_given):
        run.waits = name
        run.enter("asking")
        if answered:
            team_board.answer(run.id, name, "Keep it.")
        raise SystemExit

    with monkeypatch.context() as now:
        now.setattr(planning, "_answered", stopped)
        run, _ = plan({"hands": ["question", ASK]})
    assert run.phase == "stopped"
    run, given = plan(WRITTEN, SOUND, held=goes_on(run.id))
    assert run.phase == "ready", run.note
    said = given[0][0][-1]
    assert ASK["question"] in said
    assert ("with: Keep it." in said, "have not answered" in said) == (answered, not answered)


@GOES_ON
@either_client
def test_a_reviewer_that_was_stopped_goes_on_too(plan, goes_on):
    run, _ = plan(WRITTEN, DIES, DIES)
    assert run.phase == "failed", run.note
    kept = json.loads((run.folder / "sessions.json").read_bytes())[run.cli]["reviewer"]
    run, given = plan(PLANNED, REVIEWED, held=goes_on(run.id))
    assert run.phase == "ready", run.note
    said = given[1][0]
    assert kept in said and "Go on with your review" in said[-1]
    assert not re.search(r"\{\w+\}", said[-1])


@GOES_ON
def test_what_was_raised_before_a_plan_went_on_is_not_left_open(plan, goes_on, monkeypatch):
    def fails(*_given):
        raise planning.Failed("GitHub did not answer")

    with monkeypatch.context() as now:
        now.setattr(planning, "_finished", fails)
        run, _ = plan(WRITTEN, REVIEWED)
    run, _ = plan(PLANNED, SOUND, held=goes_on(run.id))
    assert run.phase == "ready", run.note
    assert came(run) == [] and "## Open concerns" not in (run.folder / "brief.md").read_text()


@GOES_ON
@either_client
def test_a_plan_sent_back_that_was_stopped_still_knows_the_owners_words(plan, sent_back, goes_on):
    run = planning.again(sent_back.id, "Count the rows first.")
    run, _ = plan(DIES, DIES, held=run)
    assert run.phase == "failed", run.note
    run, given = plan(PLANNED, SOUND, held=goes_on(run.id))
    assert run.phase == "ready", run.note
    for turn, begins in zip(
        given[:2], ("# Go on with your plan", "# Go on with your review"), strict=True
    ):
        assert begins in turn[0][-1] and "before/remarks.md" in turn[0][-1]
    assert planning.load(sent_back.id).phase == "set aside"


@GOES_ON
def test_a_plan_whose_mac_went_down_keeps_what_it_had(plan, goes_on, home, monkeypatch):
    seen, corrected = [], planning._corrected

    def looks(run, *given):
        whole = corrected(run, *given)
        seen.append(json.loads((run.room / "sessions.json").read_bytes())["claude"])
        return whole

    monkeypatch.setattr(planning, "_corrected", looks)
    run, _ = plan(WRITTEN, SOUND)
    assert "lead" in seen[0], "its conversation is known while it is still open"
    run.phase, run.ended, run.began = "planning", None, 1.0
    run.save()
    desk = planning._desk(run, home / "work/app")
    (desk.plans / SLUG).mkdir()
    (desk.plans / SLUG / "brief.md").write_text("Half of it.")
    outside = home / "2026-12-25-outside"
    outside.mkdir()
    (outside / "brief.md").write_text("Of this Mac.")
    (desk.plans / outside.name).symlink_to(outside)
    (desk.plans / "2026-12-25-itself").symlink_to(desk.plans / "2026-12-25-itself")
    desk.card.symlink_to(outside / "brief.md")
    monkeypatch.setattr(planning, "lives", lambda _run: True)
    with pytest.raises(planning.Refused, match="can go on"):
        goes_on(run.id)
    monkeypatch.setattr(planning, "lives", lambda _run: False)
    run = goes_on(run.id)
    assert run.phase == "starting"
    planning._swept(run)  # which its own terminal begins with
    assert not (run.folder / "desk").exists()
    assert drafted(run) == {f"{SLUG}/brief.md": "Half of it."}, "nothing behind a link"
    assert planning.load(run.id).ended is None and planning.load(run.id).began > 1.0


def drafted(run):
    kept = run.folder / "draft"
    return {
        str(each.relative_to(kept)): each.read_text() for each in kept.rglob("*") if each.is_file()
    }


@pytest.fixture
def ended(plan, goes_on):
    """A plan that failed with a draft."""
    run, _ = plan({**DIES, "files": files(BETTER)}, DIES)
    assert run.phase == "failed" and drafted(run)[f"{SLUG}/brief.md"] == BETTER
    return run


@pytest.mark.spec("A decision written down with its plan")
def test_a_plan_keeps_the_decision_it_writes_down_and_forgets_the_one_it_dropped(
    plan, sent_back, goes_on, home, monkeypatch
):
    monkeypatch.setattr(planning.publishing, "refuses", lambda *_a: "")
    old = sent_back
    records.keep(old.folder, {"decisions/old.md": "# Old"})
    run = planning.again(old.id, "Count the rows first.")
    assert records.kept(run.folder / "before") == {"decisions/old.md": "# Old"}
    folder, texts = f"work/plans/app/{SLUG}", files(BETTER)
    drops = {"dies": True, "files": texts, "gone": [f"{folder}/records/decisions/old.md"]}
    run, given = plan(drops, DIES, held=run)
    assert run.phase == "failed" and "old.md" not in str(drafted(run)), run.note
    run, _ = plan(PLANNED, SOUND, held=goes_on(run.id))
    assert run.phase == "ready" and records.kept(run.folder) == {}, run.note


@pytest.mark.spec("A decision written down with its plan")
def test_a_decision_stays_with_the_plan_that_is_sent_back_or_goes_on(
    plan, sent_back, goes_on, monkeypatch
):
    monkeypatch.setattr(planning.publishing, "refuses", lambda *_a: "")
    records.keep(sent_back.folder, {"decisions/old.md": "# Old"})
    run = planning.again(sent_back.id, "Count the rows first.")
    new = f"work/plans/app/{SLUG}/records/decisions/new.md"
    run, _ = plan({"dies": True, "files": {new: "# New"}}, DIES, held=run)
    assert run.phase == "failed", run.note
    run, _ = plan(PLANNED, SOUND, held=goes_on(run.id))
    assert run.phase == "ready", run.note
    assert records.kept(run.folder) == {"decisions/new.md": "# New", "decisions/old.md": "# Old"}


def another(home):
    """A plan of somebody else that was published meanwhile."""
    published = home / "work/plans/app/2026-12-24-another"
    published.mkdir()
    for name in ("plan.yaml", "brief.md"):
        (published / name).write_text("Of somebody else.")
    git(home / "work/plans", "add", "-A")
    git(home / "work/plans", "commit", "-q", "-m", "another")
    git(home / "work/plans", "push", "-q", "origin", "main")


@GOES_ON
def test_what_its_planner_did_not_write_is_no_draft(plan, goes_on, home):
    another(home)
    run, _ = plan(DIES, DIES)
    assert run.phase == "failed" and not (run.folder / "draft").exists()
    run, given = plan(WRITTEN, SOUND, held=goes_on(run.id))
    assert run.phase == "ready", run.note
    assert "No file you had written was kept" in given[0][0][-1]


@GOES_ON
def test_a_draft_outlives_an_attempt_that_never_reached_its_planner(plan, goes_on, ended, home):
    wrote, skills = drafted(ended), home / "work/skills"
    another(home)
    skills.rename(home / "work/gone")
    run, _ = plan(held=goes_on(ended.id))
    assert run.phase == "failed" and drafted(run) == wrote, "what is published is no draft"
    (home / "work/gone").rename(skills)
    run, given = plan(PLANNED, SOUND, held=goes_on(ended.id))
    assert run.phase == "ready", run.note
    assert told(run) == BETTER and "where you left it" in given[0][0][-1]


@GOES_ON
def test_a_clean_up_that_was_cut_short_costs_no_draft(ended):
    wrote = drafted(ended)
    left = ended.folder / "desk/work/plans/app" / SLUG
    left.mkdir(parents=True)
    (left / "brief.md").write_text("Half removed.")
    planning._swept(ended)
    assert drafted(ended) == wrote and not (ended.folder / "desk").exists()


@GOES_ON
def test_a_draft_that_cannot_be_written_stays_on_the_desk(plan, goes_on, ended, home, monkeypatch):
    wrote, desk = drafted(ended), planning._desk(ended, home / "work/app")
    (desk.plans / SLUG).mkdir()
    (desk.plans / SLUG / "brief.md").write_text("Newer.")

    def full(*_given, **_more):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as now:
        now.setattr(Path, "write_text", full)
        ended.close()
    assert drafted(ended) == wrote and (desk.plans / SLUG).exists()
    ended.close()
    assert drafted(ended) == {f"{SLUG}/brief.md": "Newer."} and not desk.cwd.exists()


@GOES_ON
@pytest.mark.parametrize("gone", [True, False], ids=["gone", "cannot be opened"])
def test_a_new_planner_is_told_of_the_draft(plan, goes_on, ended, home, gone):
    turns = [PLANNED, SOUND]
    if gone:
        for each in [*home.rglob("*.jsonl")]:
            each.unlink()
    else:
        turns = [*[{"mute": True, "code": 1}] * 2, *turns]
    run, given = plan(*turns, held=goes_on(ended.id))
    assert run.phase == "ready", run.note
    said = given[-2][0][-1]
    assert "start-planning/SKILL.md" in said and "**Begun before.**" in said and SLUG in said
    assert told(run) == BETTER


@GOES_ON
def test_a_plan_that_goes_on_hears_what_is_new(plan, goes_on, ended, home, monkeypatch):
    issue = {"title": "Last row", "url": "https://example.com/7", "body": "Now with a header."}
    monkeypatch.setattr(planning, "_gh", lambda *_args: {**issue, "comments": []})
    answers = [(["Which rows?"], "All of them.")]
    monkeypatch.setattr(planning.interactive_result, "answers", lambda *_args: answers)
    run = goes_on(ended.id)
    assert "Now with a header." in (run.folder / "issue.json").read_text()
    (home / "work/app/src/export.py").write_text("x = 2\n")
    git(home / "work/app", "commit", "-q", "-am", "newer")
    git(home / "work/app", "push", "-q", "origin", "main")
    (home / "work/skills").rename(home / "work/gone")
    plan(held=run)  # it copies the newer code and fails before its planner hears of it
    (home / "work/gone").rename(home / "work/skills")
    run, given = plan(PLANNED, SOUND, held=goes_on(ended.id))
    assert run.phase == "ready", run.note
    said = given[0][0][-1]
    assert "The code is newer" in said and "answers.md" in said and "**Answered.**" in said


@GOES_ON
def test_a_plan_that_goes_on_shows_nothing_of_the_attempt_before(plan, goes_on, monkeypatch):
    def fails(_run):
        raise planning.Failed("GitHub did not answer")

    with monkeypatch.context() as now:
        now.setattr(planning, "_offered", fails)
        run, _ = plan(WRITTEN, REVIEWED)
    assert (run.folder / "card.json").exists() and (run.folder / "concerns.json").exists()
    begun, board = [], team_board.Board(run.id)
    board.tell({"tell": "agent", "name": "gather", "state": "working", "doing": "for lead"})
    desk = planning._desk

    def looks(run, *given):
        begun.append((team_board.read(run.id), {each.name for each in run.folder.iterdir()}))
        return desk(run, *given)

    monkeypatch.setattr(planning, "_desk", looks)
    run, _ = plan(PLANNED, SOUND, held=goes_on(run.id))
    assert run.phase == "ready", run.note
    ((rows, kept),) = begun
    assert not rows["agents"] and not rows["decisions"] and not rows["concerns"]
    assert not kept & {"card.json", "card-as-written.json", "concerns.json"}


@GOES_ON
def test_a_plan_that_was_planned_again_since_does_not_go_on(plan, sent_back, goes_on):
    failed = planning.again(sent_back.id, "Count.")
    failed.enter("failed")
    failed.id, older = "planning-aaaaaaaaaaaa", failed.id
    failed.save()
    planning.load(older).enter("set aside")
    newer = planning.again(sent_back.id, "Count again.")
    newer.enter("ready")
    with pytest.raises(planning.Refused, match=f"planned again since, as {newer.id}"):
        goes_on(failed.id)
    newer.enter("stopped")
    assert goes_on(failed.id).phase == "starting"


@GOES_ON
def test_only_the_operator_lets_a_plan_go_on_and_once_its_agents_are_gone(
    goes_on, ended, monkeypatch
):
    with monkeypatch.context() as now:
        now.setattr(planning, "lives", lambda _run: True)
        with pytest.raises(planning.Refused, match="still closes its agents"):
            goes_on(ended.id)
    runtime = controls.runtime_boundary()

    def refuses():
        raise runtime.ControlError("Agent sessions cannot")

    monkeypatch.setattr(runtime, "require_operator", refuses)
    with pytest.raises((PreviewError, controls.ControlError), match="Agent sessions cannot"):
        goes_on(ended.id)
    assert planning.load(ended.id).phase == "failed"


@GOES_ON
def test_only_a_plan_that_ended_early_goes_on(sent_back, goes_on):
    with pytest.raises(planning.Refused, match="only a plan that failed or was stopped"):
        goes_on(sent_back.id)
    run = planning.again(sent_back.id, "Count.")
    run.enter("stopped")
    build = building.Build("building-0123456789ab", REPOSITORY, 7, "Last row", "pi")
    build.of = sent_back.id
    build.save()
    with pytest.raises(planning.Refused, match="has a build"):
        goes_on(run.id)


@GOES_ON
@either_client
def test_a_reviewer_that_goes_on_beside_a_new_planner_is_told_where_all_is(plan, sent_back, home):
    kept = json.loads((sent_back.folder / "sessions.json").read_bytes())
    (cli,) = kept
    for each in home.rglob(f"*{kept[cli]['lead']}.jsonl"):
        each.unlink()
    run, given = plan(WRITTEN, SOUND, held=planning.again(sent_back.id, "Count the rows first."))
    assert run.phase == "ready", run.note
    lead, reviewer = given[0][0][-1], given[1][0][-1]
    assert "start-planning/SKILL.md" in lead and "This is the same conversation" in reviewer
    assert not re.search(r"\{\w+\}", reviewer)
