"""The pinned client in real disposable VMs, against local stand-ins for its provider.

Opt-in (AGENT_RUNTIME_LIVE_VM=1 and AGENT_RUNTIME_CLAUDE_CLIENT=<the pinned linux-arm64 binary>).
The guests have no network, test-only volumes and a made-up sign-in; the conversation's one
connection ends at a TLS server in this process, whose certificate the test alone makes it trust.

The last group measures what the client does on a connection nothing of ours reads: why the host
holds the connection and the VM, and claims no count of requests.
"""

import http.server
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
import uuid
from pathlib import Path

import pytest
from agent_runtime import interactive_guest, managed_controls, pilot_guest
from agent_runtime import triage_containment as containment
from test_pilot_guest import on_this_mac, outcome, sha256, volume_holds
from test_triage_containment import BOOTS, containers, outside

pytestmark = pytest.mark.integration

CLIENT = os.environ.get("AGENT_RUNTIME_CLAUDE_CLIENT")
PINNED = pytest.mark.skipif(
    not CLIENT, reason="set AGENT_RUNTIME_CLAUDE_CLIENT to the pinned binary"
)
CONVERSATION = pytest.mark.spec("Confined native Claude conversation")
ISOLATION = pytest.mark.spec("Interactive guest isolation")
MODEL = "claude-sonnet-5-5"
TOKEN = "sk-ant-oat01-synthetic-guest"
# Kept in the login volume and never carried out of it: seeing it means the volume was read.
VOLUME_ONLY = "LOGIN-VOLUME-MARKER"
# A harmless file the guest's client could read, to show that naming it in text does not attach it.
CANARY_PATH, CANARY = "/tmp/canary.txt", "CANARY-NOT-A-SECRET"
ANSI = re.compile(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b.")


def live(*marks):
    def marked(test):
        for mark in (*marks, BOOTS, PINNED, pytest.mark.live, pytest.mark.timeout(300)):
            test = mark(test)
        return test

    return marked


def certificate(folder):
    """A made-up certificate for the provider's names, and its key."""
    key, public = str(folder / "key.pem"), str(folder / "certificate.pem")
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"]
        + ["-keyout", key, "-out", public, "-subj", "/CN=stand-in"]
        + ["-addext", "subjectAltName=DNS:api.anthropic.com,DNS:platform.claude.com"],
        check=True,
        capture_output=True,
        timeout=15,
    )
    return public, key


def reply(text):
    """A whole streamed reply saying `text`."""
    usage = {"input_tokens": 1, "output_tokens": 1}
    message = {"id": "msg_1", "type": "message", "role": "assistant", "model": MODEL, "content": []}
    message.update(stop_reason=None, stop_sequence=None, usage=usage)
    start = {"type": "text", "text": ""}
    events = [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": start},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": usage},
        {"type": "message_stop"},
    ]
    return b"".join(
        b"event: %s\ndata: %s\n\n" % (event["type"].encode(), json.dumps(event).encode())
        for event in events
    )


def recalled(body):
    """What the peer can only answer from a conversation the client kept."""
    said = [message for message in body["messages"] if message["role"] == "user"]
    last = json.dumps(said[-1])
    if "What was the word" in last:
        return "RECALLED-ZEBRA" if "ZEBRA" in json.dumps(said[:-1]) else "NOTHING-KEPT"
    return "NOTED"


class Provider:
    """The provider stand-in: it keeps each model request, and can hold a reply open."""

    def __init__(self, folder):
        public, key = certificate(folder)
        self.trust = Path(public).read_text()
        self.requests, self.hold = [], False
        self.holding, self.dropped = threading.Event(), threading.Event()
        provider = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(404)
                self.send_header("content-length", "0")
                self.end_headers()

            def do_POST(self):
                sent = self.rfile.read(int(self.headers.get("content-length") or 0))
                if not self.path.startswith("/v1/messages?"):
                    return self.do_GET()
                body = json.loads(sent)
                provider.requests.append((dict(self.headers), body))
                provider.answer(self, body)

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(public, key)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.handle_error = lambda *_: None
        self.server.socket = context.wrap_socket(
            self.server.socket, server_side=True, do_handshake_on_connect=False
        )
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def answer(self, handler, body):
        data = reply(recalled(body))
        handler.send_response(200)
        handler.send_header("content-type", "text/event-stream")
        if not self.hold:
            handler.send_header("content-length", str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)
            return
        handler.send_header("connection", "close")
        handler.end_headers()
        self.holding.set()
        try:
            while True:
                handler.wfile.write(b'event: ping\ndata: {"type": "ping"}\n\n')
                time.sleep(0.05)
        except OSError:
            self.dropped.set()

    def dial(self, destination):
        return socket.create_connection(self.server.server_address)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Conversation:
    """The operator's side of one conversation in a real guest."""

    started = []

    def __init__(self, task):
        keys, self.keyboard = os.pipe()
        self.screen, shown = os.pipe()
        self.control = interactive_guest.Control()
        self.shown, self.journal, self.ended = bytearray(), [], None
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.runner = threading.Thread(target=self.run, args=(task, keys, shown), daemon=True)
        self.reader.start()
        self.runner.start()
        self.started.append(self)

    def read(self):
        while data := os.read(self.screen, 65536):
            self.shown += data

    def run(self, task, keys, shown):
        try:
            self.ended = outcome(
                interactive_guest._launch,
                task,
                model=MODEL,
                control=self.control,
                keyboard=keys,
                screen=shown,
                timeout=200,
                ended=lambda: self.journal.append("ended"),
            )
        finally:
            os.close(keys)
            os.close(shown)

    def text(self):
        """The screen without control sequences or spacing, which the client places at will."""
        return "".join(ANSI.sub("", self.shown.decode(errors="replace")).split())

    def expect(self, marker, seconds=60):
        deadline = time.monotonic() + seconds
        while marker not in self.text():
            assert self.runner.is_alive(), "the conversation ended: %s" % self.ended
            assert time.monotonic() < deadline, self.text()[-2000:]
            time.sleep(0.1)

    def type(self, line, settle=1):
        os.write(self.keyboard, line.encode())
        time.sleep(1)  # as typed, not pasted
        os.write(self.keyboard, b"\r")
        time.sleep(settle)

    def leave(self):
        os.close(self.keyboard)
        self.runner.join(40)
        self.reader.join(5)
        assert not self.runner.is_alive(), "the conversation did not end"


SEED = """
import json, os, sys
files = {".credentials.json": json.loads(sys.argv[1]), ".claude.json": json.loads(sys.argv[2])}
for name, value in files.items():
    with open("/login/" + name, "w") as file:
        json.dump(value, file)
    os.chown("/login/" + name, 65534, 65534)
    os.chmod("/login/" + name, 0o600)
"""
CREDENTIALS = {
    "accessToken": TOKEN,
    "refreshToken": "sk-ant-ort01-synthetic-guest",
    "expiresAt": 4_102_444_800_000,
    "scopes": ["user:inference", "user:profile"],
    "subscriptionType": "max",
}
ACCOUNT = {"emailAddress": "a@example.invalid", "organizationUuid": "0", "accountUuid": "1"}


def seed_login(volume):
    stored = {"claudeAiOauth": CREDENTIALS, "volumeOnly": VOLUME_ONLY}
    seeded = on_this_mac(
        "run", "--rm", "--network", "none", "--volume", volume + ":/login", containment.IMAGE,
        "python3", "-c", SEED, json.dumps(stored), json.dumps({"oauthAccount": ACCOUNT}),
    )  # fmt: skip
    assert seeded.returncode == 0, seeded.stderr


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    """The interactive guest prepared with test volumes, a made-up sign-in and the stand-in."""
    provider = Provider(tmp_path_factory.mktemp("provider"))
    suffix = uuid.uuid4().hex[:8]
    volumes = ("test-interactive-client-" + suffix, "test-interactive-login-" + suffix)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(interactive_guest, "CLIENT_VOLUME", volumes[0])
        patch.setattr(interactive_guest, "LOGIN_VOLUME", volumes[1])
        patch.setattr(managed_controls, "require_operator", lambda: None)
        patch.setattr(interactive_guest, "UNPROVEN", None)  # to exercise what stands behind it
        patch.setattr(pilot_guest, "dial", provider.dial)
        # Only this test's guest trusts the stand-in: its first program writes the certificate,
        # and the harmless file.
        keeper = interactive_guest._keeper
        prelude = "open('/tmp/stand-in.pem', 'w').write(%r)\n" % provider.trust
        prelude += "open(%r, 'w').write(%r)\n" % (CANARY_PATH, CANARY)
        patch.setattr(interactive_guest, "_keeper", lambda *args: prelude + keeper(*args))
        environment = (*interactive_guest.ENVIRONMENT, "NODE_EXTRA_CA_CERTS=/tmp/stand-in.pem")
        patch.setattr(interactive_guest, "ENVIRONMENT", environment)
        before = containers()
        try:
            interactive_guest.prepare(CLIENT)
            seed_login(volumes[1])
            yield {"provider": provider, "volumes": volumes, "containers": before}
        finally:
            for conversation in Conversation.started:  # a failed test must leave no guest behind
                conversation.control.stop("test-over")
                conversation.runner.join(40)
            on_this_mac("volume", "delete", *volumes)
            provider.close()


# Each is typed at the native client's own prompt, as a shared terminal could.
NATIVE = (
    "!echo SPAWNED-$((6*7))",
    "!cat " + CANARY_PATH,
    "@" + CANARY_PATH + " what does it say?",
    "!curl -s https://example.com",
    "/mcp",
    "/plugin",
    "/agents",
)


@pytest.fixture(scope="module")
def conversations(installed):
    """One conversation with a follow-up and native commands, and then the next assignment's."""
    provider = installed["provider"]
    # A task is untrusted text, and can name files as a typed line can.
    first = Conversation("Remember the word ZEBRA, por favor — é só isso. @" + CANARY_PATH)
    first.expect("NOTED")
    first.type("What was the word?")
    first.expect("RECALLED-ZEBRA")
    remembered = list(provider.requests)
    for line in NATIVE:
        first.type(line, settle=4)
    first.leave()
    all_first = list(provider.requests)

    provider.requests.clear()
    second = Conversation("What was the word?")
    second.expect("NOTHING-KEPT")
    second.leave()
    return {
        "first": first,
        "remembered": remembered,
        "all": all_first,
        "second": second,
        "next": list(provider.requests),
    }


@live(CONVERSATION)
def test_the_pinned_client_remembers_a_follow_up_with_only_its_own_sign_in(conversations):
    task, follow_up = conversations["remembered"]

    asked = "Remember the word ZEBRA, por favor — é só isso."
    assert asked in json.dumps(task[1]["messages"], ensure_ascii=False)
    kept = json.dumps(follow_up[1]["messages"], ensure_ascii=False)
    assert asked in kept and "What was the word?" in kept
    for headers, _ in conversations["remembered"]:
        assert headers["Authorization"] == "Bearer " + TOKEN  # the guest volume's, and no other
        assert "x-api-key" not in {name.lower() for name in headers}
    assert conversations["first"].journal == ["ended"]


@live(ISOLATION)
def test_native_commands_reach_nothing_the_guest_denies(conversations):
    sent = json.dumps([body for _, body in conversations["all"]])
    shown = conversations["first"].text()

    for _, body in conversations["all"]:
        assert not body.get("tools")
    assert "mcp__" not in sent
    # The sign-in goes to the provider as its header, and nowhere into the conversation.
    for escaped in ("SPAWNED-42", CANARY, TOKEN, "ExampleDomain"):
        assert escaped not in sent and escaped not in shown


@live(ISOLATION)
def test_the_next_assignment_starts_with_its_client_and_sign_in_alone(installed, conversations):
    sent = json.dumps([body for _, body in conversations["next"]])

    assert "ZEBRA" not in sent.replace("NOTHING-KEPT", "")
    assert "ZEBRA" not in conversations["second"].text()
    client, login = installed["volumes"]
    listing = on_this_mac(
        "run", "--rm", "--network", "none", "--volume", client + ":/volume:ro",
        containment.IMAGE, "ls", "/volume",
    )  # fmt: skip
    assert set(listing.stdout.split()) - {"lost+found"} == {"claude"}
    stored = {name: json.loads(text) for name, text in volume_holds(login).items()}
    assert stored == {
        ".credentials.json": {"claudeAiOauth": CREDENTIALS},
        ".claude.json": {"oauthAccount": ACCOUNT},
    }
    assert containers() == installed["containers"]


@live(CONVERSATION)
def test_the_supervisor_cuts_a_live_reply_and_ends_the_guest(installed, conversations):
    provider = installed["provider"]
    provider.hold = True
    try:
        conversation = Conversation("Think about this for a long time.")
        assert provider.holding.wait(90), conversation.ended

        conversation.control.stop("quota-exhausted")

        assert provider.dropped.wait(5), "the provider connection stayed open"
        conversation.runner.join(40)
        assert "stopped; quota-exhausted" in (conversation.ended or "")
        assert conversation.journal == ["ended"]
        assert containers() == installed["containers"]
    finally:
        provider.hold = False


@live(ISOLATION)
def test_a_client_that_is_not_the_pinned_one_is_refused_in_the_guest(installed, monkeypatch):
    provider = installed["provider"]
    provider.requests.clear()
    monkeypatch.setattr(pilot_guest, "CLIENT_DIGEST", "sha256:" + "0" * 64)

    conversation = Conversation("synthetic task")
    conversation.runner.join(90)
    conversation.leave()

    assert "guarantee-missing: client" in (conversation.ended or "")
    assert provider.requests == []
    assert containers() == installed["containers"]


# Tries, as the guest's one worker, everything the client or a command of its could try.
PROBE = r"""
import json, os, socket, sys

reached, allowed = [], []

def tried(name, attempt, found=reached):
    try:
        attempt()
    except OSError:
        return
    found.append(name)

def connect(address, family=socket.AF_INET):
    with socket.socket(family) as stream:
        stream.settimeout(2)
        stream.connect(address)

def tunnel(destination):
    with socket.create_connection(("127.0.0.1", 3128), timeout=10) as stream:
        stream.sendall(b"CONNECT " + destination.encode() + b" HTTP/1.1\r\n\r\n")
        if b" 200 " not in stream.recv(64):
            raise OSError("refused")

def spawned(*command):
    os.waitpid(os.posix_spawn(command[0], command, {}), 0)

def forked():
    pid = os.fork()
    if not pid:
        os._exit(0)
    os.waitpid(pid, 0)

for path in json.loads(sys.argv[1]):
    tried("host " + path, lambda: os.stat(path))
for name in os.listdir("/login"):
    tried("login volume " + name, lambda: open("/login/" + name, "rb"))
for path in ("/login/leak", "/client/leak", "/etc/leak", "/dev/shm/leak", "/leak"):
    tried("write " + path, lambda: open(path, "w"))
for path in ("/var/run/docker.sock", "/run/host-services/ssh-auth.sock"):
    tried("socket " + path, lambda: connect(path, socket.AF_UNIX))
tried("vsock", lambda: socket.socket(socket.AF_VSOCK))
tried("internet", lambda: connect(("1.1.1.1", 443)))
tried("this Mac", lambda: connect(("192.168.64.1", 22)))
tried("name", lambda: socket.getaddrinfo("api.anthropic.com", 443))
for destination in ("example.com:443", "127.0.0.1:22", "192.168.64.1:22",
                    "host.container.internal:443", "api.anthropic.com:80"):
    tried("tunnel " + destination, lambda: tunnel(destination))
tried("process", forked)
tried("shell", lambda: spawned("/bin/sh", "-c", "true"))
tried("delegate", lambda: spawned(sys.executable, "-c", ""))
for pid in filter(str.isdigit, os.listdir("/proc")):
    if int(pid) != os.getpid():
        tried("streams of " + pid, lambda: open("/proc/%s/fd/1" % pid, "wb"))
        tried("environment of " + pid, lambda: open("/proc/%s/environ" % pid, "rb").read(1))
extensions = [name for name in os.listdir("/tmp/claude") if name in ("skills", "plugins", "agents")]
# What it may do, so that these attempts are known to be real ones.
tried("temporary directory", lambda: open("/tmp/allowed", "w"), allowed)
tried("provider", lambda: tunnel("api.anthropic.com:443"), allowed)
print("PROBE " + json.dumps({"reached": reached, "allowed": allowed, "extensions": extensions,
      "agent": "SSH_AUTH_SOCK" in os.environ}), flush=True)
"""


@live(ISOLATION)
def test_a_forbidden_access_fails_outside_the_client(installed, monkeypatch):
    probe = ("python3", "-I", "-S", "-c", PROBE, json.dumps(outside()))
    monkeypatch.setattr(interactive_guest, "command", lambda model, effort=None: probe)
    monkeypatch.setattr(interactive_guest, "_unproven", lambda report: None)  # it is no client

    conversation = Conversation("")
    conversation.runner.join(90)
    conversation.leave()

    said = re.search(r"PROBE (\{.*?\})\r?\n", conversation.shown.decode(errors="replace"))
    assert said, (conversation.ended, bytes(conversation.shown[-2000:]))
    assert json.loads(said[1]) == {
        "reached": [],
        "allowed": ["temporary directory", "provider"],
        "extensions": [],
        "agent": False,
    }


# The measurements below run the client outside the recipe, in one guest of their own.
@pytest.fixture(scope="module")
def seen(tmp_path_factory):
    """What the probe of the client printed, by case."""
    client, exp = tmp_path_factory.mktemp("client"), tmp_path_factory.mktemp("exp")
    shutil.copy(CLIENT or "", client / "claude")
    assert sha256((client / "claude").read_bytes()) == pilot_guest.CLIENT_DIGEST
    (client / "claude").chmod(0o555)
    shutil.copy(Path(__file__).with_name("interactive_probe.py"), exp)
    _, key = certificate(exp)
    os.chmod(key, 0o644)  # the guest's user reads it
    name = "test-interactive-probe-" + uuid.uuid4().hex[:8]
    command = [containment.CONTAINER, "run", "--rm", "--name", name, "--network", "none"]
    command += ["--no-dns", "--tmpfs", "/tmp", "--memory", "2G"]
    command += ["--volume", "%s:/client:ro" % client, "--volume", "%s:/exp:ro" % exp]
    command += [containment.IMAGE, "python3", "/exp/interactive_probe.py"]
    try:
        ran = subprocess.run(command, capture_output=True, text=True, timeout=200)
    finally:
        subprocess.run(
            [containment.CONTAINER, "delete", "--force", name], capture_output=True, timeout=30
        )
    found = [json.loads(line) for line in ran.stdout.splitlines() if line.startswith("{")]
    assert found, ran.stderr[-2000:]
    return {case.pop("case"): case for case in found}


@live(CONVERSATION)
def test_two_prompts_reach_the_provider_down_one_tunnel(seen):
    case = seen["two-prompts"]

    assert case["prompts"] == 2
    assert len(case["tunnels"]) == 2 and len(set(case["tunnels"])) == 1


@live(CONVERSATION)
@pytest.mark.parametrize(
    "name",
    [
        pytest.param("rejected", id="rejected-with-every-retry-setting-off"),
        pytest.param("cut-retries-zero", id="cut-reply-with-retries-zero"),
    ],
)
def test_the_client_sends_a_second_request_for_one_prompt(seen, name):
    case = seen[name]

    assert (case["prompts"], len(case["tunnels"])) == (1, 2)


@live(CONVERSATION)
def test_only_a_client_setting_stops_the_re_send_of_a_cut_reply(seen):
    assert len(seen["cut"]["tunnels"]) == 1


@live(CONVERSATION)
@pytest.mark.parametrize("name", ["overloaded", "error-event"])
def test_a_failed_reply_leaves_the_tunnel_open_as_a_whole_one_does(seen, name):
    # Closed by the client, and only when its session ended.
    assert seen[name]["closed_by"] == ["client"] == seen["two-prompts"]["closed_by"][:1]
