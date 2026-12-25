"""The box the operator writes in: what each key does, and that no text is sent or lost by accident."""

import fcntl
import os
import pty
import select
import struct
import subprocess
import sys
import termios
import threading
import time

import pytest
from agent_dispatcher import writing
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

LONG = "long " * 600 + "end"
LEFT, UP, HOME, OPTION_LEFT = "\x1b[D", "\x1b[A", "\x1b[H", "\x1bb"


class Narrow(DummyOutput):
    def get_size(self):
        return Size(rows=24, columns=22)


@pytest.fixture
def box(monkeypatch):
    """Write with these keys; "|" is a pause, as between two keys a person presses."""
    monkeypatch.setattr(writing, "drafts", {})
    with create_pipe_input() as keyboard, create_app_session(input=keyboard, output=Narrow()):

        def write(keys, check=lambda said: None, draft="run-1"):
            parts = keys.split("|")

            def press():
                for part in parts:
                    keyboard.send_text(part)
                    time.sleep(0.4)

            def ready():
                threading.Thread(target=press, daemon=True).start()

            return writing.written(lambda room: "What must change?", draft, check, ready)

        yield write


@pytest.mark.spec("Answer to a held decision")
@pytest.mark.parametrize(
    ("keys", "said"),
    {
        "enter-sends": ("Keep it.|\r", "Keep it."),
        "typed-and-sent-at-once": ("Keep it.\r", "Keep it."),
        "backslash-enter": ("One.\\|\r|Two.|\r", "One.\nTwo."),
        "option-enter": ("One.|\x1b\r|Two.|\r", "One.\nTwo."),
        "shift-enter": ("One.|\x1b[27;2;13~|Two.|\x1b[13;2u|Three.|\r", "One.\nTwo.\nThree."),
        "a-paste-sends-nothing": ("\x1b[200~One.\r\rTwo\r\x1b[201~|!|\r", "One.\n\nTwo\n!"),
        "windows-lines": ("\x1b[200~One.\r\nTwo.\x1b[201~|\r", "One.\nTwo."),
        "an-unmarked-paste": ("One.\r\rTwo, pasted|\r", "One.\n\nTwo, pasted"),
        "an-unmarked-windows-paste": ("One.\r\nTwo.|\r", "One.\nTwo."),
        "in-the-middle": (f"Kep it.|{LEFT * 5}e|\r", "Keep it."),
        "a-word-back": (f"Keep it|{OPTION_LEFT}all of |\r", "Keep all of it"),
        "up-a-shown-row": (f"{'word ' * 6}end|{UP}{HOME}|A |\r", f"A {'word ' * 6}end"),
        "corrected": ("Não, à noitf\x7fe.|\r", "Não, à noite."),
        "spaces": ("\x1b[200~Keep 1\t2, 10\u00a0% of it.\x1b[201~|\r", "Keep 1 2, 10 % of it."),
        "no-control": ("\x1b[200~A\x07\u200bB\x1b[201~|\r", "AB"),
        "a-long-line": (f"\x1b[200~{LONG}\x1b[201~|\r", LONG),
        "nothing-to-send": ("|\r|Yes.|\r", "Yes."),
        "ctrl-c-clears": ("Half|\x03|Whole|\r", "Whole"),
        "ctrl-c-leaves": ("Half|\x03|\x03", ""),
        "escape-leaves": ("Half|\x1b", ""),
    }.values(),
)
def test_a_key_does_what_it_does_in_claude_code(box, keys, said):
    assert box(keys) == said


@pytest.mark.spec("Answer to a held decision")
def test_a_draft_that_was_left_comes_back_only_where_it_was_written(box):
    assert box("Half a thought|\x1b") == ""
    assert box("Other.|\r", draft="run-2") == "Other."
    assert box(" more.|\r") == "Half a thought more."


@pytest.mark.spec("Answer to a held decision")
def test_a_text_that_is_refused_stays_to_be_corrected(box):
    def check(said):
        if "secret" in said:
            raise ValueError("it may hold a secret")

    assert box("A secret|\r|\x17thing|\r", check) == "A thing"


@pytest.mark.spec("Answer to a held decision")
def test_an_unmarked_paste_that_arrives_in_two_parts_is_not_sent_half(box, monkeypatch):
    monkeypatch.setattr(writing, "PASTE_PAUSE", 0.6)  # longer than the pause between the parts
    assert box("One.\r|Two.|\r") == "One.\nTwo."


@pytest.mark.parametrize("width", [8, 20, 60])
def test_words_are_shown_whole_and_every_character_has_its_place(width):
    text = "Make the plan much smaller, at most 4 tickets.\n\n  日本語 a" + "x" * 70
    rows = writing.rows(text, width)
    assert "".join(row for _, row in rows) == text.replace("\n", "")
    assert all(text[at : at + len(row)] == row for at, row in rows)
    shown = [row.rstrip() for _, row in rows]
    assert all(writing.get_cwidth(row) <= width for row in shown)
    assert width == 8 or not any(row.endswith("smalle") for row in shown)


def test_a_long_text_is_wrapped_at_once():
    began = time.monotonic()
    writing.rows(LONG * 5, 40)
    assert time.monotonic() - began < 0.5


ON_A_TERMINAL = """
import termios
from agent_dispatcher import writing
def check(said):
    if "secret" in said: raise ValueError("The answer may hold a secret.")
before = termios.tcgetattr(0)
said = writing.written(lambda room: "What must change?", "run-1", check)
after = termios.tcgetattr(0)
for each in (before, after):
    each[3] |= termios.PENDIN  # macOS sets it itself, for keys it reads again
print("SAID" + ascii(said), after == before or (before, after), "END", flush=True)
"""


@pytest.mark.integration
@pytest.mark.spec("Answer to a held decision")
def test_it_is_drawn_on_a_real_terminal_which_is_given_back_as_it_was():
    def own_terminal():
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    def size(columns):
        fcntl.ioctl(keyboard, termios.TIOCSWINSZ, struct.pack("HHHH", 20, columns, 0, 0))

    def until(what):
        nonlocal shown
        deadline = time.monotonic() + 20
        while what not in shown:
            assert select.select([keyboard], [], [], max(0, deadline - time.monotonic()))[0], shown
            shown += os.read(keyboard, 4096)
        said, shown = shown, b""
        return said

    keyboard, own = pty.openpty()
    size(46)
    child = subprocess.Popen(
        [sys.executable, "-c", ON_A_TERMINAL],
        stdin=own,
        stdout=own,
        stderr=own,
        env={**os.environ, "TERM": "xterm-256color"},
        start_new_session=True,
        preexec_fn=own_terminal,
    )
    os.close(own)
    shown = b""
    try:
        first = until(b"keeps")
        assert b"What must change?" in first and b"\x1b[?2004h" in first
        assert b"\x1b[6n" not in first, "it does not ask where the cursor is"
        os.write(keyboard, b"\x1b[200~The secret\rword\x1b[201~")
        until(b"word")
        time.sleep(0.1)  # as a person does; at once it would be part of a paste
        os.write(keyboard, b"\r")
        until(b"hold a secret")
        size(30)
        until(b"What must change?")  # all of it is drawn again
        os.write(keyboard, b"\x03")  # clears, and ends no program
        until(b"keeps")
        os.write(keyboard, b"Keep it.")
        until(b"it.")
        time.sleep(0.1)
        os.write(keyboard, b"\r")
        assert b"SAID'Keep it.' True END" in until(b"END")
    finally:
        child.kill()
        child.wait()
        os.close(keyboard)
