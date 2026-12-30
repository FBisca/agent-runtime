"""Explain what waits for the operator: an agent that reads what they see and what the run keeps, says in
plain words what is asked of them, and answers their questions in its own session.

It changes nothing, and what is said there reaches no run. Each use is noted with the screen it was
pressed on, because a screen that needs it is one to make clearer: once they all explain themselves,
nobody presses it.
"""

import contextlib
import hashlib
import json
import os
import secrets
import shutil
import time
import uuid
from pathlib import Path

from . import (
    interactive_result,
    places,
    planning,
    prompts,
    records,
    run_place,
    seat,
    triage_terminal,
    trusted,
)

ROOT, USES, KEPT, DESK = "explaining", "uses.jsonl", "about.json", "desk"
SHORT = 12  # of a plan's name, so that the terminal's keeps within what hc takes
EFFORT = "medium"  # it reads little, and somebody waits for it
FIRST = "Explain it to me now."
# What a plan or a build keeps that says what is going on. Its logs may hold more than one needs.
FILES = ("brief.md", "plan.yaml", "issue.json", "triage.md", "answers.md", "asks.json", "card.json")


def root() -> Path:
    return run_place._root("XDG_STATE_HOME", ".local/state") / ROOT


def explain(about: dict, route: str) -> tuple[str, str]:
    """Open the session that explains this, or the one that does already: its address and its name.
    There is one at a time, so none is left at work behind the operator's back.

    `about` holds the `repository` and `number` of the issue, the `run` if there is one, the `event`
    that waits, how it is said (`step`, `word`, `says`) and the `screen` as the operator sees it. A
    plan they drive themselves has its name for a number, and `texts` to read by their file names."""
    cli = next(name for name, each in planning.ROUTES.items() if each == route)
    planning.may_start("planning", about["repository"], cli)
    live = {(each["address"], each.get("name")) for each in planning._live()}
    mark = hashlib.sha256(json.dumps([about["event"], cli]).encode()).hexdigest()
    root().mkdir(parents=True, exist_ok=True, mode=0o700)
    for folder in root().glob("explain-*"):
        kept = _kept(folder)
        if (kept.get("address"), kept.get("name")) in live:
            if kept.get("mark") == mark:
                return kept["address"], kept["name"]
            seat.Beside(folder / "seat", kept["name"]).close()  # nobody comes back to an older one
        _dropped(folder)
    name = f"explain-{secrets.token_hex(6)}"
    folder = root() / name
    try:
        address, child = _opened(folder, about, cli)
    except BaseException:
        _dropped(folder)
        raise
    kept = {"mark": mark, "address": address, "name": child}
    interactive_result._note(folder / KEPT, kept, "where it is explained")
    _noted(about)
    return address, child


def _opened(folder: Path, about: dict, cli: str) -> tuple[str, str]:
    from agent_runtime import place

    given, desk, number = folder / "given", root() / DESK, about["number"]
    given.mkdir(parents=True, mode=0o700)
    desk.mkdir(exist_ok=True, mode=0o700)  # one for all, so that Claude is told of one folder only
    read = [given, *_shown(about, given)]
    file = run_place.create(folder.name, "planning", about["repository"], [desk], read, team=False)
    if cli == "claude":
        trusted.trust(desk)
    words = {
        "repository": about["repository"],
        "subject": f"issue #{number}" if isinstance(number, int) else f"the plan {number}",
        "given": str(given),
        "also": ", ".join(f"`{each}`" for each in read[1:]) or "nothing else",
    }
    message = f"{planning._prompt('explain-owner.md', words)}\n\n{FIRST}"
    model = ["--model", planning.MODELS[cli][planning.MEDIUM]]
    session = str(uuid.uuid4())
    program = {
        "claude": ["claude", "--effort", EFFORT, *model, "--session-id", session, message],
        "pi": ["pi", "--thinking", EFFORT, *model, "--session-dir", str(folder / "sessions"),
               "--session-id", session, message],
    }[cli]  # fmt: skip
    env = {**os.environ, place.VARIABLE: str(file)}
    short = number if isinstance(number, int) else number[:SHORT].rstrip("-")
    child = triage_terminal.named(folder.name, about["repository"], short, cli)
    beside = seat.Beside(folder / "seat", child)
    beside.open(place.within(program, cli, env), desk, env)
    return beside.address, child


def _shown(about: dict, given: Path) -> list[Path]:
    """Put what the operator sees, and what the run keeps, where the agent reads it. Returns what else
    of the run it may read: its copy of the code."""
    waits = " · ".join(filter(None, (about["step"], about["word"], about["says"])))
    (given / "screen.md").write_text(f"{waits}\n\n{about['screen']}\n", encoding="utf-8")
    for name, text in about.get("texts", {}).items():
        (given / name).write_text(text, encoding="utf-8")
    run = about["run"]
    if not planning.RUN.fullmatch(run):
        with contextlib.suppress(interactive_result.Unavailable):
            if run:  # a triage that ended without a result has nothing to add
                said = interactive_result.render(interactive_result.reopen(run))
                (given / "report.md").write_text(said, encoding="utf-8")
        return []
    kept = planning.load(run)
    for name in FILES:
        if (kept.folder / name).is_file():
            shutil.copyfile(kept.folder / name, given / name)
    records.keep(given, records.kept(kept.folder))
    follows = getattr(kept, "of", "")
    if planning.RUN.fullmatch(follows):  # the plan a build follows has the triage
        with contextlib.suppress(places.Refused, OSError):
            shutil.copyfile(planning.load(follows).folder / "triage.md", given / "triage.md")
    return [each for each in (kept.room / "desk",) if each.is_dir()]


def _kept(folder: Path) -> dict:
    try:
        return json.loads((folder / KEPT).read_bytes())
    except (OSError, ValueError):
        return {}


def _dropped(folder: Path) -> None:
    """Remove a session that is over, and all that was laid out for it."""
    for each in (run_place.folder(folder.name), folder):
        with contextlib.suppress(places.Refused):
            run_place._removed(each)


def _noted(about: dict) -> None:
    """Which screen needed an explanation. That it cannot be noted keeps nobody from getting one."""
    names = ("repository", "number", "run", "step", "word", "says", "screen")
    said = json.dumps({"at": time.time(), **{name: about[name] for name in names}})
    with contextlib.suppress(OSError):
        file = os.open(root() / USES, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(file, "a", encoding="utf-8") as stream:
            stream.write(f"{said}\n")


def said() -> str:
    """What the operator is told once it is open."""
    return prompts.SAID if prompts.unvalidated("explaining") else "opened"
