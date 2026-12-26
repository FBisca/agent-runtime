"""The drive of a build, held by a terminal of its own under the leader's.

It shows what the orchestrator's driver says as it says it, and keeps that in the run's log. It hands on
no key: whoever looks here cannot stop the build by accident. The program that supervises the build
reads how the driver ended from `driver.json`, since a terminal tells nobody.
"""

import contextlib
import json
import os
import select
import signal
import subprocess
import sys
import termios
import tty
from pathlib import Path

START, KEPT, LOG = "driver-start.json", "driver.json", "driver.log"


def began(program: int) -> str:
    """When this program began, or nothing where there is none: the same wherever the Mac travels."""
    asked, plain = ["ps", "-o", "lstart=", "-p", str(program)], {"TZ": "UTC", "LC_ALL": "C"}
    env = {**os.environ, **plain}
    done = subprocess.run(asked, env=env, capture_output=True, text=True, timeout=15)
    return done.stdout.strip()


def hold(folder: Path) -> int:
    given = json.loads((folder / START).read_bytes())
    screen, theirs = os.openpty()
    with contextlib.suppress(OSError, termios.error):
        termios.tcsetwinsize(theirs, termios.tcgetwinsize(1))
    # Its own session without a keyboard, so that nothing it runs can stop at a question here.
    driver = subprocess.Popen(
        given["command"], cwd=given["cwd"], env={**os.environ, **given["env"]},
        stdin=subprocess.DEVNULL, stdout=theirs, stderr=theirs, start_new_session=True,
    )  # fmt: skip
    os.close(theirs)

    def ended(*_) -> None:
        with contextlib.suppress(OSError):
            os.killpg(driver.pid, signal.SIGTERM)

    for each in (signal.SIGTERM, signal.SIGHUP):  # a closed terminal says the second
        signal.signal(each, ended)
    kept = {"pid": driver.pid, "began": began(driver.pid)}
    _note(folder, kept)
    with open(folder / LOG, "ab", buffering=0) as log, _deaf():
        while True:
            over = driver.poll() is not None  # before the look, so that its last words are read
            while select.select([screen], [], [], 0 if over else 0.2)[0]:
                try:
                    said = os.read(screen, 65_536)
                except OSError:
                    said = b""
                if not said:
                    break
                log.write(said)
                with contextlib.suppress(OSError):  # its terminal may be gone
                    os.write(1, said)
            if over:
                break
    _note(folder, {**kept, "code": driver.returncode})
    return driver.returncode


def _note(folder: Path, said: dict) -> None:
    """In one step: the build reads it at any time."""
    new = folder / f"{KEPT}.new"
    new.write_text(json.dumps(said), encoding="utf-8")
    new.replace(folder / KEPT)


@contextlib.contextmanager
def _deaf():
    """Keys do nothing here, Ctrl+C neither, and are not shown."""
    if not os.isatty(0):
        yield
        return
    before = termios.tcgetattr(0)
    tty.setcbreak(0, termios.TCSANOW)
    now = termios.tcgetattr(0)
    now[3] &= ~termios.ISIG
    termios.tcsetattr(0, termios.TCSANOW, now)
    try:
        yield
    finally:
        with contextlib.suppress(termios.error):
            termios.tcflush(0, termios.TCIFLUSH)
            termios.tcsetattr(0, termios.TCSANOW, before)


if __name__ == "__main__":
    sys.exit(hold(Path(sys.argv[1])))
