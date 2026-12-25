"""Plan one issue with a team of agents, in their place on this Mac, up to the owner's approval.

This program holds the run, in a terminal of its own. A lead agent follows the published planning
skill and starts its own gatherer and decision agent through agent-runtime. What they write is
checked here; a plan that is not whole goes back to the lead with the reason. Another agent then
reads the finished plan from a place where it cannot change it, and its concerns go to the owner.
Nothing is approved, published or built.
"""

import contextlib
import fcntl
import json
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
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import ClassVar

from agent_orchestrator import config

from . import (
    controls,
    interactive_result,
    places,
    plan_check,
    prompts,
    run_place,
    team_board,
    triage,
    triage_sources,
    triage_terminal,
)
from .discovery import PreviewError
from .places import Refused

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
OVER = ("ready", "failed", "stopped", "set aside")
ROUTES = {"claude": "claude-code", "pi": "pi-openai"}
# How long a run may take to open its terminal.
OPEN_SECONDS = 60
# A plan is read from text: pictures and films would only be copied.
PICTURES = ("png", "jpg", "jpeg", "webp", "gif", "mp4", "mov", "pdf")
PLAN = re.compile(r"PLAN (\d{4}-\d\d-\d\d-[a-z0-9][a-z0-9-]*)\s*\Z")


class Failed(PreviewError):
    """The run ended without a plan; why, for the owner."""


@dataclass
class Run:
    """What this Mac keeps of one run, for the screen and for the step after it."""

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
    goal: str = ""
    tickets: int = 0
    revisions: dict = field(default_factory=dict)
    # Whether a prompt it began with was; a run kept without this was made before any was judged.
    unvalidated: bool = True

    @property
    def terminal(self) -> str:
        """The name of the terminal that holds it."""
        return triage_terminal.named(self.id, self.repository, self.number, self.cli)

    @property
    def folder(self) -> Path:
        return _runs(self.id.partition("-")[0]) / self.id

    def save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        interactive_result._note(self.folder / "run.json", vars(self), "the run")

    def enter(self, phase: str, note: str = "") -> None:
        self.phase, self.note = phase, note
        if phase in OVER:
            self.ended = time.time()
        self.save()
        with contextlib.suppress(OSError):  # its terminal may be gone
            print(f"{time.strftime('%H:%M')}  {phase}{f': {note}' if note else ''}", flush=True)

    def work(self) -> None:
        """Take the run to its end."""
        _plan(self)

    def close(self) -> None:
        """What is dropped once the run is over: its copies."""
        _cleared(self)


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


def listed(kind: str = "planning") -> list[dict]:
    """Every run the operator has not set aside, as the screen shows a run of the Dispatcher."""
    found = []
    for run in runs(kind):
        if run.phase == "set aside":
            continue
        live = run.phase not in OVER and (lives(run) or time.time() - run.began < OPEN_SECONDS)
        gone = run.phase not in OVER and not live
        board = team_board.read(run.id)
        for agent in board["agents"] if board and not live else ():
            agent["state"] = "failed" if agent["state"] == "failed" else "done"
        found.append(
            {
                "assignment_id": run.id,
                "repository": run.repository,
                "number": run.number,
                "title": run.title,
                "route": ROUTES[run.cli],
                "phase": "failed" if gone else run.phase,
                "note": "its terminal is gone" if gone else run.note,
                "live": live,
                "address": _terminal(run) if live else "",
                "began_at": run.began,
                "ended_at": run.ended,
                "plan": run.plan,
                "goal": run.goal,
                "tickets": run.tickets,
                "unvalidated": run.unvalidated,
                "board": board,
            }
        )
    return found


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
    if run.phase != "ready":
        raise Refused("this run has no whole plan")
    contract = (run.folder / "plan.yaml").read_text(encoding="utf-8")
    said = (run.folder / "brief.md").read_text(encoding="utf-8")
    return f"{said}\n\n## The contract\n\n```yaml\n{contract}```\n"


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
    """Take a run that is over off the screen; its files stay on this Mac."""
    run = load(name)
    if run.phase not in OVER and lives(run):
        raise Refused("this run still goes on; stop it first")
    run.phase, run.ended = "set aside", run.ended or time.time()
    run.save()
    return f"Set aside. Its files stay in {run.folder}."


def _name(run: Run) -> str:
    """The name its terminal was opened with, whatever a later Dispatcher would name it."""
    with contextlib.suppress(OSError):
        return (run.folder / "name").read_text(encoding="utf-8")
    return run.id[:32]  # opened before the name was kept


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
    (run.folder / "issue.json").write_text(json.dumps(issue), encoding="utf-8")
    if found:
        (run.folder / "triage.md").write_text(found, encoding="utf-8")
    (run.folder / "checkout").write_text(str(checkout.resolve()), encoding="utf-8")
    return opened(run)


def may_start(step: str, repository: str, cli: str) -> None:
    """Refuse a start that is not the operator's own, or that has nowhere to run."""
    runtime = controls.runtime_boundary()
    try:
        runtime.require_operator()
    except runtime.ControlError as error:
        raise Refused(str(error)) from error
    if cli not in MODELS or not shutil.which(cli):
        raise Refused(f"{cli} is not installed on this Mac")
    if places.place(step, repository).kind != "sandbox":
        raise Refused(f"{step} runs only in a sandbox")
    run_place.sandbox()


def _kept(run: Run) -> None:
    """Keep a run that starts, unless another of its kind goes on."""
    kind = run.folder.parent
    kind.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(kind / "start.lock", "w") as lock:  # so that two starts do not both pass
        fcntl.flock(lock, fcntl.LOCK_EX)
        _settled(kind.name)
        run.save()


def opened(run: Run) -> Run:
    """The run, held from now on by a terminal of its own."""
    command = [sys.executable, "-P", "-m", "agent_dispatcher.cli", run.COMMAND, "--run", run.id]
    said = subprocess.run(
        ["hc", "run", "--bg", "--json", "--no-parent", "--no-notify", "--name", run.terminal]
        + ["--cwd", str(run.folder), "--", *command],
        capture_output=True,
        text=True,
        timeout=30,
    )
    try:
        terminal = json.loads(said.stdout)["address"]
    except (ValueError, KeyError, TypeError) as error:
        run.enter("failed", "its terminal did not open")
        raise Failed((said.stderr or said.stdout).strip()[-300:]) from error
    (run.folder / "name").write_text(run.terminal, encoding="utf-8")
    (run.folder / "terminal").write_text(terminal, encoding="utf-8")
    return run


def _settled(kind: str = "planning") -> None:
    """Refuse while a run goes on; where one ended without it, note that and drop its copies."""
    for each in runs(kind):
        if each.phase not in OVER:
            if lives(each) or time.time() - each.began < OPEN_SECONDS:
                raise Refused(each.BUSY)
            each.enter("failed", "its terminal closed")
        if any((each.folder / name).exists() for name in COPIES):
            each.close()


ISSUE = "title,body,comments,url"
COPIES = ("desk", "given", "review")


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
    try:
        run.work()
    except PreviewError as error:
        run.enter("failed", _line(str(error)))
    except (KeyboardInterrupt, SystemExit):
        run.enter("stopped", "you stopped it")
    except Exception as error:
        run.enter("failed", _line(f"{type(error).__name__}: {error}"))
        raise
    finally:
        for each in (signal.SIGTERM, signal.SIGHUP):  # hc says both, and this must end
            signal.signal(each, signal.SIG_IGN)
        _dismissed()
        run.close()
    return 0 if run.phase == "ready" else 1


def _stopped(*_) -> None:
    """hc says hangup, then terminate: the second must not cut short what the first one ends."""
    for each in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(each, signal.SIG_IGN)
    sys.exit(1)


def _cleared(run: Run) -> None:
    """Drop the run's copies. What it wrote, its logs and the record of its places stay."""
    for each in (run.id, f"{run.id}-review"):
        run_place.close(each)
    for name in COPIES:
        run_place._removed(run.folder / name)


def _plan(run: Run) -> None:
    checkout = Path((run.folder / "checkout").read_text(encoding="utf-8"))
    board = team_board.Board(run.id)
    run.enter("preparing", "copies the repositories and the latest skills")
    desk = _desk(run, checkout)
    file = run_place.create(run.id, "planning", run.repository, [desk.cwd], desk.read)
    home = Path(json.loads(file.read_bytes())["environment"]["HOME"])
    for each in desk.cwd.iterdir():  # so that the settings that name a repository by `~` hold too
        (home / each.name).symlink_to(each)
    lead = Agent(run, board, "lead", file, desk.cwd)
    run.enter("planning")
    said, asked = lead.turn(_prompt("plan-lead.md", desk.words)), 0
    for left in reversed(range(ROUNDS)):
        while os.path.lexists(desk.question):
            asked += 1
            if asked > QUESTIONS:
                raise Failed(f"it asked more than {QUESTIONS} questions")
            said = lead.turn(_asked(run, board, desk.question))
        try:
            folder = _written(desk, said)
            texts = [_text(folder / name) for name in ("plan.yaml", "brief.md")]
            checked = plan_check.checked(checkout, run.revisions["code"], *texts)
            break
        except plan_check.Refused as error:
            if not left:
                raise Failed(f"the plan was still not whole: {error}") from error
            run.enter("planning", f"corrects the plan: {_line(str(error))}")
            said = lead.turn(
                f"The plan is not accepted yet. {error}\nCorrect it and end as before."
            )
    for decision in checked.decisions:
        told = board.tell({"tell": "decision", **{k: _line(v) for k, v in vars(decision).items()}})
        if not told["kept"]:
            raise Failed(f"{_line(decision.id)} cannot be shown: {told['refused']}")
    run.plan, run.goal, run.tickets = folder.name, _line(checked.goal), checked.tickets
    shown = run.folder / "given" / "plan"  # the lead can read it there, and not change it
    shown.mkdir()
    for name, text in zip(("plan.yaml", "brief.md"), texts, strict=True):
        for folder in (run.folder, shown):
            (folder / name).write_text(text, encoding="utf-8")
    run.enter("reviewing", "another agent reads the plan and cannot change it")
    _reviewed(run, board, desk)
    run.enter("ready", "waits for you")


@dataclass
class Desk:
    """Where the run's own copies are, which of them are only read, and what its instructions say."""

    cwd: Path
    read: list[Path]
    plans: Path
    question: Path
    words: dict[str, str]


def _desk(run: Run, checkout: Path) -> Desk:
    """The run's own copy of each repository, laid out as in the home folder, so that the settings
    that name one another by `~` or `../` hold in the copy too. The lead writes only in the plans
    repository and at the top; the code, the skills and its instructions it can only read."""
    desk, given = run.folder / "desk", run.folder / "given"
    for each in (desk, given):
        each.mkdir(mode=0o700)
    ours = config.load(checkout)
    beside = _top(ours.plans_dir)
    sources = {_top(checkout), beside, *map(_top, config.load(beside).repos.values())}
    for source in sources:
        run.revisions[source.name] = _copied(source, desk / _under_home(source))
    run.revisions["code"] = run.revisions[_top(checkout).name]
    skills = given / "skills"
    run.revisions["skills"] = _skills(skills)
    (given / "plan-decision.md").write_text(_prompt("plan-decision.md", {}), encoding="utf-8")
    (given / "issue.md").write_text(_issue(run), encoding="utf-8")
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
        "question": str(desk / "question.json"),
        "date": date.today().isoformat(),
        "cli": run.cli,
        "medium": MODELS[run.cli][MEDIUM],
        "large": MODELS[run.cli][LARGE],
    }
    read = [given, *(desk / _under_home(source) for source in sources if source != beside)]
    return Desk(desk, read, plans, desk / "question.json", words)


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


def _copied(source: Path, copy: Path, whole: bool = False) -> str:
    """A copy of what is published on the default branch, and of nothing else that the operator's
    own repository holds. It shares no file with that one and has no way back to it."""
    revision = _git("ls-remote", "origin", "HEAD", cwd=source).split("\t")[0]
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


def _written(desk: Desk, said: str) -> Path:
    """The folder the lead ended with."""
    found = PLAN.search(said)
    if not found:
        raise plan_check.Refused("your last line must be PLAN and the name of the plan's folder")
    folder = desk.plans / found[1]
    if folder.resolve() != folder or not folder.is_dir():  # nor behind a link
        raise plan_check.Refused(f"{found[1]} is no folder in {desk.plans}")
    return folder


def _asked(run: Run, board: team_board.Board, file: Path) -> str:
    """Put the lead's question to the owner and wait for the answer, which is the lead's next turn."""
    try:
        asked = triage.parsed(_text(file).encode())
    except (ValueError, plan_check.Refused):
        asked = None
    file.unlink()
    name = f"Q{len((team_board.read(run.id) or {}).get('questions', ())) + 1}"
    row = asked if isinstance(asked, dict) else {}
    told = {
        **{k: _line(v) for k, v in row.items()},
        "tell": "question",
        "id": name,
        "agent": "lead",
    }
    kept = board.tell(told)
    if not kept["kept"]:
        return f"Your question was not passed on: {kept['refused']}. Write it again."
    run.enter("asking", "waits for your answer")
    while (answer := board.answer_to(name)) is None:
        time.sleep(WAIT_SECONDS)
    run.enter("planning", "goes on with your answer")
    return f"The owner answered your question: {answer}\nGo on from there."


def _reviewed(run: Run, board: team_board.Board, desk: Desk) -> None:
    """Let another agent read the plan where nothing of it can be written, and keep its concerns."""
    own = run.folder / "review"
    own.mkdir(mode=0o700)
    read = [desk.cwd, run.folder / "given"]
    file = run_place.create(f"{run.id}-review", "planning", run.repository, [own], read, team=False)
    words = {**desk.words, "plan": str(run.folder / "given" / "plan")}
    reviewer = Agent(run, board, "reviewer", file, own)
    said = reviewer.turn(_prompt("plan-review.md", words))
    for left in reversed(range(2)):
        refused = _concerns(board, said)
        if not refused:
            return
        if left:
            said = reviewer.turn(f"{refused} End with the JSON array alone.")
    raise Failed("the plan is written, but its review could not be read")


def _concerns(board: team_board.Board, said: str) -> str:
    """Keep what the reviewer raised; what is wrong with its answer, or ""."""
    found = _last_list(said)
    if found is None:
        return "Your answer did not end with a JSON array of objects."
    for at, each in enumerate(found[:8], 1):
        fields = {name: _line(value) for name, value in each.items()}
        if isinstance(about := fields.get("about"), str):
            fields["about"] = about[: team_board.NAME_CHARS].strip()
        kept = board.tell({**fields, "tell": "concern", "id": f"C{at}", "agent": "reviewer"})
        if not kept["kept"]:
            return f"Concern {at} was not kept: {kept['refused']}."
    return ""


def _last_list(said: str) -> list[dict] | None:
    """The list that ends an answer, whatever is said, or in brackets, before it."""
    for at in (at for at, sign in enumerate(said) if sign == "["):
        with contextlib.suppress(ValueError):
            found, end = json.JSONDecoder().raw_decode(said, at)
            if not said[end:].strip("` \n") and all(isinstance(each, dict) for each in found):
                return found
    return None


class Agent:
    """One agent this program starts itself. A turn is one run of its program, which ends with its
    answer; the next turn goes on with the same conversation."""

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
        self._session, self._alone = "", alone
        self._doing = "starts"
        self._log = run.folder / f"{name}.jsonl"

    def turn(self, message: str) -> str:
        from agent_runtime import pi_mcp, place

        env = {**os.environ, place.VARIABLE: str(self._file)}
        if (
            self._run.cli == "pi" and not self._alone
        ):  # which finds the runtime's tools in its own settings only
            try:
                pi_mcp.ensure(env)
            except pi_mcp.PiMcpError as error:
                raise Failed(f"Pi cannot be given the runtime's tools: {error}") from error
        program = place.within(self._program(message), self._run.cli, env)
        said, failed = "", ""
        self._tell("working")
        with open(self._log, "a", encoding="utf-8") as log:
            child = subprocess.Popen(
                program,
                cwd=self._cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=log,
                text=True,
                errors="replace",
                start_new_session=True,
            )
            assert child.stdout is not None
            slow, over = threading.Event(), threading.Event()
            late = threading.Timer(TURN_SECONDS, lambda: (slow.set(), _end(child)))
            late.start()
            helpers = threading.Thread(target=self._helpers, args=[over], daemon=True)
            if not self._alone:
                helpers.start()
            try:
                for line in child.stdout:
                    log.write(line)
                    heard = _heard(line)
                    self._session = heard.session or self._session
                    said, failed = heard.said or said, heard.failed or failed
                    if heard.doing and heard.doing != self._doing:
                        self._doing = heard.doing
                        self._tell("working")
                code = child.wait()
            finally:
                late.cancel()
                _end(child)
                over.set()
                if not self._alone:
                    helpers.join()
                    _dismissed()
        if code or failed or not said or slow.is_set():
            self._tell("failed")
            why = f"it took longer than {TURN_SECONDS} seconds" if slow.is_set() else failed
            why = why or (f"it ended with code {code}" if code else "it gave no answer")
            raise Failed(f"the {self._name} agent stopped: {why} — its log is {self._log}")
        self._doing = _line(said.strip().splitlines()[-1])
        self._tell("done")
        return said

    def _program(self, message: str) -> list[str]:
        if self._run.cli == "claude":
            options = ["-p", "--verbose", "--output-format", "stream-json", "--effort", EFFORT]
            resume = ["--resume", self._session] if self._session else []
            return ["claude", *options, "--model", self._model, *resume, message]
        resume = ["--session", self._session] if self._session else []
        options = ["-p", "--mode", "json", "--thinking", EFFORT]
        return ["pi", *options, "--model", self._model, *resume, message]

    def _tell(self, state: str) -> None:
        row = {"tell": "agent", "name": self._name, "state": state, "doing": self._doing}
        self._board.tell(row)

    def _helpers(self, over: threading.Event) -> None:
        """While the turn goes on, show each agent this one started, as hc lists it."""
        seen: set[str] = set()
        known: dict[tuple, str | None] = {}
        while not over.wait(3):
            with contextlib.suppress(OSError, ValueError, KeyError, subprocess.SubprocessError):
                listed = {each["name"]: each.get("status") for each in _started(known)}
                seen |= set(listed)
                for name in seen:
                    busy = "working" if listed.get(name) == "working" else "waiting"
                    self._helper(name, busy if name in listed else "done")
        for name in seen:
            self._helper(name, "done")

    def _helper(self, name: str, state: str) -> None:
        self._board.tell(
            {"tell": "agent", "name": name, "state": state, "doing": f"for {self._name}"}
        )


def _started(known: dict[tuple, str | None]) -> list[dict]:
    """Each live terminal that this one started, or that one of those did. `known` keeps who
    started which, for one that only shows them: hc gives an old address to a new terminal."""
    me = os.environ.get("HC_TERMINAL_ID")
    if not me:
        return []
    said = subprocess.run(["hc", "ls", "--json"], capture_output=True, text=True, timeout=15)
    parents = {}
    live = [e for e in json.loads(said.stdout)["terminals"] if e.get("state") == "live"]
    for each in live:  # the list does not say whose child a terminal is
        key = (each["address"], each.get("name"))
        # One that closed meanwhile, or that hc is unclear about, hides none of the others.
        with contextlib.suppress(OSError, ValueError, AttributeError, subprocess.SubprocessError):
            if key not in known:
                asked = ["hc", "get", each["address"], "--json"]
                one = subprocess.run(asked, capture_output=True, text=True, timeout=15)
                known[key] = json.loads(one.stdout).get("parent")
            parents[each["address"]] = known[key]
    ours, found = {me}, []
    while more := [e for e in live if e not in found and parents.get(e["address"]) in ours]:
        found += more
        ours |= {each["address"] for each in more}
    return [{**each, "name": each.get("name") or each["address"]} for each in found]


def _dismissed() -> None:
    """End every agent still open that this run started: nobody reads its report any more."""
    unclear = (OSError, ValueError, KeyError, subprocess.SubprocessError)
    with contextlib.suppress(*unclear):
        for each in _started({}):
            with contextlib.suppress(*unclear):
                subprocess.run(["hc", "kill", each["address"]], capture_output=True, timeout=30)


def _end(child: subprocess.Popen) -> None:
    """End an agent's program and all it started; what does not listen is not asked twice."""
    for each in (signal.SIGTERM, signal.SIGKILL):  # the second also where only a child is left
        with contextlib.suppress(OSError):
            os.killpg(child.pid, each)
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(END_SECONDS)


@dataclass
class Heard:
    session: str = ""
    said: str = ""
    doing: str = ""
    failed: str = ""


def _heard(line: str) -> Heard:
    """What one line of an agent's program says, whichever of the two it is."""
    try:
        event = json.loads(line)
    except ValueError:
        return Heard()
    if not isinstance(event, dict):
        return Heard()
    kind = event.get("type")
    if kind == "session":
        return Heard(session=str(event.get("id", "")))
    if kind == "result":
        said = str(event.get("result") or "")
        return (
            Heard(failed=_line(said) or "it failed") if event.get("is_error") else Heard(said=said)
        )
    if kind not in ("assistant", "message_end", "system"):
        return Heard()
    message = event.get("message")
    heard = Heard(session=str(event.get("session_id") or ""))
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return heard
    if message.get("stopReason") in ("error", "aborted"):
        heard.failed = _line(str(message.get("errorMessage") or "its model stopped"))
    parts = [each for each in message.get("content") or () if isinstance(each, dict)]
    text = "\n".join(str(each.get("text", "")) for each in parts if each.get("type") == "text")
    calls = [each for each in parts if each.get("type") in ("tool_use", "toolCall")]
    if text.strip():
        heard.doing = _line(text.strip().splitlines()[0])
        heard.said = "" if calls else text
    elif calls:
        given = calls[0].get("input") or calls[0].get("arguments") or {}
        detail = next((str(v) for v in given.values() if isinstance(v, str)), "")
        heard.doing = _line(f"{calls[0].get('name', '')} {detail}")[:160]
    return heard
