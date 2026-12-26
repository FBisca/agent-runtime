"""The leader of a run: one interactive session, open on the run's terminal from its start to its end.

Whoever looks there can read it and talk to it at any time. What the run needs of it is typed into that
session, which `hc` holds back while somebody has an unfinished line there, and it hands in its answer
through a tool (agent_runtime.hand_in). So nothing is closed to learn that it is done, and none of its
words have to be read for a result. A session that ends too early is opened once more, in the same
conversation.
"""

import contextlib
import math
import os
import subprocess
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

from . import planning, team_board, triage_terminal
from .planning import Failed

# How long it may be silent after an answer before it is reminded, and after a person spoke to it.
SILENT_SECONDS, TALK_SECONDS = 10.0, 60.0
UNHEARD_SECONDS = 30.0  # until a line that its session never took is typed again
READY_SECONDS = 5.0  # what a client needs before it takes a line, where it says nothing itself
AGAIN_SECONDS = 5.0  # between two tries to type, where its session waits at a prompt
REMINDS = 3
REMINDER = "You have not handed in what was asked: call the tool hand_in now."
UNASKED = "Nothing is asked of you now. Hand in only what the run asks for."


class Leader(planning.Agent):
    def __init__(  # noqa: PLR0913 - what an agent is, and where it hands in
        self,
        run: planning.Run,
        board: team_board.Board,
        name: str,
        file: Path,
        cwd: Path,
        into: Path,
    ):
        super().__init__(run, board, name, file, cwd, alone=True)
        self._into = into
        self._held: contextlib.ExitStack | None = None  # its open session, and how it is ended
        self._closed: Callable[[], int | None] = lambda: None
        self._line = ""  # what it was asked and has not answered
        self._said = ""  # what this program told it last: that line, or a reminder of it
        self._took = False  # whether its session has the line
        self._typing: subprocess.Popen | None = None
        self._due = math.inf  # when that is typed
        self._pending = ""  # what it handed in and was not told about yet
        self._ends = 0  # how often its session ended since something came of it
        self._answers = self._talks = False
        self._since = self._ready = time.monotonic()

    # Its session ---------------------------------------------------------------------------------

    def open(self, message: str = "") -> None:
        """Open its session. `message` begins its conversation, where it has none to go on with."""
        self._read_along()
        self._begun, self._said = self._kept is not None, message
        program, env = self._client(message)
        held = contextlib.ExitStack()
        lend = held.enter_context(triage_terminal.lent())
        child = subprocess.Popen(program, cwd=self._cwd, env=env, process_group=0)
        held.callback(planning._end, child)
        lend(child.pid)
        self._held, self._closed = held, partial(planning._code, child, lend)
        self._answers, self._since = bool(message), time.monotonic()
        self._ready, self._due = self._since + READY_SECONDS, math.inf
        self._now("working" if self._line else "waiting")

    def look(self) -> None:
        """Keep it going while the run does something else."""
        self._tend()
        for name, _what, _content in self._waiting():
            self._answer(name, UNASKED, kept=False)

    def close(self) -> None:
        """End its session: the run is over."""
        if self._held:
            self._shut()
            self._now("done", "closed with the run")

    def _shut(self) -> None:
        if self._typing:
            self._typing.kill()
            self._typing.wait()
            self._typing = None
        if self._held:
            held, self._held = self._held, None
            held.close()
        self._read_along()
        if self._kept is not None:
            self._remembered()

    def _tend(self) -> None:
        over = self._held is not None and self._closed() is not None
        self._read_along()
        if over:
            self._shut()
            self._ends += 1
            if self._ends == 1:
                self.open(self._line)
            elif self._line:
                raise Failed("the leader's session closed twice; Go on opens it again")
            else:  # whoever sits there closed it, and it opens again once it is needed
                self._now("waiting", "closed; opens again when it is needed")
        elif self._typing and (code := self._typing.poll()) is not None:
            self._typing = None
            if code:  # its session waits at a prompt of its own
                self._due = time.monotonic() + AGAIN_SECONDS
        elif self._held and not self._typing and time.monotonic() >= self._due:
            self._type()

    def _read_along(self) -> None:
        for heard in map(planning._heard, self._lines()):
            self._since = time.monotonic()
            self._ready = 0.0
            if heard.prompt:
                ours = heard.prompt.strip() == self._said.strip()
                self._took = self._took or (ours and self._said == self._line)
                self._talks = not (ours or heard.prompt.startswith(planning.PROGRAMS))
                self._answers = not heard.broken
            elif heard.ended or heard.broken or heard.failed:
                self._answers = False
            if heard.doing and heard.doing != self._doing and self._line:
                self._now("working", heard.doing)

    def _now(self, state: str, doing: str = "") -> None:
        self._doing = doing or ("decides" if state == "working" else "watches over the run")
        self._tell(state)

    # What it is asked, and what it hands in --------------------------------------------------------

    def ask(self, line: str) -> None:
        """Type one line into its session. Where it has none, or none that can be typed into, the line
        opens it."""
        self._line, self._ends, self._took = line, 0, False
        self._now("working")
        if self._held and planning._terminal(self._run):
            self._say(line)
        else:
            self._shut()
            self.open(line)

    def _say(self, words: str) -> None:
        self._said, self._due, self._since = words, self._ready, time.monotonic()
        self._tend()

    def _type(self) -> None:
        """hc waits while somebody has an unfinished line there, and refuses where a prompt is open."""
        self._due, self._since = math.inf, time.monotonic()
        self._typing = subprocess.Popen(
            ["hc", "send", planning._terminal(self._run), self._said],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip

    def handed(self) -> tuple[str, dict]:
        """What it hands in next: what it is, and its fields. `keep` or `back` then answers it."""
        reminded = 0
        while True:
            self._tend()
            for name, what, content in self._waiting():
                self._pending, self._ends = name, 0
                return what, content
            quiet = time.monotonic() - self._since
            waits = self._answers or self._typing or self._due < math.inf or not self._held
            patience = SILENT_SECONDS if self._took else UNHEARD_SECONDS
            if not waits and quiet > (TALK_SECONDS if self._talks else patience):
                if reminded == REMINDS:
                    raise Failed("the leader handed nothing in")
                reminded += 1
                self._say(REMINDER if self._took else self._line)
            time.sleep(planning.LOOK_SECONDS)

    def keep(self, says: str) -> None:
        """Tell it that what it handed in was kept."""
        if self._pending:
            self._answer(self._pending, says)
        self._pending = ""

    def settled(self, says: str = "It is kept. Nothing else is asked of you now.") -> None:
        self.keep(says)
        self._line = ""
        self._now("waiting")

    def back(self, says: str) -> None:
        """Have it correct what it handed in, or hand in another."""
        if self._pending:
            self._answer(self._pending, says, kept=False)
            self._pending = ""
        else:  # that one was answered already
            self.ask(says)

    def _waiting(self) -> list[tuple[str, str, dict]]:
        from agent_runtime import hand_in

        return hand_in.waiting(self._into)

    def _answer(self, name: str, says: str, kept: bool = True) -> None:
        from agent_runtime import hand_in

        self._since = time.monotonic()
        hand_in.answer(self._into, name, says, kept)


def folder(into: Path) -> Path:
    """An empty folder to hand in to: what an earlier session left there is of no use."""
    into.mkdir(exist_ok=True, mode=0o700)
    for each in into.iterdir():
        with contextlib.suppress(OSError):
            os.unlink(each)
    return into
