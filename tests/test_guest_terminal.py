"""What the operator's terminal lets into a guest's client, and what it shows of the client."""

import os
import select
import termios
import threading
import time
from types import SimpleNamespace

import pytest
from agent_runtime import guest_terminal

pytestmark = [pytest.mark.unit, pytest.mark.spec("Untrusted conversation input")]


def typed(data, size=None):
    """What reaches the client of `data`, read in pieces of `size` bytes."""
    keys = guest_terminal.Typed()
    size = size or len(data) or 1
    return b"".join(keys.feed(data[at : at + size]) for at in range(0, len(data), size))


def shown(data, size=None):
    screen = guest_terminal.Shown()
    size = size or len(data) or 1
    return b"".join(screen.feed(data[at : at + size]) for at in range(0, len(data), size))


@pytest.mark.parametrize(
    ("keys", "reaches"),
    [
        pytest.param(
            "also check src/export.py, the ação (v2)?\r",
            "also check src/export.py, the ação (v2)?\r",
            id="context",
        ),
        pytest.param(
            "stop\x03look at #12 instead\r", "stop\x03look at #12 instead\r", id="redirect"
        ),
        pytest.param("abd\x7fc\r", "abd\x7fc\r", id="corrected"),
        # What the client reads as a command starts with a mark, never with a letter or digit.
        pytest.param("/model opus\r", "model opus\r", id="slash-command"),
        pytest.param("!cat auth.json\r", "cat auth.json\r", id="shell"),
        pytest.param("  # remember\r& go\r?\r", "   remember\r go\r\r", id="other-prefixes"),
        pytest.param("ok\r/login\r", "ok\rlogin\r", id="after-enter"),
        pytest.param("go\x03/exit\r", "go\x03exit\r", id="after-interrupt"),
        pytest.param("ab\x7f\x7f/fast\r", "ab\x7f\x7ffast\r", id="after-erasing"),
        pytest.param("\n/model\r", "\nmodel\r", id="after-a-newline"),
        pytest.param("\uff0fmodel\r\uff01ls\r", "model\rls\r", id="full-width"),
        pytest.param("\u200b/model\r\u202e!ls\r", "model\rls\r", id="invisible"),
        # A mention reads a file into the prompt, wherever it stands.
        pytest.param(
            "@/tmp/claude/.credentials.json\rprint @x and \uff20y\r",
            "tmp/claude/.credentials.json\rprint x and y\r",
            id="mention",
        ),
        # Shift+Tab, Alt+P, Alt+O, Alt+Enter, Tab, Ctrl+L, Ctrl+R, Ctrl+V, Ctrl+B and the bell.
        pytest.param("a\x1b[Z\x1bp\x1bo\x1b\r\t\x0c\x12\x16\x02\x07b", "ab", id="native-shortcuts"),
        pytest.param("a\x1b[D\x1b[A\x1bOPb\x1b[47u\x1b[<0;1;1Mc", "abc", id="keys-and-mouse"),
        pytest.param(
            "a\x1b]52;c;aGk=\x07b\x1bPq\x1b\\c\u009b31md\x00", "abc31md", id="control-strings"
        ),
        pytest.param(
            "\x1b[200~first\r\tsecond\x1b[201~\r", "first\n second\r", id="paste-stays-one-message"
        ),
        pytest.param("\x1b[200~\r!ls\x1b[201~\r", "\nls\r", id="pasted-command"),
        pytest.param("a\x1b]never ended\rb", "a\rb", id="unfinished-string-ends-at-enter"),
    ],
)
@pytest.mark.parametrize("size", [None, 1], ids=["whole", "byte-by-byte"])
def test_typed_input_reaches_the_client_only_as_message_text(keys, reaches, size):
    assert typed(keys.encode(), size).decode() == reaches


@pytest.mark.parametrize(
    "safe",
    [
        pytest.param("plain ação ✓ ❯ 👩\u200d💻\r\n\ttab\bx", id="text"),
        pytest.param("\x1b[1;38;5;208mred\x1b[0m\x1b[m", id="colour"),
        pytest.param("\x1b[2J\x1b[10;5H\x1b[3A\x1b[K\x1b[2X\x1b[4P\x1b[1;40r\x1b[2S", id="drawing"),
        pytest.param("\x1b[s\x1b[u\x1b7\x1b8\x1bM\x1b=\x1b>\x1b[2 q", id="cursor"),
        pytest.param("\x1b[?25l\x1b[?2004h\x1b[?1049h\x1b[?2026h\x1b[?25h", id="modes"),
    ],
)
@pytest.mark.parametrize("size", [None, 1], ids=["whole", "byte-by-byte"])
def test_what_draws_the_clients_screen_is_shown_as_printed(safe, size):
    assert shown(safe.encode(), size).decode() == safe


@pytest.mark.parametrize(
    ("printed", "safe"),
    [
        pytest.param("\x1b]7501;state=blocked:app=agent-dispatcher\x1b\\", "", id="status"),
        pytest.param("\x1b]52;c;aGk=\x07", "", id="clipboard"),
        pytest.param("\x1b]7577;resume=rm -rf /\x07", "", id="resume-command"),
        pytest.param("\x1b]9;done\x07\x1b]0;title\x07\x1b]133;A\x07", "", id="notices"),
        pytest.param("\x1b]8;;http://evil.invalid\x1b\\link\x1b]8;;\x1b\\", "link", id="hyperlink"),
        pytest.param("\x1bPtmux;\x1b\x1b]52;c;eA==\x07\x1b\\", "", id="passthrough"),
        pytest.param("\x1b_G\x1b\\\x1b^x\x1b\\\x1bXx\x1b\\", "", id="other-strings"),
        # Anything the terminal would answer, or that resizes or prints.
        pytest.param(
            "\x1b[6n\x1b[c\x1b[>q\x1b[?u\x1b[?1;2$p\x1b[21t\x1b[8;9;9t\x1b[5i", "", id="queries"
        ),
        pytest.param("\x1b[>4;2m\x1b[=5u\x1b[>1u", "", id="keyboard-protocol"),
        pytest.param("\x1b[?1000h\x1b[?1004h\x1b[?1003;2004h", "\x1b[?2004h", id="mouse-and-focus"),
        pytest.param("\x1bc\x1b#8\x1b(0\x1b[!p\x1b[4h", "", id="resets"),
        pytest.param("\x1b[999999999b\x1b[" + "1;" * 80 + "m", "", id="oversized"),
        pytest.param("\u009d52;c;eA==\u009c", "52;c;eA==", id="eight-bit"),
        pytest.param("a\u202eb\u2066c\x0e\x0f\x07\x00\x7f", "abc", id="invisible"),
        pytest.param("\x1b[3\x1b]52;c;x\x07m", "m", id="interrupted-sequence"),
        pytest.param("\x1b]52;c;never ended", "", id="unfinished"),
    ],
)
@pytest.mark.parametrize("size", [None, 1], ids=["whole", "byte-by-byte"])
def test_what_could_command_the_terminal_is_not_shown(printed, safe, size):
    assert shown(printed.encode(), size).decode() == safe


def test_a_raw_eight_bit_introducer_is_not_shown_as_one():
    assert shown(b"a\x9d52;c;eA==\x07b").decode() == "a\ufffd52;c;eA==b"


def test_the_screen_is_put_back_as_the_client_found_it():
    screen = guest_terminal.Shown()
    screen.feed(b"plain")
    assert screen.restore() == b""

    screen.feed(b"\x1b[?1049h\x1b[?25l\x1b[?2004h\x1b[31m\x1b[1;9r\x1b=\x1b[2 q\x1b[?2004l")

    restored = screen.restore()
    # CAN first, so that a sequence cut off at the screen cannot swallow what follows.
    assert restored.startswith(b"\x18")
    for undone in (b"\x1b[?1049l", b"\x1b[?25h", b"\x1b[0m", b"\x1b[r", b"\x1b>", b"\x1b[0 q"):
        assert undone in restored, undone
    assert b"2004" not in restored


@pytest.mark.spec("Operate one investigation in Herdr")
def test_the_guest_is_told_each_size_of_the_window_it_is_shown_in(monkeypatch):
    """The client was started for a terminal of 120 lines, before a viewer opened it."""
    monkeypatch.setattr(guest_terminal.pilot_guest, "POLL_SECONDS", 0.01)
    viewer, screen = os.openpty()
    keyboard, typing = os.pipe()
    received, stdin = os.pipe()
    stdout, printing = os.pipe()
    heard = bytearray()

    def until(expected):
        while expected not in heard:
            assert select.select([received], [], [], 5)[0], bytes(heard)
            heard.extend(os.read(received, 99))

    termios.tcsetwinsize(viewer, (120, 200))
    with os.fdopen(stdin, "wb", 0) as sending, os.fdopen(stdout, "rb", 0) as shown:
        client = SimpleNamespace(stdin=sending, stdout=shown, args=[], wait=lambda _: 0)
        joined = threading.Thread(
            target=guest_terminal.converse,
            args=(client, b"task\0", 20),
            kwargs={
                "terminal": guest_terminal.Ends(keyboard, screen),
                "stopped": lambda: False,
            },
        )
        joined.start()
        try:
            until(b"\x1b[8;120;80t")  # no viewer yet
            termios.tcsetwinsize(viewer, (38, 160))
            until(b"\x1b[8;38;160t")
            termios.tcsetwinsize(viewer, (50, 90))
            until(b"\x1b[8;50;90t")
            os.write(typing, b"\x1b[8;1;1thello\r")  # what is typed can claim no size
            until(b"hello\r")
            termios.tcsetwinsize(viewer, (120, 200))  # the viewer left
            until(b"hello\r\x1b[8;120;80t")
            os.close(typing)
            assert os.read(received, 1) == b"", "the guest's keyboard closes with this one"
            termios.tcsetwinsize(viewer, (30, 60))  # told to nobody any more
            time.sleep(0.1)
            assert joined.is_alive()
        finally:
            os.close(printing)  # the client ends
            joined.join(10)
    for descriptor in (viewer, screen, keyboard, received):
        os.close(descriptor)

    assert heard == (b"task\0\x1b[8;120;80t\x1b[8;38;160t\x1b[8;50;90thello\r\x1b[8;120;80t")


@pytest.mark.spec("Operate one investigation in Herdr")
@pytest.mark.parametrize(
    ("sent", "found"),
    [
        (b"a\x1b[8;38;160tb\x1b[8;50;90tc", (b"abc", (50, 90), b"")),
        (b"\x1b[8;38;65535t", (b"", (38, 65535), b"")),
        (b"a\x1b[8;38;1", (b"a", None, b"\x1b[8;38;1")),
        (b"a\x1b", (b"a", None, b"\x1b")),
        (b"\x1b[B\x1b[200~8t\x1b[201~", (b"\x1b[B\x1b[200~8t\x1b[201~", None, b"")),
        (b"\x1b[8;38t", (b"\x1b[8;38t", None, b"")),
    ],
    ids=["sizes", "widest", "cut-off", "only-begun", "keys", "no-size"],
)
def test_the_guest_takes_only_a_whole_size_out_of_what_is_typed(sent, found):
    assert guest_terminal.sized(sent) == found


@pytest.mark.spec("Operate one investigation in Herdr")
@pytest.mark.parametrize(
    ("shown_in", "drawn_for"),
    [((120, 200), (120, 80)), ((38, 160), (38, 160)), ((40, 42), (40, 42)), ((0, 0), None)],
    ids=["no-viewer", "desktop", "phone", "no-window"],
)
def test_a_terminal_no_viewer_has_open_is_drawn_narrow_enough_for_a_phone(shown_in, drawn_for):
    viewer, screen = os.openpty()
    termios.tcsetwinsize(viewer, shown_in)
    try:
        assert guest_terminal.window(screen) == drawn_for
    finally:
        os.close(viewer)
        os.close(screen)
