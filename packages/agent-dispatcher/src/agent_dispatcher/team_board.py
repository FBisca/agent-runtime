"""What the agents of one run tell the operator, and what the operator answers them.

One board per assignment: its agents and what each does, the decisions with their reasoning, the
reviewer's concerns, the pull requests, and the questions that wait for the operator. What an agent
tells is only data: it is kept when it is plain, whole and bounded, and it never changes what the
run may do. Only the program that holds the run writes its board; the answers lie beside it, one
file each, so the two never write over one another.
"""

import json
import time
from pathlib import Path

from . import controls, interactive_result, triage, triage_evidence
from .interactive_result import Unavailable

LINE_CHARS, NAME_CHARS = 2_000, 200
# How many of each kind a board holds: above any plan so far, and still readable.
ROWS = 60


def _name(value) -> bool:
    return triage.is_line(value, NAME_CHARS)


def _said(value) -> bool:
    return triage.is_line(value, LINE_CHARS)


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

    def tell(self, told) -> dict:
        """Keep one thing an agent tells: {"kept": True}, or why not, for the agent to correct."""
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
        if triage_evidence.SENSITIVE_TEXT.search(json.dumps(row, ensure_ascii=False)):
            return _refused(f"{kind}: it may hold a secret; leave the value out")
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
        return _answers(self._assignment).get(question)


def read(assignment: str) -> dict | None:
    """The run's board as its agents left it, or None where there is none to show."""
    board = _read(_path(assignment))
    if board is None:
        return None
    said = _answers(assignment)
    questions = [{**row, "answer": said.get(row["id"])} for row in board["questions"]]
    return {**board, "questions": questions}


def waiting(assignment: str) -> list[dict]:
    """The questions of this run that the operator has not answered, the oldest first."""
    board = read(assignment)
    return [row for row in board["questions"] if row["answer"] is None] if board else []


def answer(assignment: str, question: str, said: str) -> None:
    """Keep the operator's one answer to a question of this run, which its agent then reads."""
    _require_operator()
    interactive_result.require_answer(said)
    if question not in {row["id"] for row in waiting(assignment)}:
        raise Unavailable("no such question waits for you; it was answered or is of another run")
    path = _path(assignment).with_suffix(".answers.json")
    given = {**_answers(assignment), question: said}
    interactive_result._note(path, given, "your answer ({}); the agent still waits")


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


def _answers(assignment: str) -> dict[str, str]:
    said = _loaded(_path(assignment).with_suffix(".answers.json"))
    if not isinstance(said, dict):
        return {}
    return {name: text for name, text in said.items() if isinstance(text, str)}
