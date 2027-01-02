"""What the agents of one run tell the operator, and what the operator answers them.

One board per assignment: its agents and what each does, the decisions with their reasoning, the
reviewer's concerns, the pull requests, and the questions that wait for the operator. What an agent
tells is only data: it is kept when it is plain, whole and bounded, and it never changes what the
run may do. Only the program that holds the run writes its board, one thing at a time. Each answer
is a file of its own beside it, made once, so that no two answers write over one another.
"""

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

from . import controls, interactive_result, places, triage, triage_evidence
from .interactive_result import Unavailable

LINE_CHARS, NAME_CHARS = 600, 120
# How many of each kind a board holds: above any plan so far, and quick to draw.
ROWS = 80
# What stands before the words of an agent that answers for the operator.
AGENT = "From an agent of the operator's, not from the operator: "


def _name(value) -> bool:
    return triage.is_line(value, NAME_CHARS)


def _said(value) -> bool:
    return triage.is_line(value, LINE_CHARS)


def _plain(value: str) -> str:
    """The line as it is kept: a run of spaces could push words to a line that looks like the
    screen's own."""
    return re.sub(" {2,}", " ", value.strip())


def _number(value) -> bool:
    return type(value) is int and value > 0


def _one_of(*words):
    return lambda value: isinstance(value, str) and value in words


# What can be told: where it is listed, what tells one row from another, and each field.
KINDS = {
    "agent": (
        "agents",
        ("name",),
        {
            "name": _name,
            "state": _one_of("working", "waiting", "done", "failed"),
            "doing": _said,
        },
    ),
    "decision": (
        "decisions",
        ("id",),
        {
            "id": _name,
            "choice": _said,
            "rejected": _said,
            "why": _said,
            "source": _said,
            "yours": lambda value: isinstance(value, bool),
        },
    ),
    "concern": (
        "concerns",
        ("id",),
        {"id": _name, "agent": _name, "about": _name, "concern": _said, "suggestion": _said},
    ),
    "pull_request": (
        "pull_requests",
        ("repository", "number"),
        {
            "repository": _name,
            "number": _number,
            "title": _said,
            "into": _name,
            "state": _one_of("open", "merged", "closed"),
        },
    ),
    "question": (
        "questions",
        ("id",),
        {
            "id": _name,
            "agent": _name,
            "question": _said,
            "recommendation": _said,
            "why": _said,
        },
    ),
}


class Board:
    """The run's own end of its board, held by the one program that supervises it."""

    def __init__(self, assignment: str, clock=time.time):
        self._assignment, self._clock = assignment, clock
        self._one = threading.Lock()  # what is told is read, changed and written as one

    def tell(self, told) -> dict:
        """Keep one thing an agent tells: {"kept": True}, or why not, for the agent to correct."""
        with self._one:
            return self._kept(told)

    def forget(self, *tables: str) -> None:
        """Drop what a run that goes on says anew. A question stays: its answer is kept by its name."""
        with self._one:
            if board := _read(_path(self._assignment)):
                board |= {name: [] for name in tables}
                interactive_result._note(_path(self._assignment), board, "what an agent told")

    def _kept(self, told) -> dict:
        path = _path(self._assignment)
        kind = told.get("tell") if isinstance(told, dict) else None
        if not isinstance(kind, str) or kind not in KINDS:
            return _refused(f"tell one of {', '.join(KINDS)}")
        table, key, fields = KINDS[kind]
        row = {name: value for name, value in told.items() if name != "tell"}
        if set(row) != set(fields):
            return _refused(f"{kind} takes exactly {', '.join(fields)}")
        if wrong := [name for name, sound in fields.items() if not sound(row[name])]:
            return _refused(f"{kind}: {', '.join(wrong)} is not one plain line of its kind")
        for name, value in row.items():
            if isinstance(value, str):
                if triage_evidence.SENSITIVE_TEXT.search(value):
                    return _refused(f"{kind}: {name} may hold a secret; leave the value out")
                row[name] = _plain(value)
        board = _read(path)
        if board is None:
            if path.exists():
                return _refused("the run's board cannot be read on the host")
            board = {name: [] for name, _, _ in KINDS.values()}
        rows, now = board[table], self._clock()
        at = next((i for i, old in enumerate(rows) if all(old[k] == row[k] for k in key)), None)
        old = None if at is None else rows[at]
        if kind == "question" and old is not None:
            # The operator may be reading it, or have answered it: its words stay.
            same = all(old[name] == row[name] for name in fields)
            return {"kept": True} if same else _refused("that question was asked; use a new id")
        if at is None and len(rows) >= ROWS:
            return _refused(f"the board holds {ROWS} of these; say it in one it has")
        # How long an agent has been at it, whatever it says of it meanwhile.
        still = old is not None and old.get("state") == row.get("state")
        row["since"] = old["since"] if old is not None and still else now
        if at is None:
            rows.append(row)
        else:
            rows[at] = row
        interactive_result._note(path, board, "what an agent told")
        return {"kept": True}

    def answer_to(self, question: str) -> str | None:
        """What the operator answered, or None while the question waits."""
        return _answer(self._assignment, _plain(question))


def read(assignment: str) -> dict | None:
    """The run's board as its agents left it, or None where there is none to show."""
    board = _read(_path(assignment))
    if board is None:
        return None
    questions = [{**row, "answer": _answer(assignment, row["id"])} for row in board["questions"]]
    return {**board, "questions": questions}


def waiting(assignment: str) -> list[dict]:
    """The questions of this run that the operator has not answered, the oldest first."""
    board = read(assignment)
    return [row for row in board["questions"] if row["answer"] is None] if board else []


def answer(assignment: str, question: str, said: str) -> None:
    """Keep the operator's one answer to a question of this run, which its agent then reads."""
    _require_operator()
    _keep(assignment, question, said)


def door() -> Path:
    """The operator's file that lets an agent of theirs answer what a build asks. No agent of a run can
    write there: its sandbox opens nothing of the folder."""
    return places.path().with_name("agent-answers")


def answer_as_agent(assignment: str, question: str, said: str) -> None:
    """Keep what an agent of the operator's answers for them. It says so itself, in front of its
    words: whoever reads it knows, and where only the operator's own yes counts it is none."""
    if not door().is_file():
        raise Unavailable(
            "only the operator answers, on the run's page in Dispatcher; they let an agent of theirs"
            f" answer what a build asks with the file {door()}"
        )
    if os.environ.get("AGENT_RUNTIME_PLACE"):
        raise Unavailable("an agent of a run answers no question; its operator does, in Dispatcher")
    if not assignment.startswith("building-"):
        raise Unavailable(
            "an agent answers only what a build asks; a plan's questions wait for you"
        )
    interactive_result.require_answer(said)
    _keep(assignment, question, AGENT + said)


def _keep(assignment: str, question: str, said: str) -> None:
    interactive_result.require_answer(said)
    if question not in {row["id"] for row in waiting(assignment)}:
        raise Unavailable("no such question waits for you; it was answered or is of another run")
    record = json.dumps({"question": question, "answer": said}).encode()
    kept = "an answer to that question is kept already, so this one was not"
    interactive_result._publish(_answer_path(assignment, question), record, kept)


def _require_operator() -> None:
    try:
        controls.runtime_boundary().require_operator()
    except controls.runtime_boundary().ControlError as error:
        raise Unavailable(str(error)) from error


def _refused(why: str) -> dict:
    return {"kept": False, "refused": why}


def _path(assignment: str) -> Path:
    return interactive_result._path(assignment).with_suffix(".board.json")


def _loaded(path: Path):
    try:
        return triage.parsed(path.read_bytes())
    except OSError:
        return None


def _read(path: Path) -> dict | None:
    board = _loaded(path)
    if not isinstance(board, dict) or set(board) != {name for name, _, _ in KINDS.values()}:
        return None
    for table, _, fields in KINDS.values():
        rows = board[table]
        if not isinstance(rows, list) or not all(_is_row(row, fields) for row in rows):
            return None
    return board


def _is_row(row, fields: dict) -> bool:
    return (
        isinstance(row, dict)
        and set(row) == {*fields, "since"}
        and isinstance(row["since"], int | float)
        and all(sound(row[name]) for name, sound in fields.items())
    )


def _answer_path(assignment: str, question: str) -> Path:
    # An agent chose the question's id, so it names no file by itself.
    name = hashlib.sha256(question.encode()).hexdigest()[:16]
    return _path(assignment).with_suffix(f".answer-{name}.json")


def _answer(assignment: str, question: str) -> str | None:
    kept = _loaded(_answer_path(assignment, question))
    if not isinstance(kept, dict) or kept.get("question") != question:
        return None
    return kept["answer"] if isinstance(kept.get("answer"), str) else None
