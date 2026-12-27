"""What both interactive guests share: the supervisor's hold and an investigation's tools.

The tools are described once, here, so that Claude and Pi are offered the same ones. Whatever a
client asks through them leaves its guest for READS, a name this host answers itself and never
dials, over the connection the supervisor holds.
"""

import json
import socket
import threading
from contextlib import contextmanager, suppress

from . import guest_terminal
from . import triage_containment as containment

# Where an investigation's tools send their requests. `.invalid` resolves nowhere: the relay
# hands the connection to this process, which answers it from the approved scope.
READS = "reads.triage.invalid:443"
# The longest request read: above a proposal at its limit, escaped.
REQUEST_BYTES = 300_000
NOT_SERVED = "the host served nothing: the assignment ended or the request was bad"
_TEXT, _WORDS = {"type": "string"}, {"type": "array", "items": {"type": "string"}}
_LINES = ("problem", "case", "today", "after", "affects", "proof")
_OPTION = {"short": _TEXT, "says": _TEXT, "why": _TEXT}
_ASK = {
    "title": _TEXT,
    "example": _WORDS,
    "question": _TEXT,
    "options": {
        "type": "array",
        "items": {"type": "object", "properties": _OPTION, "required": list(_OPTION)},
    },
}
_CARD = {
    **dict.fromkeys(_LINES, _TEXT),
    "asks": {
        "type": "array",
        "items": {"type": "object", "properties": _ASK, "required": list(_ASK)},
    },
}
_PROPOSAL = {
    "outcome": _TEXT,
    "labels": _WORDS,
    "next_step": _TEXT,
    "citations": _WORDS,
    "missing_checks": _WORDS,
    "open_questions": _WORDS,
    "handoff": {"type": ["string", "null"]},
    "card": {"type": "object", "properties": _CARD, "required": list(_CARD)},
}


def _reading(name: str, description: str, **fields) -> dict:
    """A tool that reads. `first_line` alone may be left out."""
    required = [field for field in fields if field != "first_line"]
    parameters = {"type": "object", "properties": fields, "required": required}
    return {"name": name, "description": description, "parameters": parameters}


# They hold no rule of their own, so what may be read or handed in is decided on this host alone.
# Each kind of read is a tool of its own, so that the terminal says what the agent is doing.
TOOLS = (
    _reading(
        "read_issue",
        "Read one issue of an approved repository with its comments.",
        repository=_TEXT,
        number={"type": "integer"},
    ),
    _reading(
        "search_issues",
        "Find open and closed issues of every approved repository whose title or text holds any of "
        "these words or parts of words, in any case.",
        words=_WORDS,
    ),
    _reading(
        "read_file",
        "Read one file of an approved repository, whole unless it is very long: `lines` says how "
        "many it has, and first_line where to go on. Cite the id, or the same id with fewer lines.",
        repository=_TEXT,
        path=_TEXT,
        first_line={"type": "integer"},
    ),
    _reading(
        "search_code",
        "Find any of these terms, in any case and also inside words, in the lines and the paths of "
        "an approved repository's files. `evidence` shows matching lines, which you can cite; "
        "`files` names the files with more matches, to read. Terms are plain text, not patterns.",
        repository=_TEXT,
        terms=_WORDS,
    ),
    {
        "name": "triage_propose",
        "description": "Hand in the one proposal that completes this triage. If it is refused, fix "
        "what the refusal names and call again. Once it is accepted the session ends.",
        "parameters": {
            "type": "object",
            "properties": {
                **_PROPOSAL,
                "assessment": {
                    "type": "object",
                    "properties": {"type": _TEXT, "effort": _TEXT},
                    "required": ["type", "effort"],
                },
            },
            "required": list(_PROPOSAL),
        },
    },
)
TOOL_NAMES = tuple(str(tool["name"]) for tool in TOOLS)


class Control:
    """The supervisor's hold on one conversation. `stop` may be called from any thread.

    It cuts the provider connection at once, refuses any other, and ends the guest; the launch
    then returns only once the VM is proven gone. A stop is final, also before the launch.

    Setting `reads` before the launch makes the conversation an investigation: the client has its
    tools, and each request of theirs is answered by what `reads(request)` returns, or not at
    all when that is None.
    """

    def __init__(self):
        self.reason, self.reads = None, None
        self._lock, self._relay = threading.Lock(), None

    def stop(self, reason):
        with self._lock:
            self.reason = self.reason or reason
            relay = self._relay
        if relay:
            relay.cut()

    def refuse_stopped(self):
        if self.reason:
            raise containment.ContainmentError(
                "Triage attempt ended: stopped; %s. Nothing is sent or relaunched; a new assignment "
                "needs its own approval." % self.reason
            )

    @contextmanager
    def _carrying(self, connection):
        """The guest's one connection, held so that it can be cut."""
        with connection as relay:
            with self._lock:
                self._relay = relay
                stopped = self.reason
            if stopped:
                relay.cut()
            yield relay

    def converse(self, client, data, timeout, *, terminal):
        """Join `terminal` to the guest until its client ends or this stops it."""
        guest_terminal.converse(
            client,
            data,
            timeout,
            terminal=terminal,
            stopped=lambda: self.reason,
        )
        self.refuse_stopped()
        return b""


class Reads:
    """The host's end of an investigation's tools: one request and one answer to a connection.

    Requests are answered one at a time, and none once this is left: leaving waits for the one in
    hand, so nothing is served or kept after the launch returned.
    """

    def __init__(self, answer):
        self._answer, self._lock, self._closed = answer, threading.Lock(), False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        with self._lock:
            self._closed = True

    def connect(self):
        guest, host = socket.socketpair()
        threading.Thread(target=self._serve, args=(host,), daemon=True).start()
        return guest

    def _serve(self, connection):
        # A cut connection or a request that is no JSON gets no answer, which the tool reports.
        with connection, suppress(OSError, ValueError, RecursionError):
            with connection.makefile("rb") as received:
                line = received.readline(REQUEST_BYTES)
            if not line.endswith(b"\n"):
                return
            with self._lock:
                answered = None if self._closed else self._answer(json.loads(line))
            if answered is not None:
                connection.sendall(json.dumps(answered).encode() + b"\n")
