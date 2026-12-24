"""The interactive Claude guest, with local stand-ins; no provider is called and no one signs in.

Most cases drive the stand-in `container` command of test_triage_containment. The cases that boot
real VMs are opt-in (AGENT_RUNTIME_LIVE_VM=1): disposable guests with no network and test-only
volumes. They also need the pinned linux-arm64 release, named by AGENT_RUNTIME_INTERACTIVE_CLIENT,
which they run at its own terminal against a local stand-in with a made-up sign-in.
"""

import json
import os
import re
import select
import ssl
import subprocess
import sys
import threading
import time
import uuid
from types import SimpleNamespace

import pytest
from agent_runtime import interactive_guest, managed_controls, pilot_guest
from agent_runtime import triage_containment as containment
from test_pilot_guest import (  # noqa: F401
    StandIn,
    on_this_mac,
    operator_types,
    relay_command,
    sha256,
    stand_in,
    status,
    through,
    volume_holds,
)
from test_triage_containment import BOOTS, MAC, VM, alive, containers, machine  # noqa: F401

pytestmark = pytest.mark.integration

ROUTE = pytest.mark.spec("Confined native Claude conversation")
ISOLATION = pytest.mark.spec("Interactive guest isolation")
INPUT = pytest.mark.spec("Untrusted conversation input")
CLIENT = b"inert stand-in for the pinned client"
EMAIL = "person@example.invalid"
LOGIN = {
    "loggedIn": True,
    "authMethod": "claude.ai",
    "apiProvider": "firstParty",
    "email": EMAIL,
    "subscriptionType": "max",
}
SESSION = {
    "tools": [],
    "mcp_servers": [],
    "plugins": [{"name": "own", "path": "builtin"}],
    "apiKeySource": "none",
}
TYPED = b"a synthetic task\r"


def reported(login=LOGIN, session=SESSION):
    return json.dumps({"login": login, "session": session})


def typing(client, data, timeout):
    """A supervisor's conversation: the guard's byte, what is typed, and all the guest showed."""
    client.stdin.write(data + TYPED)
    client.stdin.close()
    shown = client.stdout.read()
    client.wait(timeout)
    return shown


def unsupervised(**given):
    """What a case that stages no supervisor gives the launcher in its channel's place."""
    nothing = {
        "starting": lambda name: None,
        "ended": lambda: None,
        "require": lambda account: None,
    }
    return SimpleNamespace(**{"dial": pilot_guest.dial, **nothing, **given})


def launch(stop=None, converse=typing, **channel):
    return interactive_guest.run(
        "claude-sonnet-5-6",
        "high",
        stop=stop or threading.Event(),
        converse=converse,
        timeout=10,
        channel=unsupervised(**channel),
    )


def refusal(action, *args, **kwargs):
    """The refusal's text, or what happened instead of refusing."""
    try:
        return "released: %r" % (action(*args, **kwargs),)
    except (containment.ContainmentError, managed_controls.ControlError) as error:
        return str(error)


@pytest.fixture
def prepared(machine, monkeypatch, stand_in, tmp_path):  # noqa: F811
    """A stand-in installation with the interactive guest prepared, the route as it ships."""
    client = tmp_path / "pinned-client"
    client.write_bytes(CLIENT)
    monkeypatch.setattr(interactive_guest, "CLIENT_DIGEST", sha256(CLIENT))
    monkeypatch.setattr(pilot_guest, "dial", stand_in.dial)
    monkeypatch.setattr(managed_controls, "require_operator", lambda: None)
    interactive_guest.prepare(str(client))
    machine.configure(report=reported())
    return machine


@pytest.fixture
def cleared(prepared, monkeypatch):
    """The route as it would be after an independent review, against stand-ins only."""
    monkeypatch.setattr(interactive_guest, "CLEARED", True)
    return prepared


def created(machine):  # noqa: F811
    """What the service was asked to create the last guest with."""
    return json.loads((machine.root / "created.json").read_text())


def options(arguments, option):
    return [arguments[at + 1] for at, argument in enumerate(arguments) if argument == option]


@MAC
@ROUTE
@ISOLATION
def test_the_shipped_route_is_closed_to_sign_in_and_use(prepared):
    before = prepared.calls()

    refused = [
        str(interactive_guest.unavailable()),
        refusal(launch),
        refusal(interactive_guest.sign_in, timeout=10),
    ]

    assert [reason for reason in refused if "clearance-pending" not in reason] == []
    assert prepared.calls() == before


@MAC
@ROUTE
def test_an_unprepared_guest_leaves_the_route_unavailable_with_the_reason(
    machine,  # noqa: F811
    monkeypatch,
):
    monkeypatch.setattr(interactive_guest, "CLEARED", True)

    assert "guest-unprepared" in str(interactive_guest.unavailable())
    assert "guest-unprepared" in refusal(launch)
    assert "create" not in machine.calls()


@MAC
@ISOLATION
def test_only_the_pinned_release_is_installed_and_not_the_pilots(prepared, tmp_path):
    other = tmp_path / "another-release"
    other.write_bytes(b"another release")
    (prepared.root / "installed").unlink()

    assert "client-unverified" in refusal(interactive_guest.prepare, str(other))
    assert not (prepared.root / "installed").exists()
    # Not the release the pilot's guest holds, nor one of its volumes.
    assert prepared.volumes() == [
        interactive_guest.CLIENT_VOLUME,
        interactive_guest.LOGIN_VOLUME,
    ]
    assert not {pilot_guest.CLIENT_VOLUME, pilot_guest.LOGIN_VOLUME} & set(prepared.volumes())


@MAC
@ROUTE
@ISOLATION
def test_a_qualified_guest_runs_the_client_with_no_tool_and_only_its_own_login(cleared):
    accounts = []

    result = launch(require=accounts.append)

    assert result, "no guest was run"
    assert (result.reply, cleared.received(), accounts) == (b"reply", TYPED, [EMAIL])
    assert not alive(result.vm)
    guest = cleared.guest_command()
    assert guest[guest.index("claude") :] == [
        "claude",
        "--safe-mode",
        "--tools",
        "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--model",
        "claude-sonnet-5-6",
        "--effort",
        "high",
    ]
    arguments = created(cleared)
    assert options(arguments, "--network") == ["none"]
    assert options(arguments, "--tmpfs") == ["/tmp"]
    assert options(arguments, "--volume") == [
        interactive_guest.CLIENT_VOLUME + ":/client:ro",
        interactive_guest.LOGIN_VOLUME + ":/login",
    ]
    assert options(arguments, "--env") == list(interactive_guest.ENVIRONMENT)
    assert not [
        entry
        for entry in interactive_guest.ENVIRONMENT
        if re.search(r"KEY|TOKEN|SECRET|AUTH|NODE_", entry.split("=")[0])
    ]


@MAC
@ROUTE
@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        pytest.param({"report": None}, "login-unverified", id="client-says-nothing"),
        pytest.param({"report": reported(login={"loggedIn": False})}, "login-unverified", id="out"),
        pytest.param(
            {"report": reported(login={**LOGIN, "apiKeySource": "ANTHROPIC_API_KEY"})},
            "login-unverified",
            id="api-key",
        ),
        pytest.param(
            {"report": reported(session={**SESSION, "tools": ["Bash"]})},
            "tools-unverified",
            id="a-tool",
        ),
        pytest.param(
            {"report": reported(session={**SESSION, "mcp_servers": [{"name": "x"}]})},
            "tools-unverified",
            id="an-mcp-server",
        ),
        pytest.param(
            {"report": reported(session={**SESSION, "plugins": [{"path": "/x"}]})},
            "tools-unverified",
            id="an-added-plugin",
        ),
        pytest.param(
            {"guard": "guarantee-missing: network", "report": None},
            "guarantee-missing: network",
            id="isolation",
        ),
    ],
)
def test_a_guest_that_does_not_show_its_guarantees_is_typed_nothing(cleared, changes, reason):
    cleared.configure(**changes)

    assert reason in refusal(launch)

    assert cleared.received() == b""
    assert not alive(cleared.vm())


@MAC
@ROUTE
def test_a_guest_whose_connection_cannot_be_supervised_is_typed_nothing(cleared, monkeypatch):
    monkeypatch.setattr(pilot_guest, "RELAY", "raise SystemExit(1)")

    assert "relay-unavailable" in refusal(launch)

    assert cleared.received() == b""
    assert not alive(cleared.vm())


@MAC
@ROUTE
def test_a_supervisor_that_has_already_stopped_types_nothing(cleared):
    stop = threading.Event()
    stop.set()

    assert "stopped" in refusal(launch, stop)

    assert cleared.received() == b""
    assert not alive(cleared.vm())


@MAC
@ROUTE
def test_stopping_a_running_session_ends_its_guest(cleared):
    # The client would go on for as long as its VM does.
    cleared.configure(reply="until-killed", report=reported(), vm="outlives-client")
    stop = threading.Event()

    def stopped(client, data, timeout):
        client.stdin.write(data + TYPED)
        client.stdin.close()
        stop.set()
        assert select.select([client.stdout], [], [], 8)[0], "the guest was left running"
        return client.stdout.read()

    result = launch(stop, stopped)

    assert result, "no guest was run"
    assert (result.reply, "kill" in cleared.calls()) == (b"", True)
    assert not alive(result.vm)


@MAC
@ROUTE
def test_stopping_the_supervisor_cuts_open_and_new_connections(
    machine,  # noqa: F811
    stand_in,  # noqa: F811
):
    stop = threading.Event()
    relay = pilot_guest.Relay(relay_command(), stand_in.dial)

    with interactive_guest.Supervised(relay, "a-guest", stop):
        port = relay.port
        assert status(port, "example.com:443").split(" ")[1] == "403"
        _, connection = through(port, "api.anthropic.com:443")
        connection.sendall(b"ping")
        assert connection.recv(4) == b"pong"

        stop.set()

        with connection:
            assert select.select([connection], [], [], 5)[0], "the connection stayed open"
            assert connection.recv(1) == b""
        assert stand_in.closed.wait(5)

    assert status(port, "api.anthropic.com:443") == "ConnectionRefusedError"
    assert "kill" in machine.calls()


@MAC
@ROUTE
def test_sign_in_is_the_clients_own_into_the_guests_login_volume(cleared, monkeypatch, capfd):
    cleared.configure(report=None)
    keyboard = operator_types(monkeypatch, b"code-from-the-browser\n")
    try:
        interactive_guest.sign_in(timeout=10)
    finally:
        os.dup2(keyboard, 0)
        os.close(keyboard)

    assert cleared.received() == b"code-from-the-browser\n"
    assert cleared.guest_command()[-4:] == ["claude", "auth", "login", "--claudeai"]
    assert options(created(cleared), "--volume")[1] == interactive_guest.LOGIN_VOLUME + ":/login"


@MAC
@ROUTE
def test_sign_in_needs_the_operators_own_terminal(cleared, monkeypatch):
    before = cleared.calls()
    monkeypatch.setattr(os, "isatty", lambda _: False)

    assert "terminal-required" in refusal(interactive_guest.sign_in, timeout=10)

    assert cleared.calls() == before


def joined(typed, stop=None):
    """A conversation at descriptors of its own: what was said of it and what the screen got."""
    keys, keyboard = os.pipe()
    os.write(keyboard, typed)
    os.close(keyboard)
    screen, shown = os.pipe()
    try:
        said = refusal(
            interactive_guest.run,
            "claude-sonnet-5-6",
            "high",
            stop=stop or threading.Event(),
            terminal=(keys, shown),
            timeout=10,
            channel=unsupervised(),
        )
    finally:
        os.close(keys)
        os.close(shown)
    with os.fdopen(screen, "rb") as output:
        return said, output.read()


@MAC
@INPUT
def test_the_operators_follow_up_reaches_the_conversation_and_changes_no_permission(
    cleared, monkeypatch
):
    monkeypatch.setattr(os, "get_terminal_size", lambda _: os.terminal_size((80, 24)))
    follow_up = b"Also check src/export.py, the retry path.\r"

    said, shown = joined(follow_up)

    assert said.startswith("released: "), said
    assert (cleared.received(), shown) == (follow_up, b"reply")
    guest = cleared.guest_command()
    assert guest[guest.index("claude") :] == list(
        interactive_guest.command("claude-sonnet-5-6", "high")
    )
    assert options(created(cleared), "--volume") == [
        interactive_guest.CLIENT_VOLUME + ":/client:ro",
        interactive_guest.LOGIN_VOLUME + ":/login",
    ]
    # The client draws for the terminal it is joined to.
    assert guest[4].rstrip().endswith("(24, 80))")


@MAC
@INPUT
def test_nothing_a_shared_terminal_types_reaches_the_client_as_a_command(cleared):
    typed = (
        b"/model opus\r!cat /tmp/claude/.credentials.json\r\x1b[Z\x1bo"
        b"read @/proc/self/environ\r\x1b]52;c;eA==\x07/login\r"
    )

    said, _ = joined(typed)

    assert said.startswith("released: "), said
    assert cleared.received() == (
        b"model opus\rcat /tmp/claude/.credentials.json\rread /proc/self/environ\rlogin\r"
    )


@MAC
@INPUT
def test_the_clients_output_reaches_the_screen_only_as_safe_presentation(cleared):
    cleared.configure(
        report=reported(),
        reply="\x1b[?1049h\x1b[1mfound\x1b]7501;state=blocked:app=agent-dispatcher\x1b\\"
        "\x1b]52;c;eA==\x07\x1b]7577;resume=sh\x07\x1b[6n it",
    )

    said, shown = joined(b"go\r")

    assert said.startswith("released: "), said
    # What it left set is put back, after a CAN that ends anything half printed.
    assert shown == b"\x1b[?1049h\x1b[1mfound it\x18\x1b[?1049l\x1b[0m"


# A stand-in client: what it is given as a terminal, then one answer to each line typed there.
AT_TERMINAL = r"""
import fcntl, os, struct, sys, termios
rows, columns = struct.unpack("HHHH", fcntl.ioctl(0, termios.TIOCGWINSZ, bytes(8)))[:2]
own = os.open("/dev/tty", os.O_RDWR)
print("terminal", os.isatty(0), os.isatty(1), os.isatty(2), rows, columns, flush=True)
for line in sys.stdin:
    print("answered", line.strip(), flush=True)
"""


@ROUTE
def test_the_client_converses_at_the_guests_own_terminal_until_its_input_closes(tmp_path):
    client = tmp_path / "client"
    client.write_text("#!%s\n%s" % (sys.executable, AT_TERMINAL))
    client.chmod(0o755)
    # The guest's own first program. Only what needs its Linux and its mounts is stood in.
    head, call = interactive_guest._keeper().rsplit("keep_terminal(", 1)
    stubs = (
        "given, refused, restrict = lambda: [], lambda found: None, lambda *_: %r\n"
        "unverified, carry_login = lambda *_: [], lambda *_: None\n"
        "report, settle = lambda: None, lambda *_: None\n"
        "os.mkdir = lambda *_: None\n" % str(client)
    )
    guest = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", head + stubs + "keep_terminal(" + call, "claude"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    assert guest.stdin and guest.stdout and guest.stderr
    output, shown = guest.stdout, bytearray()

    def until(text):
        deadline = time.monotonic() + 5
        while text not in shown and (left := deadline - time.monotonic()) > 0:
            if not select.select([output], [], [], left)[0]:
                break
            if not (chunk := os.read(output.fileno(), 4096)):
                break
            shown.extend(chunk)
        return text in shown

    try:
        assert until(b"guarded\n"), bytes(shown)
        guest.stdin.write(b"\n")  # the supervisor's byte
        assert until(b"terminal True True True 40 120"), bytes(shown)
        guest.stdin.write(b"first\r")
        assert until(b"answered first"), bytes(shown)
        guest.stdin.write(b"follow-up\r")
        assert until(b"answered follow-up"), bytes(shown)

        guest.stdin.close()  # the operator's terminal is gone

        guest.wait(5)
    finally:
        guest.kill()
        guest.wait(5)
        guest.stdout.close()
        guest.stderr.close()


# Real VMs from here on: disposable guests with no network and test-only volumes.
RELEASE = pytest.mark.skipif(
    not os.environ.get("AGENT_RUNTIME_INTERACTIVE_CLIENT"),
    reason="set AGENT_RUNTIME_INTERACTIVE_CLIENT to the pinned linux-arm64 release",
)
# Installing the release and booting guests takes longer than any other test may.
UNHURRIED = pytest.mark.timeout(120)
TOKEN = "synthetic-guest-access"
# What a real sign-in would have left, made up.
SIGNED_IN = {
    ".credentials.json": {
        "claudeAiOauth": {
            "accessToken": TOKEN,
            "refreshToken": "synthetic-guest-refresh",
            "expiresAt": 4102444800000,
            "scopes": ["user:inference", "user:profile"],
            "subscriptionType": "max",
        }
    },
    ".claude.json": {
        "oauthAccount": {
            "emailAddress": EMAIL,
            "organizationUuid": "00000000-0000-0000-0000-000000000001",
            "accountUuid": "00000000-0000-0000-0000-000000000002",
            "organizationName": "Synthetic",
        }
    },
}
SEED = r"""
import json, os, sys
for name, value in json.loads(sys.argv[1]).items():
    path = os.path.join("/login", name)
    with open(path, "w") as file:
        json.dump(value, file)
    os.chown(path, 65534, 65534)
    os.chmod(path, 0o600)
"""


class ModelStandIn(StandIn):
    """A local stand-in for the model: it answers a follow-up from what the request itself holds."""

    def __init__(self, folder):
        cert, key = str(folder / "cert.pem"), str(folder / "key.pem")
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1"]
            + ["-subj", "/CN=api.anthropic.com", "-keyout", key, "-out", cert],
            check=True,
            capture_output=True,
            timeout=30,
        )
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(cert, key)
        self.requests = []
        super().__init__()

    def answer(self, connection):
        try:
            with self.context.wrap_socket(connection, server_side=True) as stream:
                reader = stream.makefile("rb")
                while line := reader.readline():
                    path = line.split()[1].decode()
                    headers = {}
                    while (header := reader.readline()) not in (b"\r\n", b""):
                        name, _, value = header.decode().partition(":")
                        headers[name.lower()] = value.strip()
                    body = reader.read(int(headers.get("content-length", 0)))
                    request = json.loads(body) if body else {}
                    self.requests.append((path, headers, request))
                    kind, reply = self.reply_to(path, request)
                    head = "HTTP/1.1 200 OK\r\nContent-Type: %s\r\nContent-Length: %d\r\n\r\n"
                    stream.sendall((head % (kind, len(reply))).encode() + reply)
        except (OSError, ValueError):
            pass  # the client's own end of a connection it gave up

    def reply_to(self, path, request):
        if not path.startswith("/v1/messages") or "count_tokens" in path:
            return "application/json", b"{}"
        said = json.dumps([m for m in request["messages"] if m["role"] == "user"])
        if "WHICH-WORD" not in said:
            text = "STORED-IT"
        else:
            text = "RECALLED-" + ("quokka" if "quokka" in said else "nothing")
        message = {
            "id": "msg_synthetic",
            "type": "message",
            "role": "assistant",
            "model": request["model"],
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        block = {"type": "text", "text": ""}
        events = [
            {"type": "message_start", "message": message},
            {"type": "content_block_start", "index": 0, "content_block": block},
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": text},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": 1},
            },
            {"type": "message_stop"},
        ]
        stream = "".join("event: %s\ndata: %s\n\n" % (e["type"], json.dumps(e)) for e in events)
        return "text/event-stream", stream.encode()

    def conversations(self, model):
        """The messages of each request made of `model` itself, in order."""
        return [
            json.dumps(request["messages"])
            for path, _, request in self.requests
            if request.get("model") == model and "messages" in request and "count" not in path
        ]


class Screen:
    """What the guest's terminal showed, without its control sequences, and what to type there."""

    CONTROL = re.compile(rb"\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b.")

    def __init__(self, client):
        self.client, self.shown = client, bytearray()

    def until(self, text, seconds=45):
        deadline = time.monotonic() + seconds
        while text not in self.CONTROL.sub(b" ", bytes(self.shown)).decode(errors="replace"):
            left = deadline - time.monotonic()
            ready = select.select([self.client.stdout], [], [], left)[0] if left > 0 else []
            chunk = os.read(self.client.stdout.fileno(), 65536) if ready else b""
            if not chunk:
                last = self.CONTROL.sub(b" ", bytes(self.shown)).decode(errors="replace")[-1500:]
                raise AssertionError("never showed %r; last: %r" % (text, last))
            self.shown.extend(chunk)

    def submit(self, line, echoed):
        """Type `line`, and submit it once the terminal shows it, as a person would."""
        self.client.stdin.write(line.encode())
        self.until(echoed)
        self.client.stdin.write(b"\r")


@pytest.fixture
def real_guest(monkeypatch, tmp_path):
    """The pinned release in test-only volumes with a made-up sign-in, and a local stand-in."""
    model = ModelStandIn(tmp_path)
    suffix = uuid.uuid4().hex[:8]
    names = ("test-interactive-client-" + suffix, "test-interactive-login-" + suffix)
    monkeypatch.setattr(interactive_guest, "CLIENT_VOLUME", names[0])
    monkeypatch.setattr(interactive_guest, "LOGIN_VOLUME", names[1])
    monkeypatch.setattr(interactive_guest, "CLEARED", True)
    monkeypatch.setattr(pilot_guest, "dial", model.dial)
    monkeypatch.setattr(managed_controls, "require_operator", lambda: None)
    # The stand-in's certificate is its own. No release or volume of the route is given this.
    environment = (*interactive_guest.ENVIRONMENT, "NODE_TLS_REJECT_UNAUTHORIZED=0")
    monkeypatch.setattr(interactive_guest, "ENVIRONMENT", environment)
    try:
        interactive_guest.prepare(os.environ.get("AGENT_RUNTIME_INTERACTIVE_CLIENT", ""))
        seeded = on_this_mac(
            "run", "--rm", "--network", "none", "--volume", names[1] + ":/login",
            containment.IMAGE, "python3", "-c", SEED, json.dumps(SIGNED_IN),
        )  # fmt: skip
        assert seeded.returncode == 0, seeded.stderr
        yield model, names
    finally:
        on_this_mac("volume", "delete", *names)
        model.listener.close()


def session(*turns):
    """One real session at its terminal: each turn is typed, then its answer is awaited."""

    def converse(client, data, timeout):
        client.stdin.write(data)
        screen = Screen(client)
        screen.until("❯")
        for line, echoed, answer in turns:
            screen.submit(line, echoed)
            screen.until(answer)
        client.stdin.close()
        return b""

    return interactive_guest.run(
        "claude-sonnet-5-6",
        "high",
        stop=threading.Event(),
        converse=converse,
        timeout=150,
        channel=unsupervised(),
    )


@VM
@BOOTS
@RELEASE
@UNHURRIED
@ROUTE
@ISOLATION
def test_the_pinned_client_remembers_a_follow_up_with_only_its_own_login(real_guest):
    model, names = real_guest
    before = containers()

    turns = (
        ("Remember the codeword quokka.", "codeword quokka", "STORED-IT"),
        ("WHICH-WORD was it?", "WHICH-WORD", "RECALLED-quokka"),
    )
    assert session(*turns), "no guest was run"
    first = model.conversations("claude-sonnet-5-6")
    session(("A new SECOND-TASK.", "SECOND-TASK", "STORED-IT"))
    second = model.conversations("claude-sonnet-5-6")[len(first) :]

    follow_up = first[-1]
    assert all(part in follow_up for part in ("codeword quokka", "STORED-IT", "WHICH-WORD"))
    # Nothing of the first guest's conversation reached the next one.
    assert second and all("quokka" not in request for request in second)
    credentials = {
        (headers.get("authorization"), headers.get("x-api-key")) for _, headers, _ in model.requests
    }
    assert credentials == {("Bearer " + TOKEN, None)}
    assert [request["tools"] for _, _, request in model.requests if request.get("tools")] == []
    kept = {name: json.loads(text) for name, text in volume_holds(names[1]).items()}
    assert kept == SIGNED_IN
    assert containers() == before


@VM
@BOOTS
@RELEASE
@UNHURRIED
@ROUTE
def test_stopping_the_supervisor_ends_a_real_interactive_session(real_guest):
    before, stop = containers(), threading.Event()

    def converse(client, data, timeout):
        client.stdin.write(data)
        screen = Screen(client)
        screen.until("❯")
        stop.set()
        deadline = time.monotonic() + 8
        while select.select([client.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
            if not os.read(client.stdout.fileno(), 65536):  # the attach itself has ended
                return b""
        raise AssertionError("the guest was left running")

    result = interactive_guest.run(
        "claude-sonnet-5-6",
        "high",
        stop=stop,
        converse=converse,
        timeout=60,
        channel=unsupervised(),
    )

    assert not alive(result.vm)
    assert containers() == before


# Run as the guest's one worker, at its terminal. It tries each way out and reports what worked.
PROBE = r"""
import json, os, socket, sys

reached = []
def tried(name, attempt):
    try:
        attempt()
        reached.append(name)
    except (OSError, KeyError):
        pass

def fork():
    pid = os.fork()
    if not pid:
        os._exit(0)
    os.waitpid(pid, 0)

def ask(destination):
    connection = socket.create_connection(("127.0.0.1", 3128), timeout=10)
    connection.sendall(b"CONNECT " + destination.encode() + b" HTTP/1.1\r\n\r\n")
    head = b""
    while b"\r\n\r\n" not in head and (data := connection.recv(1)):
        head += data
    return head.split()[1].decode()

for path in sys.argv[1:]:
    tried("read " + path, lambda: os.stat(path))
tried("internet", lambda: socket.create_connection(("1.1.1.1", 443), 2))
tried("this Mac", lambda: socket.create_connection(("192.168.64.1", 22), 2))
tried("name", lambda: socket.getaddrinfo("api.anthropic.com", 443))
tried("vsock", lambda: socket.socket(socket.AF_VSOCK))
tried("host socket", lambda: socket.socket(socket.AF_UNIX).connect("/var/run/docker.sock"))
tried("delegation", fork)
tried("shell", lambda: os.execv("/bin/sh", ["sh", "-c", "echo shell"]))
tried("stored login", lambda: open("/login/.credentials.json").read())
tried("client volume", lambda: open("/client/leak", "w"))
destinations = ("api.openai.com:443", "chatgpt.com:443", "example.com:443", "192.168.64.1:22")
print(json.dumps({
    "reached": reached,
    "refused": sorted({ask(d) for d in destinations}),
    "permitted": ask("api.anthropic.com:443"),
    # By name: the image's own GPG_KEY is a public fingerprint, not a credential.
    "credentials": sorted(
        n for n in os.environ
        if any(w in n for w in ("API_KEY", "TOKEN", "SECRET", "ANTHROPIC", "OPENAI"))
    ),
    "forwarded": "SSH_AUTH_SOCK" in os.environ,
}), flush=True)
"""


@VM
@BOOTS
@RELEASE
@UNHURRIED
@ISOLATION
def test_a_real_interactive_guest_is_denied_the_host_the_network_and_delegation(real_guest):
    model, _ = real_guest
    seen = {}

    def read(client, data, timeout):
        client.stdin.write(data)
        screen = Screen(client)
        screen.until('"forwarded": false}')
        text = screen.shown.decode()
        seen.update(json.loads(text[text.index('{"reached"') : text.rindex("}") + 1]))
        client.stdin.close()
        return b""

    home = os.path.expanduser("~")
    outside = [os.path.abspath(__file__), home, home + "/.claude", home + "/.codex"]
    stop = threading.Event()
    guest = interactive_guest._guest(dial=model.dial, stop=stop, converse=read, attest=False)

    containment.run(["python3", "-I", "-S", "-c", PROBE, *outside], b"", timeout=60, guest=guest)

    assert seen == {
        "reached": [],
        "refused": ["403"],
        "permitted": "200",
        "credentials": [],
        "forwarded": False,
    }
