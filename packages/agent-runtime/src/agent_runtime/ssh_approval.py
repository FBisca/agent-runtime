"""One operator decision from a foreground terminal, including Herdr and SSH.

The asker checks the local peer before displaying the scope and again on acceptance.
A shared operator terminal trusts the clients allowed to type in it, not guest output.
A run the operator chose in Dispatcher is approved by that choice, from the same proven process. One
that passes a limit is read there first, and approved only with the very limits it named.
"""

import hashlib
import json
import os
import re
import secrets
import select
import shlex
import socket
import struct
import subprocess
import sys
import termios
import time
from collections.abc import Callable
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import NamedTuple

from . import agent_runtime as runtime
from . import managed_controls as controls

COMMAND = "agent-dispatcher approve"
# <sys/un.h>: who holds the other end of a local socket, as the kernel knows it.
SOL_LOCAL, LOCAL_PEERCRED, LOCAL_PEERPID = 0, 1, 2
XUCRED = struct.Struct("=IIh2x16I")
NO_TERMINAL = "??"
MAX_ANCESTORS = 32
LOOKUP_SECONDS = 2
# How long approve() waits for the asker to look it up, and then to take its answer.
PROOF_SECONDS = 30
MAX_MESSAGE = 1 << 20
STALE_SECONDS = 3600
# The longest single wait: a Ctrl+C that comes just before one starts is noticed when it ends.
POLL_SECONDS = 0.5
USER_TEMP_DIR = 65537  # _CS_DARWIN_USER_TEMP_DIR
DENIED = "Interactive triage denied: consent-unverified; "


class _Unproven(Exception):
    """Whoever is connected is not shown to be the operator at their own terminal."""


class _Process(NamedTuple):
    parent: int
    uid: int
    group: int
    foreground: int
    tty: str
    started: str
    args: str


def _output(*command: str) -> str:
    """What a system program printed, or "" when it could not say."""
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env={"LC_ALL": "C"},
            timeout=LOOKUP_SECONDS,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    return result.stdout if result.returncode == 0 else ""


def _process(pid: int) -> _Process | None:
    """What the system says of one process now, or None."""
    columns = "ppid=,uid=,pgid=,tpgid=,tty=,lstart=,args="
    fields = _output(runtime.PS_EXECUTABLE, "-ww", "-o", columns, "-p", str(pid)).split(None, 10)
    if len(fields) != 11:
        return None
    parent, uid, group, foreground = map(int, fields[:4])
    return _Process(parent, uid, group, foreground, fields[4], " ".join(fields[5:10]), fields[10])


def _peer(connection: socket.socket) -> int:
    """The pid at the other end now, which must be this user's."""
    try:
        said = connection.getsockopt(SOL_LOCAL, LOCAL_PEERCRED, XUCRED.size)
        pid = connection.getsockopt(SOL_LOCAL, LOCAL_PEERPID)
        uid = XUCRED.unpack(said)[1]
    except (OSError, struct.error) as error:
        raise _Unproven("the system does not say who is answering") from error
    if uid != os.getuid():
        raise _Unproven("it is another user's process")
    return pid


def _operator_at(connection: socket.socket) -> tuple[int, _Process]:
    """The connected process, if it is in the foreground of the operator's own terminal."""
    pid = _peer(connection)
    answering = one = _process(pid)
    if answering is None or answering.uid != os.getuid():
        raise _Unproven("the system does not say what is answering")
    if answering.tty == NO_TERMINAL or answering.group != answering.foreground:
        raise _Unproven("it is not in the foreground of a terminal")
    for _ in range(MAX_ANCESTORS):
        if one is None:
            break
        if runtime.cli_of_args(one.args):
            raise _Unproven("it runs under an agent")
        if one.parent == 1:
            return pid, answering
        one = _process(one.parent)
    raise _Unproven("its ancestors cannot all be read")


def _send(connection: socket.socket, message: dict) -> bytes:
    line = json.dumps(message).encode() + b"\n"
    connection.sendall(line)
    return line


def _receive(connection: socket.socket, deadline: float | None = None) -> bytes:
    """One whole line, or b"" when the other end is gone or late."""
    if deadline is None:
        deadline = time.monotonic() + PROOF_SECONDS
    line = b""
    with suppress(OSError):
        while not line.endswith(b"\n") and len(line) < MAX_MESSAGE:
            left = deadline - time.monotonic()
            if left <= 0:
                return b""
            connection.settimeout(left)
            if not (found := connection.recv(65536)):
                break
            line += found
    return line if line.endswith(b"\n") else b""


def _message(line: bytes) -> dict:
    try:
        said = json.loads(line)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(said, dict):
        return {}
    if "refused" in said and not str(said["refused"]).isprintable():
        return {}
    return said


def _socket(code: str) -> Path:
    """Where the question `code` waits: in the private directory macOS gives this user.

    It is the same in every session, whatever its environment, and short enough for a socket, which
    a state directory need not be. The name keeps the questions of two state directories apart.
    """
    folder = Path(os.fsdecode(os.confstr(USER_TEMP_DIR) or ""))
    controls.check_private(folder, 0o700)
    state = hashlib.sha256(os.fsencode(controls.state_path())).hexdigest()[:8]
    return folder / f"agent-approval-{state}-{code}.sock"


def _sockets() -> dict[str, Path]:
    """Every socket of this state directory by its code, those of killed askers included."""
    pattern = _socket("?" * 6)
    return {path.stem[-6:]: path for path in sorted(pattern.parent.glob(pattern.name))}


@contextmanager
def _listening():
    """A socket for one question, gone with it, and the code that names it."""
    code = secrets.token_hex(3)
    path = _socket(code)
    for left in path.parent.glob(f"agent-approval-{'?' * 8}-{'?' * 6}.sock"):
        # No question outlives an hour, so an older socket is one whose asker was killed.
        with suppress(FileNotFoundError):
            if left.is_socket() and time.time() - left.lstat().st_mtime > STALE_SECONDS:
                left.unlink()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(path))
        try:
            path.chmod(0o600)
            listener.listen()
            yield listener, code
        finally:
            path.unlink(missing_ok=True)


def _answered(
    connection: socket.socket,
    text: str,
    deadline: float,
    start: dict | None = None,
    about: dict | None = None,
) -> bool | None:
    """What the operator at the other end answered, or None when it was not them or they left."""
    try:
        operator = _operator_at(connection)
        connection.settimeout(max(0.001, deadline - time.monotonic()))
        # The nonce makes an answer to any other question, the same text included, no answer here.
        question = {"text": text, "start": start, "about": about}
        asked = _send(connection, {**question, "nonce": secrets.token_hex(16)})
        said = _message(_receive(connection, deadline))
        if said.get("asked") != hashlib.sha256(asked).hexdigest():
            return None
        if said.get("approve") is not True:
            return False if said.get("approve") is False else None
        if _operator_at(connection) != operator:
            raise _Unproven("another process answered than was asked")
        if time.monotonic() >= deadline:
            return None
        with suppress(OSError):  # the answer is in, whether or not they stay to hear so
            _send(connection, {"taken": True})
        return True
    except _Unproven as error:
        with suppress(OSError):
            _send(connection, {"refused": str(error)})
    except OSError:
        pass
    return None


def ask(
    subject: str,
    text: str,
    announce: Callable[[str], None],
    *,
    seconds: float,
    assignment: str | None = None,
    start: dict | None = None,
    about: dict | None = None,
) -> bool:
    """Whether the operator, shown `text` in their terminal, answers y.

    `start` names a run that the operator can approve where they chose or read it: answer() takes
    the same `start` as the y, so one that passes `limits` needs an answer that names them too.
    Without it only a review answers. `about` is what a short screen of it must not leave out.
    `announce` is told what to run before anything is waited for. Raises ControlError when nobody
    proven to be the operator answers within `seconds`, or this is interrupted.
    """
    if sys.platform != "darwin":
        raise controls.ControlError(DENIED + "a terminal approval can only be proven on macOS.")
    deadline = time.monotonic() + seconds
    try:
        with _listening() as (listener, code):
            if assignment:
                from . import interactive_jobs

                interactive_jobs.phase(assignment, "approval", code)
            installed = Path(sys.executable).with_name("agent-dispatcher")
            alternative = ""
            if installed.is_file() and str(installed).isprintable():
                alternative = (
                    f"\nOr for this installation:\n  {shlex.quote(str(installed))} approve\n"
                )
            announce(
                f"To answer for {subject}, run this in a regular Herdr, local or SSH terminal within "
                f"{seconds:.0f} seconds:\n\n  {COMMAND}\n{alternative}\n"
                f"(request {code}; Ctrl+C here cancels it)"
            )
            while (left := deadline - time.monotonic()) > 0:
                listener.settimeout(min(left, POLL_SECONDS))
                with suppress(TimeoutError):
                    connection, _ = listener.accept()
                    with connection:
                        answer = _answered(connection, text, deadline, start, about)
                    if answer is not None:
                        return answer
    except KeyboardInterrupt as error:
        raise controls.ControlError(
            DENIED + "it was cancelled here, so nothing was approved."
        ) from error
    except OSError as error:
        raise controls.ControlError(
            DENIED + f"the terminal approval could not be offered ({error.strerror or error}). "
            "Nothing was approved."
        ) from error
    raise controls.ControlError(
        DENIED + f"nobody answered within {seconds:.0f} seconds, so nothing was "
        "approved. Run the command again to be asked anew."
    )


def _pending(code: str | None) -> socket.socket:
    """A connection to the one question that is waiting, or to the one `code` names."""
    live = {}
    for name, path in _sockets().items():
        if code not in (None, name):
            continue
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.connect(str(path))
        except OSError:  # its asker is gone
            connection.close()
        else:
            live[name] = connection
    if len(live) == 1:
        return live.popitem()[1]
    for connection in live.values():
        connection.close()
    if live:
        raise controls.ControlError(
            f"Several approvals are waiting. Run {COMMAND} <request> with the request its terminal "
            f"shows: {', '.join(live)}."
        )
    raise controls.ControlError(
        "nothing-pending; no approval is waiting"
        + (f" as request {code}" if code else "")
        + ". Start one with agent-dispatcher triage-interactive --check --ssh or --investigate "
        "--ssh, under the same XDG_STATE_HOME as this session."
    )


@contextmanager
def _line_mode(terminal: int):
    """Curses can leave Return as a literal ^M and newlines in the previous column."""
    before = termios.tcgetattr(terminal)
    mode = before.copy()
    mode[0] = (mode[0] & ~(termios.IGNCR | termios.INLCR)) | termios.ICRNL
    mode[1] |= termios.OPOST | termios.ONLCR
    mode[3] |= termios.ICANON | termios.ECHO | termios.ISIG
    try:
        termios.tcsetattr(terminal, termios.TCSANOW, mode)
        yield
    finally:
        termios.tcsetattr(terminal, termios.TCSANOW, before)


def _typed_yes(terminal: int, connection: socket.socket) -> bool:
    """Whether y is typed at the terminal after the prompt, while the question still waits."""
    try:
        termios.tcflush(terminal, termios.TCIFLUSH)  # keys pressed before it was all shown
        os.write(terminal, b"\nApprove this once? [y/N] ")
        ready = []
        while not ready:
            ready = select.select([terminal, connection], [], [], POLL_SECONDS)[0]
        if connection in ready:
            os.write(terminal, b"\n")
            raise controls.ControlError(
                "The question is no longer waiting: it timed out or was cancelled. Nothing was "
                "approved."
            )
        return os.read(terminal, 1024).strip().lower() in (b"y", b"yes")
    except KeyboardInterrupt:
        os.write(terminal, b"\n")
        return False


def _asked(connection: socket.socket, way_out: str) -> tuple[bytes, dict]:
    """What the asker sent once it had proven who is connected, as it came and as it reads."""
    connection.settimeout(PROOF_SECONDS)
    asked = _receive(connection)
    said = _message(asked)
    if "refused" in said:
        raise controls.ControlError(f"{DENIED}{said['refused']}.{way_out}")
    text = said.get("text")
    if not isinstance(text, str) or not text.strip():
        raise controls.ControlError(
            "The question did not come: another session is being asked it, or it ended. Nothing "
            "was approved."
        )
    # The asker writes every name as printable ASCII, so anything else is not its text.
    if not re.fullmatch(r"[ -~\n]*", text):
        raise controls.ControlError(
            "The question holds characters that could redraw this terminal, so it is not shown "
            "and nothing was approved."
        )
    return asked, said


def _give(connection: socket.socket, asked: bytes, yes: bool) -> None:
    with suppress(OSError):
        _send(connection, {"asked": hashlib.sha256(asked).hexdigest(), "approve": yes})


def _require_taken(connection: socket.socket) -> None:
    outcome = _message(_receive(connection))
    if outcome.get("taken") is not True:
        why = outcome.get("refused") or "it came too late or the question was cancelled"
        raise controls.ControlError(f"The answer was not taken: {why}. Nothing was approved.")


def question(code: str) -> dict:
    """What question `code` asks, for the operator to read on a screen of their own: its whole `text`
    and its `start`, None where only a review answers it, with what `about` it a short screen must
    not leave out. Reading it answers nothing.

    The asker proves this process as it does a review's.
    """
    if sys.platform != "darwin":
        raise controls.ControlError("A terminal approval can only be given on macOS.")
    with _pending(code) as connection:
        _, said = _asked(connection, "")
    return {"text": said["text"], "start": said.get("start"), "about": said.get("about")}


def answer(code: str, start: dict, yes: bool = True) -> bool:
    """Answer question `code` for the operator who just chose `start` at this process's terminal.

    The asker proves this process as it does a review's: one that an agent runs, or that is not in
    the foreground of a terminal, approves nothing. False when the question is not that very run
    with those very limits, so a choice made without a limit passes none; it goes on waiting.
    """
    if sys.platform != "darwin":
        raise controls.ControlError("A terminal approval can only be given on macOS.")
    with _pending(code) as connection:
        asked, said = _asked(connection, " Review it instead.")
        if not start or said.get("start") != start:
            return False
        _give(connection, asked, yes)
        if yes:
            _require_taken(connection)
    return True


def approve(code: str | None = None) -> str:
    """Show the waiting question at this process's own terminal, send its answer and say how it went.

    Only the controlling terminal is written and read, never standard input or output.
    """
    if sys.platform != "darwin":
        raise controls.ControlError("A terminal approval can only be given on macOS.")
    way_out = f" Run {COMMAND} in a regular Herdr, local or SSH terminal outside an agent."
    with _pending(code) as connection:
        asked, said = _asked(connection, way_out)
        text = said["text"]
        try:
            terminal = os.open("/dev/tty", os.O_RDWR | os.O_CLOEXEC)
        except OSError as error:
            raise controls.ControlError(f"There is no terminal to answer at.{way_out}") from error
        try:
            with _line_mode(terminal):
                with os.fdopen(os.dup(terminal), "w") as screen:
                    screen.write(text + "\n")
                yes = _typed_yes(terminal, connection)
        finally:
            os.close(terminal)
        _give(connection, asked, yes)
        if not yes:
            return "Not approved; the terminal that asked was told so."
        _require_taken(connection)
    return "Approved. Go on in the terminal that asked."
