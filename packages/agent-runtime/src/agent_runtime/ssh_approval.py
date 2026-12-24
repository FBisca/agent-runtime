"""One question the operator answers from their own SSH session instead of the desktop dialog.

ask() holds one socket in this user's private temporary directory while its question lives. approve(), run by
the operator in a plain SSH session, connects to it, shows the text and sends back y or n.

The socket carries the answer and is no authority: whoever may answer is decided here, by the
asker, from the kernel's own account of the connected process (its user, pid, terminal, foreground
group and ancestors) and the system's login record. It is read before the text is handed over and
again once the answer is in. Nothing the process says about itself is used.

HC terminals, multiplexers and agents' shells have a terminal, a parent or a foreground group that
sshd did not give them. A session opened from this Mac itself would pass all of that, and an HC
client could open one, so the peer the login record names must be another machine.
"""

import ctypes
import errno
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
WHO = "/usr/bin/who"
# Where macOS keeps sshd. The system volume is sealed, so only sshd runs from here.
SSHD = ("/usr/sbin/sshd", "/usr/libexec/sshd-session")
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
    """Whoever is connected is not shown to be the operator at their own SSH session."""


class _Process(NamedTuple):
    parent: int
    uid: int
    group: int
    foreground: int
    tty: str
    started: str
    args: str
    # The file it runs, as the kernel has it; `args` is whatever the process wants it to be.
    program: str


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
    path = ctypes.create_string_buffer(4096)
    found = ctypes.CDLL(None).proc_pidpath(pid, path, len(path))
    parent, uid, group, foreground = map(int, fields[:4])
    started, program = " ".join(fields[5:10]), os.fsdecode(path.value) if found > 0 else ""
    return _Process(parent, uid, group, foreground, fields[4], started, fields[10], program)


def _origin(tty: str) -> str | None:
    """The address the login record gives for the session on this terminal, or None."""
    lines = [line.split() for line in _output(WHO).splitlines()]
    hosts = {line[-1] for line in lines if len(line) > 2 and line[1] == tty}
    host = hosts.pop() if len(hosts) == 1 else ""
    return host[1:-1] if host.startswith("(") and host.endswith(")") else None


def _is_elsewhere(address: str | None) -> bool:
    """Whether this is the address of another machine: only this Mac's own can be bound here."""
    try:
        found = socket.getaddrinfo(
            address or "", 0, type=socket.SOCK_DGRAM, flags=socket.AI_NUMERICHOST
        )
    except (OSError, UnicodeError):
        return False
    for family, kind, _, _, name in found:
        with socket.socket(family, kind) as probe:
            try:
                probe.bind(name)
            except OSError as error:
                if error.errno == errno.EADDRNOTAVAIL:
                    continue
            return False
    return bool(found)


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
    """The connected process, if it is in the foreground of the operator's own SSH session."""
    pid = _peer(connection)
    answering = one = _process(pid)
    if answering is None or answering.uid != os.getuid():
        raise _Unproven("the system does not say what is answering")
    if answering.tty == NO_TERMINAL or answering.group != answering.foreground:
        raise _Unproven("it is not in the foreground of a terminal")
    for _ in range(MAX_ANCESTORS):
        if one is None:
            raise _Unproven("its ancestors cannot all be read")
        if runtime.cli_of_args(one.args):
            raise _Unproven("it runs under an agent")
        if one.tty != answering.tty:
            break
        one = _process(one.parent)
    # The first ancestor off that terminal is what opened it: the user's half of sshd, whose parent
    # is the half that runs as root. No other process of this user can have either as its parent.
    monitor = _process(one.parent) if one else None
    if not (one and one.program in SSHD and monitor):
        raise _Unproven("sshd did not open its terminal")
    if monitor.program not in SSHD or monitor.uid != 0:
        raise _Unproven("this Mac's own sshd did not open its terminal")
    if not _is_elsewhere(_origin(answering.tty)):
        raise _Unproven("the login record does not show a session from another machine")
    return pid, answering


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


def _answered(connection: socket.socket, text: str, deadline: float) -> bool | None:
    """What the operator at the other end answered, or None when it was not them or they left."""
    try:
        operator = _operator_at(connection)
        connection.settimeout(max(0.001, deadline - time.monotonic()))
        # The nonce makes an answer to any other question, the same text included, no answer here.
        asked = _send(connection, {"text": text, "nonce": secrets.token_hex(16)})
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


def ask(subject: str, text: str, announce: Callable[[str], None], *, seconds: float) -> bool:
    """Whether the operator, shown `text` in an SSH session of theirs, answers y.

    `announce` is told what to run before anything is waited for. Raises ControlError when nobody
    proven to be the operator answers within `seconds`, or this is interrupted.
    """
    if sys.platform != "darwin":
        raise controls.ControlError(DENIED + "an SSH approval can only be proven on macOS.")
    deadline = time.monotonic() + seconds
    try:
        with _listening() as (listener, code):
            installed = Path(sys.executable).with_name("agent-dispatcher")
            alternative = ""
            if installed.is_file() and str(installed).isprintable():
                alternative = (
                    f"\nOr for this installation:\n  {shlex.quote(str(installed))} approve\n"
                )
            announce(
                f"To answer for {subject}, run this in a plain SSH session to this Mac within "
                f"{seconds:.0f} seconds:\n\n  {COMMAND}\n{alternative}\n"
                f"(request {code}; Ctrl+C here cancels it)"
            )
            while (left := deadline - time.monotonic()) > 0:
                listener.settimeout(min(left, POLL_SECONDS))
                with suppress(TimeoutError):
                    connection, _ = listener.accept()
                    with connection:
                        answer = _answered(connection, text, deadline)
                    if answer is not None:
                        return answer
    except KeyboardInterrupt as error:
        raise controls.ControlError(
            DENIED + "it was cancelled here, so nothing was approved."
        ) from error
    except OSError as error:
        raise controls.ControlError(
            DENIED + f"the SSH approval could not be offered ({error.strerror or error}). "
            "Nothing was approved."
        ) from error
    raise controls.ControlError(
        DENIED + f"nobody answered over SSH within {seconds:.0f} seconds, so nothing was "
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


def approve(code: str | None = None) -> str:
    """Show the waiting question at this process's own terminal, send its answer and say how it went.

    Only the controlling terminal is written and read, never standard input or output.
    """
    if sys.platform != "darwin":
        raise controls.ControlError("An SSH approval can only be given on macOS.")
    way_out = f" Run {COMMAND} yourself in a plain SSH session to this Mac from another machine."
    with _pending(code) as connection:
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
        try:
            terminal = os.open("/dev/tty", os.O_RDWR | os.O_CLOEXEC)
        except OSError as error:
            raise controls.ControlError(f"There is no terminal to answer at.{way_out}") from error
        try:
            with os.fdopen(os.dup(terminal), "w") as screen:
                screen.write(text + "\n")
            yes = _typed_yes(terminal, connection)
        finally:
            os.close(terminal)
        with suppress(OSError):
            _send(connection, {"asked": hashlib.sha256(asked).hexdigest(), "approve": yes})
        if not yes:
            return "Not approved; the terminal that asked was told so."
        outcome = _message(_receive(connection))
    if outcome.get("taken") is not True:
        why = outcome.get("refused") or "it came too late or the question was cancelled"
        raise controls.ControlError(f"The answer was not taken: {why}. Nothing was approved.")
    return "Approved. Go on in the terminal that asked."
