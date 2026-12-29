"""The leader of a run: one interactive session, open on the run's terminal from its start to its end.
A plan's reviewer is one too, in a terminal of its own.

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
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import planning, seat, team_board
from .planning import Failed

# How long it may be silent after an answer before it is reminded, and after a person spoke to it.
SILENT_SECONDS, TALK_SECONDS = 10.0, 60.0
UNHEARD_SECONDS = 30.0  # until a line that its session never took is typed again
READY_SECONDS = 5.0  # what a client needs before it takes a line, where it says nothing itself
AGAIN_SECONDS = 5.0  # between two tries to type, where its session waits at a prompt
REMINDS = 3
# What it starts with. Its session then stays open for its owner.
BEGINS = (
    "The build starts now and nothing needs a decision yet. Read the brief, then say in at most three"
    " short sentences what is being built and in which steps. Hand nothing in this time."
)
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
        place: seat.Beside | None = None,  # a terminal of its own, not the run's
        alone: bool = True,
        doing: tuple[str, str] = ("decides", "watches over the run"),  # when asked, and when not
    ):
        super().__init__(run, board, name, file, cwd, alone)
        self._into = into
        self._seat = place or seat.Here(run)
        self._does, self._who = doing, "leader" if name == "lead" else name
        self.meanwhile: Callable[[], object] = lambda: None  # looks after another one of the run
        self._held = False  # whether its session is open there
        self._line = ""  # what it was asked and has not answered
        self._said = ""  # what is typed next: that line, or a reminder of it
        self._ours: set[str] = set()  # all this program told it, which no person typed
        self._task = ""  # what a conversation of its own begins with
        self._anew = ""  # what it is asked where the conversation it had cannot be opened again
        self._failed = ""  # why its model stopped, until it says more
        self._took = False  # whether its session has the line
        self.heard = False  # whether it had any of them: it then knows what this run told it
        self._typing: subprocess.Popen | None = None
        self._due = math.inf  # when that is typed
        self._pending = ""  # what it handed in and was not told about yet
        self._over = threading.Event()  # nobody looks after its helpers any more
        self._ends = 0  # how often its session ended since something came of it
        self._answers = self._talks = False
        self._since = self._ready = self._spoke = time.monotonic()

    # Its session ---------------------------------------------------------------------------------

    def begin(self, task: str, told: bool = False) -> None:
        """Open its session with its task, unless its conversation was told that already."""
        self._task = task
        self._read_along()
        self._open("" if told else BEGINS, told)

    def start(self, task: str, line: str, again: str = "") -> None:
        """Open its session with its task and the first line. A conversation that goes on knows the
        task, and is asked `again` instead."""
        self._task, self._anew = task, line
        self.ask(again if again and self.resumed else line)

    def _open(self, message: str = "", told: bool = True) -> None:
        self._read_along()
        self._begun = self._kept is not None
        if not (told and self._begun):  # a conversation that knows nothing of it yet
            message = f"{self._task}\n\n{message or BEGINS}"
        if message:
            self._ours.add(message)
        program, env = self._client(message)
        self._seat.open(program, self._cwd, env)
        self._held = True
        if not self._alone:
            self._over = threading.Event()
            threading.Thread(target=self._helpers, args=[self._over], daemon=True).start()
        self._answers, self._since = bool(message), time.monotonic()
        self._spoke, self._failed, self._took = self._since, "", False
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
            self._held = False
            self._over.set()
            self._seat.close()
        self._read_along()

    def _tend(self) -> None:
        over = self._held and self._seat.ended() is not None
        self._read_along()
        if over:
            self._shut()
            self._ends += 1
            if self._ends == 1:
                self._open(self._line)
            elif self._line and self._anew and self.resumed and not self._took:
                self.resumed, self._ends, self._line = False, 0, self._anew
                self._opened()  # a conversation that cannot be opened is lost: another begins
                self._open(self._line)
            elif self._line:
                raise Failed(f"the {self._who}'s session closed twice before it handed in")
            else:  # whoever sits there closed it, and it opens again once it is needed
                self._now("waiting", "closed; opens again when it is needed")
        elif self._typing and (code := self._typing.poll()) is not None:
            self._typing = None
            if code:  # its session waits at a prompt of its own
                self._due = time.monotonic() + AGAIN_SECONDS
        elif self._held and not self._typing and time.monotonic() >= self._due:
            self._type()
        if self._line and self._doing != planning.SILENT and not self._took:
            if time.monotonic() - self._spoke > planning.SILENT_SECONDS:
                self._now("waiting", planning.SILENT)

    def _read_along(self) -> None:
        for heard in map(planning._heard, self._lines()):
            self._since = self._spoke = time.monotonic()
            self._ready = 0.0
            if heard.prompt:
                # hc may set a line it types in a tag of its own.
                ours = any(each in heard.prompt for each in self._ours)
                self._took = self._took or bool(self._line and self._line in heard.prompt)
                self.heard = self.heard or self._took
                self._talks = not (ours or heard.prompt.startswith(planning.PROGRAMS))
                self._answers = not heard.broken
            elif heard.ended or heard.broken or heard.failed:
                self._answers = False
            if heard.prompt or heard.answer:
                self._failed = heard.failed
            self._talks = self._talks or heard.broken  # only somebody there interrupts it
            if heard.doing and heard.doing != self._doing and self._line:
                self._now("working", heard.doing)

    def _now(self, state: str, doing: str = "") -> None:
        self._doing = doing or self._does[state != "working"]
        self._tell(state)

    # What it is asked, and what it hands in --------------------------------------------------------

    def ask(self, line: str) -> None:
        """Type one line into its session. Where it has none, or none that can be typed into, the line
        opens it."""
        self._line, self._ends, self._took, self._failed = line, 0, False, ""
        self._spoke = time.monotonic()
        self._now("working")
        if self._held and self._seat.address:
            self._say(line)
        else:
            self._shut()
            self._open(line)

    def _say(self, words: str) -> None:
        self._said, self._due, self._since = words, self._ready, time.monotonic()
        self._ours.add(words)
        self._tend()

    def _type(self) -> None:
        """hc waits while somebody has an unfinished line there, and refuses where a prompt is open."""
        self._due, self._since = math.inf, time.monotonic()
        self._typing = subprocess.Popen(
            ["hc", "send", self._seat.address, self._said],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip

    def handed(self) -> tuple[str, dict]:
        """What it hands in next: what it is, and its fields. `keep` or `back` then answers it."""
        reminded = 0
        while True:
            self._tend()
            self.meanwhile()
            for name, what, content in self._waiting():
                self._pending, self._ends = name, 0
                # From here on, a new conversation would not know what is asked.
                self._anew = ""
                return what, content
            now = time.monotonic()
            if now - self._spoke > planning.TURN_SECONDS:
                raise Failed(f"the {self._who} has said nothing for too long; look at its session")
            waits = self._answers or self._typing or self._due < math.inf or not self._held
            # The runtime wakes it with the report of a helper of its own.
            waits = waits or now - self._busy < planning.WAKE_SECONDS
            if not waits and now - self._since > self._patience():
                if self._failed:
                    raise Failed(f"the {self._who} stopped: {self._failed}")
                if reminded == REMINDS:
                    did = "handed nothing in" if self._took else "never got what it was asked"
                    raise Failed(f"the {self._who} {did}")
                reminded += 1
                self._say(REMINDER if self._took else self._line)
            time.sleep(planning.LOOK_SECONDS)

    def _patience(self) -> float:
        """How long nothing may come from it before this program does something about it."""
        if self._failed:  # its client may try again by itself
            return planning.ERROR_SECONDS
        if self._talks:
            return TALK_SECONDS
        return SILENT_SECONDS if self._took else UNHEARD_SECONDS

    def keep(self, says: str) -> None:
        """Tell it that what it handed in was kept: nothing is asked of it until the next line."""
        if self._pending:
            self._answer(self._pending, says)
        self._pending = self._line = ""

    @property
    def owes(self) -> bool:
        """Whether it handed something in that was not answered yet."""
        return bool(self._pending)

    def tell(self, line: str) -> None:
        """Type a line that wants nothing handed in, where its session is open."""
        if self._held and self._seat.address:
            self._say(line)

    def settled(self, says: str = "It is kept. Nothing else is asked of you now.") -> None:
        self.keep(says)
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
