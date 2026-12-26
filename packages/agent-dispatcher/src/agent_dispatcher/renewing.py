"""Bring what the default branch got since into the pull request of a finished build.

Nothing here runs because that branch moved: only when the owner asks, before they merge. Where both
fit together, the merge is made without an agent. Where they do not, or GitHub's tests fail on it, one
agent solves it in a fresh copy, in the sandbox, and another one checks what it did before anything is
pushed. It is pushed without force, and only to that pull request's own branch: the merge into the
default branch stays the owner's.
"""

import contextlib
import json
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from . import building, leader, plan_card, planning, run_place, seat, team_board, trusted
from .places import Refused
from .planning import Failed, _git, _line

ROOM = "renew"  # its folder in the run's
AGENTS = ("merger", "checker")
TRIES = (
    2  # how often what was solved goes back to its agent: for its reviewer, and for GitHub's tests
)
CHECK_SECONDS, BEGIN_SECONDS, TESTS_SECONDS = 20.0, 90.0, 3_600
PASSED = ("SUCCESS", "NEUTRAL", "SKIPPED")
MARKS = re.compile(r"^(?:<{7}|>{7}|\|{7})(?: |$)", re.MULTILINE)
RUN = re.compile(r"/actions/runs/(\d+)")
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
    names = desk.clashes()
    with contextlib.ExitStack() as sessions:
        team = Team(run, desk, sessions)
        if names:
            team.solve(names)
        for left in reversed(range(TRIES + 1)):
            head = desk.push()
            # Kept before the tests are over: whoever stops it here still has to know.
            run.renewed = {"at": time.time(), "files": names, "read": team.read, "fails": None}
            run.clash = False
            run.enter("building", "waits for GitHub's tests")
            failed = _failed(run, head)
            run.renewed["fails"] = list(failed)
            if not failed:
                break
            if not left:
                raise Failed(f"GitHub's tests fail with {run.main}: {', '.join(failed)}")
            team.mend(failed)
    return f"it is up to date with {run.main} and waits for you"


@dataclass
class Desk:
    """A copy of the repository, on the pull request's branch. What is published is committed here from
    the files alone: whatever an agent did to Git in it counts for nothing."""

    code: Path
    given: Path
    main: str
    branch: str
    came: str  # what the default branch has now
    pushed: str  # what GitHub has of the pull request
    kept: str  # what was made of it, and is not published before it was checked
    merging: bool = False
    loose: frozenset[str] = frozenset()  # files that Git did not know before an agent began

    def clashes(self) -> list[str]:
        """The files that both sides changed in ways that do not fit together. Where all fits, the
        merge is made."""
        if _git("merge-base", self.pushed, self.came, cwd=self.code) == self.came:
            return []
        said = subprocess.run(
            ["git", "merge-tree", "--write-tree", "--name-only", "--no-messages"]
            + [self.pushed, self.came],
            cwd=self.code, capture_output=True, text=True, timeout=600,
        )  # fmt: skip
        if said.returncode not in (0, 1) or not said.stdout:
            raise Failed(f"git could not compare it with {self.main}: {said.stderr.strip()[-200:]}")
        tree, *names = said.stdout.splitlines()
        if said.returncode:
            return names
        self._commit(tree, self.came)
        _git("checkout", "-q", "--force", "-B", self.branch, self.kept, cwd=self.code)
        return []

    def begin(self) -> None:
        """Leave the merge in the files, for an agent to solve."""
        with contextlib.suppress(Failed):  # it says so where files clash
            _git("merge", "-q", "--no-ff", "--no-commit", self.came, cwd=self.code)
        if not _git("diff", "--name-only", "--diff-filter=U", cwd=self.code):
            raise Failed(f"git could not begin the merge of {self.main}")
        self.merging = True

    def marked(self, names: list[str]) -> list[str]:
        """Which of these files still hold the marks of a conflict."""
        found = []
        for name in names:
            file = self.code / name
            if file.is_symlink() or not file.is_file():
                continue
            if MARKS.search(file.read_bytes().decode(errors="replace")):
                found.append(name)
        return found

    def unknown(self) -> frozenset[str]:
        """The files that Git neither knows nor ignores."""
        said = _git("ls-files", "--others", "--exclude-standard", "-z", cwd=self.code)
        return frozenset(each for each in said.split("\0") if each)

    def keep(self) -> bool:
        """Commit what the files hold now; False where nothing changed since the last time."""
        _git("add", "--update", cwd=self.code)
        tree = _git("write-tree", cwd=self.code)
        if tree == _git("rev-parse", f"{self.kept}^{{tree}}", cwd=self.code):
            return False
        self._commit(tree, self.came if self.merging else "")
        return True

    def _commit(self, tree: str, came: str) -> None:
        said = f"fix: fit it to what {self.main} has now"
        said = f"chore: merge {self.main} into {self.branch}" if came else said
        parents = ["-p", self.pushed, *(["-p", came] if came else [])]
        self.kept = _git("commit-tree", tree, *parents, "-m", said, cwd=self.code)

    def push(self) -> str:
        """Publish it on that branch, unless somebody else did something there meanwhile."""
        if self.kept != self.pushed:
            into = f"{self.kept}:refs/heads/{self.branch}"
            _git("push", "-q", "--no-verify", "origin", into, cwd=self.code)
            self.pushed, self.merging = self.kept, False
        return self.pushed

    def shown(self) -> Path:
        """What was solved or corrected since GitHub had it, as its reviewer reads it: of a merge only
        what differs from what Git made of it by itself."""
        what = ["diff", self.pushed, self.kept]
        what = ["show", "--remerge-diff", self.kept] if self.merging else what
        file = self.given / "change.diff"
        file.write_text(_git(*what, cwd=self.code) + "\n", encoding="utf-8")
        return file


def _desk(run: building.Build) -> Desk:
    seen = json.loads(building._said("pr", "view", run.pull, "--json", SEEN))
    branch = seen["headRefName"]
    if seen["state"] != "OPEN":
        raise Failed("its pull request is not open any more")
    if seen["isCrossRepository"] or branch in (*building.NEVER, run.main):
        raise Refused(f"its pull request comes from {branch}, which no run changes")
    if seen["baseRefName"] != run.main:
        raise Refused(f"its pull request goes into {seen['baseRefName']}, not into {run.main}")
    source = planning._top(Path((run.folder / "checkout").read_text(encoding="utf-8")))
    code = run.folder / ROOM / planning._under_home(source)
    given = run.folder / ROOM / "given"
    given.mkdir(parents=True, mode=0o700)
    building._joined(run, source, code, planning._copied(source, code, whole=True))
    _git("checkout", "-q", "--force", "-B", branch, f"origin/{branch}", cwd=code)
    if (head := _git("rev-parse", "HEAD", cwd=code)) != seen["headRefOid"]:
        raise Failed("somebody changed the pull request just now; try again")
    came = _git("rev-parse", f"origin/{run.main}", cwd=code)
    return Desk(code, given, run.main, branch, came, head, head)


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

    def solve(self, names: list[str]) -> None:
        self._opened()
        self._desk.begin()
        listed = "\n".join(f"- {name}" for name in names)
        self._asked(f"These files conflict:\n\n{listed}\n", names)

    def mend(self, failed: dict[str, str]) -> None:
        """GitHub's tests failed on what fits together as text."""
        self._opened()
        logs = []
        for at, (name, link) in enumerate(failed.items(), 1):
            log = self._desk.given / f"failed-{at}.log"
            log.write_text(_log(self._run, link), encoding="utf-8")
            logs.append(f"- {_line(name)}: read {log}")
        self._asked("These tests fail on GitHub:\n\n" + "\n".join(logs) + "\n", [])

    def _opened(self) -> None:
        """Its place, made ready for the tests before the merge begins."""
        if self._merger:
            return
        run, desk = self._run, self._desk
        if run.cli == "claude":
            trusted.trust(run.folder, desk.code)
        into = leader.folder(run.folder / ROOM / "in")
        name = _place(run, "merger")
        read = [desk.given]
        file = run_place.create(
            name, "building", run.repository, [desk.code], read, team=False, hands_in=into
        )
        if (run.folder / "setup.sh").is_file():
            done = building.made_ready(run, file, desk.code)
            if done.returncode:
                raise Failed(f"its copy could not be set up: {done.stdout.strip()[-300:]}")
        does = ("solves the conflict", "has solved the conflict")
        desk.loose = desk.unknown()
        self._merger = leader.Leader(run, self._board, "merger", file, desk.code, into, doing=does)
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
        merger, desk = self._merger, self._desk
        assert merger
        while True:
            what, content = merger.handed()
            if what == "question":
                if (answer := self._owner(content)) is not None:
                    merger.ask(f"The owner answered: {answer} Go on, and hand in what you did.")
                continue
            says = _line(str(content.get("did") or "")).strip()
            if what != "solved" or not says:
                merger.back("Hand in `what: solved`, with `did`: one plain sentence.")
            elif marked := desk.marked(names):
                merger.back(f"These still hold the marks of a conflict: {', '.join(marked)}.")
            elif new := sorted(desk.unknown() - desk.loose):
                merger.back(
                    f"Git does not know these new files: {', '.join(new[:9])}. Add those that belong"
                    " to it with `git add`, and remove the others."
                )
            elif not desk.keep():
                merger.back("Nothing changed in the files. Solve it there, or ask the owner.")
            else:
                return says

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
        read = [desk.code, desk.given]
        file = run_place.create(
            name, "building", run.repository, [own], read, team=False, hands_in=into
        )
        place, does = seat.Beside(room / "seat", run.reviewer), ("checks it", "has checked it")
        reviewer = leader.Leader(run, self._board, "reviewer", file, own, into, place, doing=does)
        self._sessions.callback(reviewer.close)
        reviewer.start(planning._prompt("build-merge-check.md", self._words()), line, line)
        return reviewer

    def _words(self) -> dict[str, str]:
        run, desk = self._run, self._desk
        return {
            "code": str(desk.code),
            "main": f"origin/{desk.main}",
            "branch": f"origin/{desk.branch}",
            "goal": _line(run.goal or run.title),
        }


def _said(found) -> bool:
    return isinstance(found, str) and bool(found.strip())


# GitHub's tests ----------------------------------------------------------------------------------


def _failed(run: building.Build, head: str) -> dict[str, str]:
    """Wait until GitHub tested this commit; which tests failed, each with its page. A repository
    without tests has none that fail."""
    since, whole = time.monotonic(), False
    asked = ("pr", "view", run.pull, "--json", "state,headRefOid,statusCheckRollup")
    while (waited := time.monotonic() - since) < TESTS_SECONDS:
        try:
            seen = json.loads(building._said(*asked))
        except Failed:  # GitHub did not answer; the next look asks again
            seen = None
        if seen and seen["state"] != "OPEN":
            raise Refused("you merged or closed it meanwhile")
        if seen and seen["headRefOid"] == head:
            tests = [_test(each) for each in seen["statusCheckRollup"] or ()]
            done = all(how for _, how, _ in tests) and bool(tests or waited > BEGIN_SECONDS)
            if done and whole:  # twice: one test may begin only after another ended
                return {name: link for name, how, link in tests if how not in PASSED}
            whole = done
        elif seen and waited > BEGIN_SECONDS:
            raise Refused("somebody else changed the pull request meanwhile")
        time.sleep(CHECK_SECONDS)
    raise Failed("GitHub's tests did not end within an hour")


def _test(each: dict) -> tuple[str, str, str]:
    """A test's name, how it ended ("" while it runs), and its page."""
    if "context" in each:  # a status that another service reports
        how = each.get("state") or ""
        ended = "" if how in ("PENDING", "EXPECTED") else how
        return each["context"], ended, each.get("targetUrl") or ""
    ended = each.get("conclusion") or "" if each.get("status") == "COMPLETED" else ""
    return each.get("name") or "a test", ended, each.get("detailsUrl") or ""


def _log(run: building.Build, link: str) -> str:
    if not (found := RUN.search(link)):
        return f"GitHub keeps no log of it. Its page: {link}\n"
    try:
        said = building._said("run", "view", found[1], "-R", run.repository, "--log-failed")
    except Failed as error:
        return f"Its log could not be read: {error}\n"
    return said[-LOG_CHARS:]
