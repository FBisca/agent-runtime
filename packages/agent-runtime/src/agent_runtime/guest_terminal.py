"""What crosses between a guest's client and the operator's terminal.

Neither side is trusted: the client prints what a model wrote, and every client of the terminal
server can type into the terminal. So each stream is read whole, sequence by sequence, and only
what is listed here is written on. Nothing else decides it: no setting of the client's, and no
argument of the caller's.

Out to the terminal goes text and what draws the client's screen. No control string goes, so the
client can report no status, reach no clipboard and leave no command behind, and nothing goes that
the terminal would answer.

In to the client goes message text: letters, marks after a letter or digit, spaces, Enter,
newline, erasing and Ctrl+C. The client takes its commands, shell lines and mentions from a mark,
and its shortcuts from keys, none of which arrive.
"""

import codecs
import os
import re
import select
import subprocess
import time
import unicodedata
from contextlib import suppress
from typing import NamedTuple, Protocol

from . import pilot_guest
from . import triage_containment as containment

# Typed and shown bytes held for a side that is slow to take them, before the other is left waiting.
HELD_BYTES = 65536
# The longest control sequence read; no drawing one is near it.
SEQUENCE_CHARS = 64
# Introducers of the strings that end at BEL or ST: OSC, DCS, APC, PM and SOS.
STRINGS = "]P_^X"
ABORTS = "\x18\x1a"  # CAN and SUB end any sequence


class _Sequences:
    """Splits a stream into single characters and whole escape sequences, however it is chunked.

    Control strings are consumed and never returned. `ends` are the characters that also end an
    unfinished string and count for themselves.
    """

    def __init__(self, ends=""):
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._ends = ends
        self._state, self._body = self._ground, ""

    def split(self, data):
        """(kind, text, final) of each whole part of `data` and of what it completes."""
        for char in self._decoder.decode(data):
            yield from self._state(char)

    def _ground(self, char):
        if char == "\x1b":
            self._state, self._body = self._escape, ""
        else:
            yield "char", char, ""

    def _again(self, char):
        """`char` does not belong to the sequence being read, which is dropped."""
        self._state = self._ground
        yield from self._ground(char)

    def _escape(self, char):
        if char == "[":
            self._state = self._control
        elif char == "O":
            self._state = self._single
        elif char in STRINGS:
            self._state = self._string
        elif " " <= char <= "/":
            self._state = self._intermediate
        elif "0" <= char <= "~":
            self._state = self._ground
            yield "escape", char, ""
        elif not self._ends or char in "\x1b\x03" + ABORTS:
            yield from self._again(char)
        else:
            self._state = self._ground  # a key held with Alt

    def _control(self, char):
        if " " <= char <= "?":
            self._body = (self._body + char)[: SEQUENCE_CHARS + 1]
        elif "@" <= char <= "~":
            self._state = self._ground
            if len(self._body) <= SEQUENCE_CHARS:
                yield "control", self._body, char
        else:
            yield from self._again(char)

    def _single(self, char):
        if " " <= char <= "~":
            self._state = self._ground
        else:
            yield from self._again(char)

    def _intermediate(self, char):
        if "0" <= char <= "~":
            self._state = self._ground
        elif not " " <= char <= "/":
            yield from self._again(char)

    def _string(self, char):
        if char in ("\x07", "\x9c") or char in ABORTS:
            self._state = self._ground
        elif char == "\x1b":
            self._state, self._body = self._escape, ""  # ST, or the start of the next sequence
        elif char in self._ends:
            yield from self._again(char)


class Typed:
    """What is typed at the terminal, as the client may receive it."""

    def __init__(self):
        self._sequences = _Sequences(ends="\r\x03")
        # Whether no letter or digit was typed since the client's input may last have been empty.
        self._leading, self._pasting = True, False

    def feed(self, data: bytes) -> bytes:
        kept = []
        for kind, text, final in self._sequences.split(data):
            if kind == "char":
                kept.append(self._key(text))
            elif kind == "control" and final == "~" and text in ("200", "201"):
                self._pasting = text == "200"
        return "".join(kept).encode()

    def _key(self, char):
        if self._pasting:  # pasted lines stay one message, sent when the person presses Enter
            char = {"\r": "\n", "\t": " "}.get(char, char)
        if char in "\r\x03\x7f\b":  # sent, cleared or erased: the input may be empty again
            self._leading = True
            if char == "\x03":
                self._pasting = False
            return char
        if char == "\n":
            return char
        if unicodedata.category(char) in ("Cc", "Cf", "Cs"):
            return ""
        # The client may read a full-width form as the plain mark.
        form = unicodedata.normalize("NFKC", char)
        if "@" in form:
            return ""
        if self._leading and not all(part.isalnum() or part.isspace() for part in form):
            return ""
        self._leading = self._leading and not char.isalnum()
        return char


# Controls that move the cursor or draw, with numbers alone.
DRAWING = "@ABCDEFGHIJKLMPSTXZ`abdefgmr"
NUMBERS = re.compile(r"[0-9]{0,4}([;:][0-9]{0,4})*")
# The private modes a client's screen needs, and whether a terminal starts with each set. None of
# them has the terminal send anything but what is typed or pasted.
MODES = {
    "1": False,  # cursor keys
    "7": True,  # wrapping
    "25": True,  # the cursor
    "47": False,  # the other screen, in its three forms, and the saved cursor
    "1047": False,
    "1048": False,
    "1049": False,
    "2004": False,  # pasting is marked
    "2026": False,  # a frame is drawn whole
}
# Text a terminal would lay out in another order than it was written.
REORDERING = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


class Shown:
    """What the client prints, as the terminal may receive it."""

    def __init__(self):
        self._sequences = _Sequences()
        # What undoes each thing the client left set.
        self._left = {}

    def feed(self, data: bytes) -> bytes:
        kept = []
        for kind, text, final in self._sequences.split(data):
            if kind == "char":
                if text in "\r\n\t\b" or not (
                    unicodedata.category(text) in ("Cc", "Cs") or text in REORDERING
                ):
                    kept.append(text)
            elif kind == "escape":
                kept.append(self._escape(text))
            else:
                kept.append(self._control(text, final))
        return "".join(kept).encode()

    def restore(self) -> bytes:
        """What puts the terminal back once the client is gone; nothing when it changed nothing."""
        if not self._left:
            return b""
        # CAN first, so that a sequence cut off at the screen cannot swallow what follows.
        return ("\x18" + "".join(self._left.values())).encode()

    def _set(self, name, undo):
        if undo:
            self._left[name] = undo
        else:
            self._left.pop(name, None)

    def _escape(self, final):
        """Save and restore the cursor, move a line and choose the keypad's keys."""
        if final not in "78MDE=>":
            return ""
        if final in "=>":
            self._set("keypad", "\x1b>" if final == "=" else "")
        return "\x1b" + final

    def _control(self, body, final):
        if body.startswith("?"):
            modes = [mode for mode in body[1:].split(";") if mode in MODES]
            if final not in ("h", "l") or not NUMBERS.fullmatch(body[1:]) or not modes:
                return ""
            for mode in modes:
                changed = (final == "h") != MODES[mode]
                self._set(
                    mode, "\x1b[?%s%s" % (mode, "h" if MODES[mode] else "l") if changed else ""
                )
            return "\x1b[?%s%s" % (";".join(modes), final)
        if final == "q" and re.fullmatch("[0-9]? ", body):
            self._set("cursor", "\x1b[0 q")
        elif final in "su" and not body:
            pass
        elif final not in DRAWING or not NUMBERS.fullmatch(body):
            return ""
        elif final == "m":
            self._set("colour", "\x1b[0m")
        elif final == "r":
            self._set("region", "\x1b[r" if body else "")
        return "\x1b[" + body + final


# The size hc gives a terminal that no viewer has open, before one comes and after it left.
UNWATCHED = (120, 200)


def window(screen):
    """(rows, columns) to draw for on this terminal now, or None when it has no size.

    While nobody watches, it is drawn as wide as a phone can show it afterwards.
    """
    try:
        columns, rows = os.get_terminal_size(screen)
    except OSError:
        return None
    if (rows, columns) == UNWATCHED:
        return rows, 80
    return (rows, columns) if rows and columns else None


# This also runs in the guest, from its own source: it refers to nothing else in this module.
def sized(data):
    """(what was typed, the last size named, what may yet become a size) of what the host sent.

    A size is `ESC [ 8 ; rows ; columns t` among the typed bytes. The host writes it: nothing that
    is typed keeps an ESC (Typed).
    """
    import re

    begun = re.search(rb"\x1b(\[(8(;[0-9]{0,5}(;[0-9]{0,5})?)?)?)?\Z", data)
    whole, partial = (data[: begun.start()], begun[0]) if begun else (data, b"")
    named = rb"\x1b\[8;([0-9]{1,5});([0-9]{1,5})t"
    sizes = re.findall(named, whole)
    size = tuple(int(number) for number in sizes[-1]) if sizes else None
    return re.sub(named, b"", whole), size, partial


class Keys(Protocol):
    """What decides which typed bytes reach the client."""

    def feed(self, data: bytes) -> bytes: ...


class Ends(NamedTuple):
    """The host's ends of a conversation's terminal."""

    keyboard: int = 0
    screen: int = 1
    keys: Keys | None = None  # when the host takes less than Typed() does


def converse(client, data, timeout, *, terminal, stopped):
    """Join `terminal`, an Ends, to the guest until its client ends or `stopped()` is true.

    Once stopped, a client that has not ended is left to the caller, which ends the guest and has
    to prove that it did: an attach that hangs is not waited for.

    `data` is the host's own and goes to the guest as it is; only what is typed and what the client
    prints is filtered. The guest is told each size of the window, as its client would go on drawing
    for the one it was started with. No read or write here waits on the other
    side, so a terminal that is silent, detached or full cannot delay a stop.
    """
    deadline, ending = time.monotonic() + timeout, None
    joined, screen = _Joined(client, data, terminal), terminal.screen
    blocking = os.get_blocking(screen)
    os.set_blocking(screen, False)
    try:
        while joined.showing or (joined.shown and not stopped()):
            now = time.monotonic()
            if now > deadline:
                raise subprocess.TimeoutExpired(client.args, timeout)
            if stopped() and ending is None:
                ending = now + containment.EXIT_SECONDS
                joined.end()
            elif ending and now > ending:
                break
            joined.pump(pilot_guest.POLL_SECONDS)
    finally:
        joined.restore()
        os.set_blocking(screen, blocking)
    # The attach can stay open with nothing left to show.
    while not stopped():
        with suppress(subprocess.TimeoutExpired):
            client.wait(pilot_guest.POLL_SECONDS)
            return
        if time.monotonic() > deadline:
            raise subprocess.TimeoutExpired(client.args, timeout)


class _Joined:
    """What is on its way between the operator's descriptors and the guest, in both directions."""

    def __init__(self, client, data, terminal):
        self.client, self.keyboard, self.screen = client, terminal.keyboard, terminal.screen
        self.typed, self.shown = bytearray(data), bytearray()
        self.typing, self.showing, self.ended = True, True, False
        self.keys, self.display, self.size = terminal.keys or Typed(), Shown(), None

    def end(self):
        """Take no more from the operator and show them no more, while the guest finishes."""
        self.ended = True
        self.typed.clear()
        self.client.stdin.close()

    def restore(self):
        undo = self.display.restore()
        if undo:
            with suppress(OSError):  # a terminal that takes nothing is not waited for
                if select.select([], [self.screen], [], pilot_guest.POLL_SECONDS)[1]:
                    os.write(self.screen, undo)

    def pump(self, wait):
        """Move what can be moved without waiting, after at most `wait` seconds for something."""
        size = window(self.screen)
        if size and size != self.size and self.typing and not self.ended:
            self.size = size
            self.typed += b"\x1b[8;%d;%dt" % size
        sources = []
        if self.typing and not self.ended and len(self.typed) < HELD_BYTES:
            sources.append(self.keyboard)
        if self.showing and (self.ended or len(self.shown) < HELD_BYTES):
            sources.append(self.client.stdout)
        sinks = [self.client.stdin] if self.typed else []
        sinks += [self.screen] if self.shown and not self.ended else []
        readable, writable, _ = select.select(sources, sinks, [], wait)
        self._take(readable)
        self._give(writable)

    def _take(self, readable):
        if self.keyboard in readable:
            data = os.read(self.keyboard, 4096)
            self.typing = bool(data)
            self.typed += self.keys.feed(data)
        if self.client.stdout in readable:
            data = os.read(self.client.stdout.fileno(), HELD_BYTES)
            self.showing = bool(data)
            if not self.ended:
                self.shown += self.display.feed(data)

    def _give(self, writable):
        # No more than a writable pipe takes without blocking.
        if self.client.stdin in writable and self.typed:
            try:
                sent = os.write(self.client.stdin.fileno(), self.typed[: select.PIPE_BUF])
                del self.typed[:sent]
            except BrokenPipeError:
                self.typed.clear()
        if self.screen in writable and self.shown:
            with suppress(BlockingIOError):
                del self.shown[: os.write(self.screen, self.shown[: select.PIPE_BUF])]
        if not self.typing and not self.typed and not self.client.stdin.closed:
            self.client.stdin.close()
