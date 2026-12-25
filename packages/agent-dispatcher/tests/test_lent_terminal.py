"""A real terminal is lent to an agent's client, and is this program's again when the client ends."""

import json
import os
import pty
import select
import subprocess
import sys
import termios
import time

import pytest
from agent_dispatcher import controls, planning, triage_terminal
from agent_runtime import hc_boundary

pytestmark = [pytest.mark.integration, pytest.mark.spec("Every step in the agent's own session")]

# A client: it takes each key as it is, as the real ones do, and leaves that on when it is ended.
CLIENT = """
import os, sys, tty
tty.setraw(0)
print("client has it", os.tcgetpgrp(0) == os.getpgrp(), flush=True)
print("client got", os.read(0, 1), flush=True)
import time; time.sleep(60)
"""
HOLDER = """
import os, subprocess, sys, termios
from agent_dispatcher import planning, triage_terminal
def kept():
    said = termios.tcgetattr(0)
    said[3] &= ~getattr(termios, "PENDIN", 0x20000000)  # macOS's own mark, not a setting
    return said
before = kept()
with triage_terminal.lent() as lend:
    child = subprocess.Popen([sys.executable, "-c", sys.argv[1]], process_group=0)
    lend(child.pid)
    input_done = sys.argv[2]
    import time
    while not os.path.exists(input_done):
        time.sleep(0.02)
    planning._end(child)
print("mine again", os.tcgetpgrp(0) == os.getpgrp(), kept() == before, flush=True)
"""


def until(master, words, seconds=20):
    said, late = b"", time.monotonic() + seconds
    while words not in said and time.monotonic() < late:
        if select.select([master], [], [], 0.1)[0]:
            try:
                said += os.read(master, 4096)
            except OSError:
                break
    assert words in said, said
    return said


def test_the_client_has_the_keys_and_the_terminal_comes_back_as_it_was(tmp_path):
    done = tmp_path / "done"
    pid, master = pty.fork()
    if not pid:
        os.execv(sys.executable, [sys.executable, "-c", HOLDER, CLIENT, str(done)])
    try:
        until(master, b"client has it True")
        os.write(master, b"\x03")  # which would have ended both, had it been a signal
        until(master, b"client got b'\\x03'")
        done.touch()
        said = until(master, b"mine again True True")
        assert b"\x1b[?2004l" in said and b"\x1b[?25h" in said
    finally:
        os.close(master)
        os.waitpid(pid, 0)


STOPS = """
import os, signal
os.kill(0, signal.SIGTSTP)  # as the clients do on Ctrl+Z, which leaves the screen to a shell
print("goes on", os.tcgetpgrp(0) == os.getpgrp(), flush=True)
os._exit(5)
"""
WATCHES = """
import subprocess, sys, time
from agent_dispatcher import planning, triage_terminal
with triage_terminal.lent() as lend:
    child = subprocess.Popen([sys.executable, "-c", sys.argv[1]], process_group=0)
    lend(child.pid)
    while (code := planning._code(child, lend)) is None:
        time.sleep(0.02)
print("ended with", code, flush=True)
"""


def test_a_client_that_is_put_aside_goes_on_since_no_shell_can_bring_it_back():
    pid, master = pty.fork()
    if not pid:
        os.execv(sys.executable, [sys.executable, "-c", WATCHES, STOPS])
    try:
        assert b"goes on True" in until(master, b"ended with 5", 15)
    finally:
        os.close(master)
        os.waitpid(pid, 0)


def test_without_a_terminal_there_is_nothing_to_lend():
    reader, writer = os.pipe()
    with triage_terminal.lent(keyboard=reader) as lend:
        lend(1)
    os.close(reader)
    os.close(writer)


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("HC_TERMINAL_ID", "t0")
    run = planning.Run("planning-0123456789ab", "acme/app", 7, "Last row", "pi")
    run.save()
    return run


def test_a_run_opens_under_dispatcher_as_a_lead(run, monkeypatch):
    asked = []
    monkeypatch.setattr(hc_boundary, "open_lead", lambda *said: asked.append(said) or "t5")
    monkeypatch.setattr(planning, "_apart", lambda *_said: pytest.fail("it stands apart"))
    planning.opened(run)
    ((name, command, cwd, _env, _ctx),) = asked
    assert (name, cwd) == (run.terminal, str(run.folder)) and command[-1] == run.id
    assert (run.folder / "terminal").read_text() == "t5"


def test_a_run_that_cannot_stand_there_still_opens(run, monkeypatch):
    def refused(*_said):
        raise hc_boundary.CommandNotStarted("the store is locked")

    monkeypatch.setattr(hc_boundary, "open_lead", refused)
    done = subprocess.CompletedProcess([], 0, json.dumps({"address": "t6"}), "")
    monkeypatch.setattr(planning.subprocess, "run", lambda *_said, **_how: done)
    planning.opened(run)
    assert (run.folder / "terminal").read_text() == "t6"


def test_a_run_whose_terminal_may_have_opened_is_not_opened_twice(run, monkeypatch):
    def unclear(*_said):
        raise controls.child_boundary()[1].ToolError("hc run timed out")

    monkeypatch.setattr(hc_boundary, "open_lead", unclear)
    monkeypatch.setattr(planning, "_apart", lambda *_said: pytest.fail("it opened a second one"))
    with pytest.raises(planning.Failed, match="timed out"):
        planning.opened(run)
    assert planning.load(run.id).phase == "failed"


@pytest.mark.parametrize(
    ("phase", "state"), [("planning", "working"), ("asking", "blocked"), ("ready", "idle")]
)
def test_herdr_hears_how_far_the_run_is(run, monkeypatch, phase, state):
    master, slave = os.openpty()
    termios.tcsetwinsize(slave, (24, 80))
    with open(slave, "w") as screen:
        monkeypatch.setattr(sys, "stdout", screen)
        run.enter(phase, "x")
        monkeypatch.undo()
        assert triage_terminal.status_report(state) in os.read(master, 4096)
    os.close(master)
