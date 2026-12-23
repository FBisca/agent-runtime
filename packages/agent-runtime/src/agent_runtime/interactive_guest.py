"""The interactive Claude guest: the pinned client's own terminal interface in one disposable VM.

It is the pilot's confinement with volumes of its own. The guest has no network interface, and its
connection is the pilot's relay, which passes bytes and never reads them: the client's TLS ends at
the provider, so nothing of ours sees the sign-in. The host therefore counts no requests, and the
client may send several, or send one again, down one connection. What the host holds instead is the
connection and the VM, and `Control.stop` takes both away whatever the terminal is doing.

The route is closed (`UNPROVEN`): part of what would keep a conversation isolated is the pinned
client's own settings, and a client's settings are not confinement. Nothing here spends on its own
authority either: the launch is private until a claim stands in front of it.
"""

import os
import select
import subprocess
import threading
import time
from contextlib import contextmanager, suppress
from dataclasses import replace
from functools import partial

from . import pilot_guest
from . import triage_containment as containment

# Its own volumes: the one-shot pilot's client and sign-in are never mounted here.
CLIENT_VOLUME = "agent-runtime-interactive-claude-client"
LOGIN_VOLUME = "agent-runtime-interactive-claude-login"
ENVIRONMENT = (
    *pilot_guest.ENVIRONMENT,
    "TERM=xterm-256color",
    "CLAUDE_CODE_DISABLE_TERMINAL_TITLE=1",  # a model request of its own
    # Typed text and task text stay text: the client reads no file they name.
    "CLAUDE_CODE_DISABLE_FILE_MENTIONS=1",
    "CLAUDE_CODE_DISABLE_IN_PROCESS_SHELL_READS=1",
    # Fewer re-sends, not none: the client's cooperation is nothing the host can rely on.
    "CLAUDE_CODE_MAX_RETRIES=0",
    "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK=1",
)
# Typed and shown bytes held for a side that is slow to take them, before the other is left waiting.
HELD_BYTES = 65536
UNAVAILABLE = "Claude interactive route unavailable: "
# Why the route stays closed, whatever is installed; None once a reviewed change has shown the
# isolation from outside the client.
UNPROVEN: str | None = (
    "isolation-unproven; part of what would keep a conversation isolated is the pinned client's own "
    "settings, which are not confinement outside the client. Nothing on this installation changes "
    "that: the route opens only with a reviewed change that demonstrates it."
)

# The guest's first process for a conversation, after the pilot keeper's functions. It opens the
# terminal before anything is restricted, confines one child, and hands that child the terminal and
# the task only once the host has seen the verdict and agreed.
CONVERSATION = r"""
import fcntl, select, termios

def configure(folder):
    # A fresh configuration would open on questions; nothing here is kept after the VM.
    path = os.path.join(folder, ".claude.json")
    state = {}
    with suppress(OSError), open(path) as file:
        state = json.load(file)
    trusted = {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}
    state.update(hasCompletedOnboarding=True, theme="dark", projects={"/tmp/work": trusted})
    with open(path, "w") as file:
        json.dump(state, file)

def attach(device):
    task = bytearray()  # the host's first bytes, up to a NUL: the client's first prompt
    while (byte := os.read(0, 1)) not in (b"\0", b""):
        task += byte
    if task:
        sys.argv += ["--", bytes(task)]  # as sent, whatever the guest's locale
    os.write(1, b"attached\n")
    os.setsid()
    fcntl.ioctl(device, termios.TIOCSCTTY, 0)
    for descriptor in (0, 1, 2):
        os.dup2(device, descriptor)
    os.close(device)

def join(terminal):
    # Until the client ends or the host closes the keyboard.
    typed = b""
    os.set_blocking(terminal, False)
    while True:
        sources = [terminal, 0] if len(typed) < 65536 else [terminal]
        readable, writable, _ = select.select(sources, [terminal] if typed else [], [])
        if 0 in readable:
            data = os.read(0, 4096)
            if not data:
                return
            typed += data
        if writable:
            try:
                typed = typed[os.write(terminal, typed):]
            except OSError:  # the client ended with input still waiting for it
                return
        if terminal in readable:
            try:
                shown = os.read(terminal, 65536)
            except OSError:  # the client ended and closed its side
                return
            if not shown:
                return
            while shown:
                shown = shown[os.write(1, shown):]

def converse(approved, attest, rows, columns):
    try:
        found = unverified("/client", "/login", approved)
        if found:
            refuse("guarantee-missing: " + ", ".join(found))
        for folder in ("/tmp/claude", "/tmp/home", "/tmp/work"):
            os.mkdir(folder, 0o700)
        carry_login("/login", "/tmp/claude")
        configure("/tmp/claude")
        os.chdir("/tmp/work")
        if attest:
            report(("--print",))
        terminal, device = os.openpty()
        fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
        said, saying = os.pipe()
        worker = os.fork()
    except Exception as error:
        refuse("guard-failed: " + type(error).__name__)
    if not worker:
        os.dup2(saying, 1)
        for descriptor in (terminal, said, saying):
            os.close(descriptor)
        guard(readable=READABLE, writable=WRITABLE, before=lambda: attach(device))
    os.close(device)
    os.close(saying)
    with os.fdopen(said, "rb") as child:
        print(child.readline().decode().strip() or "guard-failed: no-verdict", flush=True)
        # The child reads the host's answer and the task itself; nothing typed is read before it has.
        if child.readline() != b"attached\n":
            sys.exit(1)
    join(terminal)
    with suppress(OSError):
        os.kill(worker, signal.SIGKILL)
    status = os.waitstatus_to_exitcode(os.waitpid(worker, 0)[1])
    carry_login("/tmp/claude", "/login")
    sys.exit(status if status >= 0 else 128 - status)
"""


class Control:
    """The supervisor's hold on one conversation. `stop` may be called from any thread.

    It cuts the provider connection at once, refuses any other, and ends the guest; the launch
    then returns only once the VM is proven gone. A stop is final, also before the launch.
    """

    def __init__(self):
        self.reason = None
        self._lock, self._relay = threading.Lock(), None

    def stop(self, reason):
        with self._lock:
            self.reason = self.reason or reason
            relay = self._relay
        if relay:
            relay.cut()

    @contextmanager
    def _carrying(self, connection):
        """The guest's one connection, held so that it can be cut."""
        with connection as relay:
            with self._lock:
                self._relay = relay
                stopped = self.reason
            if stopped:
                relay.cut()
            yield relay


def command(model, effort=None):
    """The client's command: its own terminal interface, with no tool and nothing inherited."""
    chosen = ("claude", "--tools", "", "--strict-mcp-config", "--setting-sources", "")
    chosen += ("--disable-slash-commands", "--permission-mode", "dontAsk", "--model", model)
    return chosen + (("--effort", effort) if effort else ())


def unavailable():
    """Why no interactive Claude conversation can start on this installation, or None.

    The login and the client's restrictions can only be shown by the guest itself, so a launch
    checks them again before it sends anything.
    """
    if UNPROVEN:
        return UNAVAILABLE + UNPROVEN
    try:
        pilot_guest._require_prepared((CLIENT_VOLUME, LOGIN_VOLUME))
    except containment.ContainmentError as error:
        return UNAVAILABLE + str(error)
    return None


def prepare(client):
    """Install the approved client into the interactive guest's own volumes. Operator only."""
    pilot_guest._prepare(client, (CLIENT_VOLUME, LOGIN_VOLUME))


def sign_in(*, timeout=pilot_guest.SIGN_IN_SECONDS):
    """Let the operator sign the interactive guest in, at their own terminal.

    Refused while the route is closed: no real sign-in belongs in a guest nothing may use.
    """
    if UNPROVEN:
        raise containment.ContainmentError(UNAVAILABLE + UNPROVEN)
    pilot_guest._sign_in(timeout, (CLIENT_VOLUME, LOGIN_VOLUME))


def _keeper(attest=False, size=(40, 120)):
    program = pilot_guest._keeper(attest).rsplit("keep(", 1)[0]
    return (
        program
        + CONVERSATION
        + "converse(%r, %r, %d, %d)\n"
        % (
            pilot_guest.CLIENT_DIGEST,
            attest,
            *size,
        )
    )


def _guest(*, attest=False, size=(40, 120)):
    volumes = (CLIENT_VOLUME, LOGIN_VOLUME)
    return pilot_guest._recipe(_keeper(attest, size), volumes, ENVIRONMENT)


def _unproven(report):
    """Why what the guest's client says of itself does not show an approved session, or None."""
    login = report.get("login") if isinstance(report, dict) else None
    if not (
        isinstance(login, dict)
        and login.get("loggedIn") is True
        and login.get("authMethod") == "claude.ai"
        and login.get("subscriptionType")
    ):
        return (
            "login-unverified; the guest's client shows no claude.ai subscription. Sign the "
            "interactive guest in again with interactive_guest.sign_in()."
        )
    if not pilot_guest.restricted(report):
        return (
            "isolation-unverified; the guest's client does not show a session without tools, MCP "
            "servers, API key and plugins other than its own. Check the pinned client before "
            "retrying."
        )
    return None


def _launch(task, *, model, effort=None, control, keyboard=0, screen=1, timeout, **journal):
    """Hold one conversation between `keyboard`, `screen` and the pinned client in a guest.

    `task` is the client's first prompt, `control` the supervisor's hold, `timeout` the longest the
    assignment may live; `journal` is containment.run's `starting` and `ended`. Returns its Result
    once the VM is proven gone. Raises ContainmentError before the task is sent when the login, the
    isolation or the hold on the guest cannot be shown, and when the supervisor stopped it.
    """
    if "\0" in task:
        raise ValueError("a task cannot hold a NUL byte")
    reason = unavailable()
    if reason:
        raise containment.ContainmentError(reason)
    said = []

    def handoff():
        _refuse_stopped(control)
        reason = _unproven(pilot_guest._report(said))
        if reason:
            raise containment.ContainmentError(UNAVAILABLE + reason)

    size = (40, 120)
    if os.isatty(screen):
        size = tuple(reversed(os.get_terminal_size(screen)))
    guest = _guest(attest=True, size=size)
    guest = replace(
        guest,
        report=said.append,
        channel=lambda name: control._carrying(pilot_guest._connection(name)),
        converse=partial(_converse, keyboard=keyboard, screen=screen, control=control),
    )
    return containment.run(
        command(model, effort),
        task.encode() + b"\0",
        timeout=timeout,
        guest=guest,
        handoff=handoff,
        **journal,
    )


def _refuse_stopped(control):
    if control.reason:
        raise containment.ContainmentError(
            "Triage attempt ended: stopped; %s. Nothing is sent or relaunched; a new assignment "
            "needs its own approval." % control.reason
        )


def _converse(client, data, timeout, *, keyboard, screen, control):
    """Join `keyboard` and `screen` to the guest until its client ends or `control` stops it.

    No read or write here waits on the other side, so a terminal that is silent, detached or full
    cannot delay a stop.
    """
    deadline, ending = time.monotonic() + timeout, None
    joined = _Joined(client, data, keyboard, screen)
    blocking = os.get_blocking(screen)
    os.set_blocking(screen, False)
    try:
        while joined.showing or (joined.shown and not control.reason):
            now = time.monotonic()
            if now > deadline:
                raise subprocess.TimeoutExpired(client.args, timeout)
            if control.reason and ending is None:
                ending = now + containment.EXIT_SECONDS
                joined.end()
            elif ending and now > ending:
                break
            joined.pump(pilot_guest.POLL_SECONDS)
    finally:
        os.set_blocking(screen, blocking)
    _refuse_stopped(control)
    client.wait(max(0, deadline - time.monotonic()))
    return b""


class _Joined:
    """What is on its way between the operator's descriptors and the guest, in both directions."""

    def __init__(self, client, data, keyboard, screen):
        self.client, self.keyboard, self.screen = client, keyboard, screen
        self.typed, self.shown = bytearray(data), bytearray()
        self.typing, self.showing, self.ended = True, True, False

    def end(self):
        """Take no more from the operator and show them no more, while the guest finishes."""
        self.ended = True
        self.typed.clear()
        # Closing its keyboard lets the guest keep a renewed login before it is killed.
        self.client.stdin.close()

    def pump(self, wait):
        """Move what can be moved without waiting, after at most `wait` seconds for something."""
        sources = []
        if self.typing and not self.ended and len(self.typed) < HELD_BYTES:
            sources.append(self.keyboard)
        if self.showing and (self.ended or len(self.shown) < HELD_BYTES):
            sources.append(self.client.stdout)
        sinks = [self.client.stdin] if self.typed else []
        sinks += [self.screen] if self.shown and not self.ended else []
        readable, writable, _ = select.select(sources, sinks, [], wait)
        self._take(readable)
        self._give(writable)

    def _take(self, readable):
        if self.keyboard in readable:
            data = os.read(self.keyboard, 4096)
            self.typing = bool(data)
            self.typed += data
        if self.client.stdout in readable:
            data = os.read(self.client.stdout.fileno(), HELD_BYTES)
            self.showing = bool(data)
            if not self.ended:
                self.shown += data

    def _give(self, writable):
        # No more than a writable pipe takes without blocking.
        if self.client.stdin in writable and self.typed:
            try:
                del self.typed[
                    : os.write(self.client.stdin.fileno(), self.typed[: select.PIPE_BUF])
                ]
            except BrokenPipeError:
                self.typed.clear()
        if self.screen in writable and self.shown:
            with suppress(BlockingIOError):
                del self.shown[: os.write(self.screen, self.shown[: select.PIPE_BUF])]
        if not self.typing and not self.typed and not self.client.stdin.closed:
            self.client.stdin.close()
