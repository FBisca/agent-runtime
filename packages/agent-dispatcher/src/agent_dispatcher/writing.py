"""The box in which the operator writes to an agent, with the keys of Claude Code's own."""

import contextlib
import ctypes
import re
import select
import signal
import sys
import termios
import textwrap
import time
import unicodedata
from collections.abc import Callable

from prompt_toolkit.application import Application, get_app_session
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.data_structures import Point
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES
from prompt_toolkit.input.typeahead import clear_typeahead
from prompt_toolkit.input.vt100 import Vt100Input
from prompt_toolkit.key_binding import KeyBindings, merge_key_bindings
from prompt_toolkit.key_binding.defaults import load_key_bindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import BufferControl, FormattedTextControl, HSplit, Layout, Window
from prompt_toolkit.layout.controls import UIContent
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth

SAID = "Enter sends. \\ then Enter starts a new line. Esc leaves and keeps your text."
STYLE = Style.from_dict({"rule": "ansibrightblack", "mark": "bold ansicyan", "no": "ansired"})
MARGIN = 2  # the mark, and the same room under it
PASTE_PAUSE = 0.2  # what a paste from a terminal that marks none may take between two parts
BURST = 0.03  # no person presses Enter this soon after another key, so it is of a paste
# Shift+Enter, from the terminals that tell it apart: as Option+Enter.
for sequence in ("\x1b[27;2;13~", "\x1b[13;2u"):
    ANSI_SEQUENCES[sequence] = (Keys.Escape, Keys.ControlM)

drafts: dict[str, str] = {}
"""What was written and may still be needed, until Dispatcher closes. It is never put on the disk."""


def rows(text: str, room: int) -> list[tuple[int, str]]:
    """The text as rows of whole words, each with the place where it starts in the text."""
    made, at = [], 0
    for line in text.split("\n"):
        start = wide = 0
        gap = 0  # after the last space that fits
        for place, character in enumerate(line):
            size = get_cwidth(character)
            if wide + size > room and not character.isspace():
                cut = gap if gap > start else place
                made.append((at + start, line[start:cut]))
                start, wide = cut, get_cwidth(line[cut:place])
            wide += size
            if character.isspace():
                gap = place + 1
        made.append((at + start, line[start:]))
        at += len(line) + 1
    return made


def plain(text: str) -> str:
    """The text without what no answer may hold: every space is one, and no control is left."""
    text = re.sub("\r\n?", "\n", text)
    spaced = (" " if c == "\t" or unicodedata.category(c) == "Zs" else c for c in text)
    return "".join(c for c in spaced if c.isprintable() or c == "\n")


class Words(BufferControl):
    """What is written, wrapped at its words. The library wraps in the middle of them."""

    def place(self, width: int) -> tuple[list[tuple[int, str]], int, int]:
        """The rows, and the row and column of the cursor."""
        made, cursor = rows(self.buffer.text, width - MARGIN - 1), self.buffer.cursor_position
        row = max(i for i, (start, _) in enumerate(made) if start <= cursor)
        start, shown = made[row]
        return made, row, min(get_cwidth(shown[: cursor - start]), width - MARGIN - 1)

    def create_content(self, width: int, height: int, preview_search: bool = False) -> UIContent:
        self.width = width
        made, row, column = self.place(width)

        def line(number: int):
            mark = ("class:mark", "❯ ") if number == 0 else ("", " " * MARGIN)
            return [mark, ("", made[number][1] + " ")]  # room for the cursor at its end

        return UIContent(line, len(made), Point(x=MARGIN + column, y=row))

    def preferred_height(self, width, max_available_height, wrap_lines, get_line_prefix) -> int:
        return len(self.place(width)[0])

    def move(self, by: int) -> None:
        """Go up or down by one shown row."""
        made, row, column = self.place(self.width)
        if not 0 <= row + by < len(made):
            self.buffer.cursor_position = 0 if by < 0 else len(self.buffer.text)
            return
        start, shown = made[row + by]
        end = len(shown)
        if row + by + 1 < len(made) and made[row + by + 1][0] == start + end:
            end -= 1  # the place after it is the start of the next row
        while get_cwidth(shown[:end]) > column:
            end -= 1
        self.buffer.cursor_position = start + max(end, 0)


class Box:
    """What is written now, why it was refused last, and what each key does to it."""

    def __init__(self, draft: str, check: Callable[[str], None]) -> None:
        self.draft, self.check, self.refused, self.changed = draft, check, "", 0.0
        self.buffer = Buffer(multiline=True)
        self.buffer.text = drafts.get(draft, "")
        self.buffer.cursor_position = len(self.buffer.text)
        self.buffer.on_text_changed += self._changed
        self.words = Words(self.buffer, focusable=True)

    def _changed(self, _) -> None:
        self.refused, self.changed = "", time.monotonic()

    def over(self, event, said: str = "") -> None:
        if not event.app.is_done:  # another key that arrived with the one that ended it
            drafts[self.draft] = self.buffer.text
            event.app.exit(said)

    def enter(self, event) -> None:
        said = plain(self.buffer.text).strip()
        if self._pasted(event):
            self.new_line(event)
        elif self.buffer.document.char_before_cursor == "\\":
            self.buffer.delete_before_cursor()
            self.new_line(event)
        elif said:
            try:
                self.check(said)
            except Exception as error:
                self.refused = str(error)
            else:
                self.over(event, said)

    def _pasted(self, event) -> bool:
        """Whether this Enter is one of a paste that the terminal did not mark: it came at once with
        the text before it, or more follows. A person may have to press it again, but no paste is
        sent by itself."""
        queue = event.key_processor.input_queue
        if queue and queue[0].key == Keys.ControlJ:  # the other half of a Windows line end
            queue.popleft()
        if queue or time.monotonic() - self.changed < BURST:
            return True
        return bool(select.select([event.app.input.fileno()], [], [], PASTE_PAUSE)[0])

    def new_line(self, _) -> None:
        self.buffer.insert_text("\n")

    def paste(self, event) -> None:
        self.buffer.insert_text(plain(event.data))

    def clear(self, event) -> None:
        if not self.buffer.text:
            self.over(event)
            return
        self.buffer.save_to_undo_stack()
        self.buffer.text = ""

    def keys(self) -> KeyBindings:
        bound = KeyBindings()
        bound.add("enter")(self.enter)
        bound.add("escape", "enter")(self.new_line)
        bound.add("c-j")(self.new_line)
        bound.add(Keys.BracketedPaste)(self.paste)
        bound.add("up")(lambda _: self.words.move(-1))
        bound.add("down")(lambda _: self.words.move(1))
        bound.add("tab")(lambda _: self.buffer.insert_text(" "))
        for erases in (("c-o",), ("escape", "#")):  # the library's own, past any undo
            bound.add(*erases)(lambda _: None)
        bound.add("escape")(self.over)
        bound.add("c-c")(self.clear)
        return bound

    def below(self, room: int) -> StyleAndTextTuples:
        """What stands under the box: why the text was refused, or else what the keys do."""
        style, said = ("class:no", self.refused) if self.refused else ("class:rule", SAID)
        return [(style, textwrap.fill(said, room))]


def written(
    heading: Callable[[int], str],
    draft: str,
    check: Callable[[str], None],
    ready: Callable[[], None] | None = None,
) -> str:
    """What the operator writes under `heading`, which is given the width; "" once they leave.

    What `check` refuses stays in the box, with the reason. What was left or sent before under the
    name `draft` is there again: a text whose use failed is not written twice.
    """
    box, output, drawn = Box(draft, check), get_app_session().output, [None]
    if isinstance(output, Vt100_Output):
        output = Vt100_Output.from_pty(sys.stdout)
        output.enable_cpr = False  # a late answer to where the cursor is would be taken for keys

    def headed(_) -> None:
        # A new size moves what was drawn before, so all of it is drawn again.
        size = output.get_size()
        if size != drawn[0]:
            drawn[0] = size
            said = heading(size.columns - 1).replace("\n", "\r\n")
            output.write_raw(f"\x1b[H\x1b[J{said}\r\n")

    def rule() -> Window:
        return Window(height=1, char="─", style="class:rule")

    typed = Window(
        box.words,
        height=lambda: Dimension(min=1, max=max(output.get_size().rows // 2, 3)),
        dont_extend_height=True,
    )
    below = FormattedTextControl(lambda: box.below(max(output.get_size().columns - 1, 10)))
    said = Window(below, dont_extend_height=True)
    app: Application[str] = Application(
        Layout(HSplit([rule(), typed, rule(), said]), focused_element=typed),
        key_bindings=merge_key_bindings([load_key_bindings(), box.keys()]),
        style=STYLE,
        output=output,
        before_render=headed,
    )
    # The rest of an arrow may come late from a phone; by itself its first byte is Esc.
    app.ttimeoutlen, app.timeoutlen = 0.2, 0.3
    # Keys pressed before the box was shown are not for it, nor are those left from another.
    clear_typeahead(app.input)
    with contextlib.suppress(termios.error, OSError):
        termios.tcflush(app.input.fileno(), termios.TCIFLUSH)
    if isinstance(app.input, Vt100Input):
        _escapable(app.input.vt100_parser)
    try:
        with _resizes_heard():
            return app.run(pre_run=ready)
    except EOFError:  # the terminal is gone
        return ""


def _escapable(parser) -> None:
    """Let Ctrl+C end a marked paste whose own end never arrives, which would take every key."""
    feed = parser.feed

    def fed(data: str) -> None:
        feed("\x1b[201~" if data == "\x03" and parser._in_bracketed_paste else data)

    parser.feed = fed


@contextlib.contextmanager
def _resizes_heard():
    """Leave the signal of a new size with whom it was: curses' own handler is none of Python's,
    so the event loop does not give it back."""
    api, size = ctypes.pythonapi, signal.SIGWINCH
    api.PyOS_getsig.restype, api.PyOS_getsig.argtypes = ctypes.c_void_p, (ctypes.c_int,)
    api.PyOS_setsig.restype = ctypes.c_void_p
    api.PyOS_setsig.argtypes = (ctypes.c_int, ctypes.c_void_p)
    before = api.PyOS_getsig(size)
    try:
        yield
    finally:
        api.PyOS_setsig(size, before)
