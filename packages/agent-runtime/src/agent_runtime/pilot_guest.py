"""The one prepared Claude guest: its approved parts, its one connection and what it keeps.

The guest has no network interface. Its only way out is the relay below: a program in the guest
listens on the guest's own loopback and carries each connection over the streams of an attach
this host holds, and this host alone decides what is dialled. The bytes are passed through as
they are, so the client's TLS ends at the provider and no credential can be read on the way.
Losing this process closes those streams and every socket, and nothing else leads out.
"""

import hashlib
import inspect
import json
import os
import select
import socket
import stat
import struct
import subprocess
import threading
import time
import uuid
from contextlib import suppress
from dataclasses import replace
from typing import IO, cast

from . import managed_controls as controls
from . import triage_containment as containment

# The unmodified Claude Code release for the guest, by the checksum in the publisher's signed
# manifest (downloads.claude.ai/claude-code-releases/2.1.345/manifest.json, linux-arm64).
CLIENT_VERSION = "2.1.345"
CLIENT_DIGEST = "sha256:15c947b38f057fae24a172a02f236e5d08dab8377f2c7b152c41905f59975ac1"
# The guest's two volumes: the client, mounted read-only, and the login, the only state kept.
CLIENT_VOLUME = "agent-runtime-pilot-client"
LOGIN_VOLUME = "agent-runtime-pilot-login"
VOLUME_SIZES = {"CLIENT_VOLUME": "1G", "LOGIN_VOLUME": "64M"}
# Marks a volume this runtime created, so that no other is written into.
LABEL = "local.agent-runtime.pilot-guest"
PROXY_PORT = 3128
MEMORY = "2G"
ENVIRONMENT = (
    "HOME=/tmp/home",
    "CLAUDE_CONFIG_DIR=/tmp/claude",
    "HTTPS_PROXY=http://127.0.0.1:%d" % PROXY_PORT,
    # The client comes last, so that nothing in its volume can stand in for the guard's Python.
    "PATH=/usr/local/bin:/usr/bin:/bin:/client",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1",
    "DISABLE_AUTOUPDATER=1",
)
SIGN_IN = ("claude", "auth", "login", "--claudeai")
SIGN_IN_SECONDS = 600
INSTALL_SECONDS = 120
CONNECT_SECONDS = 20

# Where a signed-in Claude Code sends requests and exchanges or renews its login. Sign-in is
# completed in a browser on this host, so no guest needs the sign-in pages.
PROVIDER = ("api.anthropic.com:443", "platform.claude.com:443")

# One frame of the relay: which connection, what about it, and how many bytes follow.
FRAME = struct.Struct("!IBI")
READY, OPEN, OPENED, DATA, CLOSE = range(5)
# Above any read either end makes, so a longer frame is not the relay program's.
FRAME_BYTES = 65536
CONNECTIONS = 32
# How long a wait on a pipe goes before asking whether the supervisor is closing.
POLL_SECONDS = 0.1

# What the guest's worker may read and write beside what every worker may.
READABLE = ("/etc", "/proc", "/dev/urandom")
WRITABLE = ("/tmp", "/dev/null")
# How long the client has to answer one question about itself. The host waits BOOT_SECONDS for both.
PROBE_SECONDS = 10

# The guest's first process. It keeps the login volume out of the worker's reach: it copies the
# login into the tmpfs the worker can write, and copies the login alone back once the worker ends.
#
# Asked to, it first prints what the client says of itself: its login, and the session the very
# command about to run would give it. Each question is a process confined exactly as the worker is,
# and no connection exists yet: the host opens it only after this guest's verdict.
KEEPER = r"""
import hashlib, json, signal, stat
from contextlib import suppress

def refuse(verdict):
    # As guard() does: say why, and stay until the supervisor, which is still identifying this VM,
    # sends its byte or goes. A VM that ends first cannot be proven ended.
    print(verdict, flush=True)
    os.read(0, 1)
    sys.exit(1)

def asked(arguments, given, answer):
    reading, writing = os.pipe()
    source, sink = os.pipe()
    pid = os.fork()
    if not pid:
        try:
            os.dup2(source, 0)
            os.dup2(writing, 1)
            os.dup2(os.open(os.devnull, os.O_WRONLY), 2)
            os.close(sink)
            signal.alarm(PROBE_SECONDS)
            os.execv(restrict([], READABLE, WRITABLE), arguments)
        finally:
            os._exit(1)
    os.close(source)
    os.close(writing)
    try:
        with suppress(OSError):
            os.write(sink, given)
        os.close(sink)
        with os.fdopen(reading, "rb") as output:
            return answer(output)
    finally:
        os.kill(pid, signal.SIGKILL)  # an exited one is not yet reaped, so the id is still its own
        os.waitpid(pid, 0)

def session(output):
    # The client describes its session before it sends anything, so the first prompt is never sent.
    for line in output:
        message = json.loads(line)
        if message.get("subtype") == "init":
            return {key: message.get(key) for key in ("tools", "mcp_servers", "plugins", "apiKeySource")}

def report(probe=()):
    # `probe` turns a command that would converse into one that only describes its session.
    worker = sys.argv[1:]
    questions = (
        ("login", [worker[0], "auth", "status", "--json"], b"", json.load),
        ("session", [*worker, *probe, "--output-format", "stream-json", "--verbose"], b"x", session),
    )
    found = dict.fromkeys(("login", "session"))
    for name, arguments, given, answer in questions:
        with suppress(Exception):  # the host refuses what is not reported
            found[name] = asked(arguments, given, answer)
    print("report " + json.dumps(found), flush=True)

def keep(approved, attest=False):
    try:
        found = unverified("/client", "/login", approved)
        if found:
            refuse("guarantee-missing: " + ", ".join(found))
        for folder in ("/tmp/claude", "/tmp/home"):
            os.mkdir(folder, 0o700)
        carry_login("/login", "/tmp/claude")
        if attest:
            report()
        worker = os.fork()
    except Exception as error:
        refuse("guard-failed: " + type(error).__name__)
    if not worker:
        guard(readable=READABLE, writable=WRITABLE)
    status = os.waitstatus_to_exitcode(os.waitpid(worker, 0)[1])
    carry_login("/tmp/claude", "/login")  # whatever its status: a renewed token is kept
    sys.exit(status if status >= 0 else 128 - status)
"""

# Runs as root in an offline guest of its own, with the approved client on its stdin.
INSTALL = r"""
import os, shutil, sys
if os.path.exists("/client/claude"):
    os.remove("/client/claude")
with open("/client/claude", "wb") as file:
    shutil.copyfileobj(sys.stdin.buffer, file, 1 << 20)
    file.flush()
    os.fsync(file.fileno())
os.chmod("/client/claude", 0o555)
os.chmod("/login", 0o700)
os.chown("/login", 65534, 65534)
print("installed", flush=True)
"""

# The guest's end. It refuses nothing but what is not a CONNECT: the host decides the rest.
RELAY = r"""
import os, socket, struct, sys, threading

FRAME = struct.Struct("!IBI")
out, sending = sys.stdout.buffer, threading.Lock()
connections, answers = {}, {}

def send(stream, kind, data=b""):
    with sending:
        out.write(FRAME.pack(stream, kind, len(data)) + data)
        out.flush()

def end(stream):
    connection = connections.pop(stream, None)
    if connection:
        try:
            connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

def refuse(connection, answer):
    connection.sendall(b"HTTP/1.1 " + answer + b"\r\nContent-Length: 0\r\n\r\n")

def serve(stream, connection):
    with connection:
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                data = connection.recv(4096)
                if not data or len(head) > 8192:
                    return
                head += data
            head, _, early = head.partition(b"\r\n\r\n")
            request = head.split(b"\r\n")[0].split(b" ")
            if len(request) != 3 or request[0] != b"CONNECT":
                return refuse(connection, b"403 Forbidden")
            connections[stream] = connection
            answered = answers[stream] = threading.Event()
            send(stream, 1, request[1])
            answered.wait()
            if stream not in connections:
                return refuse(connection, b"403 Forbidden")
            connection.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            data = early or connection.recv(65536)
            while data:
                send(stream, 3, data)
                data = connection.recv(65536)
            send(stream, 4)
        except OSError:
            pass
        finally:
            connections.pop(stream, None)

def accept(listener):
    stream = 0
    while True:
        stream += 1
        threading.Thread(target=serve, args=(stream, listener.accept()[0]), daemon=True).start()

listener = socket.create_server(("127.0.0.1", int(sys.argv[1])))
send(0, 0, str(listener.getsockname()[1]).encode())
threading.Thread(target=accept, args=(listener,), daemon=True).start()
while True:
    header = sys.stdin.buffer.read(FRAME.size)
    if len(header) < FRAME.size:
        break
    stream, kind, length = FRAME.unpack(header)
    data = sys.stdin.buffer.read(length)
    if kind == 3 and stream in connections:
        try:
            connections[stream].sendall(data)
        except OSError:
            end(stream)
    elif kind in (2, 4):
        answered = answers.pop(stream, None)
        if kind == 4 and answered:
            connections.pop(stream, None)  # never opened: its thread still owes a refusal
        elif kind == 4:
            end(stream)
        if answered:
            answered.set()
os._exit(0)  # the supervisor is gone: close the listener and every connection with it
"""


# The two functions below also run in the guest, from their own source: they use only what the
# guest program imports and refer to nothing else in this module.
def unverified(client, login, digest):
    """Name each prepared part that is not the approved one.

    The client volume holds the approved binary and nothing else. The login volume holds login
    files and nothing else, so no setting, hook or history reaches a guest through it.
    """
    found = []
    try:
        with open(os.path.join(client, "claude"), "rb") as program:
            same = "sha256:" + hashlib.file_digest(program, "sha256").hexdigest() == digest
        if not same or set(os.listdir(client)) - {"claude", "lost+found"}:
            found.append("client")
    except OSError:
        found.append("client")
    files = {".credentials.json", ".credentials.json.new", ".claude.json", ".claude.json.new"}
    if set(os.listdir(login)) - files - {"lost+found"}:
        found.append("login-state")
    return found


def carry_login(source, target):
    """Copy the client's two login objects, and nothing else, between configuration directories.

    What the source no longer has is removed from the target, as after a logout. A file that
    cannot be read as the client wrote it leaves the target's as it was.
    """
    for name, field in ((".credentials.json", "claudeAiOauth"), (".claude.json", "oauthAccount")):
        kept = os.path.join(target, name)
        try:
            # Neither a link out of the directory nor a pipe that never ends is followed.
            opened = os.open(
                os.path.join(source, name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            )
            with os.fdopen(opened, "rb") as file:
                if not stat.S_ISREG(os.fstat(opened).st_mode):
                    continue
                value = json.loads(file.read(1_000_000)).get(field)
        except FileNotFoundError:
            value = None
        except (OSError, ValueError, AttributeError):
            continue
        if value is None:
            with suppress(FileNotFoundError):
                os.remove(kept)
            continue
        # Replaced whole, so that a guest stopped midway leaves the earlier login.
        written = os.open(kept + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(written, "w") as file:
            json.dump({field: value}, file)
            file.flush()
            os.fsync(written)
        os.replace(kept + ".new", kept)


def dial(destination):
    """A connection from this host to an approved destination; the guest resolves no name."""
    host, port = destination.rsplit(":", 1)
    connection = socket.create_connection((host, int(port)), timeout=CONNECT_SECONDS)
    connection.settimeout(None)
    return connection


def run(reservation_id, argv, payload, *, timeout):
    """Run the attempt the pool claimed as `reservation_id` in the prepared guest.

    It takes no callback or label of its caller. The pool says whether these very bytes and this
    command were claimed, and the runtime's own record and handoff check go with the launch.
    Refuses before anything of a guest is touched.
    """
    from . import managed_triage  # which imports this module

    argv, payload = tuple(argv), bytes(payload)  # what is judged is what is sent
    journal = managed_triage._claimed_journal(reservation_id, argv, payload)
    return _launch(argv, payload, timeout=timeout, **journal)


def _launch(argv, payload, *, timeout, handoff=None, **journal):
    """containment.run in the prepared guest, whose one connection is to the provider.

    `handoff(report)`, when given, is called before anything is sent with what the client in this
    very guest says of itself: `login`, its `auth status --json`, and `session`, the tools, MCP
    servers, plugins and key source of `argv`'s own session. None stands for what it did not say.

    Refuses as it does, and as `guest-unprepared` when prepare() has not run here.
    """
    _require_prepared()
    guest, said = _guest(attest=handoff is not None), []
    if handoff:
        guest = replace(guest, report=said.append)
        journal["handoff"] = lambda: handoff(_report(said))
    return containment.run(argv, payload, timeout=timeout, guest=guest, **journal)


def _report(said):
    """The guest's report as it printed it, or None when it printed none that can be read."""
    with suppress(IndexError, ValueError, RecursionError):
        return json.loads(said[0])
    return None


def ready():
    """Whether this is an approved installation whose guest the operator has prepared."""
    try:
        _require_prepared()
    except containment.ContainmentError:
        return False
    return True


def sign_in(*, timeout=SIGN_IN_SECONDS):
    """Let the operator sign the guest's client in, at their own terminal.

    The client prints the address to open on this host and waits for the code the browser shows.
    Nothing here opens it, reads the code or supplies one.
    """
    _sign_in(timeout, (CLIENT_VOLUME, LOGIN_VOLUME))


def _sign_in(timeout, volumes):
    controls.require_operator()
    if not (os.isatty(0) and os.isatty(1)):
        raise containment.ContainmentError(
            "Sign-in denied: terminal-required; only you can sign in, by opening the client's "
            "address and typing the code it asks for. Run it yourself in a plain terminal."
        )
    _require_prepared(volumes)
    attended = replace(_guest(volumes=volumes), converse=_attend)
    result = containment.run(SIGN_IN, b"", timeout=timeout, guest=attended)
    if result.status:
        raise containment.ContainmentError(
            "Sign-in failed: the guest exited %d, with any reason the client gave above. Run it "
            "again; if it repeats, prepare the guest again." % result.status
        )


def prepare(client):
    """Install the approved client, read from the file `client`, and create the login volume.

    Only the operator may; it signs nothing in and copies nothing else from this host.
    """
    _prepare(client, (CLIENT_VOLUME, LOGIN_VOLUME))


def _prepare(client, volumes):
    controls.require_operator()
    containment._require_installation()
    with open(client, "rb") as program:
        if "sha256:" + hashlib.file_digest(program, "sha256").hexdigest() != CLIENT_DIGEST:
            raise containment.ContainmentError(
                "Preparation denied: client-unverified; %s is not Claude Code %s for linux-arm64. "
                "Give it that published binary, unmodified." % (client, CLIENT_VERSION)
            )
        for volume, size in zip(volumes, VOLUME_SIZES.values(), strict=True):
            _ensure_volume(volume, size)
        program.seek(0)
        command = [containment.CONTAINER, "run", "--rm", "--interactive"]
        name = "pilot-install-" + uuid.uuid4().hex
        command += ["--name", name, "--network", "none", "--no-dns"]
        command += ["--read-only", "--cap-drop", "ALL", "--cap-add", "CHOWN", "--cap-add", "FOWNER"]
        command += ["--volume", volumes[0] + ":/client", "--volume", volumes[1] + ":/login"]
        command += [containment.IMAGE, "python3", "-I", "-S", "-c", INSTALL]
        try:
            installed = subprocess.run(
                command,
                stdin=program,
                capture_output=True,
                env=containment._environment(),
                timeout=INSTALL_SECONDS,
            )
        except subprocess.TimeoutExpired:
            installed = None
            with suppress(containment.ContainmentError):
                containment._container("delete", "--force", name)
    if installed is None or installed.returncode or installed.stdout.split()[-1:] != [b"installed"]:
        raise containment.ContainmentError(
            "Preparation failed: client-not-installed; check `container system status`, make sure "
            "no guest is running, and run it again."
        )


def _volume(name):
    """The labels of the volume `name`, or None when there is none."""
    found = containment._container("volume", "inspect", name)
    if found.returncode:
        return None
    with suppress(ValueError, LookupError, TypeError, AttributeError):
        return json.loads(found.stdout)[0]["configuration"].get("labels") or {}
    return {}


def _ensure_volume(name, size):
    labels = _volume(name)
    if labels is None:
        created = containment._container(
            "volume", "create", "--label", LABEL + "=1", "-s", size, name
        )
        labels = None if created.returncode else _volume(name)
    if not labels or LABEL not in labels:
        raise containment.ContainmentError(
            "Preparation failed: volume-unavailable; %s could not be created, or something else "
            "made it. Check `container volume inspect %s` and remove or rename it." % (name, name)
        )


def _require_prepared(volumes=None):
    containment._require_installation()  # before the command is asked anything else
    for name in volumes or (CLIENT_VOLUME, LOGIN_VOLUME):
        if LABEL not in (_volume(name) or {}):
            raise containment.ContainmentError(
                "Triage attempt denied: guest-unprepared; %s is not a volume this runtime "
                "prepared. Prepare the guest as the agent-dispatcher README describes." % name
            )


def _keeper(attest=False):
    functions = "\n".join(inspect.getsource(part) for part in (unverified, carry_login))
    settings = "READABLE, WRITABLE, PROBE_SECONDS = %r, %r, %r\n" % (
        READABLE,
        WRITABLE,
        PROBE_SECONDS,
    )
    program = containment.GUARD_LIBRARY + KEEPER + settings + functions
    return program + "keep(%r, %r)\n" % (CLIENT_DIGEST, attest)


def restricted(report):
    """Whether the client's own account of the session it would run leaves it nothing to act with.

    Its flags are not taken for it, and neither is anything a model says: no tool, no MCP server,
    no plugin but the client's own and no API key.
    """
    session = report.get("session") if isinstance(report, dict) else None
    if not isinstance(session, dict):
        return False
    plugins = session.get("plugins")
    return (
        session.get("tools") == []
        and session.get("mcp_servers") == []
        and session.get("apiKeySource") == "none"
        and isinstance(plugins, list)
        and all(isinstance(plugin, dict) and plugin.get("path") == "builtin" for plugin in plugins)
    )


def _guest(*, attest=False, volumes=None):
    return _recipe(_keeper(attest), volumes or (CLIENT_VOLUME, LOGIN_VOLUME), ENVIRONMENT)


def _recipe(program, volumes, environment):
    """A guest with the client, the login, a temporary directory and the one opaque connection."""
    client, login = volumes
    return containment.Guest(
        program=program,
        options=(
            "--tmpfs",
            "/tmp",
            "--volume",
            client + ":/client:ro",
            "--volume",
            login + ":/login",
            "--memory",
            MEMORY,
            *(word for variable in environment for word in ("--env", variable)),
        ),
        mounts=(
            ("tmpfs", "/tmp"),
            ("volume", "/client", client, True),
            ("volume", "/login", login, False),
        ),
        environment=environment,
        channel=_connection,
    )


def _connection(name):
    command = [containment.CONTAINER, "exec", "--interactive", "--user", containment.USER, name]
    command += ["python3", "-I", "-S", "-c", RELAY, str(PROXY_PORT)]
    return Relay(command, dial, env=containment._environment())


def _attend(client, data, timeout):
    """Join the operator's terminal to the guest until its client ends."""
    deadline = time.monotonic() + timeout
    client.stdin.write(data)  # the line the guard waits for
    sources = [0, client.stdout]
    while True:
        left = deadline - time.monotonic()
        ready = select.select(sources, [], [], left)[0] if left > 0 else []
        if not ready:
            raise subprocess.TimeoutExpired(client.args, timeout)
        if 0 in ready:
            typed = os.read(0, 4096)
            if not typed:
                sources.remove(0)
            with suppress(BrokenPipeError):
                if typed:
                    client.stdin.write(typed)
                else:
                    client.stdin.close()
        if client.stdout in ready:
            shown = os.read(client.stdout.fileno(), 65536)
            if not shown:
                break
            os.write(1, shown)
    client.wait(max(0, deadline - time.monotonic()))
    return b""


class Relay:
    """This host's end of one guest's connection, open for as long as it is entered.

    `command` runs the guest's relay program with its stdin and stdout joined to this process.
    `dial(destination)` returns a connected socket; only a destination in PROVIDER is ever asked.
    """

    def __init__(self, command, dial, *, env=None):
        self._command, self._dial, self._env = command, dial, env
        # A stream's socket, or None while it is being dialled.
        self._sockets, self._lock, self._sending = {}, threading.Lock(), threading.Lock()
        self.port, self._pumping, self._closed, self._cut = 0, None, False, False
        self._process: subprocess.Popen[bytes]
        self._input: IO[bytes]
        self._output: IO[bytes]

    def __enter__(self):
        # Unbuffered, so that no read or write holds a lock that closing would have to wait for.
        self._process = subprocess.Popen(
            self._command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=self._env,
            bufsize=0,
        )
        self._input = cast("IO[bytes]", self._process.stdin)
        self._output = cast("IO[bytes]", self._process.stdout)
        frame = self._read(time.monotonic() + containment.BOOT_SECONDS)
        if not frame or frame[1] != READY:
            self.__exit__()
            raise containment.ContainmentError(
                "Triage attempt denied: relay-unavailable; the guest's only connection did not "
                "start. Check the approved image and service before retrying."
            )
        self.port = int(frame[2])
        self._pumping = threading.Thread(target=self._pump, daemon=True)
        self._pumping.start()
        return self

    def __exit__(self, *exc):
        self._closed = True
        self._drop_all()
        if self._pumping:
            self._pumping.join()
        with self._sending, suppress(OSError):
            self._input.close()  # the guest's program ends on this
        try:
            self._process.wait(containment.EXIT_SECONDS)
        except subprocess.TimeoutExpired:
            self._process.kill()  # the attach client only; the VM's end closes the program's
            self._process.wait()
        self._output.close()

    def cut(self):
        """Drop every connection and open no other, from any thread; the relay itself stays."""
        with self._lock:
            self._cut = True
        self._drop_all()

    def _read_exactly(self, length, deadline):
        """`length` bytes from the guest, or None once they cannot come or closing has begun."""
        data = bytearray()
        while len(data) < length:
            if self._closed or (deadline and time.monotonic() > deadline):
                return None
            if select.select([self._output], [], [], POLL_SECONDS)[0]:
                chunk = os.read(self._output.fileno(), length - len(data))
                if not chunk:
                    return None
                data += chunk
        return bytes(data)

    def _read(self, deadline=None):
        """The next frame from the guest, or None once there is no other."""
        header = self._read_exactly(FRAME.size, deadline)
        if header is None:
            return None
        stream, kind, length = FRAME.unpack(header)
        if length > FRAME_BYTES:
            return None
        data = self._read_exactly(length, deadline)
        return None if data is None else (stream, kind, data)

    def _pump(self):
        with suppress(OSError, ValueError):
            while frame := self._read():
                stream, kind, data = frame
                if kind == OPEN:
                    self._request(stream, data.decode("ascii", errors="replace"))
                    continue
                with self._lock:
                    connection = (
                        self._sockets.pop(stream, None)
                        if kind == CLOSE
                        else self._sockets.get(stream)
                    )
                if connection is None:
                    continue
                if kind == CLOSE:
                    self._drop(connection)
                elif kind == DATA:
                    try:
                        connection.sendall(data)
                    except OSError:
                        self._drop(connection)
        # A guest that stops making sense keeps no connection.
        self._drop_all()

    def _request(self, stream, destination):
        """Dial an approved destination for `stream`, or say that there is no connection."""
        with self._lock:
            allowed = (
                not self._cut
                and destination in PROVIDER
                and stream not in self._sockets
                and len(self._sockets) < CONNECTIONS
            )
            if allowed:
                self._sockets[stream] = None
        if allowed:
            threading.Thread(target=self._carry, args=(stream, destination), daemon=True).start()
        else:
            self._send(stream, CLOSE)

    def _carry(self, stream, destination):
        connection = None
        with suppress(OSError):
            connection = self._dial(destination)
        with self._lock:
            wanted = not (self._closed or self._cut) and stream in self._sockets
            if wanted and connection:
                self._sockets[stream] = connection
        if connection and wanted:
            self._send(stream, OPENED)
            with suppress(OSError):
                while data := connection.recv(FRAME_BYTES):
                    self._send(stream, DATA, data)
        with self._lock:
            self._sockets.pop(stream, None)
        self._send(stream, CLOSE)
        if connection:
            connection.close()

    def _send(self, stream, kind, data=b""):
        pending = memoryview(FRAME.pack(stream, kind, len(data)) + data)
        with self._sending, suppress(OSError, ValueError):
            pipe = self._input.fileno()
            while pending and not self._closed:
                # A writable pipe takes this much without blocking, so closing is never waited on.
                if select.select([], [pipe], [], POLL_SECONDS)[1]:
                    pending = pending[os.write(pipe, pending[: select.PIPE_BUF]) :]

    def _drop_all(self):
        with self._lock:
            connections = [connection for connection in self._sockets.values() if connection]
        for connection in connections:
            self._drop(connection)

    @staticmethod
    def _drop(connection):
        # Shut down first: it wakes the thread reading, which then closes.
        with suppress(OSError):
            connection.shutdown(socket.SHUT_RDWR)
