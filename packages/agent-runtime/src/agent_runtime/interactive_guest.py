"""The interactive Claude guest: the pinned native client at a terminal of its own, confined.

It is the pilot's confinement (triage_containment) and opaque relay (pilot_guest) around another
client release, other volumes and a session that is conversed with. Nothing of the pilot's guest
and no login of this host is read, so the guest's client signs in on its own, and that sign-in is
the one thing a guest leaves for the next.

The pinned client is trusted with that login. What it is told to do is not: it has no tool, MCP
server, added plugin or skill, and the guest holds it to one process, no host file and the relay.

The route is closed: CLEARED stays False until an independent review has cleared it for a real
sign-in and use. No argument, environment variable or configuration stands for that review.
Nothing installed launches it: interactive_launch asks only why it is closed.
"""

import inspect
import os
import threading
from contextlib import suppress
from dataclasses import replace
from functools import partial

from . import guest_terminal, managed_samples, managed_triage, pilot_guest
from . import managed_controls as controls
from . import triage_containment as containment

# The unmodified Claude Code release for the guest, by the checksum in the publisher's signed
# manifest (downloads.claude.ai/claude-code-releases/2.1.357/manifest.json, linux-arm64). It is
# pinned for checks against local stand-ins; being newer than the pilot's clears nothing.
CLIENT_VERSION = "2.1.357"
CLIENT_DIGEST = "sha256:24c6673a7169401174a57bda888e38ed27fa0d8823b6214db9c90d907b285754"
CLIENT_VOLUME = "agent-runtime-claude-interactive-client"
LOGIN_VOLUME = "agent-runtime-claude-interactive-login"
CLEARED = False
ENVIRONMENT = (*pilot_guest.ENVIRONMENT, "TERM=xterm-256color")
SESSION_SECONDS = 3600
# What a first start would otherwise ask at the terminal. None of it is kept after the guest.
FIRST_RUN = {
    "hasCompletedOnboarding": True,
    "theme": "dark",
    "projects": {"/": {"hasTrustDialogAccepted": True}},
}
ROWS, COLUMNS = 40, 120

# The guest's first process: the pilot's keeper, with the client at a pseudo-terminal whose other
# end this process joins to the attach. The session report is asked of the same command in print
# mode, where the client describes it.
TERMINAL = r"""
import fcntl, select, struct, termios

def at_terminal(replica):
    os.setsid()
    fcntl.ioctl(replica, termios.TIOCSCTTY, 0)
    for stream in (0, 1, 2):
        os.dup2(replica, stream)

def carry_terminal(primary, worker):
    # What is typed reaches the terminal and what it shows comes back. A closed input is a closed
    # terminal, and ends the client.
    os.set_blocking(primary, False)
    typed, sources = b"", [0, primary]
    try:
        while True:
            # Nothing is read while some still waits, so a slow client holds the typist back.
            ready, writable, _ = select.select(
                [primary] if typed else sources, [primary] if typed else [], []
            )
            if 0 in ready:
                typed = os.read(0, 4096)
                if not typed:
                    os.kill(worker, signal.SIGKILL)
                    sources = [primary]
            if primary in writable:
                typed = typed[os.write(primary, typed):]
            if primary in ready:
                shown = os.read(primary, 65536)
                if not shown:
                    return
                while shown:
                    shown = shown[os.write(1, shown):]
    except OSError:
        # Linux ends a terminal nothing holds with an error; any other failure loses the attach.
        # Either way the client is done, and what follows still saves its sign-in.
        os.kill(worker, signal.SIGKILL)  # an exited one is not yet reaped, so the id is its own

def settle(first_run):
    path = "/tmp/claude/.claude.json"
    state = {}
    with suppress(OSError, ValueError):
        with open(path) as file:
            state = json.load(file)
    with open(path, "w") as file:
        json.dump({**first_run, **state}, file)

def keep_terminal(approved, first_run, size):
    try:
        found = unverified("/client", "/login", approved)
        if found:
            refuse("guarantee-missing: " + ", ".join(found))
        for folder in ("/tmp/claude", "/tmp/home"):
            os.mkdir(folder, 0o700)
        carry_login("/login", "/tmp/claude")
        sys.argv.append("--print")
        report()
        sys.argv.pop()
        settle(first_run)
        primary, replica = os.openpty()
        fcntl.ioctl(replica, termios.TIOCSWINSZ, struct.pack("HHHH", *size, 0, 0))
        started, starting = os.pipe()
        worker = os.fork()
    except Exception as error:
        refuse("guard-failed: " + type(error).__name__)
    if not worker:
        os.close(primary)
        os.close(started)
        guard(readable=READABLE, writable=WRITABLE, ready=lambda: at_terminal(replica))
    os.close(replica)
    os.close(starting)
    os.read(started, 1)  # the supervisor's byte is the guard's to read; this ends once it has
    carry_terminal(primary, worker)
    status = os.waitstatus_to_exitcode(os.waitpid(worker, 0)[1])
    carry_login("/tmp/claude", "/login")
    sys.exit(status if status >= 0 else 128 - status)
"""


class Supervised:
    """A guest's one connection, cut and the guest ended as soon as `stop` is set."""

    def __init__(self, relay, name, stop):
        self.relay, self.name, self.stop = relay, name, stop
        self._left = threading.Event()
        self._watching = threading.Thread(target=self._watch, daemon=True)

    def __enter__(self):
        self.relay.__enter__()
        self._watching.start()
        return self.relay

    def __exit__(self, *exc):
        self._left.set()
        self._watching.join()
        self.relay.__exit__()

    def _watch(self):
        while not self._left.is_set():
            if self.stop.wait(pilot_guest.POLL_SECONDS):
                self.relay.__exit__()  # the connection first, whatever the service then says
                with suppress(containment.ContainmentError):  # the VM's end is proven by run()
                    containment._container("kill", self.name)
                return


def unavailable():
    """Why the interactive Claude route cannot be used now, or None."""
    try:
        _require_cleared()
        _require_prepared()
    except containment.ContainmentError as error:
        return str(error)
    return None


def prepare(client):
    """Install the pinned release, read from the file `client`, into this route's own volumes.

    Only the operator may; it signs nothing in and copies nothing else from this host.
    """
    controls.require_operator()
    containment._require_installation()
    pilot_guest._install(client, CLIENT_VERSION, CLIENT_DIGEST, CLIENT_VOLUME, LOGIN_VOLUME)


def sign_in(*, timeout=pilot_guest.SIGN_IN_SECONDS):
    """Let the operator sign this route's guest in, at their own terminal."""
    controls.require_operator()
    _require_cleared()
    if not (os.isatty(0) and os.isatty(1)):
        raise containment.ContainmentError(
            "Sign-in denied: terminal-required; only you can sign in, by opening the client's "
            "address and typing the code it asks for. Run it yourself in a plain terminal."
        )
    _require_prepared()
    stop = threading.Event()
    keeper = _program() + "keep(%r)\n" % CLIENT_DIGEST
    guest = replace(
        _guest(dial=pilot_guest.dial, stop=stop, converse=pilot_guest._attend), program=keeper
    )
    result = containment.run(pilot_guest.SIGN_IN, b"", timeout=timeout, guest=guest)
    if result.status:
        raise containment.ContainmentError(
            "Sign-in failed: the guest exited %d, with any reason the client gave above. Run it "
            "again; if it repeats, prepare the guest again." % result.status
        )


def command(model, effort):
    """The client with every tool, MCP server, skill and customization off."""
    return (
        "claude",
        "--safe-mode",
        "--tools",
        "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--model",
        model,
        "--effort",
        effort,
    )


def run(
    model,
    effort,
    *,
    stop,
    channel,
    converse=None,
    terminal=(0, 1),
    timeout=SESSION_SECONDS,
):
    """One conversation in a disposable guest, returned only once its VM is proven gone.

    `terminal` is the descriptors (keyboard, screen) it is held between, through guest_terminal,
    which decides what of either side reaches the other. The caller sets up its own terminal.
    `converse(client, data, timeout)` takes their place in checks against stand-ins: it gets the
    client's own streams, which are not safe to display. Setting `stop`, from any thread, cuts the
    provider connection and ends the guest.

    `channel` is the supervised one (interactive_triage.Supervised) and has no default: every
    connection goes through its `dial`, the VM is recorded by its `starting` before it is asked for
    and by its `ended` once it exited, and its `require(account)`, given the email of the guest's
    own subscription login before anything is typed, withholds it all by raising. Refuses with the
    reason while the route is closed, or once the guest does
    not show its login, its restrictions or a supervised connection.
    """
    _require_cleared()
    _require_prepared()
    said, size = [], (ROWS, COLUMNS)
    if converse is None:
        keyboard, screen = terminal
        with suppress(OSError):  # the client draws for the terminal it is joined to
            size = tuple(reversed(os.get_terminal_size(screen)))
        converse = partial(_converse, keyboard=keyboard, screen=screen, stop=stop)
    guest = _guest(dial=channel.dial, stop=stop, converse=converse, size=size)

    def withheld():
        if stop.is_set():
            raise containment.ContainmentError(
                "Interactive Claude denied: stopped; its supervisor stopped it before anything was "
                "typed. Review the assignment again to start another."
            )
        channel.require(_require_report(pilot_guest._report(said)))

    return containment.run(
        command(model, effort),
        b"",
        timeout=timeout,
        handoff=withheld,
        guest=replace(guest, report=said.append),
        starting=channel.starting,
        ended=channel.ended,
    )


def _converse(client, data, timeout, *, keyboard, screen, stop):
    guest_terminal.converse(
        client, data, timeout, keyboard=keyboard, screen=screen, stopped=stop.is_set
    )
    if stop.is_set():  # never a session that ended well, whatever the attach client says
        raise containment.ContainmentError(
            "Interactive Claude ended: stopped; its supervisor stopped it. Nothing is sent or "
            "relaunched; review a new assignment to start another."
        )
    return b""


def _require_cleared():
    if not CLEARED:
        raise containment.ContainmentError(
            "Interactive Claude denied: clearance-pending; no independent review has cleared this "
            "route for a real sign-in or use, and no setting opens it. Claude Code %s is pinned for "
            "checks against local stand-ins only. Use agent-dispatcher triage-one --evidence-only "
            "until a reviewed release of agent-runtime clears it." % CLIENT_VERSION
        )


def _require_prepared():
    pilot_guest._require_prepared(CLIENT_VOLUME, LOGIN_VOLUME)


def _require_report(report):
    """The guest's subscription email, once its login and session are what the route allows."""
    email = managed_samples.subscription_login(managed_triage.effective_login(report))
    if email is None:
        raise containment.ContainmentError(
            "Interactive Claude denied: login-unverified; the guest's client is not shown to be "
            "signed in to its own Claude subscription, so nothing was typed to it. Sign the guest "
            "in again with interactive_guest.sign_in."
        )
    if not managed_triage._restricted(report):
        raise containment.ContainmentError(
            "Interactive Claude denied: tools-unverified; the guest's client did not report a "
            "session with no tool, MCP server, added plugin or API key, so nothing was typed to "
            "it. Prepare the guest again with the pinned release."
        )
    return email


def _program():
    """The pilot's guard and keeper with what they use, for this route's guest to call."""
    functions = "\n".join(
        inspect.getsource(part) for part in (pilot_guest.unverified, pilot_guest.carry_login)
    )
    settings = "READABLE, WRITABLE, PROBE_SECONDS = %r, %r, %r\n" % (
        pilot_guest.READABLE,
        pilot_guest.WRITABLE,
        pilot_guest.PROBE_SECONDS,
    )
    return containment.GUARD_LIBRARY + pilot_guest.KEEPER + settings + functions + TERMINAL


def _keeper(attest=True, size=(ROWS, COLUMNS)):
    """The first process of a conversation's guest. Without `attest` it reports no session."""
    unasked = "" if attest else "report = lambda: None\n"
    call = "keep_terminal(%r, %r, %r)\n" % (CLIENT_DIGEST, FIRST_RUN, size)
    return _program() + unasked + call


def _guest(*, dial, stop, converse, attest=True, size=(ROWS, COLUMNS)):
    return containment.Guest(
        program=_keeper(attest, size),
        options=(
            "--tmpfs",
            "/tmp",
            "--volume",
            CLIENT_VOLUME + ":/client:ro",
            "--volume",
            LOGIN_VOLUME + ":/login",
            "--memory",
            pilot_guest.MEMORY,
            *(word for variable in ENVIRONMENT for word in ("--env", variable)),
        ),
        mounts=(
            ("tmpfs", "/tmp"),
            ("volume", "/client", CLIENT_VOLUME, True),
            ("volume", "/login", LOGIN_VOLUME, False),
        ),
        environment=ENVIRONMENT,
        channel=lambda name: Supervised(pilot_guest._connection(name, dial), name, stop),
        converse=converse,
    )
