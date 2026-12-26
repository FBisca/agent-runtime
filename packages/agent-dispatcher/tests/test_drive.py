"""The program that holds a build's drive in a terminal: what it shows, keeps and does not pass on."""

import json
import os
import pty
import signal
import sys
import time

import pytest
from agent_dispatcher import drive

pytestmark = [
    pytest.mark.integration,
    pytest.mark.spec("Every step in the agent's own session"),
    pytest.mark.timeout(30),
]


@pytest.fixture
def held(tmp_path):
    """Hold a driver that runs this Python in a terminal, do something to it, and say how it ended."""

    def run(program, *does):
        said = {"command": [sys.executable, "-c", program], "cwd": str(tmp_path), "env": {"X": "7"}}
        (tmp_path / drive.START).write_text(json.dumps(said))
        pid, screen = pty.fork()
        if not pid:
            os.execv(
                sys.executable, [sys.executable, "-m", "agent_dispatcher.drive", str(tmp_path)]
            )
        shown = b""
        while b"begins" not in shown:
            shown += os.read(screen, 1024)
        for each in does:
            each(pid, screen)
        while True:
            try:
                more = os.read(screen, 1024)
            except OSError:
                more = b""
            if not more:
                break
            shown += more
        os.waitpid(pid, 0)
        return shown.decode(), json.loads((tmp_path / drive.KEPT).read_bytes())["code"]

    return run


def test_it_shows_what_the_driver_says_as_in_a_terminal_and_keeps_it(held, tmp_path):
    shown, code = held(
        "import os, sys; print('begins', sys.stdout.isatty(), os.environ['X']); exit(3)"
    )
    assert "begins True 7" in shown and code == 3
    assert "begins True 7" in (tmp_path / drive.LOG).read_text()


def test_no_key_stops_the_build(held):
    keys = b"\x03\x1a\x1cq\n"
    program = "import time; print('begins', flush=True); time.sleep(1); print('ends')"
    shown, code = held(program, lambda _pid, screen: os.write(screen, keys))
    assert "ends" in shown and "q" not in shown and code == 0


def test_a_terminal_that_closes_ends_its_driver(held):
    program = "import time; print('begins', flush=True); time.sleep(20)"
    began = time.monotonic()
    _, code = held(program, lambda pid, _screen: os.kill(pid, signal.SIGHUP))
    assert code == -signal.SIGTERM and time.monotonic() - began < 10


def test_a_program_began_at_the_same_moment_in_another_time_zone(monkeypatch):
    here = drive.began(os.getpid())
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    assert here and drive.began(os.getpid()) == here
