"""What both interactive guests share: the supervisor's hold and an investigation's two tools.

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

# Where an investigation's two tools send their requests. `.invalid` resolves nowhere: the relay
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
# They hold no rule of their own, so what may be read or handed in is decided on this host alone.
TOOLS = (
    {
        "name": "triage_read",
        "description": "Read the approved issue, related issues and approved source. `read` is one "
        "of: issue (repository, number), search_issues (words), search_source (repository, terms) "
        "and source (repository, path, first_line). Give only that read's fields. Cite evidence by "
        "its id.",
        "parameters": {
            "type": "object",
            "properties": {
                "read": {
                    "type": "string",
                    "enum": ["issue", "search_issues", "search_source", "source"],
                },
                "repository": _TEXT,
                "number": {"type": "integer"},
                "words": _WORDS,
                "terms": _WORDS,
                "path": _TEXT,
                "first_line": {"type": "integer"},
            },
            "required": ["read"],
        },
    },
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
    two tools, and each request of theirs is answered by what `reads(request)` returns, or not at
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
