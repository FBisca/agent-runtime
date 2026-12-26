"""Bring what the default branch got since into the pull request of a finished build.

Nothing here runs because that branch moved: only when the owner asks, before they merge. Where both
fit together, the merge is made without an agent. Where they do not, or GitHub's tests fail on it, one
agent solves it in a fresh copy, in the sandbox, and another one checks what it did before anything is
pushed. It is pushed without force, and only to that pull request's own branch: the merge into the
default branch stays the owner's.
"""

import contextlib
import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from agent_orchestrator import config
from agent_runtime import place

from . import building, leader, plan_card, planning, run_place, seat, team_board, trusted
from .places import Refused
from .planning import Failed, _git, _line

ROOM = "renew"  # its folder in the run's
AGENTS = ("merger", "checker")
TRIES = 2  # how often what was solved goes back to its agent: for its reviewer, and for tests
CHECK_SECONDS, BEGIN_SECONDS, TESTS_SECONDS = 20.0, 90.0, 3_600
MARKS = re.compile(r"^(?:<{7}|>{7}|\|{7})(?: |$)", re.MULTILINE)
JOB = re.compile(r"/actions/runs/\d+/job/(\d+)")
LOG_CHARS = 60_000
SEEN = "state,headRefName,headRefOid,baseRefName,isCrossRepository"


def renew(run: building.Build) -> None:
    said = _renewed(run)
    run.renews = False
    run.enter("ready", _line(said))


def dropped(run: building.Build) -> None:
    """Drop its copy and its places."""
    seat.Beside(run.folder / ROOM / "seat", run.reviewer).close()
    for each in AGENTS:
        run_place._removed(run_place.folder(_place(run, each)))
    run_place._removed(run.folder / ROOM)


def _place(run: building.Build, agent: str) -> str:
    return f"{run.id}-{agent}"  # short: a tool's socket in it has only so much room for its path


def _renewed(run: building.Build) -> str:
    run.enter("preparing", f"copies the pull request and what {run.main} has now")
    dropped(run)
    desk = _desk(run)
    if (before := _tests(run)) is None:
        raise Failed("GitHub does not say how its tests went until now; try again")
    names, red = desk.clashes(), set(_failing(before))
    with contextlib.ExitStack() as sessions:
        team = Team(run, desk, sessions)
        if names:
            team.solve(names)
        for left in reversed(range(TRIES + 1)):
            if desk.kept != desk.pushed:
                _open_pull(run, desk.pushed)  # its owner may have closed it while an agent worked
                desk.push()
            # Kept before the tests are over: whoever stops it here still has to know.
            run.renewed = {"at": desk.at, "read": team.read, "tests": "waited for"}
            run.clash = False
            run.enter("building", "waits for GitHub's tests")
            tests = _tested(run, desk.pushed, team.look)
            failed = _failing(tests)
            run.renewed["tests"] = list(failed) or ("passed" if tests else "none")
            run.save()
            # What failed before this began is not for these agents to mend.
            new = {name: link for name, link in failed.items() if name not in red}
            if not new:
                break
            if not left:
                raise Failed(f"GitHub's tests fail with {run.main}: {', '.join(new)}")
            team.mend(new)
    said = f"it is up to date with {run.main} and waits for you"
    return f"{said}; what fails on GitHub failed before" if failed else said


@dataclass
class Desk:
    """A copy of the repository, and a checkout of the pull request in it. Dispatcher commits what the
    index there holds, onto the commits it knows, and shows a reviewer that very commit."""

    code: Path
    tree: Path
    given: Path
    main: str
    branch: str
    at: float  # when it was copied
    came: str  # what the default branch had then
    first: str  # what the pull request had then
    pushed: str  # what GitHub has of it now
    kept: str  # what was made of it, and is not published before it was checked
    merging: bool = False
    loose: frozenset[str] = frozenset()  # files that Git did not know before an agent began

    def clashes(self) -> list[str]:
        """The files that both sides changed in ways that do not fit together. Where all fits, the
        merge is made."""
        if _git("merge-base", self.pushed, self.came, cwd=self.code) == self.came:
            return []
        said = subprocess.run(
            ["git", "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z"]
            + [self.pushed, self.came],
            cwd=self.code, capture_output=True, timeout=600,
        )  # fmt: skip
        if said.returncode not in (0, 1) or not said.stdout:
            why = said.stderr.decode(errors="replace").strip()[-200:]
            raise Failed(f"git could not compare it with {self.main}: {why}")
        tree, *names = os.fsdecode(said.stdout).split("\0")
        if said.returncode:
            return sorted({name for name in names if name})
        self._commit(tree, self.came)
        _git("checkout", "-q", "--force", "--detach", self.kept, cwd=self.tree)
        return []

    def begin(self) -> None:
        """Leave the merge in the files, for an agent to solve."""
        with contextlib.suppress(Failed):  # it says so where files clash
            _git("merge", "-q", "--no-ff", "--no-commit", self.came, cwd=self.tree)
        if not _git("diff", "--name-only", "--diff-filter=U", cwd=self.tree):
            raise Failed(f"git could not begin the merge of {self.main}")
        self.merging = True

    def marked(self, names: list[str]) -> list[str]:
        """Which of these files hold the marks of a conflict."""
        found = []
        for name in names:
            file = self.tree / name
            if file.is_symlink() or not file.is_file():
                continue
            if MARKS.search(file.read_bytes().decode(errors="replace")):
                found.append(name)
        return found

    def unknown(self) -> frozenset[str]:
        """The files that Git neither knows nor ignores."""
        said = _git("ls-files", "--others", "--exclude-standard", "-z", cwd=self.tree)
        return frozenset(each for each in said.split("\0") if each)

    def keep(self) -> bool:
        """Commit what is there now; False where nothing changed since the last time. The first of a
        merge always counts: what solves it may be just what one side had."""
        # Also a file that this checkout leaves out: a conflict brings it back.
        _git("add", "--update", "--sparse", cwd=self.tree)
        tree = _git("write-tree", cwd=self.tree)
        begun = self.merging and self.kept == self.pushed
        if not begun and tree == _git("rev-parse", f"{self.kept}^{{tree}}", cwd=self.code):
            return False
        self._commit(tree, self.came if self.merging else "")
        return True

    def _commit(self, tree: str, came: str) -> None:
        said = f"fix: fit it to what {self.main} has now"
        said = f"chore: merge {self.main} into {self.branch}" if came else said
        parents = ["-p", self.pushed, *(["-p", came] if came else [])]
        self.kept = _git("commit-tree", tree, *parents, "-m", said, cwd=self.code)

    def push(self) -> None:
        """Publish it on that branch, unless somebody else did something there meanwhile."""
        into = f"{self.kept}:refs/heads/{self.branch}"
        _git("push", "-q", "--no-verify", "origin", into, cwd=self.code)
        self.pushed, self.merging = self.kept, False

    def shown(self) -> Path:
        """What was solved or corrected since GitHub had it, as its reviewer reads it: of a merge only
        what differs from what Git made of it by itself."""
        file = self.given / "change.diff"
        what = ["show", "--remerge-diff"] if self.merging else ["diff", self.pushed]
        _git(*what, f"--output={file}", self.kept, cwd=self.code)
        return file


def _open_pull(run: building.Build, head: str = "") -> dict:
    """The build's pull request, where it is still what this may change."""
    seen = json.loads(building._said("pr", "view", run.pull, "--json", SEEN))
    branch = seen["headRefName"]
    if seen["state"] != "OPEN":
        raise Refused("its pull request is not open any more")
    if seen["isCrossRepository"] or branch in (*building.NEVER, run.main):
        raise Refused(f"its pull request comes from {branch}, which no run changes")
    if seen["baseRefName"] != run.main:
        raise Refused(f"its pull request goes into {seen['baseRefName']}, not into {run.main}")
    if head and seen["headRefOid"] != head:
        raise Refused("somebody else changed the pull request meanwhile")
    return seen


def _desk(run: building.Build) -> Desk:
    seen = _open_pull(run)
    branch, head = seen["headRefName"], seen["headRefOid"]
    source, at = _source(run), time.time()
    code = run.folder / ROOM / planning._under_home(source)
    tree = code.parent / f"{code.name}.worktrees" / "fit"
    given = run.folder / ROOM / "given"
    given.mkdir(parents=True, mode=0o700)
    building._joined(run, source, code, planning._copied(source, code, whole=True))
    if _git("rev-parse", f"origin/{branch}", cwd=code) != head:
        raise Failed("somebody changed the pull request just now; try again")
    # As a ticket's: which files a checkout holds can be chosen only in one beside the copy.
    _git("worktree", "add", "-q", "--detach", str(tree), head, cwd=code)
    came = _git("rev-parse", f"origin/{run.main}", cwd=code)
    return Desk(code, tree, given, run.main, branch, at, came, head, head, head)


def _source(run: building.Build) -> Path:
    return planning._top(Path((run.folder / "checkout").read_text(encoding="utf-8")))


# Who solves it ----------------------------------------------------------------------------------


class Team:
    """One agent that solves what does not fit, and one that checks it and can change nothing."""

    def __init__(self, run: building.Build, desk: Desk, sessions: contextlib.ExitStack):
        self._run, self._desk, self._sessions = run, desk, sessions
        self._board = team_board.Board(run.id)
        self._merger: leader.Leader | None = None
        self._reviewer: leader.Leader | None = None
        self._unread: list[str] = []
        self.read = False  # whether another agent passed what was solved

    def look(self) -> None:
        """Keep both going while something else is waited for."""
        for each in (self._merger, self._reviewer):
            if each:
                each.look()

    def solve(self, names: list[str]) -> None:
        if closed := [name for name in names if set(Path(name).parts) & set(place.SETTINGS)]:
            raise Refused(
                f"no agent may change {', '.join(closed)}, which conflicts; solve it yourself"
            )
        self._opened()
        self._desk.begin()
        marked = self._desk.marked(names)
        whole = "both sides changed it as a whole, or one removed it: choose, and say which"
        listed = [f"- `{name}`{'' if name in marked else f' ({whole})'}" for name in names]
        self._asked("These files conflict:\n\n" + "\n".join(listed) + "\n", names)

    def mend(self, failed: dict[str, str]) -> None:
        """GitHub's tests failed on what fits together as text."""
        self._opened()
        logs = []
        for at, (name, link) in enumerate(failed.items(), 1):
            log = self._desk.given / f"failed-{at}.log"
            log.write_text(_log(self._run, link), encoding="utf-8")
            logs.append(f"- {_line(name)}: read {log}")
        told = "These tests fail on GitHub since both are together, and did not before:"
        self._asked(f"{told}\n\n" + "\n".join(logs) + "\n", [])

    def _opened(self) -> None:
        """Its place, made ready for the tests before the merge begins."""
        if self._merger:
            return
        run, desk = self._run, self._desk
        if run.cli == "claude":
            trusted.trust(run.folder, desk.code)
        into, name = leader.folder(run.folder / ROOM / "in"), _place(run, "merger")
        work, read = [desk.code, desk.tree], [desk.given]
        file = run_place.create(
            name, "building", run.repository, work, read, team=False, hands_in=into
        )
        if (run.folder / "setup.sh").is_file():
            done = building.made_ready(run, file, desk.tree, str(desk.code))
            if done.returncode:
                raise Failed(f"its copy could not be set up: {done.stdout.strip()[-300:]}")
            _git("reset", "-q", "--hard", cwd=desk.tree)  # what the setup changed is no part of it
        does = ("solves the conflict", "has solved the conflict")
        desk.loose = desk.unknown()
        self._merger = leader.Leader(run, self._board, "merger", file, desk.tree, into, doing=does)
        self._sessions.callback(self._merger.close)

    def _asked(self, what: str, names: list[str]) -> None:
        """Have it solved, checked by the other one, and solved again where that one found something."""
        run, desk, merger = self._run, self._desk, self._merger
        assert merger
        told = desk.given / "task.md"
        told.write_text(f"# What does not fit\n\n{what}", encoding="utf-8")
        run.enter("building", f"an agent fits it to {run.main}")
        line = f"Read {told}, solve it, and hand in what you did."
        merger.start(planning._prompt("build-merge.md", self._words()), line, line)
        for left in reversed(range(TRIES + 1)):
            says = self._solved(names)
            merger.settled()
            if not (problems := self._checked(says)):
                self.read = True
                return
            if not left:
                raise Failed(f"the agent that checked it still finds: {problems[0]}")
            run.enter("building", f"an agent fits it to {run.main}")
            listed = " ".join(f"({at}) {each}" for at, each in enumerate(problems, 1))
            merger.ask(
                f"Another agent checked it and found: {listed} Settle that and hand in again."
            )

    def _solved(self, names: list[str]) -> str:
        """What it says it did, once it is whole and kept."""
        merger, left = self._merger, planning.ROUNDS
        assert merger
        while left:
            what, content = merger.handed()
            if what == "question":
                if (answer := self._owner(content)) is not None:
                    merger.ask(f"The owner answered: {answer} Go on, and hand in what you did.")
                continue
            says = _line(str(content.get("did") or "")).strip()
            wrong = "Hand in `what: solved`, with `did`: one plain sentence."
            if what == "solved" and says and not (wrong := self._unfinished(names)):
                return says
            merger.back(wrong)
            left -= 1
        raise Failed("the agent did not get it into one piece")

    def _unfinished(self, names: list[str]) -> str:
        """Why what is there now cannot be kept, or "" once it is."""
        desk = self._desk
        if marked := desk.marked(names):
            return f"These still hold the marks of a conflict: {', '.join(marked)}."
        if new := sorted(desk.unknown() - desk.loose):
            return (
                f"Git does not know these new files: {', '.join(new[:9])}. Add those that belong"
                " to it with `git add`, and remove the others."
            )
        try:
            kept = desk.keep()
        except Failed as error:
            return _line(f"Git could not take it: {error}")
        return "" if kept else "Nothing changed in the files. Solve it there, or ask the owner."

    def _owner(self, content: dict) -> str | None:
        """The owner's answer; None where the question went back because nobody could follow it."""
        assert self._merger
        try:
            return building.ask_owner(self._run, self._board, self._merger, content, self._unread)
        except plan_card.Refused as error:
            self._merger.back(f"Your question was not passed on: {error}. Hand it in again.")
            return None

    def _checked(self, says: str) -> list[str]:
        """What another agent finds wrong in it."""
        run, desk = self._run, self._desk
        run.enter("reviewing", "another agent checks it and cannot change it")
        line = f"The other agent says: {says} Read {desk.shown()} now, and hand in what you found."
        if self._reviewer:
            self._reviewer.ask(line)
        else:
            self._reviewer = self._opens(line)
        while True:
            what, content = self._reviewer.handed()
            found = content.get("problems")
            if what == "problems" and isinstance(found, list) and all(map(_said, found)):
                self._reviewer.settled()
                return [_line(each) for each in found]
            self._reviewer.back("Hand in `what: problems`, with `problems`: a list of sentences.")

    def _opens(self, line: str) -> leader.Leader:
        run, desk, room = self._run, self._desk, self._run.folder / ROOM
        own, into = room / "review", leader.folder(room / "in-review")
        own.mkdir(mode=0o700)
        name = _place(run, "checker")
        read = [desk.code, desk.tree, desk.given]
        file = run_place.create(
            name, "building", run.repository, [own], read, team=False, hands_in=into
        )
        beside, does = seat.Beside(room / "seat", run.reviewer), ("checks it", "has checked it")
        reviewer = leader.Leader(run, self._board, "reviewer", file, own, into, beside, doing=does)
        self._sessions.callback(reviewer.close)
        if self._merger:
            reviewer.meanwhile, self._merger.meanwhile = self._merger.look, reviewer.look
        reviewer.start(planning._prompt("build-merge-check.md", self._words()), line, line)
        return reviewer

    def _words(self) -> dict[str, str]:
        run, desk = self._run, self._desk
        return {
            "code": str(desk.tree),
            "main": desk.came,
            "branch": desk.first,
            "goal": _line(run.goal or run.title),
        }


def _said(found) -> bool:
    return isinstance(found, str) and bool(found.strip())


# GitHub's tests ----------------------------------------------------------------------------------


def _tested(run: building.Build, head: str, meanwhile: Callable[[], None]) -> list[dict]:
    """GitHub's tests of this commit, once all of them ended; none, where none began in time."""
    since, whole, ask = time.monotonic(), False, 0.0
    while (now := time.monotonic()) - since < TESTS_SECONDS:
        meanwhile()
        if now < ask:
            time.sleep(min(planning.LOOK_SECONDS, CHECK_SECONDS))
            continue
        ask, tests, seen = now + CHECK_SECONDS, None, None
        with contextlib.suppress(Failed, ValueError):  # it did not answer; the next look asks again
            seen = json.loads(building._said("pr", "view", run.pull, "--json", "state,headRefOid"))
        if seen and seen["state"] != "OPEN":
            raise Refused("you merged or closed it meanwhile")
        if seen and seen["headRefOid"] == head:
            tests = _tests(run)
        elif seen and now - since > BEGIN_SECONDS:
            raise Refused("somebody else changed the pull request meanwhile")
        # A quick one may be over before the others begin; and one may begin only after another ended.
        done = tests is not None and all(each["bucket"] != "pending" for each in tests)
        if done and whole and now - since > BEGIN_SECONDS:
            return tests or []
        whole = done
    raise Failed("GitHub's tests did not end within an hour")


def _tests(run: building.Build) -> list[dict] | None:
    """The newest run of each test of the pull request, without those that the repository's settings
    ignore; None where GitHub does not say."""
    asked = ["gh", "pr", "checks", run.pull, "--json", "name,bucket,link"]
    try:
        said = subprocess.run(asked, capture_output=True, text=True, timeout=120)
        rows = json.loads(said.stdout or "null")
    except (subprocess.TimeoutExpired, ValueError):
        return None
    if rows is None:  # it says so only in words where there is none
        return [] if "no checks reported" in said.stderr else None
    ignored = config.load(_source(run)).ci_ignore
    return [each for each in rows if each["name"] not in ignored]


def _failing(tests: list[dict]) -> dict[str, str]:
    """Which of them failed, each with its page."""
    return {each["name"]: each["link"] for each in tests if each["bucket"] in ("fail", "cancel")}


def _log(run: building.Build, link: str) -> str:
    if not (found := JOB.search(link)):
        return f"GitHub keeps no log of it. Its page: {link}\n"
    try:
        said = building._said(
            "run", "view", "--job", found[1], "-R", run.repository, "--log-failed"
        )
    except Failed as error:
        return f"Its log could not be read: {error}\n"
    return said[-LOG_CHARS:]
