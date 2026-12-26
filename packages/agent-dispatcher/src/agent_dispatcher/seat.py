"""Where an agent of a run has its session: on the run's own terminal, or on one of its own under it.

Either way the client itself is what the terminal shows, with its keys and its colours. A terminal of
its own gets the surroundings of the Herdr server and not of this program, so what the client needs is
left in a file for the small program that starts there and then becomes the client.
"""

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from functools import partial
from pathlib import Path

from . import controls, drive, planning, triage_terminal
from .planning import Failed


class Here:
    """The run's own terminal, lent to the client until its session is closed."""

    def __init__(self, run: planning.Run):
        self._run, self._held = run, contextlib.ExitStack()

    @property
    def address(self) -> str:
        return planning._terminal(self._run)

    def open(self, program: list[str], cwd: Path, env: dict[str, str]) -> None:
        self._held = contextlib.ExitStack()
        lend = self._held.enter_context(triage_terminal.lent())
        child = subprocess.Popen(program, cwd=cwd, env=env, process_group=0)
        self._held.callback(planning._end, child)
        lend(child.pid)
        self.ended = partial(planning._code, child, lend)

    def ended(self) -> int | None:
        """What the client ended with, or None while its session is open."""
        return None

    def close(self) -> None:
        self._held.close()


class Beside:
    """A terminal of the agent's own under the run's."""

    def __init__(self, folder: Path, name: str):
        self._folder, self._name = folder, name
        self.address = ""
        self._since = 0.0

    def open(self, program: list[str], cwd: Path, env: dict[str, str]) -> None:
        self._folder.mkdir(exist_ok=True, mode=0o700)
        (self._folder / "began.json").unlink(missing_ok=True)
        given = self._folder / "start.json"
        given.touch(mode=0o600)
        given.write_text(json.dumps({"program": program, "env": env}), encoding="utf-8")
        starts = [sys.executable, "-P", "-m", "agent_dispatcher.seat", str(self._folder)]
        planning.free(self._name)
        try:
            self.address = triage_terminal.beside(self._name, starts, cwd)
        except controls.ControlError as error:
            raise Failed(planning._line(f"{self._name} did not open: {error}")) from error
        self._since = time.monotonic()

    def ended(self) -> int | None:
        try:
            kept = json.loads((self._folder / "began.json").read_bytes())
        except (FileNotFoundError, ValueError):
            late = time.monotonic() - self._since > planning.OPEN_SECONDS
            return 1 if late else None
        try:
            now = drive.began(kept["pid"])
            if now and now != kept["began"]:  # its number is another program's
                return 0
            os.kill(kept["pid"], 0)
        except ProcessLookupError:
            return 0
        except (OSError, subprocess.SubprocessError):  # nobody could say: it counts as open
            return None
        return None

    def close(self) -> None:
        """End the client, by the moment it began: its number may be another program's by now. One that
        has not begun finds nothing to begin with."""
        (self._folder / "start.json").unlink(missing_ok=True)
        with contextlib.suppress(FileNotFoundError, ValueError):
            group = json.loads((self._folder / "began.json").read_bytes())["pid"]
            if self.ended() is not None:
                return
            for sign in (
                signal.SIGTERM,
                signal.SIGKILL,
            ):  # the second also where only a child is left
                with contextlib.suppress(OSError):
                    os.killpg(group, sign)
                until = time.monotonic() + planning.END_SECONDS
                while self.ended() is None and time.monotonic() < until:
                    time.sleep(0.05)


def become(folder: Path) -> None:
    """Turn into the client: what ends it, ends this terminal."""
    kept = {"pid": os.getpid(), "began": drive.began(os.getpid())}
    new = folder / "began.json.new"
    new.write_text(json.dumps(kept), encoding="utf-8")
    new.replace(folder / "began.json")
    given = folder / "start.json"
    said = json.loads(given.read_bytes())  # after that note, so that whoever ends this finds it
    given.unlink(missing_ok=True)  # it holds the run's surroundings, which nobody needs twice
    # This terminal's own names stay: by them the client's tools know where they are.
    own = {name: value for name, value in os.environ.items() if name.startswith("HC_")}
    env = {k: v for k, v in said["env"].items() if not k.startswith("HC_")} | own
    os.execvpe(said["program"][0], said["program"], env)


if __name__ == "__main__":
    become(Path(sys.argv[1]))
