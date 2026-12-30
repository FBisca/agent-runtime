"""The terminal of one interactive triage assignment: a child of the dispatcher's own, named by its
task, issue and agent, where the guest's client is conversed with.

Only a readiness check opens one (interactive_session). What is typed and shown there passes the
guest's filter
(agent_runtime.guest_terminal), and the program status of the terminal is this host's alone.

A viewer that detaches leaves the terminal and this program as they are. A terminal that closes is
the supervisor's to answer (agent_runtime.interactive_triage).
"""

import hashlib
import os
import re
import select
import signal
import subprocess
import tempfile
import termios
import tty
from contextlib import contextmanager, suppress

from . import controls

AGENTS = {"claude-code": "claude", "pi-openai": "pi"}
# What a run is for, by how its id begins.
TASKS = {"planning": "plan", "building": "build"}  # any other is called by its own name
NAME_CHARS = 32  # the longest name hc takes


def named(run: str, repository: str, number: int | str, agent: str) -> str:
    """The name of a run's terminal: its task first, so that a list of terminals reads by task.
    Another run of the same issue has another."""
    task = run.partition("-")[0]
    task = TASKS.get(task, task)
    ending = f"-{number}-{agent}-{hashlib.sha256(run.encode()).hexdigest()[:2]}"
    repository = re.sub("[^a-z0-9_-]", "-", repository.split("/")[-1].lower())
    return f"{task}-{repository[: NAME_CHARS - len(task) - len(ending) - 1]}{ending}"


def child_name(job: dict) -> str:
    """The name of this assignment's child, which a job that was started keeps."""
    agent = AGENTS.get(job["route"], job["route"])
    return job.get("child") or named(job["assignment_id"], job["repository"], job["number"], agent)


def launch(job: dict, program: list[str], *, env=None, cwd=None) -> dict:
    """Open `program` as the assignment's child of this terminal; the job with the address that was
    verified to be that child, which is all a view may open."""
    boundary, calls = controls.child_boundary()
    name = child_name(job)
    env = dict(os.environ) if env is None else env
    try:
        address = boundary.open_child(name, program, cwd or os.getcwd(), env, calls.Context())
    except calls.ToolError as error:
        raise controls.ControlError(
            f"Interactive triage denied: child-unverified; {error}. Run it from a terminal that "
            "`hc run` opened, and check `hc ls` before trying again."
        ) from error
    return {**job, "address": address, "child": name}


def beside(name: str, program: list[str], cwd) -> str:
    """Open `program` in a terminal under this one and return its address. It leads no agents, so the
    team of the agent on this terminal stays that agent's, and it ends with this one's program."""
    boundary, calls = controls.child_boundary()
    try:
        return boundary.open_child(name, program, str(cwd), dict(os.environ), calls.Context())
    except calls.ToolError as error:
        raise controls.ControlError(str(error)) from error


def lead(name: str, program: list[str], cwd) -> str:
    """Open `program` as an agent team's lead under this terminal, where it goes on when this one ends;
    its address, or nothing where it cannot stand under this one."""
    if not os.environ.get("HC_TERMINAL_ID"):
        return ""
    boundary, calls = controls.child_boundary()
    try:
        return boundary.open_lead(name, program, str(cwd), dict(os.environ), calls.Context())
    except boundary.CommandNotStarted:
        return ""
    except calls.ToolError as error:
        raise controls.ControlError(str(error)) from error


def status_report(state: str) -> bytes:
    """OSC 7501: what Herdr lists this terminal's program as."""
    return f"\x1b]7501;state={state}:app=agent-dispatcher\x1b\\".encode()


@contextmanager
def _as_typed(keyboard: int):
    """The terminal hands on each key as it is, and echoes and edits none of them itself."""
    before = termios.tcgetattr(keyboard)
    tty.setraw(keyboard, termios.TCSANOW)  # waiting for the screen to drain could wait for good
    try:
        yield
    finally:
        with suppress(termios.error):  # a closed terminal has no settings left to restore
            termios.tcsetattr(keyboard, termios.TCSANOW, before)


def last_line(said: bytes) -> str:
    """The reason a program gave: a warning or the system's comes before it, hc's hint after."""
    said_lines = said.decode(errors="replace").strip().splitlines()
    lines = [line for line in said_lines if not line.startswith("hint:")]
    return lines[-1].strip() if lines else ""


# Ctrl+] as a terminal sends it: one byte, or either long form once the program in it asked for that,
# as Claude does. The numbers are Ctrl alone, and with Caps Lock, Num Lock or both on.
LEAVES = re.compile(
    rb"\x1d|\x1b\[93(?::\d*)*;(?:5|69|133|197)(?::1)?u|\x1b\[27;(?:5|69|133|197);93~"
)


def attach(address: str, *, keyboard=0):
    """Ctrl+] detaches this viewer even when an outer hc attach owns Ctrl+\\."""
    writer, reader = os.openpty()
    try:
        tty.setraw(reader)
        size = termios.tcgetwinsize(keyboard)
        termios.tcsetwinsize(reader, size)
        with (
            _as_typed(keyboard),
            tempfile.TemporaryFile() as said,
            subprocess.Popen(["hc", "attach", address], stdin=reader, stderr=said) as viewer,
        ):
            try:
                # What was typed while the terminal was looked up was meant for the screen before it.
                termios.tcflush(keyboard, termios.TCIFLUSH)
                while viewer.poll() is None:
                    if size != (now := termios.tcgetwinsize(keyboard)):
                        size = now
                        termios.tcsetwinsize(reader, size)
                        viewer.send_signal(signal.SIGWINCH)
                    if select.select([keyboard], [], [], 0.2)[0]:
                        keys = os.read(keyboard, 1024)
                        if not keys:
                            return
                        os.write(writer, LEAVES.sub(b"\x1c", keys))
                if viewer.returncode:
                    said.seek(0)
                    why = last_line(said.read()) or f"exit {viewer.returncode}"
                    raise ValueError(f"Could not attach: {why}; refresh Dispatcher.")
            finally:
                if viewer.poll() is None:
                    viewer.terminate()
    finally:
        os.close(reader)
        os.close(writer)


# What a client that was ended may have left on: its keyboard modes, mouse, paste, colours, hidden
# cursor and second screen.
LEFT_ON = "\x1b[<u\x1b[>4;0m" + "".join(
    f"\x1b[?{mode}l" for mode in (1000, 1002, 1003, 1004, 1006, 2004, 1047)
)
RESTORED = f"{LEFT_ON}\x1b[?25h\x1b[0m\r\n".encode()


# Whether another program has this terminal's screen now, so that nothing is written over it.
LENT: list[bool] = []


@contextmanager
def lent(*, keyboard=0, screen=1):
    """Lend this terminal to a program: call what this gives with the id of its process group, which
    then has the keyboard and the screen. Afterwards both are this program's again, as they were."""
    if not os.isatty(keyboard):
        yield lambda _group: None
        return
    before = termios.tcgetattr(keyboard)
    # From behind the other program, taking the terminal back would otherwise stop this one.
    handler = signal.signal(signal.SIGTTOU, signal.SIG_IGN)

    def lend(group: int) -> None:
        with suppress(OSError):  # it may have ended already
            os.tcsetpgrp(keyboard, group)
            os.killpg(group, signal.SIGCONT)  # it may have asked for a key before it could have one

    with suppress(termios.error):  # what was typed before was not meant for this program
        termios.tcflush(keyboard, termios.TCIFLUSH)
    LENT.append(True)
    try:
        yield lend
    finally:
        LENT.pop()
        with suppress(OSError, termios.error):  # a closed terminal has nothing left to restore
            os.tcsetpgrp(keyboard, os.getpgrp())
            termios.tcsetattr(keyboard, termios.TCSANOW, before)
            os.write(screen, RESTORED)
        signal.signal(signal.SIGTTOU, handler)


@contextmanager
def undisturbed():
    """Nothing is written over what this terminal shows by way of stderr until this ends.

    macOS writes there itself in the copy of this process that starts a helper, before the
    helper's own output is caught. A stderr that goes elsewhere is left as it is.
    """
    if not os.isatty(2):
        yield
        return
    kept, nowhere = os.dup(2), os.open(os.devnull, os.O_WRONLY)
    os.dup2(nowhere, 2)
    os.close(nowhere)
    try:
        yield
    finally:
        os.dup2(kept, 2)
        os.close(kept)


def attend(converse, *, terminal=(0, 1)):
    """Hold `converse((keyboard, screen))` at this terminal and report its status around it.

    `converse` is one of the runtime's guests, which alone read and write the descriptors.
    """
    keyboard, screen = terminal
    os.write(screen, status_report("working"))
    try:
        with _as_typed(keyboard), undisturbed():
            return converse(terminal)
    finally:
        with suppress(OSError):  # nothing reads a closed terminal, and the outcome is what counts
            os.write(screen, status_report("idle"))
