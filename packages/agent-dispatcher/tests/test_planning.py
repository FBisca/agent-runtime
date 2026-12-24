"""A whole planning run with stand-in agents: real repositories, places, launcher and plan checker."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from agent_dispatcher import cli, controls, places, planning, run_place, team_board
from test_plan_check import BRIEF, PLAN

pytestmark = [pytest.mark.integration, pytest.mark.spec("A plan by a team of agents")]
REPOSITORY = "acme/app"
SLUG = "2026-12-25-keep-last-row"
CONCERN = {
    "about": "S2",
    "concern": "Nobody asked for the header row.",
    "suggestion": "Leave it out.",
}

# One turn a line of `turns.json`: what the agent writes, and what it says last.
STAND_IN = """\
#!{python}
import json, os, pathlib, sys
here = pathlib.Path(__file__).parent
who = pathlib.Path(__file__).name
turns = json.loads((here / "turns.json").read_text())
at = len(list(here.glob("turn-*")))
(here / f"turn-{{at}}").write_text(json.dumps([sys.argv[1:], dict(os.environ), os.getcwd()]))
turn = turns[at]
home = pathlib.Path(os.getcwd())
for name, text in turn.get("files", {{}}).items():
    file = home / name
    file.parent.mkdir(parents=True, exist_ok=True)
    if text.startswith("->"):
        file.symlink_to(text[2:])
    else:
        file.write_text(text)
said = turn["said"]
if who == "claude":
    print(json.dumps({{"type": "system", "subtype": "init", "session_id": "conversation-1"}}))
    call = {{"type": "tool_use", "name": "Read", "input": {{"file_path": "src/export.py"}}}}
    print(json.dumps({{"type": "assistant", "message": {{"role": "assistant", "content": [call]}}}}))
    print(json.dumps({{"type": "result", "result": said, "is_error": bool(turn.get("error"))}}))
else:
    print(json.dumps({{"type": "session", "id": "conversation-1"}}))
    call = {{"type": "toolCall", "name": "read", "arguments": {{"path": "src/export.py"}}}}
    for content in ([call], [{{"type": "text", "text": said}}]):
        message = {{"role": "assistant", "content": content}}
        message |= {{"stopReason": "error", "errorMessage": said}} if turn.get("error") else {{}}
        print(json.dumps({{"type": "message_end", "message": message}}))
sys.exit(turn.get("code", 0))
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


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = (tmp_path / "home").resolve()
    monkeypatch.setenv("HOME", str(home))
    for name in ("STATE", "DATA", "CONFIG"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(home / name.lower()))
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    for name in ("CLAUDE_CONFIG_DIR", "PI_CODING_AGENT_DIR"):
        monkeypatch.delenv(name, raising=False)
    published(home / "work/app", {"src/export.py": "x = 1\n", "a.png": "picture"})
    settings = home / "work/app/.orchestrate/config.yaml"  # on this Mac alone, not published
    settings.parent.mkdir()
    settings.write_text("plans:\n  dir: ~/work/plans/app\narchive:\n  mode: discard\n")
    config = "repos:\n  app: ../app\n"
    published(home / "work/plans", {".orchestrate/config.yaml": config, "app/old/plan.yaml": "x\n"})
    skills = {f"skills/{name}/SKILL.md": name for name in planning.SKILLS}
    published(home / "work/skills", skills)
    (home / ".claude/skills").mkdir(parents=True)
    for name in planning.SKILLS:
        (home / ".claude/skills" / name).symlink_to(home / "work/skills/skills" / name)
    places.path().parent.mkdir(parents=True)
    places.path().write_text("steps:\n  planning: sandbox\nsandbox:\n  app: {}\n")
    monkeypatch.setattr(run_place, "sandbox", lambda: ["sandbox"])
    return home


@pytest.fixture(params=["claude", "pi"])
def plan(home, tmp_path, monkeypatch, request):
    """Hold a run whose agents take these turns, and return it with what each turn was given."""
    programs = tmp_path / "programs"
    programs.mkdir()
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")

    def held(*turns):
        (programs / "turns.json").write_text(json.dumps(turns))
        program = programs / request.param
        program.write_text(STAND_IN.format(python=sys.executable))
        program.chmod(0o700)
        run = planning.Run("planning-0123456789ab", REPOSITORY, 7, "Last row", request.param)
        run.save()
        issue = {"title": "Last row", "url": "https://example.com/7", "body": "It is lost."}
        issue["comments"] = [{"author": {"login": "ana"}, "body": "Mine too."}]
        (run.folder / "issue.json").write_text(json.dumps(issue))
        (run.folder / "checkout").write_text(str(home / "work/app"))
        planning.hold(run.id)
        given = [json.loads(p.read_text()) for p in sorted(programs.glob("turn-*"))]
        return planning.load(run.id), given

    return held


def files(brief=BRIEF, contract=PLAN):
    folder = f"work/plans/app/{SLUG}"
    return {f"{folder}/plan.yaml": contract, f"{folder}/brief.md": brief}


WRITTEN = {"files": files(), "said": f"All agents are stopped.\nPLAN {SLUG}"}
REVIEWED = {"said": f"I read it.\n{json.dumps([CONCERN])}"}


def test_a_plan_is_corrected_reviewed_and_waits_for_the_owner(plan):
    unsaid = BRIEF.replace("Rejected: an empty file. ", "")
    run, given = plan({"files": files(unsaid), "said": f"PLAN {SLUG}"}, WRITTEN, REVIEWED)
    assert (run.phase, run.note) == ("ready", "waits for you")
    assert (run.plan, run.tickets) == (SLUG, 1)
    assert (run.folder / "brief.md").read_text() == BRIEF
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
    assert "conversation-1" in corrected, "the same conversation goes on"
    left = {each.name for each in run.folder.iterdir()}
    assert not left & {"desk", "given", "review"}, "the copies are gone"
    assert not run_place.folder(run.id).joinpath("home").exists()


def test_the_lead_works_on_copies_of_what_is_published(plan, home):
    (home / "work/app/src/export.py").write_text("not published\n")
    run, given = plan(WRITTEN, REVIEWED)
    message, env, cwd = given[0][0][-1], given[0][1], Path(given[0][2])
    assert cwd == run.folder.resolve() / "desk"
    for said in (f"{REPOSITORY}#7", str(cwd / "work/plans/app"), str(cwd.parent / "given/skills")):
        assert said in message
    assert "{" not in message.replace("{>>", ""), "every word of the instructions is filled in"
    assert set(run.revisions) == {"app", "plans", "code", "skills"}
    assert env["AGENT_RUNTIME_PLACE"].startswith(str(run_place.folder(run.id)))


def test_the_reviewer_cannot_write_the_plan(plan):
    run, given = plan(WRITTEN, REVIEWED)
    lead, reviewer = (json.loads(Path(g[1]["AGENT_RUNTIME_PLACE"]).read_text()) for g in given)
    desk = str(run.folder.resolve() / "desk")
    assert lead["work"] == [desk] and f"{desk}/work/app" in lead["read"]
    assert f"{desk}/work/plans" not in lead["read"], "the plan is written there"
    assert not any(desk.startswith(folder) for folder in reviewer["write"])
    assert desk in reviewer["read"]


def test_a_question_waits_for_the_owner_and_the_answer_goes_on(plan, monkeypatch):
    asked = {"question": "Delete the old column?", "recommendation": "No.", "why": "It is final."}
    monkeypatch.setattr(team_board, "_require_operator", lambda: None)
    seen = []

    def owner():
        while not (rows := team_board.waiting("planning-0123456789ab")):
            time.sleep(0.02)
        seen.append((rows[0]["question"], planning.load("planning-0123456789ab").phase))
        team_board.answer("planning-0123456789ab", rows[0]["id"], "Keep it.")

    monkeypatch.setattr(planning, "WAIT_SECONDS", 0.05)
    threading.Thread(target=owner, daemon=True).start()
    stopped = {"files": {"question.json": json.dumps(asked)}, "said": "I stopped."}
    run, given = plan(stopped, WRITTEN, REVIEWED)
    assert run.phase == "ready"
    assert seen[0][0] == "Delete the old column?"
    assert "The owner answered your question: Keep it." in given[1][0][-1]


@pytest.mark.parametrize(
    ("turns", "why"),
    [
        ([{"said": "The model is overloaded", "error": True}], "The model is overloaded"),
        ([{"said": "x", "code": 3}], "it ended with code 3"),
        ([{"said": "I am done."}] * planning.ROUNDS, "your last line must be PLAN"),
        ([{"said": "PLAN 2026-12-25-nothing"}] * planning.ROUNDS, "is no folder in"),
        ([WRITTEN, *[{"said": "Fine."}] * 2], "its review could not be read"),
    ],
    ids=["model", "code", "no-plan", "no-folder", "no-review"],
)
def test_a_run_that_fails_says_why_and_keeps_no_plan_as_ready(plan, turns, why):
    run, _ = plan(*turns)
    assert run.phase == "failed" and why in run.note
    assert run.ended is not None


def test_a_plan_that_is_a_link_to_another_file_is_not_read(plan, home):
    (home / "private").write_text(PLAN)
    folder = f"work/plans/app/{SLUG}"
    linked = {f"{folder}/plan.yaml": f"->{home}/private", f"{folder}/brief.md": BRIEF}
    said = {"said": f"PLAN {SLUG}"}
    run, given = plan({"files": linked, **said}, *[said] * (planning.ROUNDS - 1))
    assert run.phase == "failed"
    assert "plan.yaml: it is missing or no plain text" in given[1][0][-1]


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
    assert cli.main(["plan", "acme/app#7"]) == 2, "no person is at this terminal"
    boundary = controls.runtime_boundary()
    monkeypatch.setattr(boundary, "require_operator", lambda: None)
    real = subprocess.run

    def run(command, **options):
        if command[0] != "hc":
            return real(command, **options)
        ran.append(command)
        said = {"address": "t1", "name": planning.runs()[0].id[:32], "state": "live"}
        return subprocess.CompletedProcess(command, 0, json.dumps(said), "")

    monkeypatch.setattr(planning.subprocess, "run", run)
    assert cli.main(["plan", "acme/app#7", "--agent", "pi"]) == 0
    (started,) = planning.runs()
    assert ran[0][-2:] == ["--run", started.id]
    assert "hc attach t1" in capsys.readouterr().out
    assert cli.main(["plan", "acme/app#8"]) == 2
    assert "one runs at a time" in capsys.readouterr().err
    assert len(planning.runs()) == 1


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
    assert "planning has no place yet" in capsys.readouterr().err
    assert planning.runs() == []
