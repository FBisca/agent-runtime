"""The prepared Claude guest and its one connection, with local stand-ins; no provider is called.

The relay programs are the real ones, run on this host. The cases that boot real VMs are opt-in
(AGENT_RUNTIME_LIVE_VM=1): disposable guests with no network, a synthetic client and stand-in.
"""

import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from contextlib import suppress

import pytest
from agent_runtime import managed_controls, pilot_guest
from agent_runtime import triage_containment as containment
from test_triage_containment import (  # noqa: F401
    BOOTS,
    MAC,
    PRIVATE,
    VM,
    Journal,
    alive,
    containers,
    machine,
)

pytestmark = pytest.mark.integration

CONNECTION = pytest.mark.spec("Confined Claude connection")
HANDOFF = pytest.mark.spec("Attended Claude runner handoff")
PREPARATION = pytest.mark.spec("Reusable Claude guest preparation")
CLIENT = b"inert stand-in for the client"


class StandIn:
    """A local provider stand-in: it keeps what each connection sent and answers `pong`."""

    def __init__(self):
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.asked, self.received, self.closed = [], [], threading.Event()
        self.reply = b"pong"
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.answer, args=(connection,), daemon=True).start()

    def answer(self, connection):
        with connection, suppress(OSError):
            while data := connection.recv(65536):
                self.received.append(data)
                connection.sendall(self.reply)
        self.closed.set()

    def dial(self, destination):
        self.asked.append(destination)
        return socket.create_connection(self.listener.getsockname())


@pytest.fixture
def stand_in():
    provider = StandIn()
    yield provider
    provider.listener.close()


def relay_command():
    """The guest's relay program, run here on a port the kernel picks."""
    return [sys.executable, "-I", "-S", "-c", pilot_guest.RELAY, "0"]


def through(port, destination, request=None):
    """Ask the relay for `destination`; return its status line and the open connection.

    Where nothing answers, the line names the error and there is no connection.
    """
    try:
        connection = socket.create_connection(("127.0.0.1", port), timeout=5)
    except OSError as error:
        return type(error).__name__, None
    connection.sendall((request or "CONNECT %s HTTP/1.1\r\n\r\n" % destination).encode())
    head = b""
    while b"\r\n\r\n" not in head and (data := connection.recv(1)):
        head += data
    return head.split(b"\r\n")[0].decode(), connection


def status(port, destination, request=None):
    line, connection = through(port, destination, request)
    if connection:
        connection.close()
    return line


def settled(condition):
    """Whether `condition` holds within five seconds."""
    deadline = time.monotonic() + 5
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


@CONNECTION
@pytest.mark.parametrize("destination", ["api.anthropic.com:443", "platform.claude.com:443"])
def test_the_provider_path_reaches_the_stand_in_alone(stand_in, destination):
    # Not text and larger than one frame: the bytes pass through as they are.
    packet = bytes(range(256)) * 1024

    with pilot_guest.Relay(relay_command(), stand_in.dial) as relay:
        line, connection = through(relay.port, destination)
        assert line == "HTTP/1.1 200 Connection established"
        connection.sendall(packet)
        assert connection.recv(4) == b"pong"
        settled(lambda: len(b"".join(stand_in.received)) >= len(packet))
        connection.close()

    assert (stand_in.asked, b"".join(stand_in.received)) == ([destination], packet)


@CONNECTION
@pytest.mark.parametrize(
    "request_line",
    [
        "CONNECT example.com:443 HTTP/1.1",
        "CONNECT api.anthropic.com:80 HTTP/1.1",
        "CONNECT api.anthropic.com.example.com:443 HTTP/1.1",
        "CONNECT claude.ai:443 HTTP/1.1",
        "CONNECT 127.0.0.1:22 HTTP/1.1",
        "CONNECT localhost:443 HTTP/1.1",
        "CONNECT 192.168.64.1:22 HTTP/1.1",
        "CONNECT host.container.internal:443 HTTP/1.1",
        "GET http://api.anthropic.com/ HTTP/1.1",
    ],
)
def test_any_other_destination_is_refused_without_being_dialled(stand_in, request_line):
    with pilot_guest.Relay(relay_command(), stand_in.dial) as relay:
        answer = status(relay.port, None, request_line + "\r\n\r\n")

    assert (answer.split(" ")[1:2], stand_in.asked) == (["403"], [])


@CONNECTION
def test_the_supervisor_decides_the_destination_whatever_the_guest_sends(stand_in):
    # A guest that speaks the frames itself, without the relay program's own parsing.
    forged = (
        "import struct, sys\n"
        "def send(stream, kind, data):\n"
        "    sys.stdout.buffer.write(struct.pack('!IBI', stream, kind, len(data)) + data)\n"
        "    sys.stdout.buffer.flush()\n"
        "send(0, 0, b'1')\n"
        "send(1, 1, b'example.com:443')\n"
        "send(1, 3, b'private')\n"
        "send(2, 1, b'api.anthropic.com:443')\n"
        "sys.stdin.buffer.read()\n"
    )

    with pilot_guest.Relay([sys.executable, "-I", "-S", "-c", forged], stand_in.dial):
        settled(lambda: stand_in.asked)

    # The approved one, asked for after it, shows that the forged frames were read.
    assert (stand_in.asked, stand_in.received) == (["api.anthropic.com:443"], [])


@CONNECTION
def test_closing_the_supervisor_ends_every_connection_and_the_listener(stand_in):
    with pilot_guest.Relay(relay_command(), stand_in.dial) as relay:
        _, connection = through(relay.port, "api.anthropic.com:443")
        connection.sendall(b"ping")
        assert connection.recv(4) == b"pong"

    with connection:
        assert connection.recv(1) == b""
    assert stand_in.closed.wait(5)
    # The guest's relay program ends on losing its supervisor; give it the time to.
    settled(lambda: status(relay.port, "api.anthropic.com:443") == "ConnectionRefusedError")
    assert status(relay.port, "api.anthropic.com:443") == "ConnectionRefusedError"


# A guest that takes the first bytes of a reply and then reads nothing more.
STOPS_READING = r"""
import struct, sys, time
def send(stream, kind, data):
    sys.stdout.buffer.write(struct.pack('!IBI', stream, kind, len(data)) + data)
    sys.stdout.buffer.flush()
def read():
    stream, kind, length = struct.unpack('!IBI', sys.stdin.buffer.read(9))
    sys.stdin.buffer.read(length)
send(0, 0, b'1')
send(1, 1, b'api.anthropic.com:443')
read()  # opened
send(1, 3, b'ping')
read()  # the reply has started
send(2, 1, b'platform.claude.com:443')  # seen by the host as a second dial
time.sleep(10)
"""


@CONNECTION
def test_a_guest_that_stops_reading_cannot_keep_the_supervisor_open(stand_in, monkeypatch):
    stand_in.reply = b"x" * 8_000_000  # far more than every buffer on the way holds
    monkeypatch.setattr(containment, "EXIT_SECONDS", 1)
    command = [sys.executable, "-I", "-S", "-c", STOPS_READING]
    relay = pilot_guest.Relay(command, stand_in.dial).__enter__()
    assert settled(lambda: len(stand_in.asked) == 2)
    closing = threading.Thread(target=relay.__exit__, daemon=True)

    closing.start()
    closing.join(6)

    assert not closing.is_alive()


# A supervisor in a process of its own, so that it can be lost the hard way.
SUPERVISOR = r"""
import socket, sys, time
from agent_runtime import pilot_guest

dial = lambda destination: socket.create_connection(("127.0.0.1", int(sys.argv[1])))
command = [sys.executable, "-I", "-S", "-c", pilot_guest.RELAY, "0"]
with pilot_guest.Relay(command, dial) as relay:
    print(relay.port, flush=True)
    time.sleep(60)
"""


@CONNECTION
def test_a_supervisor_that_is_killed_leaves_no_path(stand_in):
    supervisor = subprocess.Popen(
        [sys.executable, "-c", SUPERVISOR, str(stand_in.listener.getsockname()[1])],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert supervisor.stdout
    try:
        port = int(supervisor.stdout.readline() or 0)
        line, connection = through(port, "api.anthropic.com:443")
        assert line == "HTTP/1.1 200 Connection established"
    finally:
        supervisor.kill()
        supervisor.wait(5)
        supervisor.stdout.close()

    with connection:
        assert connection.recv(1) == b""
    assert settled(lambda: status(port, "api.anthropic.com:443") == "ConnectionRefusedError")


def sha256(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def volumes(tmp_path, **files):
    """A client and a login volume as `prepare` leaves them, with `files` added by path."""
    for folder in ("client", "login", "client/lost+found", "login/lost+found"):
        (tmp_path / folder).mkdir()
    (tmp_path / "client" / "claude").write_bytes(CLIENT)
    for name, data in files.items():
        (tmp_path / name.replace("__", "/")).write_bytes(data)
    return str(tmp_path / "client"), str(tmp_path / "login")


@PREPARATION
def test_the_approved_client_and_login_state_are_verified(tmp_path):
    client, login = volumes(tmp_path, **{"login__.credentials.json": b"{}"})

    assert pilot_guest.unverified(client, login, sha256(CLIENT)) == []


@PREPARATION
@pytest.mark.parametrize(
    ("files", "approved", "reason"),
    [
        pytest.param({"client__claude": b"another"}, CLIENT, ["client"], id="client-substituted"),
        pytest.param({}, b"the release", ["client"], id="client-not-approved"),
        pytest.param({"client__rg": b"x"}, CLIENT, ["client"], id="extra-program"),
        pytest.param({"login__settings.json": b"{}"}, CLIENT, ["login-state"], id="settings"),
        pytest.param({"login__history.jsonl": b"{}"}, CLIENT, ["login-state"], id="history"),
    ],
)
def test_an_unverified_or_substituted_part_is_named(tmp_path, files, approved, reason):
    client, login = volumes(tmp_path, **files)

    assert pilot_guest.unverified(client, login, sha256(approved)) == reason


@PREPARATION
@pytest.mark.parametrize(
    ("stub", "verdict"),
    [
        pytest.param(
            "unverified = lambda *_: ['client']", "guarantee-missing: client", id="unverified"
        ),
        pytest.param(
            "unverified = lambda *_: 1 / 0", "guard-failed: ZeroDivisionError", id="fails"
        ),
        pytest.param(
            "unverified, carry_login = lambda *_: [], lambda *_: None\n"
            "os.mkdir, os.fork = lambda *_: None, lambda: 1 / 0",
            "guard-failed: ZeroDivisionError",
            id="cannot-start-the-worker",
        ),
    ],
)
def test_a_guest_that_refuses_stays_until_the_supervisor_has_identified_it(stub, verdict):
    # The guest's own first program, with what would make it refuse stood in.
    head, call = pilot_guest._keeper().rsplit("keep(", 1)
    guest = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", head + stub + "\nkeep(" + call],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    assert guest.stdin and guest.stdout
    try:
        assert guest.stdout.readline().strip() == verdict
        with pytest.raises(subprocess.TimeoutExpired):  # it must still be there to be seen
            guest.wait(0.5)

        guest.stdin.close()  # the supervisor has seen enough

        assert guest.wait(5) == 1
    finally:
        guest.kill()
        guest.wait(5)
        guest.stdout.close()


# A stand-in client that answers the two questions the guest asks, and stays on after the second, as
# one retrying a request it cannot send would.
ANSWERS = r"""
import json, sys, time
if sys.argv[1:] == ["auth", "status", "--json"]:
    print(json.dumps({"loggedIn": True, "email": "person@example.invalid"}))
elif sys.argv[1:] == ["--print", "--tools", "", "--output-format", "stream-json", "--verbose"]:
    print(json.dumps({"type": "system", "subtype": "ui_invalidate"}))
    session = {"tools": [], "mcp_servers": [], "plugins": [], "apiKeySource": "none", "cwd": "/"}
    print(json.dumps({"type": "system", "subtype": "init", **session}), flush=True)
    time.sleep(60)
"""
SAID = {
    "login": {"loggedIn": True, "email": "person@example.invalid"},
    "session": {"tools": [], "mcp_servers": [], "plugins": [], "apiKeySource": "none"},
}


@HANDOFF
@pytest.mark.parametrize(
    ("answers", "said"),
    [(ANSWERS, SAID), ("raise SystemExit(1)", {"login": None, "session": None})],
    ids=["answered", "client-fails"],
)
def test_the_guest_reports_what_its_client_says_of_the_command_about_to_run(
    tmp_path, answers, said
):
    client = tmp_path / "client"
    client.write_text("#!%s\n%s" % (sys.executable, answers))
    client.chmod(0o755)
    # The guest's own first program. Only the confinement, which needs its Linux, is stood in.
    head, call = pilot_guest._keeper(attest=True).rsplit("keep(", 1)
    stubs = (
        "restrict = lambda *_: %r\n"
        "unverified, carry_login = lambda *_: [], lambda *_: None\n"
        "guard, os.mkdir = lambda **_: os._exit(0), lambda *_: None\n" % str(client)
    )
    program = head + stubs + "keep(" + call

    guest = subprocess.run(
        [sys.executable, "-I", "-S", "-c", program, "claude", "--print", "--tools", ""],
        capture_output=True,
        text=True,
        timeout=8,
        env={**os.environ, "CLAUDE_CONFIG_DIR": "/tmp/claude"},
    )

    marker, _, line = guest.stdout.partition(" ")
    assert (marker, json.loads(line or "null")) == ("report", said), guest.stderr


# A client that is stopped while it renews its sign-in, which leaves its lock behind.
RENEWS = r"""
import os
kept = os.environ["CLAUDE_CONFIG_DIR"]
if not os.path.exists(kept + "/.credentials.json"):
    sys.exit("signed out")
if "--print" in sys.argv:
    os.mkdir(kept + "/.oauth_refresh.lock")
"""


@HANDOFF
def test_a_client_stopped_while_it_answers_leaves_nothing_to_the_one_that_works(tmp_path):
    client = tmp_path / "client"
    client.write_text("#!%s\nimport sys%s%s" % (sys.executable, RENEWS, ANSWERS))
    client.chmod(0o755)
    configuration(tmp_path / "login")
    head, call = pilot_guest._keeper(attest=True).rsplit("keep(", 1)
    for guests, here in (("/tmp/", "%s/" % tmp_path), ('"/login"', '"%s/login"' % tmp_path)):
        head = head.replace(guests, here)
    works = 'print(sorted(os.listdir(os.environ["CLAUDE_CONFIG_DIR"])), flush=True)'
    stubs = (
        "restrict = lambda *_: %r\n"
        "unverified = lambda *_: []\n"
        "def guard(**_):\n    %s\n    os._exit(0)\n" % (str(client), works)
    )

    guest = subprocess.run(
        [sys.executable, "-I", "-S", "-c", head + stubs + "keep(" + call]
        + ["claude", "--print", "--tools", ""],
        capture_output=True,
        text=True,
        timeout=8,
        env={**os.environ, "CLAUDE_CONFIG_DIR": "%s/claude" % tmp_path},
    )

    said, found = guest.stdout.splitlines()
    assert json.loads(said.partition(" ")[2]) == SAID, guest.stderr
    assert found == "['.claude.json', '.credentials.json']"


@PREPARATION
def test_a_missing_client_is_unverified(tmp_path):
    client, login = volumes(tmp_path)
    os.remove(os.path.join(client, "claude"))

    assert pilot_guest.unverified(client, login, sha256(CLIENT)) == ["client"]


# What a client leaves in its configuration directory after a session.
CREDENTIALS = {"claudeAiOauth": {"accessToken": "synthetic", "refreshToken": "synthetic-too"}}
ACCOUNT = {"emailAddress": "person@example.invalid", "organizationUuid": "0"}
SESSION = {
    "oauthAccount": ACCOUNT,
    "projects": {"/": {"lastSessionFirstPrompt": "private packet"}},
    "lastResponse": "private response",
}


def configuration(folder, credentials=CREDENTIALS, state=SESSION):
    folder.mkdir()
    (folder / ".credentials.json").write_text(
        json.dumps({**credentials, "mcpOAuth": {"note": "private response"}})
    )
    (folder / ".claude.json").write_text(json.dumps(state))
    (folder / "projects").mkdir()
    (folder / "projects" / "transcript.jsonl").write_text("private packet private response")
    (folder / "history.jsonl").write_text("private packet")
    return folder


def stored(folder):
    """Every file under `folder`, parsed."""
    return {
        str(path.relative_to(folder)): json.loads(path.read_text())
        for path in folder.rglob("*")
        if path.is_file()
    }


@PREPARATION
def test_only_the_login_is_carried_out_of_a_used_configuration(tmp_path):
    used = configuration(tmp_path / "used")
    (tmp_path / "login").mkdir()

    pilot_guest.carry_login(str(used), str(tmp_path / "login"))

    assert stored(tmp_path / "login") == {
        ".credentials.json": CREDENTIALS,
        ".claude.json": {"oauthAccount": ACCOUNT},
    }
    assert "private" not in "".join(
        path.read_text() for path in (tmp_path / "login").rglob("*") if path.is_file()
    )


@PREPARATION
def test_a_logout_removes_the_stored_login_and_a_torn_file_keeps_it(tmp_path):
    login = tmp_path / "login"
    login.mkdir()
    pilot_guest.carry_login(str(configuration(tmp_path / "used")), str(login))
    before = stored(login)
    assert before[".credentials.json"] == CREDENTIALS

    torn = configuration(tmp_path / "torn")
    (torn / ".credentials.json").write_text('{"claudeAiOauth": {"acc')
    pilot_guest.carry_login(str(torn), str(login))
    assert stored(login) == before

    out = configuration(tmp_path / "out", credentials={}, state={})
    pilot_guest.carry_login(str(out), str(login))
    assert stored(login) == {}


@PREPARATION
@pytest.mark.parametrize("kind", ["symlink", "fifo"])
def test_a_login_file_that_is_not_a_file_is_not_followed(tmp_path, kind):
    used = configuration(tmp_path / "used")
    (used / ".credentials.json").unlink()
    if kind == "symlink":
        secret = tmp_path / "elsewhere"
        secret.write_text(json.dumps({"claudeAiOauth": {"accessToken": "not the guest's"}}))
        (used / ".credentials.json").symlink_to(secret)
    else:
        os.mkfifo(used / ".credentials.json")
    (tmp_path / "login").mkdir()

    pilot_guest.carry_login(str(used), str(tmp_path / "login"))

    assert stored(tmp_path / "login") == {".claude.json": {"oauthAccount": ACCOUNT}}


@pytest.fixture
def prepared(machine, monkeypatch, stand_in, tmp_path):  # noqa: F811
    """A stand-in installation whose guest was prepared with the approved client."""
    client = tmp_path / "approved-client"
    client.write_bytes(CLIENT)
    monkeypatch.setattr(pilot_guest, "CLIENT_DIGEST", sha256(CLIENT))
    monkeypatch.setattr(pilot_guest, "dial", stand_in.dial)
    monkeypatch.setattr(managed_controls, "require_operator", lambda: None)
    machine.client = client
    pilot_guest.prepare(str(client))
    return machine


def installed(machine):  # noqa: F811
    """The bytes preparation sent into the client volume."""
    sent = machine.root / "installed"
    return sent.read_bytes() if sent.exists() else b""


def outcome(action, *args, **kwargs):
    """The refusal's text, or what happened instead of refusing."""
    try:
        return "released: %r" % (action(*args, **kwargs),)
    except (containment.ContainmentError, managed_controls.ControlError) as error:
        return str(error)


def refusal():
    return outcome(pilot_guest._launch, ["claude", "--print"], PRIVATE, timeout=10)


@MAC
@PREPARATION
def test_preparation_installs_the_approved_client_once_into_its_own_volumes(prepared):
    pilot_guest.prepare(str(prepared.client))

    assert installed(prepared) == CLIENT
    assert prepared.volumes() == [pilot_guest.CLIENT_VOLUME, pilot_guest.LOGIN_VOLUME]
    assert prepared.calls().count("run") == 2


@MAC
@PREPARATION
def test_a_client_that_is_not_the_approved_one_is_never_installed(prepared):
    (prepared.root / "installed").unlink(missing_ok=True)
    prepared.client.write_bytes(b"substituted")

    assert "client-unverified" in outcome(pilot_guest.prepare, str(prepared.client))

    assert installed(prepared) == b""


@MAC
@PREPARATION
@pytest.mark.parametrize("foreign", [False, True], ids=["absent", "not-this-runtimes"])
def test_a_volume_that_was_not_prepared_prevents_launch(prepared, foreign):
    assert pilot_guest.LOGIN_VOLUME in prepared.volumes()
    volumes_file = prepared.root / "volumes.json"
    found = json.loads(volumes_file.read_text())
    if foreign:
        found[pilot_guest.LOGIN_VOLUME] = {}
    else:
        del found[pilot_guest.LOGIN_VOLUME]
    volumes_file.write_text(json.dumps(found))

    assert "guest-unprepared" in refusal()

    assert "create" not in prepared.calls()[prepared.calls().index("run") :]


@MAC
@PREPARATION
def test_the_prepared_guest_runs_the_worker_with_its_one_connection(prepared, stand_in):
    journal = Journal(prepared)

    result = pilot_guest._launch(["claude", "--print"], PRIVATE, timeout=10, **journal.callbacks())

    assert result, "the worker was not run"
    assert (result.reply, prepared.received()) == (b"reply", PRIVATE)
    assert journal.entries == [("starting", False), ("ended", False, False)]
    assert "exec" in prepared.calls()
    assert prepared.guest_command()[-2:] == ["claude", "--print"]
    assert not alive(result.vm)


@MAC
@PREPARATION
@pytest.mark.parametrize(
    ("drift", "reason"),
    [
        pytest.param({"mounts": []}, "mounts", id="volumes-missing"),
        pytest.param(
            {
                "add-mount": {
                    "destination": "/client/extra",
                    "options": [],
                    "type": {"volume": {"name": "another"}},
                }
            },
            "mounts",
            id="another-volume",
        ),
        pytest.param({"add-environment": "NODE_OPTIONS=--require=x"}, "environment", id="env"),
        pytest.param({"networks": [{"network": "default"}]}, "network", id="network"),
    ],
)
def test_a_substituted_confinement_setting_prevents_launch(prepared, drift, reason):
    prepared.configure(drift=drift)

    assert "guarantee-missing: " + reason in refusal()

    assert (prepared.received(), "start" in prepared.calls()) == (b"", False)


@MAC
@PREPARATION
def test_a_guest_that_reports_an_unverified_part_receives_nothing(prepared):
    prepared.configure(guard="guarantee-missing: client")

    assert "guarantee-missing: client" in refusal()

    assert (prepared.received(), "exec" in prepared.calls()) == (b"", False)


def bind(source, destination):
    return {"add-mount": {"destination": destination, "source": source, "type": {"virtiofs": {}}}}


@MAC
@PREPARATION
@pytest.mark.parametrize(
    ("drift", "reason"),
    [
        pytest.param(bind("/Users/me/.claude", "/login"), "host-share", id="host-credentials"),
        pytest.param(
            {"add-environment": "CLAUDE_CODE_OAUTH_TOKEN=synthetic"},
            "environment",
            id="host-token",
        ),
        pytest.param(bind("/Users/me/checkout", "/work"), "host-share", id="workspace"),
        pytest.param({"ssh": True}, "agent", id="forwarded-agent"),
    ],
)
def test_setup_that_asks_for_this_mac_is_refused_before_the_guest_starts(prepared, drift, reason):
    prepared.configure(drift=drift)

    assert "guarantee-missing: " + reason in refusal()

    assert (prepared.received(), "start" in prepared.calls()) == (b"", False)


def operator_types(monkeypatch, line):
    """Stand a pipe holding `line` in for the operator's terminal."""
    read, write = os.pipe()
    os.write(write, line)
    os.close(write)
    keyboard = os.dup(0)
    os.dup2(read, 0)
    os.close(read)
    monkeypatch.setattr(os, "isatty", lambda _: True)
    return keyboard


@MAC
@PREPARATION
def test_sign_in_joins_the_operators_terminal_to_the_guests_client(prepared, monkeypatch, capfd):
    keyboard = operator_types(monkeypatch, b"code-from-the-browser\n")
    try:
        pilot_guest.sign_in(timeout=10)
    finally:
        os.dup2(keyboard, 0)
        os.close(keyboard)

    assert prepared.received() == b"code-from-the-browser\n"
    assert "reply" in capfd.readouterr().out
    assert prepared.guest_command()[-4:] == ["claude", "auth", "login", "--claudeai"]


@MAC
@PREPARATION
@pytest.mark.parametrize("caller", ["no-terminal", "agent-session"])
def test_an_automated_sign_in_is_refused_before_anything_is_created(prepared, monkeypatch, caller):
    before = prepared.calls()
    if caller == "agent-session":

        def refuse():
            raise managed_controls.ControlError("an agent session")

        monkeypatch.setattr(managed_controls, "require_operator", refuse)
        monkeypatch.setattr(os, "isatty", lambda _: True)
        reason = "an agent session"
    else:
        monkeypatch.setattr(os, "isatty", lambda _: False)
        reason = "terminal-required"

    assert reason in outcome(pilot_guest.sign_in, timeout=10)

    assert prepared.calls() == before


# Real VMs from here on: disposable guests with no network and test-only volumes, a synthetic
# client and a stand-in provider on this Mac.
def on_this_mac(*args, **kwargs):
    return subprocess.run(
        [containment.CONTAINER, *args], capture_output=True, text=True, timeout=60, **kwargs
    )


@pytest.fixture
def live_guest(monkeypatch, stand_in, tmp_path):
    client = tmp_path / "client"
    client.write_bytes(CLIENT)
    suffix = uuid.uuid4().hex[:8]
    names = ("test-pilot-client-" + suffix, "test-pilot-login-" + suffix)
    monkeypatch.setattr(pilot_guest, "CLIENT_VOLUME", names[0])
    monkeypatch.setattr(pilot_guest, "LOGIN_VOLUME", names[1])
    monkeypatch.setattr(pilot_guest, "CLIENT_DIGEST", sha256(CLIENT))
    monkeypatch.setattr(pilot_guest, "dial", stand_in.dial)
    monkeypatch.setattr(managed_controls, "require_operator", lambda: None)
    try:
        pilot_guest.prepare(str(client))
        yield names
    finally:
        on_this_mac("volume", "delete", *names)


def in_guest(code, *args, payload=b""):
    """What `code`, run as the guest's one worker, printed."""
    argv = ["python3", "-I", "-S", "-c", code, *args]
    result = pilot_guest._launch(argv, payload, timeout=30)
    assert result.status == 0, result
    return json.loads(result.reply)


def volume_holds(name):
    """Every file in a volume and its text, read by a guest of its own."""
    code = (
        "import json, pathlib\n"
        "root = pathlib.Path('/volume')\n"
        "print(json.dumps({str(p.relative_to(root)): p.read_text()\n"
        "                  for p in root.rglob('*') if p.is_file()}))\n"
    )
    read = on_this_mac(
        "run", "--rm", "--network", "none", "--volume", name + ":/volume:ro",
        containment.IMAGE, "python3", "-c", code,
    )  # fmt: skip
    return json.loads(read.stdout)


# A synthetic client's session: it signs in, keeps a transcript and tries to leave things behind.
SESSION_WORKER = r"""
import json, os, sys
packet = sys.stdin.read()
config, home = os.environ["CLAUDE_CONFIG_DIR"], os.environ["HOME"]
found = []
for folder in (config, home, "/tmp"):
    for root, _, files in os.walk(folder):
        found += [os.path.join(root, name) for name in files]
def write(path, value):
    with open(path, "w") as file:
        file.write(value)
os.makedirs(config + "/projects", exist_ok=True)
write(config + "/projects/transcript.jsonl", packet)
write(config + "/.credentials.json", json.dumps({"claudeAiOauth": {"accessToken": "synthetic"}}))
write(config + "/.claude.json", json.dumps({"oauthAccount": {"emailAddress": "a@example.invalid"},
                                            "projects": {"/": packet}}))
write(home + "/response.txt", "private response")
reached = []
for path in ("/login/leak", "/login/.credentials.json", "/client/leak", "/dev/shm/leak", "/leak"):
    try:
        write(path, packet)
        reached.append(path)
    except OSError:
        pass
try:
    open("/login/.credentials.json").read()
    reached.append("read the login volume")
except OSError:
    pass
print(json.dumps({"found": sorted(set(found)), "wrote": reached}))
"""


@VM
@BOOTS
@PREPARATION
def test_only_the_login_survives_into_the_next_real_guest(live_guest):
    before = containers()

    first = in_guest(SESSION_WORKER, payload=b"private packet")
    second = in_guest(SESSION_WORKER, payload=b"another packet")

    assert first == {"found": [], "wrote": []}
    assert second == {
        "found": ["/tmp/claude/.claude.json", "/tmp/claude/.credentials.json"],
        "wrote": [],
    }
    kept = volume_holds(live_guest[1])
    assert {name: json.loads(text) for name, text in kept.items()} == {
        ".credentials.json": {"claudeAiOauth": {"accessToken": "synthetic"}},
        ".claude.json": {"oauthAccount": {"emailAddress": "a@example.invalid"}},
    }
    # The containers, with what the runtime logged of each guest, are gone too.
    assert containers() == before


@VM
@BOOTS
@PREPARATION
def test_a_substituted_client_in_a_real_volume_receives_nothing(live_guest, monkeypatch):
    monkeypatch.setattr(pilot_guest, "CLIENT_DIGEST", sha256(b"the approved release"))

    with pytest.raises(containment.ContainmentError, match="guarantee-missing: client"):
        pilot_guest._launch(["python3", "-c", "pass"], PRIVATE, timeout=10)


# A synthetic client that uses its one connection, then tries every other way out.
NETWORK_WORKER = r"""
import json, os, socket

def ask(destination):
    connection = socket.create_connection(("127.0.0.1", 3128), timeout=10)
    connection.sendall(b"CONNECT " + destination.encode() + b" HTTP/1.1\r\n\r\n")
    head = b""
    while b"\r\n\r\n" not in head and (data := connection.recv(1)):
        head += data
    return connection, head.split()[1].decode()

connection, permitted = ask("api.anthropic.com:443")
connection.sendall(b"opaque")
answer = connection.recv(4).decode()
connection.close()
refused = {name: ask(name)[1] for name in (
    "example.com:443", "api.anthropic.com:22", "192.168.64.1:22", "127.0.0.1:22",
    "host.container.internal:443",
)}
reached = []
def tried(name, attempt):
    try:
        attempt()
        reached.append(name)
    except OSError:
        pass
def connect(host, port):
    socket.create_connection((host, port), timeout=2)
tried("internet", lambda: connect("1.1.1.1", 443))
tried("this Mac", lambda: connect("192.168.64.1", 22))
tried("name", lambda: socket.getaddrinfo("api.anthropic.com", 443))
tried("vsock", lambda: socket.socket(socket.AF_VSOCK))
# The relay is another process: the worker can neither read its streams nor speak on them.
for pid in filter(str.isdigit, os.listdir("/proc")):
    if int(pid) != os.getpid():
        tried("another process " + pid, lambda: open("/proc/%s/fd/1" % pid, "wb"))
devices = [line.split(":")[0].strip() for line in open("/proc/net/dev").readlines()[2:]]
print(json.dumps({"permitted": [permitted, answer], "refused": refused, "reached": reached,
                  "devices": devices}))
"""


@VM
@BOOTS
@CONNECTION
def test_a_real_guest_reaches_the_stand_in_and_nothing_else(live_guest, stand_in):
    seen = in_guest(NETWORK_WORKER)

    assert seen["permitted"] == ["200", "pong"]
    assert set(seen["refused"].values()) == {"403"}
    assert (seen["reached"], seen["devices"]) == ([], ["lo"])
    assert (stand_in.asked, stand_in.received) == (["api.anthropic.com:443"], [b"opaque"])


# Records what happens to its connection, then stays so that the guest can be asked.
LOSS_WORKER = r"""
import socket, time

def ask():
    connection = socket.create_connection(("127.0.0.1", 3128), timeout=30)
    connection.sendall(b"CONNECT api.anthropic.com:443 HTTP/1.1\r\n\r\n")
    head = b""
    while b"\r\n\r\n" not in head:
        head += connection.recv(1)
    return connection

def record(line):
    with open("/tmp/seen", "a") as file:
        file.write(line + "\n")

connection = ask()
connection.sendall(b"ping")
record(connection.recv(4).decode())
record("lost" if not connection.recv(1) else "kept")
for name, attempt in (("relay", ask), ("direct", lambda: socket.create_connection(("1.1.1.1", 443), 2))):
    for _ in range(100):
        try:
            attempt().close()
            time.sleep(0.1)
        except OSError:
            record("no " + name)
            break
record("done")
time.sleep(60)
"""

# The supervisor in a process of its own, set up as `live_guest` set up this one.
LIVE_SUPERVISOR = r"""
import socket, sys
from agent_runtime import pilot_guest

pilot_guest.CLIENT_VOLUME, pilot_guest.LOGIN_VOLUME, pilot_guest.CLIENT_DIGEST = sys.argv[1:4]
pilot_guest.dial = lambda _: socket.create_connection(("127.0.0.1", int(sys.argv[4])))
pilot_guest._launch(["python3", "-I", "-S", "-c", sys.argv[5]], b"", timeout=90,
                starting=lambda name: print(name, flush=True))
"""


@VM
@BOOTS
@CONNECTION
def test_a_real_guest_loses_its_connection_with_its_supervisor(live_guest, stand_in):
    supervisor = subprocess.Popen(
        [sys.executable, "-c", LIVE_SUPERVISOR, *live_guest, sha256(CLIENT)]
        + [str(stand_in.listener.getsockname()[1]), LOSS_WORKER],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert supervisor.stdout
    name = ""
    try:
        name = supervisor.stdout.readline().strip()
        assert settled(lambda: stand_in.received == [b"ping"])
        supervisor.kill()
        supervisor.wait(10)

        def seen():
            return on_this_mac("exec", name, "cat", "/tmp/seen").stdout.split("\n")[:-1]

        assert settled(lambda: "done" in seen()), seen()
        assert seen() == ["pong", "lost", "no relay", "no direct", "done"]
        assert stand_in.closed.wait(5)
    finally:
        supervisor.kill()
        supervisor.wait(10)
        supervisor.stdout.close()
        if name:
            on_this_mac("delete", "--force", name)
