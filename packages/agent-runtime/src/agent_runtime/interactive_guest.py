"""The interactive Claude guest: the pinned native client at a terminal of its own, confined.

It is the pilot's confinement (triage_containment) and opaque relay (pilot_guest) around another
client release, other volumes and a session that is conversed with. Nothing of the pilot's guest
and no login of this host is read, so the guest's client signs in on its own, and that sign-in is
the one thing a guest leaves for the next.

The pinned client is trusted with that login. What it is told to do is not: it has no tool, added
plugin or skill, and the guest holds it to one process, no host file and the relay. An
investigation gives it the two tools of interactive_channel and no other. The client takes tools
from an MCP server alone and may start no process, so the guest's first program is that server, on
the guest's own loopback; it passes each request to this host over the relay and decides nothing.
"""

import inspect
import json
import os
from dataclasses import replace
from functools import partial

from . import guest_releases, guest_terminal, managed_samples, managed_triage, pilot_guest
from . import managed_controls as controls
from . import triage_containment as containment
from .interactive_channel import NOT_SERVED, READS, TOOL_NAMES, TOOLS, Reads

CLIENT_VOLUME = "agent-runtime-claude-interactive-client"
LOGIN_VOLUME = "agent-runtime-claude-interactive-login"
ROUTE = "claude-code"
SERVER, SERVER_PORT = "triage", 3129
GUEST_TOOLS = tuple("mcp__%s__%s" % (SERVER, name) for name in TOOL_NAMES)
ENVIRONMENT = (
    *pilot_guest.ENVIRONMENT,
    "TERM=xterm-256color",
    "ENABLE_TOOL_SEARCH=false",
    "NO_PROXY=127.0.0.1",  # the tools' server is in the guest; everything else takes the relay
)
SESSION_SECONDS = 3600
# What a first start would otherwise ask at the terminal. None of it is kept after the guest.
FIRST_RUN = {
    "hasCompletedOnboarding": True,
    "theme": "dark",
    "projects": {"/": {"hasTrustDialogAccepted": True}},
}
ROWS, COLUMNS = 40, 80
# How long the client may show the accepted proposal, and then take to close.
CLOSING_SECONDS = 3
# How long it may take to ask for its two tools; without them it is given no task.
LISTING_SECONDS = 60

# The guest's first process: the pilot's keeper, with the client at a pseudo-terminal whose other
# end this process joins to the attach. The session report is asked of the same command in print
# mode, where the client describes it.
TERMINAL = r"""
import fcntl, select, struct, termios, time

def ask(tool, arguments):
    request = json.dumps({"tool": tool, "arguments": arguments}).encode() + b"\n"
    with socket.create_connection(("127.0.0.1", PROXY_PORT)) as connection:
        connection.sendall(b"CONNECT " + READS.encode() + b" HTTP/1.1\r\n\r\n" + request)
        received = b""
        while data := connection.recv(65536):
            received += data
    head, _, body = received.partition(b"\r\n\r\n")
    if not head.startswith(b"HTTP/1.1 200") or not body.endswith(b"\n"):
        raise OSError
    return json.loads(body)

def serve_tools(ready, events):
    # The client's one MCP server, a process of its own until the VM ends.
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    # The client moves a longer result to a file, which it has no tool to read, unless told this.
    whole = {"anthropic/maxResultSizeChars": 500000}
    offered = [{"name": tool["name"], "description": tool["description"],
                "inputSchema": tool["parameters"], "_meta": whole} for tool in TOOLS]

    def answered(method, given):
        # What the request is answered with, and whether it handed in the accepted proposal.
        if method == "initialize":
            return {"protocolVersion": given["protocolVersion"], "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER, "version": "1"}}, False
        if method == "tools/list":
            os.write(events, LISTED)
            return {"tools": offered}, False
        if method != "tools/call":
            return {}, False
        name = given["name"]
        try:
            answer, failed = ask(name, given.get("arguments")), False
        except (OSError, ValueError):
            answer, failed = NOT_SERVED, True
        text = answer if failed else json.dumps(answer)
        done = not failed and name == "triage_propose" and answer.get("accepted") is True
        return {"content": [{"type": "text", "text": text}], "isError": failed}, done

    class Tools(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def reply(self, status, body=b""):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.reply(405)

        do_DELETE = do_GET

        def do_POST(self):
            asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "id" not in asked:
                return self.reply(202)
            result, done = answered(asked["method"], asked.get("params") or {})
            self.reply(200, json.dumps({"jsonrpc": "2.0", "id": asked["id"], "result": result}).encode())
            if done:
                self.wfile.flush()
                time.sleep(CLOSING_SECONDS)  # for the client to say so on the screen
                os.write(events, ACCEPTED)

    server = ThreadingHTTPServer(("127.0.0.1", SERVER_PORT), Tools)
    os.close(ready)
    server.serve_forever()

def start_tools():
    # What the server tells of its client: LISTED and ACCEPTED. Returns once it listens.
    told, events = os.pipe()
    listening, ready = os.pipe()
    if not os.fork():
        try:
            for stream in (0, 1, 2):
                os.dup2(os.open(os.devnull, os.O_RDWR), stream)
            serve_tools(ready, events)
        finally:
            os._exit(1)
    os.close(events)
    os.close(ready)
    os.read(listening, 1)
    os.close(listening)
    return told

def first_prompt():
    # The host's first bytes, up to a NUL.
    task = bytearray()
    while (byte := os.read(0, 1)) not in (b"\0", b""):
        task += byte
    # A leading mark would make a command, a shell line or a file of it.
    return b" " + task if task[:1] in (b"/", b"!", b"@", b"#") else bytes(task)

def at_terminal(replica):
    # With tools the prompt is typed instead, once the client has them: it waits for none.
    if not TOOLS and (task := first_prompt()):
        sys.argv += ["--", task]
    os.setsid()
    fcntl.ioctl(replica, termios.TIOCSCTTY, 0)
    for stream in (0, 1, 2):
        os.dup2(replica, stream)

def carry_terminal(primary, worker, told, task):
    # What is typed reaches the terminal and what it shows comes back. A closed input is a closed
    # terminal, and ends the client; so does an accepted proposal, which is told by True.
    os.set_blocking(primary, False)
    typed, sources, accepted, partial = b"", [0, primary], False, b""
    due = []  # (when, what is typed then, or None to kill a client that did not get this far)
    if told is not None:
        sources.append(told)
        due.append((time.monotonic() + LISTING_SECONDS, None))
    try:
        while True:
            # Nothing is read while some still waits, so a slow client holds the typist back.
            wait = max(0, due[0][0] - time.monotonic()) if due else None
            ready, writable, _ = select.select(
                [primary] if typed else sources, [primary] if typed else [], [], wait
            )
            if due and time.monotonic() >= due[0][0]:
                keys = due.pop(0)[1]
                if keys is None:
                    os.kill(worker, signal.SIGKILL)
                else:
                    typed += keys
            if 0 in ready:
                sent = os.read(0, 4096)
                keys, size, partial = sized(partial + sent)
                typed += keys
                if size:  # the client is told by its terminal, and draws anew
                    fcntl.ioctl(primary, termios.TIOCSWINSZ, struct.pack("HHHH", *size, 0, 0))
                if not sent:
                    os.kill(worker, signal.SIGKILL)
                    sources, due = [primary], []
            if told in ready:
                said = os.read(told, 64)
                if ACCEPTED in said:
                    accepted, typed, sources = True, b"", [primary]
                    os.kill(worker, signal.SIGTERM)
                    due = [(time.monotonic() + CLOSING_SECONDS, None)]
                elif LISTED in said and task:
                    # Pasted, so that its lines stay one message, and sent as a person would.
                    now = time.monotonic()
                    due = [(now + 1, b"\x1b[200~" + task + b"\x1b[201~"), (now + 2, b"\r")]
                    task = b""
                elif not said:
                    sources.remove(told)
            if primary in writable:
                typed = typed[os.write(primary, typed):]
            if primary in ready:
                shown = os.read(primary, 65536)
                if not shown:
                    return accepted
                while shown:
                    shown = shown[os.write(1, shown):]
    except OSError:
        # Linux ends a terminal nothing holds with an error; any other failure loses the attach.
        # Either way the client is done, and what follows still saves its sign-in.
        os.kill(worker, signal.SIGKILL)  # an exited one is not yet reaped, so the id is its own
    return accepted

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
        told = start_tools() if TOOLS else None
        sys.argv.append("--print")
        report()
        sys.argv.pop()
        if told is not None and select.select([told], [], [], 0)[0]:
            os.read(told, 64)  # of the client that described its session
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
    accepted = carry_terminal(primary, worker, told, first_prompt() if TOOLS else b"")
    status = os.waitstatus_to_exitcode(os.waitpid(worker, 0)[1])
    carry_login("/tmp/claude", "/login")
    if accepted:  # ended from here, as it had nothing left to do
        sys.exit(0)
    sys.exit(status if status >= 0 else 128 - status)
"""


def unavailable():
    """Why the interactive Claude route cannot be used now, or None."""
    try:
        _require_prepared()
    except containment.ContainmentError as error:
        return str(error)
    return None


def prepare(version=None):
    """Install this published release, or the newest, into this route's own volumes.

    Returns its version. Only the operator may; it signs nothing in or out, and copies nothing
    from this host.
    """
    controls.require_operator()
    containment._require_installation()
    with guest_releases.download(ROUTE, version) as (release, client):
        volumes = CLIENT_VOLUME, LOGIN_VOLUME
        pilot_guest._run_installer(client, volumes, pilot_guest.INSTALL)
        guest_releases.record(ROUTE, release)
    return release.version


def sign_in(*, timeout=pilot_guest.SIGN_IN_SECONDS):
    """Let the operator sign this route's guest in, at their own terminal."""
    controls.require_operator()
    if not (os.isatty(0) and os.isatty(1)):
        raise containment.ContainmentError(
            "Sign-in denied: terminal-required; only you can sign in, by opening the client's "
            "address and typing the code it asks for. Run it yourself in a plain terminal."
        )
    _require_prepared()
    guest = replace(
        _guest(_program() + "keep(%r)\n" % guest_releases.installed(ROUTE).digest),
        channel=lambda name: pilot_guest._connection(name, pilot_guest.dial),
        converse=pilot_guest._attend,
    )
    with guest_releases.way_back(ROUTE):
        result = containment.run(pilot_guest.SIGN_IN, b"", timeout=timeout, guest=guest)
    if result.status:
        raise containment.ContainmentError(
            "Sign-in failed: the guest exited %d, with any reason the client gave above. Run it "
            "again; if it repeats, prepare the guest again." % result.status
        )


def command(model, effort, *, reads=False):
    """The client with every built-in tool, other MCP server, skill and customization off."""
    if reads:
        address = "http://127.0.0.1:%d/mcp" % SERVER_PORT
        # Offered whole from the first prompt on, and given the time a slow search takes.
        server = {"type": "http", "url": address, "alwaysLoad": True, "timeout": 600_000}
        # The safe mode takes no MCP server. Without it the client reads its configuration, which
        # each guest starts with none of, and the session it reports is still held to the two tools.
        tools = ("--mcp-config", json.dumps({"mcpServers": {SERVER: server}}))
        # Named, or a first start asks which mode to use: what is not allowed here is refused.
        tools += ("--permission-mode", "dontAsk", "--allowedTools", ",".join(GUEST_TOOLS))
    else:
        tools = ("--safe-mode",)
    chosen = ("claude", *tools, "--tools", "", "--strict-mcp-config", "--disable-slash-commands")
    return (*chosen, "--model", model, "--effort", effort)


def _launch(
    task,
    *,
    model,
    effort,
    control,
    channel,
    terminal=guest_terminal.Ends(),
    timeout=SESSION_SECONDS,
):
    """Hold one conversation between `terminal` and the pinned client in a guest.

    It is interactive_pi._launch for this client, with the same arguments: `task` is the first
    prompt, `control` the supervisor's hold and `channel` the supervised one. Its
    `require(account)`, given the email of the guest's own subscription login, withholds the task
    by raising. Returns once the VM is proven gone, and refuses with the reason when the guest does
    not show its login, its restrictions or a supervised connection.
    """
    if "\0" in task:
        raise ValueError("a task cannot hold a NUL byte")
    control.refuse_stopped()
    _require_prepared()
    said, size = [], (ROWS, COLUMNS)
    opened = guest_terminal.window(terminal.screen)
    if opened:
        # The client draws for the terminal it is joined to. One no viewer has opened yet can be 200
        # columns wide, which a phone cannot show.
        size = (opened[0], min(opened[1], 80))
    terminal = terminal._replace(size=opened)
    investigating = control.reads is not None

    def proven():
        control.refuse_stopped()
        report = pilot_guest._report(said)
        channel.require(_require_report(report, channel, investigating))

    hosts = pilot_guest.PROVIDER + ((READS,) if investigating else ())
    with guest_releases.way_back(ROUTE), Reads(control.reads) as served:

        def dial(destination):
            return served.connect() if destination == READS else channel.dial(destination)

        guest = replace(
            _guest(_keeper(size, reads=investigating)),
            report=said.append,
            channel=lambda name: control._carrying(
                pilot_guest._connection(name, dial, destinations=hosts)
            ),
            converse=partial(control.converse, terminal=terminal),
        )
        return containment.run(
            command(model, effort, reads=investigating),
            task.encode() + b"\0",
            timeout=timeout,
            handoff=proven,
            guest=guest,
            starting=channel.starting,
            ended=channel.ended,
        )


def _require_prepared():
    how = "with agent-dispatcher triage-interactive --prepare-claude"
    pilot_guest._require_prepared(CLIENT_VOLUME, LOGIN_VOLUME, how=how)


def _require_report(report, channel, investigating):
    """The guest's subscription email, once its login and session are what the route allows."""
    login = managed_triage.effective_login(report)
    email = managed_samples.subscription_login(login)
    if email is None:
        raise containment.ContainmentError(
            "Interactive Claude denied: login-unverified; the guest's client is not shown to be "
            "signed in to its own Claude subscription, so nothing was sent to it. Sign the guest "
            "in with agent-dispatcher triage-interactive --sign-in-claude."
        )
    if not _same_organization(login, channel.organization()):
        raise containment.ContainmentError(
            "Interactive Claude denied: organization-mismatched; the guest is signed in to another "
            "organization of the account than the quota readings are of, so nothing was sent to it. "
            "Sign it in to that one with agent-dispatcher triage-interactive --sign-in-claude."
        )
    allowed = (GUEST_TOOLS, (SERVER,)) if investigating else ()
    if not managed_triage._restricted(report, *allowed):
        raise containment.ContainmentError(
            "Interactive Claude denied: tools-unverified; the guest's client did not report a "
            "session with %s and no added plugin or API key, so nothing was sent to it. This "
            "version may not work here: install another with agent-dispatcher triage-interactive "
            "--prepare-claude VERSION."
            % ("the two triage tools alone" if investigating else "no tool, no MCP server")
        )
    return email


def _same_organization(login, billed):
    """Whether the login contradicts nothing the readings gave of who is billed since the review.

    An id tells two organizations of one name apart, so names count only where an id is missing.
    """
    if billed is None:  # the readings contradict each other
        return False
    for field, key in (("id", "orgId"), ("name", "orgName")):
        if None not in (billed[field], login.get(key)):
            return billed[field] == login[key]
    return True


def _program(reads=False):
    """The pilot's guard and keeper with what they use, for this route's guest to call."""
    functions = "\n".join(
        inspect.getsource(part)
        for part in (pilot_guest.unverified, pilot_guest.carry_login, guest_terminal.sized)
    )
    settings = {
        "READABLE": pilot_guest.READABLE,
        "WRITABLE": pilot_guest.WRITABLE,
        "PROBE_SECONDS": pilot_guest.PROBE_SECONDS,
        "PROXY_PORT": pilot_guest.PROXY_PORT,
        "SERVER": SERVER,
        "SERVER_PORT": SERVER_PORT,
        "READS": READS,
        "NOT_SERVED": NOT_SERVED,
        "TOOLS": TOOLS if reads else (),
        "CLOSING_SECONDS": CLOSING_SECONDS,
        "LISTING_SECONDS": LISTING_SECONDS,
        "LISTED": b"l",
        "ACCEPTED": b"a",
    }
    given = "".join("%s = %r\n" % setting for setting in settings.items())
    return containment.GUARD_LIBRARY + pilot_guest.KEEPER + given + functions + TERMINAL


def _keeper(size=(ROWS, COLUMNS), *, attest=True, reads=False):
    """The first process of a conversation's guest. Without `attest` it reports no session."""
    unasked = "" if attest else "report = lambda: None\n"
    digest = guest_releases.installed(ROUTE).digest
    call = "keep_terminal(%r, %r, %r)\n" % (digest, FIRST_RUN, size)
    return _program(reads) + unasked + call


def _guest(program):
    return containment.Guest(
        program=program,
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
    )
