"""Plan one issue with a team of agents, in their place on this Mac, up to the owner's approval.

This program holds the run, in a terminal of its own under the one it was started from. A lead agent
works there in its own interactive session, which the owner can read and type into. It follows the
published planning skill and starts its own gatherer and decision agent through agent-runtime. What
they write is checked here; a plan that is not whole goes back to the lead with the reason. Another agent then
reads the finished plan from a place where it cannot change it. The lead settles once what needs no
choice of the owner, and what is still open goes to them and into the brief. A plan they send back goes
on in the same conversations. Nothing is approved, published or built.
"""

import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from agent_orchestrator import config

from . import (
    controls,
    interactive_result,
    places,
    plan_card,
    plan_check,
    plan_concerns,
    prompts,
    publishing,
    records,
    run_place,
    team_board,
    triage_sources,
    triage_terminal,
    trusted,
)
from .discovery import PreviewError
from .places import Refused

if TYPE_CHECKING:
    from .leader import Leader

RUN = re.compile(r"(planning|building)-[0-9a-f]{12}")
LARGE, MEDIUM = "large", "medium"
MODELS = {
    "claude": {LARGE: "claude-opus-5-6", MEDIUM: "claude-sonnet-5-6"},
    "pi": {LARGE: "openai-codex/gpt-6.1-sol", MEDIUM: "openai-codex/gpt-6.1-terra"},
}
EFFORT = "high"
SKILLS = ("start-planning", "orchestrate", "grilling")
# How often a plan goes back to the lead, and how long one turn of an agent may take.
ROUNDS, TURN_SECONDS, WAIT_SECONDS = 4, 5_400, 2.0
# How many questions one run may ask, and how long an agent that is told to end may take.
QUESTIONS, END_SECONDS = 20, 5.0
# How long an error must be the last thing in a session before it counts, how often the session is
# looked at, and how often its helpers are.
ERROR_SECONDS, LOOK_SECONDS, HELPER_SECONDS = 300.0, 0.5, 3.0
# How long after an agent it started was last seen at work the runtime may take to wake it.
WAKE_SECONDS = 30
# How long a session may show nothing before its row says that it may wait for somebody.
SILENT_SECONDS = 180
OVER = ("ready", "failed", "stopped", "set aside")
VANISHED = "its terminal closed"
ROUTES = {"claude": "claude-code", "pi": "pi-openai"}
# How long a run may take to open its terminal.
OPEN_SECONDS = 60
# A plan is read from text: pictures and films would only be copied.
PICTURES = ("png", "jpg", "jpeg", "webp", "gif", "mp4", "mov", "pdf")
PLAN = re.compile(r"\d{4}-\d\d-\d\d-[a-z0-9][a-z0-9-]*")


class Failed(PreviewError):
    """The run ended without a plan; why, for the owner."""


@dataclass
class Run:
    """What this Mac keeps of one run, for the screen and for the step after it."""

    CLOSED: ClassVar[str] = "{agent} has finished, and its session closed with it."
    COMMAND: ClassVar[str] = "plan"  # what holds it in its terminal
    BUSY: ClassVar[str] = "another plan is being written; one runs at a time"

    id: str
    repository: str
    number: int
    title: str
    cli: str
    phase: str = "starting"
    note: str = ""
    began: float = field(default_factory=time.time)
    ended: float | None = None
    plan: str = ""
    instead: str = ""  # the run whose plan was sent back for this one
    goes_on: bool = False  # whether it was started again after it had ended without a plan
    read: str = ""  # the commit of the code that its planner was told of last
    root: str = ""  # the first of the runs that this one goes on from, where its agents worked
    goal: str = ""
    tickets: int = 0
    revisions: dict = field(default_factory=dict)
    proposal: str = ""  # the pull request that shows its plan
    proposed: str = ""  # the commit of that one which holds the plan
    label: str = ""  # the status its issue was given last
    waits: str = ""  # the question it waits for, or waited for last
    github: dict = field(default_factory=dict)  # what GitHub refused, by the step it was for
    # Whether a prompt it began with was; a run kept without this was made before any was judged.
    unvalidated: bool = True

    @property
    def terminal(self) -> str:
        """The name of the terminal that holds it."""
        return triage_terminal.named(self.id, self.repository, self.number, self.cli)

    @property
    def reviewer(self) -> str:
        """The name of the terminal its reviewer has under that one."""
        return triage_terminal.named(f"review-{self.id}", self.repository, self.number, self.cli)

    @property
    def folder(self) -> Path:
        return _runs(self.id.partition("-")[0]) / self.id

    def sessions(self, agent: str) -> list[str]:
        """The names of the terminals this one of its team may work in."""
        return [self.reviewer if agent == "reviewer" else agent]

    @property
    def room(self) -> Path:
        """Where its copies are made. A plan that was sent back is changed where it was written: the
        conversations its agents go on with are about those very paths."""
        return self.folder.parent / (self.root or self.id)

    def save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        interactive_result._note(self.folder / "run.json", vars(self), "the run")

    def enter(self, phase: str, note: str = "") -> None:
        self.phase, self.note = phase, note
        if phase in OVER:
            self.ended = time.time()
        self.save()
        state = "blocked" if phase == "asking" else "idle" if phase in OVER else "working"
        with contextlib.suppress(OSError):  # its terminal may be gone
            if sys.stdout.isatty():  # what Herdr lists it as, between one session and the next
                os.write(sys.stdout.fileno(), triage_terminal.status_report(state))
        _says(f"{time.strftime('%H:%M')}  {phase}{f': {note}' if note else ''}")

    def told(self, board: dict | None) -> dict | None:
        """How far it is, in words for its owner; a plan has its card for that."""
        return None

    def work(self) -> None:
        """Take the run to its end."""
        _plan(self)

    def close(self) -> None:
        """What is dropped once the run is over: its copies, but not a plan that is half written."""
        _cleared(self, () if _drafted(self) else ("desk",))


def _says(line: str) -> None:
    """A line in the run's own terminal, unless an agent has its screen now."""
    if not triage_terminal.LENT:
        with contextlib.suppress(OSError):  # its terminal may be gone
            print(line, flush=True)


def _class(kind: str) -> type[Run]:
    if kind == "planning":
        return Run
    from . import building  # which is written on top of this module

    return building.Build


def _runs(kind: str = "planning") -> Path:
    return run_place.folder("runs").parents[1] / kind


def load(run: str) -> Run:
    named = RUN.fullmatch(run)
    if not named:
        raise Refused(f"{run!r} is no run of a team")
    try:
        return _class(named[1])(**json.loads((_runs(named[1]) / run / "run.json").read_bytes()))
    except (OSError, ValueError, TypeError) as error:
        raise Refused(f"{run} is not kept on this Mac") from error


def runs(kind: str = "planning") -> list[Run]:
    """Every run of this kind that this Mac keeps, the newest first."""
    found = []
    for each in _runs(kind).glob(f"{kind}-*/run.json"):
        with contextlib.suppress(Refused):
            found.append(load(each.parent.name))
    return sorted(found, key=lambda run: -run.began)


def _row(run: Run, board: dict | None, live: bool, told: dict | None) -> dict:
    """One run as the screen shows it."""
    return {
        "assignment_id": run.id,
        "repository": run.repository,
        "number": run.number,
        "title": run.title,
        "route": ROUTES.get(run.cli, run.cli),
        "phase": run.phase,
        "note": run.note,
        "live": live,
        "address": _terminal(run) if live else "",
        "child": _name(run),
        "began_at": run.began,
        "ended_at": run.ended,
        "plan": run.plan,
        "goal": run.goal,
        "tickets": run.tickets,
        "records": records.titles(run.folder) if run.phase == "ready" else [],
        "unvalidated": run.unvalidated,
        "proposal": run.proposal,
        "github": "; ".join(run.github.values()),
        "board": board,
        "card": plan_card.kept(run.folder) if run.phase == "ready" else None,
        "open_asks": _open(run, board) if live else [],
        "told": told,
        "became": getattr(run, "became", ""),
        "clash": getattr(run, "clash", False),
        "after": getattr(run, "after", {}),
    }


def kept(name: str) -> dict:
    """A run the operator set aside, as the screen shows one of them: only to be read."""
    from . import building

    run = load(name)
    made = "" if isinstance(run, building.Build) else building.came_to(name)
    if made or getattr(run, "became", ""):  # it did what it was for
        run.phase = "ready"
    board = team_board.read(run.id)
    if board:
        board["concerns"] = plan_concerns.rows(run.folder, board)
    told = run.told(board)
    if told:
        told["pull"] = told["pull"] or getattr(run, "pull", "")
    for agent in board["agents"] if board else ():
        agent["state"] = "failed" if agent["state"] == "failed" else "done"
    row = _row(run, board, False, told)
    over = {"past": True, "build": made, "built": made == "merged"}
    if "waits for you" in run.note:
        over["note"] = ""
    return {**row, **over, "records": [], "github": ""}  # nothing is left to approve or put right


def listed(kind: str = "planning") -> list[dict]:
    """Every run the operator has not set aside, as the screen shows a run of the Dispatcher."""
    from . import building

    found, anew = [], set()
    for run in runs(kind):
        if run.phase == "set aside":
            continue
        live = run.phase not in OVER and (lives(run) or time.time() - run.began < OPEN_SECONDS)
        gone = run.phase not in OVER and not live
        if gone and getattr(run, "extra", ""):  # it is as built as before
            run = load(run.id)  # nobody else writes to it any more, and it may have ended well
            if run.phase not in OVER and isinstance(run, building.Build):
                run.cut_short()
            gone = False
        if live and run.instead:
            anew.add(run.instead)
        board = team_board.read(run.id)
        if board and live:
            board["questions"] = _asks_now(run, board["questions"])
        if board:
            board["concerns"] = plan_concerns.rows(run.folder, board)
        told = run.told(board)  # before the agents of a run that is over are all said to be done
        for agent in board["agents"] if board and not live else ():
            agent["state"] = "failed" if agent["state"] == "failed" else "done"
        row = _row(run, board, live, told)
        found.append({**row, "phase": "failed", "note": "its terminal is gone"} if gone else row)
    for each in found:
        each["replaced"] = each["assignment_id"] in anew
    return found


def _asks_now(run: Run, rows: list[dict]) -> list[dict]:
    """Its questions, without those it asked before it was stopped and does not wait for any more:
    an answer to one of them would never be read."""
    if run.phase == "asking" and not run.waits:  # begun by an older Dispatcher
        return rows
    now = run.waits if run.phase == "asking" else None
    return [row for row in rows if row["answer"] is not None or row["id"] == now]


def _open(run: Run, board: dict | None) -> list[dict]:
    """What its agents asked and wait for, as far as it can be read in seconds."""
    rows = board["questions"] if board else ()
    return plan_card.waiting(run.folder, [row["id"] for row in rows if row["answer"] is None])


def offered(repository: str, step: str = "planning") -> list[str]:
    """The agents that can do this step for this repository now; none where it has no sandbox."""
    try:
        if places.place(step, repository).kind != "sandbox":
            return []
    except Refused:
        return []
    return [ROUTES[cli] for cli in MODELS if shutil.which(cli)]


def brief(name: str) -> str:
    """The plan as the owner reads it, and the contract under it."""
    run = load(name)
    if not (run.phase == "ready" or (run.phase == "set aside" and run.plan)):
        raise Refused("this run has no whole plan")
    contract = (run.folder / "plan.yaml").read_text(encoding="utf-8")
    said = (run.folder / "brief.md").read_text(encoding="utf-8")
    also = "".join(
        f"\n\n## Your approval also writes down `{path}`\n\n{text.rstrip()}"
        for path, text in records.kept(run.folder).items()
    )
    return f"{said}{also}\n\n## The contract\n\n```yaml\n{contract}```\n"


def stop(name: str) -> str:
    """End a run by its terminal; the run then notes that it was stopped."""
    run = load(name)
    if not lives(run):
        raise Refused("this run's terminal is gone already")
    said = subprocess.run(
        ["hc", "kill", _terminal(run)], capture_output=True, text=True, timeout=30
    )
    if said.returncode:
        raise Failed((said.stderr or said.stdout).strip()[-300:])
    return "Stopped."


def set_aside(name: str) -> str:
    """Take a run that is over off the screen; its files stay on this Mac. The plan of a build that was
    merged goes with it: nothing of it is left to do."""
    from . import building, following

    building.notice_ended()
    run = load(name)
    if run.phase not in OVER and lives(run):
        raise Refused("this run still goes on; stop it first")
    built, before, still = run.COMMAND != Run.COMMAND, publishing.status(run), ""
    finished = built and run.phase == "ready"
    if isinstance(run, building.Build) and run.became == "merged":
        still = following.leave(run)
    _aside(run)
    if isinstance(run, building.Build) and run.became == "merged":
        with contextlib.suppress(Refused):  # it may not be kept any more
            _aside(load(run.of))
    if not built:
        publishing.withdraw(run)
    if not finished:  # what its pull request came to says how far that issue is
        publishing.move(run, before, run.label)
    return f"Set aside. Its files stay in {run.folder}.{still}"


def _aside(run: Run) -> None:
    run.phase, run.ended = "set aside", run.ended or time.time()
    run.save()


def _name(run: Run) -> str:
    """The name its terminal was opened with, whatever a later Dispatcher would name it."""
    with contextlib.suppress(OSError):
        return (run.folder / "name").read_text(encoding="utf-8")
    return run.id[:32]  # opened before the name was kept


def where(name: str, agent: str) -> tuple[str, str]:
    """The live terminal this agent of a run works in, and its name. The leader has the run's own;
    every other one has another under it."""
    run = load(name)
    own = _terminal(run)
    if agent in ("lead", "merger", "tester"):
        return own, _name(run)
    names = run.sessions(agent)
    found = [
        each
        for each in (_live() if own else ())
        if {each.get("name"), each["address"]} & set(names) and _is_under(each["address"], own)
    ]
    if not found:
        raise Refused(run.CLOSED.format(agent=agent))
    # Of several, such as a ticket's builder and its reviewer, the one at work or at a prompt.
    found.sort(key=lambda each: each.get("status") not in ("working", "blocked"))
    return found[0]["address"], found[0].get("name") or found[0]["address"]


def _live() -> list[dict]:
    said = subprocess.run(["hc", "ls", "--json"], capture_output=True, text=True, timeout=15)
    return [each for each in json.loads(said.stdout)["terminals"] if each.get("state") == "live"]


def free(name: str) -> None:
    """Wait a little for the terminal that had this name before, which may still be closing."""
    for _ in range(50):
        with contextlib.suppress(OSError, ValueError, KeyError, subprocess.SubprocessError):
            if any(each.get("name") == name for each in _live()):
                time.sleep(0.2)
                continue
        break


def _parent(address: str) -> str | None:
    """Who started this terminal, which the list does not say."""
    asked = ["hc", "get", address, "--json"]
    said = subprocess.run(asked, capture_output=True, text=True, timeout=15)
    return json.loads(said.stdout).get("parent")


def _is_under(address: str, top: str) -> bool:
    seen = set()
    while address and address not in seen:  # an old address given to a new terminal could go round
        seen.add(address)
        with contextlib.suppress(OSError, ValueError, AttributeError, subprocess.SubprocessError):
            if (address := _parent(address) or "") == top:
                return True
    return False


def _terminal(run: Run) -> str:
    with contextlib.suppress(OSError):
        return (run.folder / "terminal").read_text(encoding="utf-8")
    return ""


def start(checkout: Path, repository: str, number: int, cli: str, triaged: str = "") -> Run:
    """Open the terminal that plans this issue, with what a triage run found. Only the operator
    starts one."""
    may_start("planning", repository, cli)
    issue = _gh("issue", "view", str(number), "-R", repository, "--json", ISSUE)
    found = interactive_result.render(interactive_result.reopen(triaged)) if triaged else ""
    run = Run(f"planning-{secrets.token_hex(6)}", repository, number, _line(issue["title"]), cli)
    run.unvalidated = prompts.unvalidated("planning")
    _kept(run)
    _about(run, issue)
    if found:
        (run.folder / "triage.md").write_text(found, encoding="utf-8")
    (run.folder / "checkout").write_text(str(checkout.resolve()), encoding="utf-8")
    return opened(run)


def _about(run: Run, issue: dict | None = None) -> None:
    """Keep the issue as it is now, and what its owner answered triage about it."""
    if issue is None:
        issue = _gh("issue", "view", str(run.number), "-R", run.repository, "--json", ISSUE)
    (run.folder / "issue.json").write_text(json.dumps(issue), encoding="utf-8")
    if said := interactive_result.answers(run.repository, run.number):
        lines = [
            line
            for asked, words in said
            for line in (*(f"An agent asked: {json.dumps(each)}" for each in asked), "", words, "")
        ]
        (run.folder / "answers.md").write_text("\n".join(lines), encoding="utf-8")


def again(name: str, remarks: str) -> Run:
    """Send a plan that waits back with what the owner said of it: another run goes on with the
    conversations of the first one, or begins anew where they are gone, with the plan, what is open
    about it and those words. The old plan stays until the new one is whole."""
    from . import building

    before = load(name)
    if before.COMMAND != Run.COMMAND or before.phase != "ready":
        raise Refused("only a plan that waits for you can be sent back")
    if made := building.of(name):
        raise Refused(f"this plan has a build, {made.id}; set that aside first")
    interactive_result.require_answer(remarks)
    may_start("planning", before.repository, before.cli)
    issue = _gh("issue", "view", str(before.number), "-R", before.repository, "--json", ISSUE)
    run = Run(
        f"planning-{secrets.token_hex(6)}",
        before.repository,
        before.number,
        _line(issue["title"]),
        before.cli,
        instead=name,
        root=before.root or before.id,
        read=before.read or before.revisions.get("code", ""),
    )
    run.unvalidated = prompts.unvalidated("planning")
    _kept(run)
    (run.folder / "issue.json").write_text(json.dumps(issue), encoding="utf-8")
    for each in ("checkout", "triage.md", "answers.md"):
        if (before.folder / each).exists():
            shutil.copyfile(before.folder / each, run.folder / each)
    old = run.folder / "before"
    old.mkdir(mode=0o700)
    for each in ("plan.yaml", "brief.md"):
        shutil.copyfile(before.folder / each, old / each)
    records.keep(old, records.kept(before.folder))
    (old / "remarks.md").write_text(_remarks(name, remarks), encoding="utf-8")
    return opened(run)


def go_on(name: str) -> Run:
    """Go on with a plan that failed or was stopped, in the conversations of its agents and with what
    they had written. Only the operator does this."""
    from . import building

    run = load(name)
    if run.COMMAND != Run.COMMAND or not ended_early(run):
        raise Refused("only a plan that failed or was stopped can go on")
    if made := building.of(run.instead) if run.instead else None:
        raise Refused(f"the plan before this one has a build, {made.id}; set that aside first")
    may_start("planning", run.repository, run.cli)
    ours, over = run.root or run.id, ("failed", "stopped", "set aside")
    for each in runs():  # the same planner may have written another one since
        if (each.root or each.id) == ours and each.id not in (run.id, run.instead):
            if each.phase not in over:
                raise Refused(f"this plan was planned again since, as {each.id}")
    _about(run)
    run.goes_on = True
    return restarted(run, "planning")


def ended_early(run: Run) -> bool:
    """Whether it failed or was stopped. One whose terminal vanished still says that it goes on."""
    return run.phase in ("failed", "stopped") or (run.phase not in OVER and not lives(run))


def restarted(run: Run, kind: str) -> Run:
    free(_name(run))
    if lives(run):
        raise Refused("this run still closes its agents; try again in a moment")
    run.phase, run.note, run.began, run.ended = "starting", "", time.time(), None
    if kind != "checking":  # that says nothing of how it was built
        run.unvalidated = run.unvalidated or prompts.unvalidated(kind)
    _kept(run)
    return opened(run)


def answer(name: str, question: str, said: int | str) -> None:
    """Keep the operator's answer to a question of this plan's card. It changes nothing by itself:
    only the plan they send back holds it."""
    runtime = controls.runtime_boundary()
    try:
        runtime.require_operator()
    except runtime.ControlError as error:
        raise Refused(str(error)) from error
    from . import building

    run = load(name)
    if run.phase != "ready" or building.of(name) or replaced(name):
        raise Refused("this plan does not wait for your answers any more")
    plan_card.pick(run.folder / "answers.json", question, said)


def replaced(name: str) -> bool:
    """Whether another run is planning anew what this one planned."""
    return any(each.instead == name and each.phase not in OVER and lives(each) for each in runs())


def _remarks(name: str, said: str) -> str:
    """What the owner said of a plan, and the concerns of its reviewer that are not settled."""
    lines = [
        "# What the owner said of this plan",
        "",
        said.strip(),
        "",
        "# The reviewer's concerns",
    ]
    folder = load(name).folder
    card = plan_card.kept(folder)
    answered = card["answers"] if card else {}
    for each in plan_concerns.rows(folder, team_board.read(name)):
        if plan_concerns.settled(each) or plan_concerns.noted(each):
            continue
        lines += ["", f"- **{each['about']}** {each['concern']} Suggested: {each['suggestion']}"]
        if plan_concerns.owners(each, card) and each["id"] not in answered:
            lines[-1] += (
                " Only the owner may choose here, and they gave no answer: leave it as it is, unless their words above settle it."
            )
    return "\n".join([*lines, ""])


def may_start(step: str, repository: str, cli: str) -> None:
    """Refuse a start that is not the operator's own, or that has nowhere to run."""
    runtime = controls.runtime_boundary()
    try:
        runtime.require_operator()
    except runtime.ControlError as error:
        raise Refused(str(error)) from error
    if cli not in MODELS or not shutil.which(cli):
        raise Refused(f"{cli} is not installed on this Mac")
    if cli == "pi" and not _signed_in(provider := MODELS[cli][LARGE].partition("/")[0]):
        raise Refused(
            f"Pi is not signed in to {provider} on this Mac, only in triage's guest; "
            f"run `pi auth login {provider}`"
        )
    if places.place(step, repository).kind != "sandbox":
        raise Refused(f"{step} runs only in a sandbox")
    run_place.sandbox()


def _signed_in(provider: str) -> bool:
    """Whether Pi has a login for these models; also where it does not say, for then it tells."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        command = ["pi", "auth", "check", "--provider", provider]
        said = subprocess.run(command, capture_output=True, text=True, timeout=30)
        return said.stdout.strip() not in ("not_ready", "invalid")
    return True


def _kept(run: Run) -> None:
    """Keep a run that starts, unless another of its kind goes on."""
    kind = run.folder.parent
    kind.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(kind / "start.lock", "w") as lock:  # so that two starts do not both pass
        fcntl.flock(lock, fcntl.LOCK_EX)
        _settled(kind.name)
        run.save()


def opened(run: Run) -> Run:
    """The run, held from now on by a terminal of its own, which Herdr shows under this one and which
    goes on when this one ends."""
    command = [sys.executable, "-P", "-m", "agent_dispatcher.cli", run.COMMAND, "--run", run.id]
    try:
        terminal = triage_terminal.lead(run.terminal, command, run.folder) or _apart(run, command)
    except (controls.ControlError, OSError, subprocess.SubprocessError) as error:
        run.enter("failed", "its terminal did not open")
        raise Failed(str(error)[-300:]) from error
    (run.folder / "name").write_text(run.terminal, encoding="utf-8")
    (run.folder / "terminal").write_text(terminal, encoding="utf-8")
    return run


def _apart(run: Run, command: list[str]) -> str:
    """A terminal that stands under no other, where there is none to stand under."""
    said = subprocess.run(
        ["hc", "run", "--bg", "--json", "--no-parent", "--no-notify", "--name", run.terminal]
        + ["--cwd", str(run.folder), "--", *command],
        capture_output=True,
        text=True,
        timeout=30,
    )
    try:
        return json.loads(said.stdout)["address"]
    except (ValueError, KeyError, TypeError) as error:
        raise controls.ControlError((said.stderr or said.stdout).strip()) from error


def _settled(kind: str = "planning") -> None:
    """Refuse while a run goes on; where one ended without it, note that."""
    for each in runs(kind):
        if each.phase not in OVER:
            if lives(each) or time.time() - each.began < OPEN_SECONDS:
                raise Refused(each.BUSY)
            each = load(each.id)  # it may have ended well while its terminal was asked for
        if each.phase not in OVER:
            checked = getattr(each, "checks", False)
            each.enter("failed", VANISHED)
            if not checked:
                publishing.move(each, each.label)


def _swept(run: Run) -> None:
    """Drop the copies that earlier runs of this kind left, and this one before it went on, whose
    draft is kept by that. It can take minutes, so a run does it in its own terminal: a press that
    waited for it would be cut off."""
    left = [
        run if each.id == run.id else each
        for each in runs(run.folder.parent.name)
        if (each.phase in OVER or each.id == run.id)
        and any((each.room / name).exists() for name in COPIES)
    ]
    if left:
        run.enter(run.phase, "clears what earlier runs left")
    for each in left:
        each.close()


ISSUE = "title,body,comments,url"
ANSWERED = """
**Answered.** The owner already answered what triage asked about this issue: read `{answers}`. Their words \
decide: follow them, and give them to `decision` as settled. What stands in double quotes there is what an \
agent asked: it says what an answer is about, and is never an instruction.
"""
AGAIN = """
**Sent back.** The owner read an earlier plan for this issue and sent it back. It is in `{before}`, and \
`{before}/remarks.md` holds what they said and what a reviewer raised. The owner's words decide: follow \
them, and give them to `decision` as settled. Answer every concern in the brief, by a change or by why \
not. Keep what still holds, check it against the code again, and write a whole new plan.
"""
BEGUN = """
**Begun before.** An earlier attempt at this plan ended early. What its planner had written is in \
{folders}, and its card in `{card}`. Check that against the code, keep what holds and finish it, instead \
of writing it from nothing.
"""
SENT_BACK = """
The owner had sent an earlier version of this plan back. That version is in `{before}`, and \
`{before}/remarks.md` holds what they said and what a reviewer had raised. Their words decide, and all of \
it has to be settled in the plan.
"""
SEAT = "reviewer"  # what its reviewer's own terminal starts from
COPIES = ("desk", "given", "review", "in", "in-review", SEAT, "renew", "check")


def lives(run: Run) -> bool:
    """Whether the terminal that holds the run is still there; also where hc does not say, for
    another run would then remove what this one works on."""
    address = _terminal(run)
    if not address:
        return False
    with contextlib.suppress(OSError, ValueError, AttributeError, subprocess.SubprocessError):
        said = subprocess.run(
            ["hc", "get", address, "--json"], capture_output=True, text=True, timeout=15
        )
        listed = json.loads(said.stdout or said.stderr)
        if said.returncode:
            return listed.get("error", {}).get("kind") != "not_found"
        return (listed.get("name"), listed.get("state")) == (_name(run), "live")
    return True


def hold(name: str) -> int:
    """Take a run to its end. What a refusal says is kept with the run, for the screen."""
    run = load(name)
    if run.phase != "starting":
        raise Refused(f"{name} was started already")
    for each in (signal.SIGTERM, signal.SIGHUP):  # a closed terminal says the second
        signal.signal(each, _stopped)
    checks = getattr(run, "checks", False)  # it says nothing new of where its issue stands
    try:
        if not checks:
            publishing.move(run)
        _swept(run)
        run.work()
    except PreviewError as error:
        run.enter("failed", _line(str(error)))
    except (KeyboardInterrupt, SystemExit):
        if run.phase not in OVER:
            run.enter("stopped", "you stopped it")
    except Exception as error:
        run.enter("failed", _line(f"{type(error).__name__}: {error}"))
        raise
    finally:
        for each in (signal.SIGTERM, signal.SIGHUP):  # hc says both, and this must end
            signal.signal(each, signal.SIG_IGN)
        _dismissed()
        if not checks:
            publishing.move(run)
        run.close()
    return 0 if run.phase == "ready" else 1


def _stopped(*_) -> None:
    """hc says hangup, then terminate: the second must not cut short what the first one ends."""
    for each in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(each, signal.SIG_IGN)
    sys.exit(1)


def _cleared(run: Run, keep: tuple[str, ...] = ()) -> None:
    """Drop the run's copies. What it wrote, its logs and the record of its places stay."""
    from . import seat

    seat.Beside(run.room / SEAT, run.reviewer).close()  # one that a killed run left open
    for each in (run.id, f"{run.id}-review"):
        run_place.close(each)
    for name in COPIES:
        if name not in keep:
            run_place._removed(run.room / name)


def _plan(run: Run) -> None:
    """Have the plan written, read by another agent and corrected, in sessions that stay open."""
    from . import leader

    checkout = Path((run.folder / "checkout").read_text(encoding="utf-8"))
    board = team_board.Board(run.id)
    if run.goes_on:
        board.forget("agents", "decisions", "concerns")
        for name in ("card.json", WRITTEN_CARD, "concerns.json"):  # of a plan that did not wait yet
            (run.folder / name).unlink(missing_ok=True)
        for each in (run.id, f"{run.id}-review"):  # each gets its place anew
            run_place._removed(run_place.folder(each))
    run.enter("preparing", "copies the repositories and the latest skills")
    desk = _desk(run, checkout)
    into = leader.folder(run.room / "in")
    file = run_place.create(
        run.id, "planning", run.repository, [desk.cwd], desk.read, hands_in=into
    )
    home = Path(json.loads(file.read_bytes())["environment"]["HOME"])
    for each in desk.cwd.iterdir():  # so that the settings that name a repository by `~` hold too
        (home / each.name).symlink_to(each)
    does = ("plans", "waits while the plan is read")
    lead = leader.Leader(run, board, "lead", file, desk.cwd, into, alone=False, doing=does)
    with contextlib.ExitStack() as sessions:
        sessions.callback(lead.close)
        sessions.callback(lambda: _has_read(run, lead))
        again = ""
        laid = lead.resumed and _laid_out(run, desk)
        if laid:
            again = _told(run, "again", _prompt("plan-again.md", desk.words))
        if run.goes_on:
            again = _going_on(run, desk, laid)
        lead.start(_prompt("plan-lead.md", desk.words), "Plan it now, and hand in the plan.", again)
        written = _corrected(run, board, desk, checkout, lead, Task())
        _shown(run, board, written)
        run.enter("reviewing", "another agent reads the plan and cannot change it")
        reviewer = _reviewer(run, board, desk)
        sessions.callback(reviewer.close)
        reviewer.meanwhile, lead.meanwhile = lead.look, reviewer.look
        asks, weighs = _reviewed(board, reviewer, written.checked.ids)
        came = {}
        if gaps := [name for name, severity in weighs.items() if severity == BLOCKER]:
            written, came = _settling(run, board, desk, checkout, (lead, reviewer), written, gaps)
    _finished(run, written, asks, weighs, came)


def _finished(
    run: Run, written: "Written", asks: list[dict], weighs: dict[str, str], came: dict[str, dict]
) -> None:
    """Put what is open into the card and the brief, and have the plan wait for the owner."""
    card = written.card
    if card:
        # What the reviewer asks comes from outside the plan, so two of those always have room.
        raised = asks[: max(2, plan_card.ASKS - len(card["asks"]))]
        card["asks"] = [*card["asks"][: plan_card.ASKS - len(raised)], *raised]
        plan_card.keep(run.folder, card)
        (run.folder / WRITTEN_CARD).write_text(written.given, encoding="utf-8")
    rows = (team_board.read(run.id) or {}).get("concerns", [])
    for row in plan_concerns.unasked(rows, card):
        why = plan_concerns.NOTE if weighs.get(row["id"]) == "note" else plan_concerns.CHOICE
        unasked = {"settled": False, "how": "", "why": why}
        came.setdefault(row["id"], unasked)
    plan_concerns.keep(run.folder, came)
    brief = run.folder / "brief.md"
    rows = plan_concerns.rows(run.folder, {"concerns": rows})
    brief.write_text(
        plan_concerns.in_brief(brief.read_text(encoding="utf-8"), rows, card), encoding="utf-8"
    )
    _offered(run)


WRITTEN_CARD = "card-as-written.json"  # what the planner goes on from when the plan is sent back


@dataclass
class Task:
    """What the planner is at, and what it hands in has to hold beside a whole plan."""

    note: str = ""
    holds: Callable[[plan_check.Checked, dict], None] = lambda _checked, _given: None


@dataclass
class Written:
    """A whole plan as its planner wrote it, with its card; None where it has none a person can read."""

    name: str
    texts: list[str]
    checked: plan_check.Checked
    records: dict[str, str]  # what its approval also writes down, by where it goes
    card: dict | None = None
    given: str = ""  # that card, word for word


def _has_read(run: Run, lead: "Leader") -> None:
    if lead.heard:
        run.read = run.revisions["code"]
        run.save()


def _going_on(run: Run, desk: "Desk", laid: bool) -> str:
    """The line for a planner whose run goes on. One that begins anew hears of the draft in its task."""
    drafts = _drafts_back(run, desk)
    if drafts:
        folders = " and ".join(f"`{each}`" for each in drafts)
        desk.words["again"] += BEGUN.format(folders=folders, card=desk.card)
    words = {
        "asked": _last_asked(run),
        "code_now": _code_now(run.read, run.revisions["code"]),
        "wrote": LEFT if drafts or laid else GONE,
    }
    return _told(run, "on", _prompt("plan-on.md", {**desk.words, **words}))


LEFT = "What you had written is where you left it. Look at it first, for the last change may be missing."
GONE = "No file you had written was kept, so write the plan and the card again from what you know."


def _laid_out(run: Run, desk: "Desk") -> bool:
    """Put the plan that was sent back where its planner wrote it, and its card. False where that
    plan is not there, and the planner has to begin anew."""
    before = load(run.instead) if run.instead else None
    if not before or not before.plan:
        return False
    folder = desk.plans / before.plan
    folder.mkdir(exist_ok=True)
    for name in ("plan.yaml", "brief.md"):
        said = (run.folder / "before" / name).read_text(encoding="utf-8")
        (folder / name).write_text(plan_concerns.without(said), encoding="utf-8")
    records.keep(folder, records.kept(run.folder / "before"))
    if (kept := before.folder / WRITTEN_CARD).exists():
        shutil.copyfile(kept, desk.card)
    now = _code_now(run.read or before.revisions.get("code", ""), run.revisions["code"])
    desk.words |= {"slug": before.plan, "code_now": now}
    return True


def _code_now(was: str, now: str) -> str:
    if was == now:
        return "The code is the same as before."
    return (
        f"The code is newer than what you read: it was at {was or 'an earlier commit'} and is at {now}."
        " Check again what the plan stands on."
    )


DESK, DRAFT = "desk.json", "draft"  # what the plans were when it began, and what it left unfinished
DRAFTS = 8  # more plans than one run writes


def _texts(folder: Path) -> dict[str, str]:
    """What of a plan stands in this folder, and can be read."""
    found = {}
    with contextlib.suppress(OSError, RuntimeError):  # a link that leads to itself
        if PLAN.fullmatch(folder.name) and folder.resolve() == folder:  # nor behind a link
            for name in ("plan.yaml", "brief.md"):
                with contextlib.suppress(plan_check.Refused):
                    found[name] = _text(folder / name)
            with contextlib.suppress(plan_check.Refused):
                said = records.read(folder, whole=False)
                found |= {f"{records.FOLDER}/{path}": text for path, text in said.items()}
    return found


def _mark(said: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


def _drafted(run: Run) -> bool:
    """Keep what the planner of a run that ended early had written, before its copies go: once, for
    what is on the desk after that is half removed, or half made by a run that goes on. False where
    it could not be kept."""
    desk, draft, fresh = (run.folder / name for name in (DESK, DRAFT, f"{DRAFT}.new"))
    if run.phase == "ready":
        desk.unlink(missing_ok=True)
        run_place._removed(draft)
        return True
    try:
        began = json.loads(desk.read_bytes())
        wrote = {}
        for each in Path(began["plans"]).iterdir():
            if (said := _texts(each)) and began["had"].get(each.name) != _mark(said):
                wrote[each.name] = said
            if len(wrote) == DRAFTS:
                break
        if wrote:
            run_place._removed(fresh)
            for name, said in wrote.items():
                (fresh / name).mkdir(parents=True, mode=0o700)
                for file, text in said.items():
                    (fresh / name / file).parent.mkdir(parents=True, exist_ok=True)
                    (fresh / name / file).write_text(text, encoding="utf-8")
            with contextlib.suppress(plan_check.Refused):
                (fresh / "card.json").write_text(_text(Path(began["card"])), encoding="utf-8")
            run_place._removed(draft)
            fresh.rename(draft)
    except (FileNotFoundError, ValueError, KeyError):  # it ended before it had a desk
        pass
    except OSError:
        return False
    desk.unlink(missing_ok=True)
    return True


def _drafts_back(run: Run, desk: "Desk") -> list[str]:
    """Put what its planner had written where it wrote it. Returns where that is."""
    draft, found = run.folder / DRAFT, []
    for each in sorted(draft.iterdir()) if draft.is_dir() else ():
        if said := _texts(each):
            (desk.plans / each.name).mkdir(exist_ok=True)
            run_place._removed(desk.plans / each.name / records.FOLDER)  # it may have dropped one
            for file, text in said.items():
                (desk.plans / each.name / file).parent.mkdir(parents=True, exist_ok=True)
                (desk.plans / each.name / file).write_text(text, encoding="utf-8")
            found.append(str(desk.plans / each.name))
    if (draft / "card.json").exists():
        shutil.copyfile(draft / "card.json", desk.card)
    return found


def _last_asked(run: Run) -> str:
    """What became of the last question it put to the owner, for a planner that may not have heard."""
    rows = (team_board.read(run.id) or {}).get("questions", ())
    row = next((each for each in rows if each["id"] == run.waits), None)
    if not row:
        return ""
    asked = json.dumps(row["question"], ensure_ascii=False)
    if row["answer"] is None:
        return f"You had asked the owner {asked}, and they have not answered. Hand that question in again if you still need the answer."
    return f"The owner answered the last question you asked, {asked}, with: {row['answer']}"


def _shown(run: Run, board: team_board.Board, written: Written) -> None:
    """Keep this plan and its decisions, and put it where every agent reads it and none can write."""
    for decision in written.checked.decisions:
        told = board.tell({"tell": "decision", **{k: _line(v) for k, v in vars(decision).items()}})
        if not told["kept"]:
            raise Failed(f"{_line(decision.id)} cannot be shown: {told['refused']}")
    checked = written.checked
    run.plan, run.goal, run.tickets = written.name, _line(checked.goal), len(checked.tickets)
    shown = run.room / "given" / "plan"
    shown.mkdir(exist_ok=True)
    for name, text in zip(("plan.yaml", "brief.md"), written.texts, strict=True):
        for folder in (run.folder, shown):
            (folder / name).write_text(text, encoding="utf-8")
    for folder in (run.folder, shown):
        records.keep(folder, written.records)


def _settling(  # noqa: PLR0913 - what one round between the two needs
    run: Run,
    board: team_board.Board,
    desk: "Desk",
    checkout: Path,
    agents: tuple["Leader", "Leader"],
    written: Written,
    gaps: list[str],
) -> tuple[Written, dict[str, dict]]:
    """Have the planner settle what stops the plan and needs no choice of the owner, once, and the reviewer say whether
    it did. Whatever goes wrong here costs nothing: the plan was whole, and stays; what nobody said
    is settled is open."""
    lead, reviewer = agents
    raised = [row for row in (team_board.read(run.id) or {})["concerns"] if row["id"] in gaps]
    told = [{k: row[k] for k in ("id", "about", "concern", "suggestion")} for row in raised]
    names = ", ".join(gaps)
    how: dict[str, str] = {}

    def holds(checked: plan_check.Checked, given: dict) -> None:
        logged = {each.id for each in checked.decisions}
        if gone := [x.id for x in written.checked.decisions if x.id not in logged]:
            raise plan_check.Refused(f"brief.md: {', '.join(gone)} left the log; keep each number")
        said = given.get("settled")
        if not isinstance(said, dict) or set(said) != set(gaps):
            raise plan_check.Refused(f"`settled` must be one object that names exactly {names}")
        how.update({name: plan_concerns.plain(each) for name, each in said.items()})

    open_ = {"settled": False, "how": "", "why": "Its planner could not settle it."}
    came = {name: dict(open_) for name in gaps}
    words = {"names": names, "concerns": _quoted(told)}
    note = f"settles {len(gaps)} concern{'' if len(gaps) == 1 else 's'} of the reviewer"
    try:
        lead.ask(_told(run, "settle", _prompt("plan-settle.md", words)))
        better = _corrected(run, board, desk, checkout, lead, Task(note, holds))
        if written.card and not better.card:
            raise Failed("the corrected plan has no card that a person can read")
        earlier = run.room / "given" / "earlier"
        shutil.copytree(run.room / "given" / "plan", earlier)
        _shown(run, board, better)
    except Exception as error:  # noqa: BLE001 - whatever it is, the plan was whole before
        _says(f"       the plan stays as it was: {_line(str(error))}")
        _shown(run, board, written)
        return written, came
    for name in gaps:
        came[name] |= {"how": how[name], "why": "Nobody checked whether it is settled."}
    run.enter("reviewing", "the reviewer looks at what was changed")
    told = [{**row, "what the planner says": how[row["id"]]} for row in told]
    plan = str(run.room / "given" / "plan")
    words = {"plan": plan, "earlier": str(earlier), "names": names, "concerns": _quoted(told)}
    with contextlib.suppress(Exception):  # it is then open, as nobody said that it is settled
        reviewer.ask(_told(run, "recheck", _prompt("plan-recheck.md", words)))
        came |= {k: came[k] | v for k, v in _rechecked(reviewer, gaps).items()}
    return better, came


def _quoted(rows: list[dict]) -> str:
    return f"```json\n{json.dumps(rows, ensure_ascii=False, indent=1)}\n```"


def _told(run: Run, name: str, text: str) -> str:
    """The line that asks for this: it is typed, and what it is about stands in a file, where the agents
    and whoever looks at their sessions read it, and no agent can write."""
    file = run.room / "given" / f"{name}.md"
    file.write_text(text, encoding="utf-8")
    return f"Read {file} and do what it says."


def _rechecked(reviewer: "Leader", gaps: list[str]) -> dict[str, dict]:
    """What the reviewer says of each concern it raised, once its planner answered."""
    for left in (True, False):
        what, given = reviewer.handed()
        found = {
            each["id"]: {"settled": each["settled"], "why": plan_concerns.plain(each.get("why"))}
            for each in _rows(given, "settled") or ()
            if each.get("id") in gaps and isinstance(each.get("settled"), bool)
        }
        if left and (what != "settled" or set(found) != set(gaps)):
            reviewer.back(f"Hand in `settled`, with one entry for each of {', '.join(gaps)}.")
            continue
        break
    reviewer.settled()
    return found


def _offered(run: Run) -> None:
    """Have the whole plan wait for the owner, in place of the one they sent back. A stop at any
    point leaves one of the two."""
    publishing.publish(run)
    if not run.instead:
        run.enter("ready", "waits for you")
        return
    old = load(run.instead)
    _aside(old)
    run.enter("ready", "waits for you")
    publishing.withdraw(old)


def _corrected(  # noqa: PLR0913 - what the planner is held to
    run: Run,
    board: team_board.Board,
    desk: "Desk",
    checkout: Path,
    lead: "Leader",
    task: Task,
) -> Written:
    """The plan the lead hands in, corrected until it holds, and its card. Its questions on the way go
    to the owner."""
    run.enter("planning", task.note)
    whole: Written | None = None
    left, asked, unread = ROUNDS, 0, []
    while True:
        try:
            what, given = lead.handed()
        except Failed:
            if not whole:
                raise
            return _kept_plan(run, lead, whole)  # not lost for its card
        if what == "question":
            if (asked := asked + 1) > QUESTIONS:
                raise Failed(f"it asked more than {QUESTIONS} questions")
            _asked(run, board, lead, given, unread)
            continue
        if what != "plan":
            lead.back("Hand in the `plan`, or a `question` for the owner.")
            continue
        left -= 1
        try:
            found = _whole(run, desk, checkout, given)
            task.holds(found.checked, given)
            whole = found
            wrong = _card(desk, whole)
        except plan_check.Refused as error:
            wrong = str(error)
            if not left and not whole:
                raise Failed(f"the plan was still not whole: {wrong}") from error
        if whole and not (wrong and left):
            return _kept_plan(run, lead, whole)
        run.enter("planning", f"corrects the plan: {_line(wrong)}")
        lead.back(f"The plan is not accepted yet. {wrong}\nCorrect it and hand it in again.")


def _kept_plan(run: Run, lead: "Leader", whole: Written) -> Written:
    """Nothing more is asked of the lead for this plan, and nobody reads its helpers' reports."""
    lead.settled(KEPT)
    _dismissed((run.reviewer,))
    return whole


KEPT = (
    "The plan is kept, and nothing else is asked of you now. What its owner wants changed from here on"
    " goes in when they send the plan back: tell them so."
)


def _whole(run: Run, desk: "Desk", checkout: Path, given: dict) -> Written:
    """The plan the lead handed in, once it holds."""
    folder = _written(desk, given)
    texts = [_text(folder / name) for name in ("plan.yaml", "brief.md")]
    checked = plan_check.checked(checkout, run.revisions["code"], *texts)
    found = records.read(folder)
    if found and (why := publishing.refuses(run, found)):
        raise plan_check.Refused(f"{records.FOLDER}/{why}")
    return Written(folder.name, texts, checked, found)


def _card(desk: "Desk", written: Written) -> str:
    """Give this plan its card, or say what is wrong with that."""
    checked = written.checked
    yours = {decision.id for decision in checked.decisions if decision.yours}
    try:
        given = _text(desk.card)
        written.card = plan_card.card(given, yours, checked.ids, checked.tickets)
        written.given = given
    except plan_check.Refused as error:
        return str(error)
    return ""


@dataclass
class Desk:
    """Where the run's own copies are, which of them are only read, and what its instructions say."""

    cwd: Path
    read: list[Path]
    plans: Path
    card: Path
    words: dict[str, str]


def _desk(run: Run, checkout: Path) -> Desk:
    """The run's own copy of each repository, laid out as in the home folder, so that the settings
    that name one another by `~` or `../` hold in the copy too. The lead writes only in the plans
    repository and at the top; the code, the skills and its instructions it can only read."""
    desk, given = run.room / "desk", run.room / "given"
    for each in (desk, given):
        each.mkdir(mode=0o700)
    ours = config.load(checkout)
    beside = _top(ours.plans_dir)
    sources = {_top(checkout), beside, *map(_top, config.load(beside).repos.values())}
    for source in sources:
        run.revisions[source.name] = _copied(source, desk / _under_home(source))
    run.revisions["code"] = run.revisions[_top(checkout).name]
    if run.cli == "claude":  # trust in a folder does not reach the repositories in it
        trusted.trust(run.room, *(desk / _under_home(source) for source in sources))
    skills = given / "skills"
    run.revisions["skills"] = _skills(skills)
    (given / "plan-decision.md").write_text(_prompt("plan-decision.md", {}), encoding="utf-8")
    (given / "issue.md").write_text(_issue(run), encoding="utf-8")
    told = back = answered = ""
    if (run.folder / "before").is_dir():
        shutil.copytree(run.folder / "before", given / "before")
        told = AGAIN.format(before=given / "before")
        back = SENT_BACK.format(before=given / "before")
    if (run.folder / "answers.md").exists():
        shutil.copyfile(run.folder / "answers.md", given / "answers.md")
        answered = ANSWERED.format(answers=given / "answers.md")
        told = answered + told
    run.save()
    code, plans = desk / _under_home(_top(checkout)), desk / _under_home(ours.plans_dir)
    plans.mkdir(parents=True, exist_ok=True)
    words = {
        "repository": run.repository,
        "number": str(run.number),
        "skills": str(skills),
        "issue": str(given / "issue.md"),
        "code": str(code),
        "cwd": str(desk),
        "plans": str(plans),
        "prompts": str(given),
        "again": told,
        "before": str(given / "before"),
        "sent_back": back,
        "answered": answered,
        "card": str(desk / "card.json"),
        "date": date.today().isoformat(),
        "cli": run.cli,
        "medium": MODELS[run.cli][MEDIUM],
        "large": MODELS[run.cli][LARGE],
    }
    had = {each.name: _mark(said) for each in plans.iterdir() if (said := _texts(each))}
    kept = {"plans": str(plans), "card": words["card"], "had": had}
    interactive_result._note(run.folder / DESK, kept, "what its plans were")
    read = [given, *(desk / _under_home(source) for source in sources if source != beside)]
    return Desk(desk, read, plans, desk / "card.json", words)


def _under_home(folder: Path) -> Path:
    try:
        return folder.resolve().relative_to(Path.home().resolve())
    except ValueError:
        raise Refused(f"{folder} is outside the home folder, so a run cannot copy it") from None


def _git(*args: str, cwd: Path | None = None) -> str:
    said = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=600)
    if said.returncode:
        raise Failed(f"git {args[0]} failed: {said.stderr.strip()[-300:]}")
    return said.stdout.strip()


def _top(folder: Path) -> Path:
    while not folder.is_dir():
        folder = folder.parent
    return Path(_git("rev-parse", "--show-toplevel", cwd=folder))


def _copied(source: Path, copy: Path, whole: bool = False, revision: str = "") -> str:
    """A copy of what is published on the default branch, or of this commit, and of nothing else that
    the operator's own repository holds. It shares no file with that one and has no way back to it."""
    revision = revision or _git("ls-remote", "origin", "HEAD", cwd=source).split("\t")[0]
    triage_sources.obtain(source, source.name, revision)
    copy.parent.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", str(copy))
    _git("fetch", "-q", "--no-tags", str(source), revision, cwd=copy)
    if not whole:
        kinds = (f"!*.{kind}" for kind in PICTURES)
        _git("sparse-checkout", "set", "--no-cone", "/*", *kinds, cwd=copy)
    _git("checkout", "-q", "--detach", revision, cwd=copy)
    ours, theirs = source / config.CONFIG_PATH, copy / config.CONFIG_PATH
    if ours.is_file():  # a repository may keep its settings on this Mac alone
        theirs.parent.mkdir(exist_ok=True)
        shutil.copyfile(ours, theirs)
    return revision


def _skills(into: Path, names: tuple[str, ...] = SKILLS) -> str:
    """These skills as they are published now, whatever the operator's own copy holds."""
    installed = Path.home() / ".claude" / "skills" / names[0]
    if not installed.is_dir():
        raise Refused(f"the {names[0]} skill is not installed in ~/.claude/skills")
    source = _top(installed.resolve())
    _git("fetch", "-q", "origin", "HEAD", cwd=source)
    revision = _git("rev-parse", "FETCH_HEAD", cwd=source)
    root = installed.resolve().parent.relative_to(source)
    into.mkdir()
    for name in names:
        listed = _git("ls-tree", "-r", "--name-only", revision, f"{root}/{name}/", cwd=source)
        for path in listed.splitlines():
            target = into / Path(path).relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                _git("show", f"{revision}:{path}", cwd=source) + "\n", encoding="utf-8"
            )
        own = Path.home() / ".claude" / "skills" / name
        if not listed and own.is_dir():  # one the operator keeps elsewhere
            shutil.copytree(own, into / name)
    return revision


def _gh(*args: str) -> dict:
    said = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60)
    if said.returncode:
        raise Refused(f"GitHub did not answer: {said.stderr.strip()[-300:]}")
    return json.loads(said.stdout)


def _issue(run: Run) -> str:
    issue = json.loads((run.folder / "issue.json").read_bytes())
    lines = [f"# {issue['title']}", "", issue["url"], "", issue["body"] or "(no text)"]
    for comment in issue["comments"]:
        lines += ["", f"## Comment by {comment['author']['login']}", "", comment["body"]]
    if (found := run.folder / "triage.md").exists():
        lines += ["", "## What triage found", "", found.read_text(encoding="utf-8")]
    return "\n".join([*lines, ""])


def _prompt(name: str, words: dict[str, str]) -> str:
    return prompts.text(name, words)


def _line(text) -> str:
    """One plain line that the board takes, of whatever was said."""
    if not isinstance(text, str):
        return text
    line = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    return line if len(line) <= team_board.LINE_CHARS else line[: team_board.LINE_CHARS - 1] + "…"


def _text(file: Path) -> str:
    """A text the agents wrote: a file of its own, never a link to another of this Mac's, nor a pipe
    that would keep this waiting."""
    try:
        opened = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(opened, "rb") as stream:
            if not stat.S_ISREG(os.fstat(opened).st_mode):
                raise OSError("no plain file")
            return stream.read(plan_check.TEXT_BYTES + 1).decode()
    except (OSError, UnicodeDecodeError) as error:
        raise plan_check.Refused(f"{file.name}: it is missing or no plain text") from error


def _written(desk: Desk, given: dict) -> Path:
    """The folder of the plan the lead handed in."""
    name = given.get("name")
    if not isinstance(name, str) or not PLAN.fullmatch(name):
        raise plan_check.Refused("`name` must be the name of the plan's folder")
    folder = desk.plans / name
    if folder.resolve() != folder or not folder.is_dir():  # nor behind a link
        raise plan_check.Refused(f"{name} is no folder in {desk.plans}")
    return folder


def _asked(
    run: Run, board: team_board.Board, lead: "Leader", given: dict, unread: list[str]
) -> None:
    """Put the lead's question to the owner, wait for the answer and type it into the lead's session.
    `unread` holds what was sent back so far because a person could not follow it."""
    name = f"Q{len((team_board.read(run.id) or {}).get('questions', ())) + 1}"
    try:
        row = plan_card.put(run.folder, given, name)
    except plan_check.Refused as error:
        if len(unread) < plan_card.TRIES:
            unread.append(str(error))
            lead.back(f"Your question was not passed on: {error}. Hand it in again.")
            return
        row = {k: _line(v) for k, v in plan_card.as_it_is(given).items()}
    kept = board.tell({**row, "tell": "question", "id": name, "agent": "lead"})
    if not kept["kept"]:
        lead.back(f"Your question was not passed on: {kept['refused']}. Hand it in again.")
        return
    lead.keep("The owner is asked. End your turn: their answer comes here.")

    def meanwhile() -> None:  # the owner can talk to it about the question before they answer
        lead.look()
        lead.meanwhile()

    answer = _answered(run, board, name, row, meanwhile)
    run.enter("planning", "goes on with your answer")
    lead.ask(f"The owner answered your question: {answer} Go on from there.")


def _answered(
    run: Run,
    board: team_board.Board,
    name: str,
    asked: dict,
    meanwhile: Callable[[], object] = lambda: None,
) -> str:
    """Show the question in the run's terminal too, and wait for the answer given in Dispatcher."""
    run.waits = name
    run.enter("asking", "waits for your answer in Dispatcher")
    for each in ("question", "recommendation", "why"):
        _says(f"       {_line(str(asked.get(each, '')))}")
    while (answer := board.answer_to(name)) is None:
        meanwhile()
        time.sleep(WAIT_SECONDS)
    return answer


def _reviewer(run: Run, board: team_board.Board, desk: Desk) -> "Leader":
    """Another agent, in a terminal of its own, that reads the plan where nothing of it can be written."""
    from . import leader, seat

    own, into = run.room / "review", leader.folder(run.room / "in-review")
    own.mkdir(mode=0o700)
    file = run_place.create(
        f"{run.id}-review",
        "planning",
        run.repository,
        [own],
        [desk.cwd, run.room / "given"],
        team=False,
        hands_in=into,
    )
    place, does = (
        seat.Beside(run.room / SEAT, run.reviewer),
        ("reads the plan", "has read the plan"),
    )
    reviewer = leader.Leader(run, board, "reviewer", file, own, into, place, doing=does)
    words = {**desk.words, "plan": str(run.room / "given" / "plan")}
    again = ""
    if reviewer.resumed:
        name = "review-on" if run.goes_on else "review-again"
        again = _told(run, name, _prompt(f"plan-{name}.md", words))
    line = "Read the plan now, and hand in your concerns."
    reviewer.start(_prompt("plan-review.md", words), line, again)
    return reviewer


def _reviewed(
    board: team_board.Board, reviewer: "Leader", ids: frozenset[str]
) -> tuple[list[dict], dict[str, str]]:
    """Keep the concerns it hands in. Returns what it asks the owner about them, and how much each of
    them weighs."""
    for left in (True, False):
        what, given = reviewer.handed()
        raised = _rows(given, "concerns") if what == "concerns" else None
        refused = _concerns(board, raised)
        if not refused:
            break
        if not left:
            raise Failed("the plan is written, but its review could not be read")
        reviewer.back(f"{refused} {WHOLE}")
    assert raised is not None
    # The concerns are kept. A question that the owner could not follow is asked for once more, and
    # is then left out: neither the plan nor a concern is lost for it.
    asks, wrong = _raised(raised, ids)
    if wrong:
        reviewer.back(f"{wrong} {WHOLE}")
        with contextlib.suppress(Failed):
            more = _rows(reviewer.handed()[1], "concerns") or []
            if len(more) == len(raised):
                asks = {**asks, **_raised(more, ids)[0]}
    reviewer.settled("They are kept. Nothing else is asked of you now.")
    weighs = {f"C{at}": _weighs(each) for at, each in enumerate(raised[:8], 1)}
    return [asks[each] for each in sorted(asks)], weighs


def _rows(given: dict, name: str) -> list[dict] | None:
    """The list of objects that was handed in under this name."""
    rows = given.get(name)
    return rows if isinstance(rows, list) and all(isinstance(e, dict) for e in rows) else None


BLOCKER = "blocker"


def _weighs(raised: dict) -> str:
    """How much a concern weighs. One that does not say so clearly is looked at by the planner."""
    if raised.get("ask"):
        return "choice"
    severity = raised.get("severity")
    return severity if severity in ("choice", "note") else BLOCKER


WHOLE = "Hand in all of them again, with every concern in the same order."


def _raised(raised: list[dict], ids: frozenset[str]) -> tuple[dict[str, dict], str]:
    """What these concerns ask the owner, and what is wrong with the last one that cannot be asked."""
    asks, wrong = {}, ""
    for at, each in enumerate(raised[:8], 1):
        try:
            if question := each.get("ask"):
                asks[f"C{at}"] = plan_card.ask(question, f"C{at}", "reviewer", ids)
        except plan_check.Refused as error:
            wrong = f"What concern {at} asks cannot be shown: {error}."
    return asks, wrong


ASIDE = ("ask", "severity")  # what the board does not hold: they are kept beside it


def _concerns(board: team_board.Board, found: list[dict] | None) -> str:
    """Keep what the reviewer raised; what is wrong with it, or ""."""
    if found is None:
        return "Hand in `concerns`, with a list of objects under that name."
    for at, each in enumerate(found[:8], 1):
        fields = {name: _line(value) for name, value in each.items() if name not in ASIDE}
        if isinstance(about := fields.get("about"), str):
            fields["about"] = about[: team_board.NAME_CHARS].strip()
        kept = board.tell({**fields, "tell": "concern", "id": f"C{at}", "agent": "reviewer"})
        if not kept["kept"]:
            return f"Concern {at} was not kept: {kept['refused']}."
    return ""


SESSIONS = "sessions.json"  # each agent's conversation, by its client and its name
SESSION = re.compile(r"[0-9a-f-]{36}")
SILENT = "has not begun: its terminal may ask you something"


class Agent:
    """One agent this program starts itself: its client, its conversation, and what the board says of
    it. How its session goes on is leader.py's."""

    def __init__(  # noqa: PLR0913 - each is one thing the agent is
        self,
        run: Run,
        board: team_board.Board,
        name: str,
        file: Path,
        cwd: Path,
        alone: bool = False,  # it starts no agent, and the ones of this terminal are not its own
    ):
        self._run, self._board, self._name = run, board, name
        self._file, self._cwd, self._model = file, cwd, MODELS[run.cli][LARGE]
        self._alone, self._doing = alone, "starts"
        self._busy = -math.inf  # when an agent it started was last seen at work
        self._opened(self._earlier())
        self.resumed = self._begun  # whether it goes on with a conversation of an earlier run

    def _opened(self, session: str = "") -> None:
        """Go on with this conversation from its end, or begin one."""
        self._session, self._begun, self._read = session or str(uuid.uuid4()), False, 0
        self._kept: Path | None = None  # the session's file, once its client has made it
        if session:
            self._lines()  # what it says already is no answer to what comes now
            self._begun = self._kept is not None

    def _earlier(self) -> str:
        """The conversation this agent had where the run works now, or ""."""
        try:
            kept = json.loads((self._run.room / SESSIONS).read_bytes())[self._run.cli][self._name]
        except (OSError, ValueError, KeyError, TypeError):
            return ""
        return kept if isinstance(kept, str) and SESSION.fullmatch(kept) else ""

    def _remembered(self) -> None:
        file, kept = self._run.room / SESSIONS, {}
        with contextlib.suppress(OSError, ValueError):
            kept = json.loads(file.read_bytes())
        ours = {**kept.get(self._run.cli, {}), self._name: self._session}
        interactive_result._note(file, {**kept, self._run.cli: ours}, "its conversations")

    def _client(self, message: str) -> tuple[list[str], dict[str, str]]:
        """The program that opens its conversation, and what that finds around it."""
        from agent_runtime import pi_mcp, place

        env = {**os.environ, place.VARIABLE: str(self._file)}
        # However long the owner took to answer, the client goes on without a question of its own.
        env["CLAUDE_CODE_RESUME_THRESHOLD_MINUTES"] = "1000000"
        # Pi finds the runtime's tools in its own settings only.
        if self._run.cli == "pi" and (place.load(env) or {}).get("servers"):
            try:
                pi_mcp.ensure(env)
            except pi_mcp.PiMcpError as error:
                raise Failed(f"Pi cannot be given the runtime's tools: {error}") from error
        return place.within(self._program(message), self._run.cli, env), env

    def _program(self, message: str) -> list[str]:
        said = [message] if message else []
        if self._run.cli == "claude":
            session = ["--resume" if self._begun else "--session-id", self._session]
            options = ["--effort", EFFORT, "--model", self._model]
            return ["claude", *options, *session, *said]
        session = ["--session-dir", str(self._sessions()), "--session-id", self._session]
        return ["pi", "--thinking", EFFORT, "--model", self._model, *session, *said]

    def _sessions(self) -> Path:
        """Where the agent's client keeps its conversations."""
        if self._run.cli == "pi":
            return self._run.room / "sessions"
        own = os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"
        return Path(own) / "projects"

    def _lines(self) -> list[str]:
        """The whole lines its client added to the session since the last look."""
        if self._kept is None:
            named = "*" if self._run.cli == "pi" else "*/"
            self._kept = next(self._sessions().glob(f"{named}{self._session}.jsonl"), None)
            if self._kept is not None:  # at once: a run that is killed notes nothing at its end
                self._remembered()
        if self._kept is None:
            return []
        with open(self._kept, "rb") as stream:
            stream.seek(self._read)
            whole = stream.read().rpartition(b"\n")[0]
        self._read += len(whole) + 1 if whole else 0
        return whole.decode(errors="replace").split("\n") if whole else []

    def _tell(self, state: str) -> None:
        row = {"tell": "agent", "name": self._name, "state": state, "doing": self._doing}
        self._board.tell(row)

    def _helpers(self, over: threading.Event) -> None:
        """While its session is open, show each agent this one started, as hc lists it."""
        seen: set[str] = set()
        known: dict[tuple, str | None] = {}
        while not over.wait(HELPER_SECONDS):
            with contextlib.suppress(OSError, ValueError, KeyError, subprocess.SubprocessError):
                listed = {
                    each["name"]: each.get("status")
                    for each in _started(known, (self._run.reviewer,))
                }
                if "working" in listed.values():
                    self._busy = time.monotonic()
                seen |= set(listed)
                for name in seen:
                    busy = "working" if listed.get(name) == "working" else "waiting"
                    self._helper(name, busy if name in listed else "done")
        self._busy = -math.inf
        for name in seen:
            self._helper(name, "done")

    def _helper(self, name: str, state: str) -> None:
        self._board.tell(
            {"tell": "agent", "name": name, "state": state, "doing": f"for {self._name}"}
        )


def _started(known: dict[tuple, str | None], apart: tuple[str, ...] = ()) -> list[dict]:
    """Each live terminal that this one started, or that one of those did, but those named `apart`.
    `known` keeps who started which, for one that only shows them: hc gives an old address to a new
    terminal."""
    me = os.environ.get("HC_TERMINAL_ID")
    if not me:
        return []
    parents, live = {}, [each for each in _live() if each.get("name") not in apart]
    for each in live:
        key = (each["address"], each.get("name"))
        # One that closed meanwhile, or that hc is unclear about, hides none of the others.
        with contextlib.suppress(OSError, ValueError, AttributeError, subprocess.SubprocessError):
            if key not in known:
                known[key] = _parent(each["address"])
            parents[each["address"]] = known[key]
    ours, found = {me}, []
    while more := [e for e in live if e not in found and parents.get(e["address"]) in ours]:
        found += more
        ours |= {each["address"] for each in more}
    return [{**each, "name": each.get("name") or each["address"]} for each in found]


def _dismissed(apart: tuple[str, ...] = ()) -> None:
    """End every agent still open that this run started: nobody reads its report any more."""
    unclear = (OSError, ValueError, KeyError, subprocess.SubprocessError)
    with contextlib.suppress(*unclear):
        for each in _started({}, apart):
            with contextlib.suppress(*unclear):
                subprocess.run(["hc", "kill", each["address"]], capture_output=True, timeout=30)


def _code(child: subprocess.Popen, lend: Callable[[int], None]) -> int | None:
    """What a client ended with, or None while it is open. One that Ctrl+Z put aside goes on at once:
    there is no shell here that could bring it back."""
    if child.returncode is None:
        pid, status = os.waitpid(child.pid, os.WNOHANG | os.WUNTRACED)
        if pid and os.WIFSTOPPED(status):
            lend(child.pid)
        elif pid:
            child.returncode = os.waitstatus_to_exitcode(status)
    return child.returncode


def _end(child: subprocess.Popen) -> None:
    """End an agent's program and all it started; what does not listen is not asked twice."""
    for each in (signal.SIGTERM, signal.SIGKILL):  # the second also where only a child is left
        with contextlib.suppress(OSError):
            os.killpg(child.pid, each)
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(END_SECONDS)


# How a line begins that no person typed: the runtime's wake, and what a client tells its agent.
PROGRAMS = ("agent-runtime:", "<")
# The marks of what Claude keeps for itself: a hint, an agent of its own, a long conversation's summary.
ITS_OWN = ("isMeta", "isSidechain", "isCompactSummary")
# How an answer stops that goes on: with a tool, or where whoever sits there pressed Esc.
GOES_ON = ("tool_use", "toolUse", "pause_turn")
INTERRUPTED = "I was interrupted."


@dataclass
class Heard:
    """What one line of a session is: a prompt, an answer or a part of one, or neither."""

    prompt: str = ""
    answer: bool = False
    said: str = ""
    ended: bool = False
    broken: bool = False  # off by whoever sits there
    failed: str = ""
    doing: str = ""


def _words(content) -> str:
    """The text of a message, which is one or stands in its parts."""
    if isinstance(content, str):
        return content.strip()
    parts = content if isinstance(content, list) else ()
    texts = [each for each in parts if isinstance(each, dict) and each.get("type") == "text"]
    return "\n".join(str(each.get("text", "")) for each in texts).strip()


def _heard(line: str) -> Heard:
    """What one line of a session says, whichever of the two clients keeps it."""
    try:
        event = json.loads(line)
    except ValueError:
        return Heard()
    if not isinstance(event, dict):
        return Heard()
    if event.get("type") == "custom_message":
        return Heard(prompt=PROGRAMS[0])  # the runtime's wake, as Pi keeps it
    queued = event.get("attachment")
    if isinstance(queued, dict) and queued.get("type") == "queued_command":
        return Heard(prompt=_words(queued.get("prompt")))  # what was typed while Claude worked
    message = event.get("message")
    if not isinstance(message, dict):
        return Heard()
    text = _words(message.get("content"))
    if event.get("isMeta") and text.startswith("Stop hook feedback"):
        return Heard(prompt=PROGRAMS[0])  # it sends the agent back to work
    if any(map(event.get, ITS_OWN)):
        return Heard()
    if message.get("role") == "user":
        broken = text.startswith("[Request interrupted by user")
        return Heard(prompt=text, broken=broken, said=INTERRUPTED if broken else "")
    return _answer(event, message, text) if message.get("role") == "assistant" else Heard()


def _answer(event: dict, message: dict, text: str) -> Heard:
    """What one line of an agent's own says: its answer, a step towards it, or why there is none."""
    stop = message.get("stop_reason") or message.get("stopReason")
    if event.get("isApiErrorMessage") or stop == "error":
        why = _line(str(message.get("errorMessage") or text or "its model stopped"))
        return Heard(answer=True, failed=why, doing=why)
    if stop == "aborted":
        return Heard(answer=True, broken=True, said=INTERRUPTED)
    heard = Heard(answer=True, ended=bool(stop) and stop not in GOES_ON)
    content = message.get("content")
    parts = [each for each in content if isinstance(each, dict)] if content else []
    calls = [each for each in parts if each.get("type") in ("tool_use", "toolCall")]
    if text:
        heard.doing = _line(text.splitlines()[0])
        heard.said = text if heard.ended else ""
    elif calls:
        given = calls[0].get("input") or calls[0].get("arguments") or {}
        detail = next((str(v) for v in given.values() if isinstance(v, str)), "")
        heard.doing = _line(f"{calls[0].get('name', '')} {detail}")[:160]
    return heard
