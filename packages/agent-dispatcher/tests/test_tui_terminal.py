"""`agent-dispatcher tui` in a real pseudo-terminal, over a real repository, with `hc` faked."""

import json
import os
import re
import select
import subprocess
import sys
import time

import pytest
import yaml
from agent_dispatcher import attention, tui

pytestmark = pytest.mark.integration

TUI = [sys.executable, "-m", "agent_dispatcher.cli", "tui"]
ESCAPES = re.compile(rb"\x1b(\[[0-?]*[ -/]*[@-~]|\][^\x1b\x07]*(\x1b\\|\x07)|[()][0-9A-B]|.)")


def environment(root):
    """A home of its own holding one repository with one plan, which `hc` says has a terminal."""
    repo, binaries = root / "app", root / "bin"
    path = repo / "docs" / "plans" / "plan-a" / "plan.yaml"
    path.parent.mkdir(parents=True)
    binaries.mkdir()
    ticket = {
        "id": "T1",
        "delivers": "ZZQQXX",
        "satisfies": ["S1"],
        "paths": ["src/"],
        "size": "small",
        "difficulty": "simple",
    }
    scenario = {"id": "S1", "when": "a", "then": "b"}
    path.write_text(
        yaml.safe_dump(
            {
                "schema": "plan/2",
                "slug": "plan-a",
                "goal": "deliver",
                "spec": "docs/specs/demo.md",
                "requirements": {
                    "added": [
                        {"title": "Demo", "shall": "It SHALL.", "scenarios": [scenario]},
                    ]
                },
                "tickets": [ticket],
            }
        ),
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=10)
    terminals = {"terminals": [{"address": "t1", "cwd": str(repo), "state": "live"}]}
    hc = binaries / "hc"
    hc.write_text(f"#!/bin/sh\necho '{json.dumps(terminals)}'\n", encoding="utf-8")
    hc.chmod(0o755)
    return {
        **os.environ,
        "HOME": str(root / "home"),
        "XDG_STATE_HOME": str(root / "home" / "state"),
        "PATH": f"{binaries}{os.pathsep}{os.environ['PATH']}",
        "TERM": "xterm-256color",
        "LINES": "30",
        "COLUMNS": "46",
    }


class Terminal:
    def __init__(self, env):
        self.master, child = os.openpty()
        self.process = subprocess.Popen(
            TUI, stdin=child, stdout=child, stderr=child, env=env, start_new_session=True
        )
        os.close(child)
        self.seen = b""

    def expect(self, part: str, *, raw: bool = False, never: str = "\0"):
        """Waits until what was written since the last match holds `part`, escapes stripped."""
        deadline = time.monotonic() + 10
        while True:
            written = self.seen if raw else ESCAPES.sub(b"", self.seen)
            assert never.encode() not in written, written[-2000:]
            if part.encode() in written:
                self.seen = b""
                return
            ready = select.select([self.master], [], [], max(deadline - time.monotonic(), 0))[0]
            try:
                chunk = os.read(self.master, 65536) if ready else b""
            except OSError:
                chunk = b""
            assert chunk, f"{part!r} never appeared; the terminal holds {written[-2000:]!r}"
            self.seen += chunk

    def press(self, keys: str):
        os.write(self.master, keys.encode())

    def finish(self) -> int:
        """The exit code, once everything written is read: a tty holds its last close until then."""
        deadline = time.monotonic() + 10
        while select.select([self.master], [], [], max(deadline - time.monotonic(), 0))[0]:
            try:
                if not os.read(self.master, 65536):
                    break
            except OSError:  # the other side is gone
                break
        return self.process.wait(timeout=max(deadline - time.monotonic(), 0))

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=10)
        os.close(self.master)


@pytest.mark.spec("Dispatcher TUI")
@pytest.mark.spec("TUI navigation")
@pytest.mark.spec("TUI program status")
def test_the_tui_command_draws_reports_and_follows_the_keys_in_a_terminal(tmp_path):
    terminal = Terminal(environment(tmp_path.resolve()))
    try:
        terminal.expect("\x1b]7501;state=idle:app=agent-dispatcher\x1b\\", raw=True)
        terminal.press("\x1bOB")  # Down, from the project's name to its plan
        terminal.press("\r")
        terminal.expect("ZZQQXX")
        # Enter opens the plan again only if Escape went back to it, still selected.
        terminal.press("\x1b")
        terminal.expect("Next")  # which only the first screen's card has
        terminal.press("\x1bOC")  # Right opens it too, and Left goes back
        terminal.expect("ZZQQXX")
        terminal.press("\x1bOD")
        terminal.expect("Next")
        terminal.press("q")
        assert terminal.finish() == 0
    finally:
        terminal.close()


@pytest.mark.spec("Dispatcher TUI")
def test_what_is_written_beside_the_screen_is_not_drawn_over_it(tmp_path):
    env, beside = environment(tmp_path.resolve()), tmp_path / "beside"
    beside.mkdir()
    (beside / "sitecustomize.py").write_text(
        "import os, sys, threading, time\n"
        "def write():\n"
        "    while True:\n"
        "        time.sleep(0.05)\n"
        "        if 'curses' in sys.modules and os.path.exists(os.environ['DRAWN']):\n"
        "            os.write(2, b'MallocStackLogging')\n"
        "            open(os.environ['WRITTEN'], 'w').close()\n"
        "if os.isatty(2):\n"
        "    threading.Thread(target=write, daemon=True).start()\n"
    )
    drawn, written = tmp_path / "drawn", tmp_path / "written"
    terminal = Terminal({**env, "PYTHONPATH": str(beside), "DRAWN": drawn, "WRITTEN": written})
    try:
        terminal.expect("plan-a")
        drawn.touch()
        deadline = time.monotonic() + 10
        while not written.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert written.exists(), "nothing was written beside the screen"
        terminal.press("\x1bOB\r")
        terminal.expect("ZZQQXX", never="Malloc")
        drawn.unlink()
        terminal.press("q")
        assert terminal.finish() == 0
    finally:
        terminal.close()


@pytest.mark.spec("Text reader")
def test_a_reader_that_fails_says_why(tmp_path):
    env = environment(tmp_path.resolve())
    bat = tmp_path / "bin" / "bat"
    bat.write_text("#!/bin/sh\ncat > /dev/null\necho 'no such theme' >&2\nexit 3\n")
    bat.chmod(0o755)
    terminal = Terminal(env)
    try:
        terminal.expect("plan-a")
        terminal.press("\x1bOB\r")
        terminal.expect("Read plan")
        terminal.press("\x1bOB\r")
        terminal.expect("no such theme")
        terminal.press("q")
        assert terminal.finish() == 0
    finally:
        terminal.close()


@pytest.mark.spec("Text reader")
def test_a_plan_opens_in_bat_and_the_plan_is_still_there_after_it(tmp_path):
    env = environment(tmp_path.resolve())
    bat, asked = tmp_path / "bin" / "bat", tmp_path / "asked"
    # Holds the terminal until a key, as a pager does. The screen's session has no /dev/tty.
    bat.write_text(
        f"#!/bin/sh\necho \"$@\" > '{asked}'\ncat\nhead -c 1 <&1 > /dev/null\n",
        encoding="utf-8",
    )
    bat.chmod(0o755)
    terminal = Terminal(env)
    try:
        terminal.expect("plan-a")
        terminal.press("\x1bOB\r")
        terminal.expect("Read plan")
        terminal.press("\x1bOB\r")
        terminal.expect("schema: plan/2")
        terminal.press("\r")
        terminal.expect("Read plan")
        terminal.press("q")
        assert terminal.finish() == 0
    finally:
        terminal.close()
    assert "--language=yaml" in asked.read_text(encoding="utf-8")


@pytest.mark.spec("TUI navigation")
def test_a_project_stays_folded_or_open_when_the_tui_starts_again(tmp_path):
    env = environment(tmp_path.resolve())

    def run(expected: str, key: str):
        terminal = Terminal(env)
        try:
            terminal.expect(expected)
            terminal.press(key)
            terminal.press("q")
            assert terminal.finish() == 0
        finally:
            terminal.close()

    run("▾ app", "\x1bOD")  # Left folds it
    run("▸ app", "\r")  # Enter opens it
    run("▾ app", "")


@pytest.mark.spec("TUI navigation")
@pytest.mark.parametrize("kept", ["", "{", "7", "[{}]"])
def test_a_damaged_record_of_the_folds_leaves_every_project_open(tmp_path, kept):
    folds = tmp_path / "folded.json"
    folds.write_text(kept, encoding="utf-8")

    assert attention.read_folds(folds) == set()


@pytest.mark.spec("TUI navigation")
def test_a_fold_that_cannot_be_saved_still_folds_and_says_why(tmp_path):
    (tmp_path / "file").touch()
    screen = tui.Screen(
        lambda *_, **__: None, lambda _: None, folds=tmp_path / "file" / "folded.json"
    )
    screen.scanned = True  # this fixture supplies the completed project scan
    screen.answer = {
        "dispatcher": None,
        "needs_you": [],
        "projects": [{"name": "app", "repo": "/repos/app", "plans": []}],
        "errors": [],
    }
    screen.frame(46, 40)  # which selects its first row
    screen.press("left")

    lines = [line.left for line in screen.frame(46, 40)]
    assert any("▸ app" in line for line in lines), lines
    assert "This lasts only until you leave: File exists" in " ".join(lines), lines


@pytest.mark.spec("Dispatcher TUI")
def test_the_tui_command_refuses_without_a_terminal_and_says_how_to_get_one(tmp_path):
    result = subprocess.run(
        TUI,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
        env=environment(tmp_path.resolve()),
    )

    assert result.returncode == 2
    assert "hc run --name dispatcher agent-dispatcher tui" in result.stderr, result.stderr
