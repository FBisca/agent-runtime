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
    places,
    plan_card,
    plan_concerns,
    planning,
    run_place,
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

# One turn a line of `turns.json`: what the agent writes, and what it says last. As the real ones do, it
# keeps the conversation in its session file and stays open when it has answered.
STAND_IN = """\
#!{python}
import json, os, pathlib, sys, time
here = pathlib.Path(__file__).parent
who = pathlib.Path(__file__).name
silent = sys.argv[-2] in ("--session-id", "--resume")
rests = silent or "nothing needs a decision yet" in sys.argv[-1]  # a leader that is left open
if not rests:
    turns = json.loads((here / "turns.json").read_text())
    at = len(list(here.glob("turn-*")))
    kept = json.dumps([sys.argv[1:], dict(os.environ), os.getcwd()])
    (here / f"turn-{{at}}").write_text(kept)
turn = {{}} if rests else turns[at]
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

if rests:
    with open(here / "rests", "a") as file:
        file.write(json.dumps(sys.argv[1:]) + "\\n")
    if not silent:
        keep("user", sys.argv[-1] if who == "claude" else text(sys.argv[-1]))
        answer("It begins.")
    time.sleep(60)
if turn.get("mute"):
    sys.exit(turn["code"]) if "code" in turn else time.sleep(60)
if turn.get("early") and who == "pi":
    with open(session, "a") as file:
        file.write(json.dumps({{"type": "custom_message", "content": "x"}}) + "\\n")
keep("user", sys.argv[-1] if who == "claude" else text(sys.argv[-1]))
for name, words in turn.get("files", {{}}).items():
    file = home / name
    file.parent.mkdir(parents=True, exist_ok=True)
    if words == "|":
        os.mkfifo(file)
    elif words.startswith("->"):
        file.symlink_to(words[2:])
    else:
        file.write_text(words)
if turn.get("deaf"):
    import signal
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(60)
if turn.get("error") and who == "claude":
    keep("assistant", text(turn["said"]), "stop_sequence", isApiErrorMessage=True)
elif turn.get("error"):
    keep("assistant", [], "error", turn["said"])
else:
    answer(turn["said"])
for pause, typed, said in turn.get("typed", ()):  # by whoever sits at the terminal
    time.sleep(pause)
    if who == "claude" and typed.startswith("(meanwhile) "):  # while it worked, so it is no prompt
        kept = {{"type": "queued_command", "commandMode": "prompt", "prompt": typed}}
        with open(session, "a") as file:
            file.write(json.dumps({{"type": "attachment", "attachment": kept}}) + "\\n")
    elif who == "pi" and typed.startswith("agent-runtime:"):  # no typed line: its extension's message
        with open(session, "a") as file:
            file.write(json.dumps({{"type": "custom_message", "content": typed}}) + "\\n")
    elif who == "pi" and typed.startswith("[Request interrupted"):  # it marks its own answer
        keep("assistant", [], "aborted")
    else:
        keep("user", typed if who == "claude" else text(typed))
    time.sleep(0.2)
    if said:
        answer(said)
if "code" in turn:
    sys.exit(turn["code"])
time.sleep(60)
"""


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    """The stand-ins need no time to be sure that they are done."""
    for name, seconds in (("SETTLE_SECONDS", 0.2), ("ERROR_SECONDS", 0.3), ("LOOK_SECONDS", 0.02)):
        monkeypatch.setattr(planning, name, seconds)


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


@pytest.fixture
def plan(home, tmp_path, monkeypatch, request):
    """Hold a run whose agents take these turns, and return it with what each turn was given."""
    client = getattr(request, "param", "claude")
    programs = tmp_path / "programs"
    programs.mkdir()
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")

    def held(*turns, held=None):
        (programs / "turns.json").write_text(json.dumps(turns))
        for each in programs.glob("turn-*"):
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
        before = {each: signal.getsignal(each) for each in (signal.SIGTERM, signal.SIGHUP)}
        try:
            planning.hold(run.id)
        finally:
            for each, handler in before.items():
                signal.signal(each, handler)
        given = [json.loads(p.read_text()) for p in sorted(programs.glob("turn-*"))]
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
    "steps": {"T1": "Keep the last row"},
    "asks": [{"about": "D1", **ASK}],
}


def files(brief=BRIEF, contract=PLAN, card=CARD):
    folder = f"work/plans/app/{SLUG}"
    texts = {f"{folder}/plan.yaml": contract, f"{folder}/brief.md": brief}
    return {**texts, "card.json": json.dumps(card)}


WRITTEN = {"files": files(), "said": f"All agents are stopped.\nPLAN {SLUG}"}
REVIEWED = {"said": f"I read it.\n{json.dumps([CONCERN])}"}
SOUND = {"said": "[]"}


def settles(brief=BRIEF, how=None, **more):
    said = {"C1": "A scenario covers it now."} if how is None else how
    return {
        "files": {**files(brief, **more), "settled.json": json.dumps(said)},
        "said": f"PLAN {SLUG}",
    }


def told(run, folder=None):
    """The brief as its planner wrote it, without what Dispatcher says is open."""
    said = ((folder or run.folder) / "brief.md").read_text()
    return plan_concerns.SECTION.sub("", said)


def judges(settled=True, why="S2 covers it."):
    return {"said": json.dumps([{"id": "C1", "settled": settled, "why": why}])}


@either_client
def test_only_the_copies_of_a_plan_are_trusted_and_only_for_claude(plan, home):
    (home / ".claude.json").write_text("{}")
    run, _given = plan({"said": "I give up."})
    kept = json.loads((home / ".claude.json").read_text()).get("projects", {})
    ours = {str(run.room / each) for each in ("", "desk/work/app", "desk/work/plans")}
    assert set(kept) == (ours if run.cli == "claude" else set())


@either_client
def test_a_plan_is_corrected_reviewed_and_waits_for_the_owner(plan):
    unsaid = BRIEF.replace("Rejected: an empty file. ", "")
    run, given = plan(
        {"files": files(unsaid), "said": f"PLAN {SLUG}"}, WRITTEN, REVIEWED, settles(), judges()
    )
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
    first = given[0][0]
    named = first[first.index("--session-id") + 1]
    assert named in corrected and "-p" not in first, "the same conversation goes on, and is open"
    if run.cli == "claude":  # which refuses to begin one whose name is taken
        assert corrected[corrected.index("--resume") + 1] == named
    left = {each.name for each in run.folder.iterdir()}
    assert not left & {"desk", "given", "review"}, "the copies are gone"
    assert not run_place.folder(run.id).joinpath("home").exists()


@pytest.mark.spec("A plan is read in seconds")
def test_a_card_that_cannot_be_followed_goes_back_and_the_reviewer_can_ask_too(plan):
    unclear = {**CARD, "change": "As D1 says, src/export.py keeps the last row."}
    asks = [{**CONCERN, "ask": ASK}, CONCERN]
    unasked = [{**CONCERN, "ask": {**ASK, "title": "See S2"}}, CONCERN]
    run, given = plan(
        {"files": files(card=unclear), "said": f"PLAN {SLUG}"},
        WRITTEN,
        {"said": json.dumps(unasked)},
        {"said": json.dumps(asks)},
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
    bad = {"files": files(card={}), "said": f"PLAN {SLUG}"}
    unclear = {"said": json.dumps([{**CONCERN, "ask": {"title": "x"}}])}
    run, _ = plan(*[bad] * planning.ROUNDS, unclear, unclear)
    assert run.phase == "ready", run.note
    (shown,) = planning.listed()
    assert shown["card"] is None and len(shown["board"]["concerns"]) == 1


@pytest.mark.spec("A plan is read in seconds")
def test_a_plan_that_was_whole_is_not_lost_while_its_card_is_corrected(plan):
    bad = {"files": files(card={}), "said": f"PLAN {SLUG}"}
    broken = {"files": files("# Nothing\n", card={}), "said": f"PLAN {SLUG}"}
    run, _ = plan(*[bad] * (planning.ROUNDS - 1), broken, REVIEWED)
    assert run.phase == "ready", run.note
    assert told(run) == BRIEF


@pytest.mark.spec("A plan is read in seconds")
def test_a_whole_plan_is_not_lost_when_its_planner_cannot_go_on(plan):
    bad = {"files": files(card={}), "said": f"PLAN {SLUG}"}
    run, _ = plan(bad, {"said": "usage limit", "error": True}, REVIEWED)
    assert run.phase == "ready", run.note
    assert told(run) == BRIEF


@pytest.mark.spec("A plan is read in seconds")
def test_no_concern_is_lost_when_only_the_corrected_one_comes_back(plan):
    first = [{**CONCERN, "about": "S1"}, {**CONCERN, "ask": {"title": "x"}}]
    run, _ = plan(
        WRITTEN, {"said": json.dumps(first)}, {"said": json.dumps([{**CONCERN, "ask": ASK}])}
    )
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


@either_client
@pytest.mark.parametrize(
    "typed",
    [
        [(0.1, "Which file is that?", "It is src/export.py."), (1, "Go on", f"PLAN {SLUG}")],
        [(0.1, "[Request interrupted by user]", ""), (1, "Go on", f"PLAN {SLUG}")],
        [(0.1, "(meanwhile) Which file?", "It is x.py."), (1, "Go on", f"PLAN {SLUG}")],
    ],
    ids=["asks", "interrupts", "asks-meanwhile"],
)
def test_whoever_types_into_the_session_is_not_cut_off(plan, typed):
    """What the lead answers them is no plan, and it is not told so: they are talking to it."""
    said = {"files": files(), "said": "I read the code first.", "typed": typed}
    planning.SETTLE_SECONDS = 0.6  # they type before the first answer counts as the end
    run, given = plan(said, SOUND)
    assert (run.phase, len(given)) == ("ready", 2), run.note


@either_client
@pytest.mark.parametrize(
    "typed",
    [(0.1, "Which file?", "It is src/export.py."), (0.1, "[Request interrupted by user]", "")],
    ids=["asks", "interrupts"],
)
def test_whoever_typed_and_left_does_not_hold_the_run_up(plan, monkeypatch, typed):
    monkeypatch.setattr(planning, "PERSON_SECONDS", 1)
    monkeypatch.setattr(planning, "TURN_SECONDS", 8)
    typed = {"said": "I read.", "typed": [typed]}
    run, given = plan(typed, WRITTEN, SOUND)
    assert (run.phase, len(given)) == ("ready", 3), "its answer went back to the lead"


@either_client
def test_a_lead_that_waits_for_its_helper_is_not_done(plan, monkeypatch):
    """The runtime wakes it with a line of its own when the helper has reported."""
    monkeypatch.setenv("HC_TERMINAL_ID", "t0")
    monkeypatch.setattr(planning, "HELPER_SECONDS", 0.05)
    monkeypatch.setattr(planning, "WAKE_SECONDS", 5)
    busy = [{"name": "gather", "address": "t9", "status": "working"}]
    looks = iter([busy] * 5)  # and then it is over
    monkeypatch.setattr(planning, "_started", lambda _known: next(looks, []))
    monkeypatch.setattr(planning, "_dismissed", lambda: None)
    woken = [(1.5, "agent-runtime: 1 event: gather complete; call receive_events", f"PLAN {SLUG}")]
    waits = {"files": files(), "said": "I wait for gather.", "typed": woken}
    run, given = plan(waits, SOUND)
    assert (run.phase, len(given)) == ("ready", 2), run.note


@pytest.mark.parametrize("plan", ["pi"], indirect=True)  # only its session begins with one
def test_a_message_before_the_first_prompt_makes_nobody_a_person(plan):
    run, given = plan({"said": "Done.", "early": True}, WRITTEN, SOUND)
    assert (run.phase, len(given)) == ("ready", 3), "the first answer went back to the lead"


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


@pytest.mark.spec("Every step in the agent's own session")
def test_an_open_session_finishes_what_it_says_and_lets_a_person_talk(home, monkeypatch):
    """The next turn waits for both, and a silent session is ended at once."""
    run = waiting()
    monkeypatch.setattr(planning, "TALK_SECONDS", 0.6)
    agent = planning.Agent(run, team_board.Board(run.id), "lead", home, home, alone=True)
    monkeypatch.setattr(agent, "_client", lambda _message: (["sleep", "60"], dict(os.environ)))
    agent._sessions().mkdir(parents=True)
    file = agent._sessions() / f"2026_{agent._session}.jsonl"

    def says(role, words, **more):
        with open(file, "a") as stream:
            message = {"role": role, "content": [{"type": "text", "text": words}], **more}
            stream.write(json.dumps({"type": "message", "message": message}) + "\n")

    def waits():
        began = time.monotonic()
        agent.wake()
        assert not agent.look(), "it is closed"
        return time.monotonic() - began

    agent.rest("Begin.")
    threading.Timer(0.3, says, ["assistant", "It begins."], {"stopReason": "stop"}).start()
    assert 0.2 < waits() < 0.6 and agent.begun
    agent.rest()
    assert waits() < 0.3
    agent.rest()
    says("user", "Again?")
    says("assistant", "Yes.", stopReason="stop")
    agent.look()
    says("user", "How far is it?")
    says("assistant", "Half.", stopReason="stop")
    assert waits() > 0.5
    agent.rest()
    agent._rest.held.close()  # whoever sits there closed it
    assert not agent.look()


def test_a_session_that_is_closed_before_its_answer_says_so(plan):
    run, _ = plan({"said": "I am still reading.", "code": 0})
    assert (run.phase, "its session was closed" in run.note) == ("failed", True), run.note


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
    stopped = {"files": {"question.json": json.dumps(asked)}, "said": "I stopped."}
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
        ("claude", [{"said": "x", "code": 3}], "it ended with code 3"),
        ("claude", [{"said": "I am done."}] * planning.ROUNDS, "your last line must be PLAN"),
        ("claude", [{"said": "PLAN 2026-12-25-nothing"}] * planning.ROUNDS, "is no folder in"),
        ("claude", [WRITTEN, *[{"said": "Fine."}] * 2], "its review could not be read"),
        (
            "claude",
            [WRITTEN, *[{"said": f"{json.dumps([CONCERN])} Bye."}] * 2],
            "its review could not be",
        ),
        ("claude", [{"said": "x", "deaf": True}], "it took longer than"),
    ],
    ids=[
        "model",
        "model-pi",
        "code",
        "no-plan",
        "no-folder",
        "no-review",
        "review-not-last",
        "deaf",
    ],
    indirect=["plan"],
)
def test_a_run_that_fails_says_why_and_keeps_no_plan_as_ready(plan, turns, why, monkeypatch):
    monkeypatch.setattr(planning, "TURN_SECONDS", 1 if "longer" in why else 60)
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
    said = {"said": f"PLAN {SLUG}"}
    run, given = plan({"files": linked, **said}, *[said] * (planning.ROUNDS - 1))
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
    run, _ = plan({"files": files(contract=contract), "said": f"PLAN {SLUG}"}, REVIEWED)
    assert (run.phase, run.note) == ("ready", "waits for you")


def test_the_copies_hold_only_what_is_published_and_share_no_file(plan, home):
    app = home / "work/app"
    git(app, "checkout", "-q", "-b", "private")
    (app / "mine.txt").write_text("not published")
    git(app, "add", "mine.txt")
    git(app, "commit", "-q", "-m", "mine")
    mine = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=app, capture_output=True, text=True
    ).stdout.strip()
    seen = {}
    looked = planning.Agent.turn

    def turn(self, message, over, anew=""):
        copy = self._run.folder / "desk/work/app"
        seen["mine"] = subprocess.run(["git", "cat-file", "-e", mine], cwd=copy).returncode
        packed = copy.glob(".git/objects/**/*")
        seen["links"] = {file.stat().st_nlink for file in packed if file.is_file()}
        return looked(self, message, over, anew)

    planning.Agent.turn = turn
    try:
        run, _ = plan(WRITTEN, REVIEWED)
    finally:
        planning.Agent.turn = looked
    assert run.phase == "ready"
    assert seen == {"mine": 1, "links": {1}}


def test_the_reviewer_reads_the_very_plan_that_was_checked(plan):
    later = {"files": {f"../desk/work/plans/app/{SLUG}/brief.md": "changed"}, **REVIEWED}
    run, given = plan(WRITTEN, later)
    message = given[1][0][-1]
    assert (run.phase, told(run)) == ("ready", BRIEF)
    assert str(run.folder.resolve() / "given/plan/plan.yaml") in message


@pytest.mark.parametrize(
    "said",
    [
        f"S2 returns `[]` for none. See [D1].\n{json.dumps([CONCERN])}",
        f"```json\n{json.dumps([CONCERN | {'about': 'the plan ' * 40}])}\n```",
    ],
)
def test_no_concern_is_lost_in_the_words_around_it(plan, said):
    run, _ = plan(WRITTEN, {"said": said})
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


@pytest.mark.spec("Every step in the agent's own session")
def test_each_agent_is_found_in_the_terminal_it_works_in(home, monkeypatch):
    """The lead is in the run's own; `gather` is under it, and the one of another run is not."""
    run = waiting("planning")
    (run.folder / "name").write_text("plan-app-7-claude-0a")
    (run.folder / "terminal").write_text("t1")
    Terminals(monkeypatch, {"t9": None, "t1": "t0", "t2": "t1", "t3": "t2"})
    monkeypatch.setattr(planning, "lives", lambda _run: True)
    (row,) = planning.listed()
    assert (row["address"], row["child"]) == ("t1", "plan-app-7-claude-0a")
    assert planning.where(run.id, "lead") == ("t1", "plan-app-7-claude-0a")
    assert planning.where(run.id, "reviewer") == ("t1", "plan-app-7-claude-0a")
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


def test_a_start_removes_the_copies_a_killed_run_left(home, monkeypatch):
    run = waiting("stopped")
    (run.folder / "desk").mkdir()
    planning._settled()
    assert not (run.folder / "desk").exists()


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
            [settles(BETTER), {"said": "Looks good."}, {"said": "[]"}, {"said": "[]"}],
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
    run, given = plan(WRITTEN, {"said": json.dumps([{**CONCERN, "ask": ASK}])})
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
    return {"said": json.dumps([{**each, **more} for each in said])}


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
    judged = {"said": json.dumps([{"id": "C3", "settled": True, "why": "S2 covers it."}])}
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
    assert not {each.name for each in old.folder.iterdir()} & {"desk", "given", "review"}
    assert "## Open concerns" not in (run.folder / "brief.md").read_text()
    third = planning.again(run.id, "And the header.")
    assert third.root == old.id


@GOES_ON
def test_the_planner_finds_its_plan_and_card_where_it_left_them(plan, sent_back):
    run = planning.again(sent_back.id, "Leave it as it is.")
    run, _ = plan({"said": f"PLAN {SLUG}"}, SOUND, held=run)
    assert run.phase == "ready", run.note
    assert (run.folder / "brief.md").read_text() == BRIEF, "without what was open before"
    (shown,) = [each for each in planning.listed() if each["assignment_id"] == run.id]
    assert [ask["id"] for ask in shown["card"]["asks"]] == ["D1"]


@GOES_ON
@either_client
def test_an_answer_of_before_does_not_end_the_new_turn(plan, sent_back):
    run = planning.again(sent_back.id, "Count the rows first.")
    slow = {"said": "Which rows?", "typed": [[0.05, "all of them", f"PLAN {SLUG}"]]}
    run, given = plan({**settles(BETTER), **slow}, SOUND, held=run)
    assert run.phase == "ready" and len(given) == 2, run.note
    assert (run.folder / "brief.md").read_text() == BETTER


@GOES_ON
@pytest.mark.parametrize("gone", [True, False], ids=["gone", "cannot be opened"])
@either_client
def test_a_conversation_that_is_lost_begins_anew(plan, sent_back, home, gone):
    turns = [WRITTEN, SOUND]
    if gone:
        for each in [*home.rglob("*.jsonl")]:
            each.unlink()
    else:
        turns = [{"mute": True, "code": 1}, WRITTEN, SOUND]
    run = planning.again(sent_back.id, "Count the rows first.")
    run, given = plan(*turns, held=run)
    assert run.phase == "ready", run.note
    told = given[-2][0]
    assert "start-planning/SKILL.md" in told[-1] and "**Sent back.**" in told[-1]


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
