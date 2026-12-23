"""The interactive Claude guest with local stand-ins; no provider is called and no VM booted.

test_interactive_client.py proves the same guest with the pinned client in real VMs.
"""

import json
import os
import subprocess
import sys
import threading
import time
from contextlib import suppress

import pytest
from agent_runtime import interactive_guest, managed_controls, pilot_guest
from agent_runtime import triage_containment as containment
from test_pilot_guest import (  # noqa: F401
    CLIENT,
    outcome,
    relay_command,
    settled,
    sha256,
    stand_in,
    status,
    through,
)
from test_triage_containment import MAC, Journal, alive, machine  # noqa: F401

pytestmark = pytest.mark.integration

CONVERSATION = pytest.mark.spec("Confined native Claude conversation")
ISOLATION = pytest.mark.spec("Interactive guest isolation")

MODEL = "claude-sonnet-5-5"
# What the client says of itself in a guest that is as approved.
SIGNED_IN = {"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max"}
ISOLATED = {"tools": [], "mcp_servers": [], "plugins": [], "apiKeySource": "none"}


@CONVERSATION
def test_cutting_the_connection_ends_open_streams_and_opens_no_other(stand_in):  # noqa: F811
    with pilot_guest.Relay(relay_command(), stand_in.dial) as relay:
        _, connection = through(relay.port, "api.anthropic.com:443")
        connection.sendall(b"ping")
        assert connection.recv(4) == b"pong"
        connection.settimeout(5)

        relay.cut()

        with connection:
            assert connection.recv(1) == b""
        assert stand_in.closed.wait(5)
        assert status(relay.port, "api.anthropic.com:443").split()[1] == "403"
    assert stand_in.asked == ["api.anthropic.com:443"]


# The guest's client: it says what it was started with and what is typed at its terminal.
FAKE_CLIENT = """
import os, sys
print("args=%r tty=%r" % (sys.argv[1:], os.isatty(0) and os.isatty(1)), flush=True)
for line in sys.stdin:
    print("got=" + line.strip(), flush=True)
"""


LEAVING_CLIENT = """
import sys, time
sys.stdin.readline()
time.sleep(0.3)
"""


def keeper(tmp_path, source, *command, checked=False):
    """The guest's own first program on this host, running `source` as its client.

    Only the confinement, which needs the guest's Linux, is stood in. `checked` keeps the guest's
    check of its two volumes, with `tmp_path` standing for the client's.
    """
    client, carried = tmp_path / "claude", tmp_path / "carried"
    client.write_text("#!%s\n%s" % (sys.executable, source))
    client.chmod(0o755)
    head, call = interactive_guest._keeper().rsplit("converse(", 1)
    stubs = (
        "restrict = lambda *_: %r\n"
        "given, refused = lambda: [], lambda found: None\n"
        "unverified, configure = lambda *_: [], lambda *_: None\n"
        "os.mkdir = os.chdir = lambda *_: None\n"
        "carry_login = lambda source, target: open(%r, 'a').write(source + '>' + target + ' ')\n"
        % (str(client), str(carried))
    )
    if checked:
        stubs += (
            "from_volumes = unverified_\n"
            "unverified = lambda _, __, digest: from_volumes(%r, %r, digest)\n"
            % (str(tmp_path), str(tmp_path / "empty"))
        )
        head += "unverified_ = unverified\n"
    guest = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", head + stubs + "converse(" + call, *command],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    )
    return guest, carried


def read_until(stream, expected):
    said = b""
    while expected not in said:
        data = os.read(stream.fileno(), 4096)
        assert data, said
        said += data
    return said


@CONVERSATION
def test_the_guest_runs_the_client_on_a_terminal_with_the_task_as_its_first_prompt(tmp_path):
    guest, carried = keeper(tmp_path, FAKE_CLIENT, "claude", "--tools", "")
    assert guest.stdin and guest.stdout
    try:
        assert read_until(guest.stdout, b"\n") == b"guarded\n"
        guest.stdin.write("\n-the synthetic task, ação\0".encode())
        started = read_until(guest.stdout, b"tty=True")
        assert "args=['--tools', '', '--', '-the synthetic task, ação']".encode() in started
        guest.stdin.write(b"follow-up\r")
        read_until(guest.stdout, b"got=follow-up")
        assert carried.read_text() == "/login>/tmp/claude "

        guest.stdin.close()  # the host ends the conversation

        guest.wait(5)
        assert carried.read_text() == "/login>/tmp/claude /tmp/claude>/login "
    finally:
        guest.kill()
        guest.wait(5)
        guest.stdout.close()


@CONVERSATION
def test_a_client_that_ends_with_input_still_waiting_keeps_its_renewed_login(tmp_path):
    guest, carried = keeper(tmp_path, LEAVING_CLIENT, "claude")
    assert guest.stdin and guest.stdout
    try:
        assert read_until(guest.stdout, b"\n") == b"guarded\n"
        guest.stdin.write(b"\n\0")
        writing = threading.Thread(target=flood, args=(guest.stdin,), daemon=True)
        writing.start()
        while guest.stdout.read(65536):  # the terminal echoes what is typed
            pass

        assert guest.wait(5) == 0
        assert carried.read_text() == "/login>/tmp/claude /tmp/claude>/login "
    finally:
        guest.kill()
        guest.wait(5)
        guest.stdout.close()


def flood(stream):
    with suppress(OSError):
        while True:
            stream.write(b"typed ahead of the client\r" * 100)


@ISOLATION
def test_a_guest_whose_client_is_not_the_pinned_one_goes_no_further(tmp_path):
    (tmp_path / "empty").mkdir()
    guest, carried = keeper(tmp_path, FAKE_CLIENT, "claude", checked=True)
    assert guest.stdin and guest.stdout
    try:
        assert read_until(guest.stdout, b"\n") == b"guarantee-missing: client\n"
        guest.stdin.write(b"\n")

        assert guest.wait(5) == 1
        assert not carried.exists()  # the sign-in was never brought in
    finally:
        guest.kill()
        guest.wait(5)
        guest.stdout.close()


@CONVERSATION
def test_the_route_stays_closed_while_its_isolation_is_unproven(machine):  # noqa: F811
    refusals = (
        interactive_guest.unavailable() or "",
        outcome(
            interactive_guest._launch,
            "synthetic task",
            model=MODEL,
            control=interactive_guest.Control(),
            timeout=5,
        ),
        outcome(interactive_guest.sign_in, timeout=5),
    )

    for refusal in refusals:
        assert "Claude interactive route unavailable: isolation-unproven" in refusal
    assert machine.calls() == []


@pytest.fixture
def prepared(machine, monkeypatch, tmp_path):  # noqa: F811
    """A stand-in installation whose interactive guest was prepared, with the closed route opened
    so that what stands behind it can be exercised."""
    monkeypatch.setattr(interactive_guest, "UNPROVEN", None)
    client = tmp_path / "approved-client"
    client.write_bytes(CLIENT)
    monkeypatch.setattr(pilot_guest, "CLIENT_DIGEST", sha256(CLIENT))
    monkeypatch.setattr(managed_controls, "require_operator", lambda: None)
    interactive_guest.prepare(str(client))
    machine.configure(report=json.dumps({"login": SIGNED_IN, "session": ISOLATED}))
    return machine


class Operator:
    """The operator's side of one conversation: a keyboard, and a screen nobody has to read."""

    def __init__(self, typed=b"", *, leaves=True, control=None, task="synthetic task", **journal):
        keys, self.keyboard = os.pipe()
        self.screen, shown = os.pipe()
        self.pipes = [keys, self.screen, shown, self.keyboard]
        os.write(self.keyboard, typed)
        if leaves:
            self.pipes.remove(self.keyboard)
            os.close(self.keyboard)
        self.control, self.ended = control or interactive_guest.Control(), None
        arguments = {"keyboard": keys, "screen": shown, "control": self.control, **journal}
        self.thread = threading.Thread(target=self.converse, args=(task, arguments), daemon=True)
        self.thread.start()

    def converse(self, task, arguments):
        self.ended = outcome(interactive_guest._launch, task, model=MODEL, timeout=10, **arguments)

    def finished(self):
        """How the conversation ended: the refusal's text, or what was returned."""
        self.thread.join(8)
        assert not self.thread.is_alive(), "the conversation did not end"
        return self.ended

    def close(self):
        for descriptor in self.pipes:
            os.close(descriptor)


@pytest.fixture
def operator():
    made = []

    def start(*args, **kwargs):
        made.append(Operator(*args, **kwargs))
        return made[-1]

    yield start
    for one in made:
        one.close()


@MAC
@CONVERSATION
def test_the_task_and_what_the_operator_types_reach_the_approved_guest(prepared, operator):
    conversation = operator(b"follow-up")

    assert conversation.finished().startswith("released: ")
    assert prepared.received() == b"synthetic task\0follow-up"
    assert os.read(conversation.screen, 100) == b"reply"
    command = list(interactive_guest.command(MODEL))
    assert prepared.guest_command()[-len(command) :] == command
    # Its own client and sign-in, and never the one-shot pilot's.
    assert prepared.volumes() == [interactive_guest.CLIENT_VOLUME, interactive_guest.LOGIN_VOLUME]
    assert not {pilot_guest.CLIENT_VOLUME, pilot_guest.LOGIN_VOLUME} & set(prepared.volumes())


@MAC
@CONVERSATION
def test_the_plugins_built_into_the_client_do_not_close_the_route(prepared, operator):
    built_in = [{"name": "cc-plugin-privacy", "path": "builtin"}]
    session = {**ISOLATED, "plugins": built_in}
    prepared.configure(report=json.dumps({"login": SIGNED_IN, "session": session}))

    assert operator().finished().startswith("released: ")

    assert prepared.received() == b"synthetic task\0"


@ISOLATION
def test_the_client_is_started_without_tools_extensions_or_a_credential_of_the_hosts():
    command = interactive_guest.command(MODEL, "high")

    assert command[0] == "claude"
    for option, value in (
        ("--tools", ""),
        ("--setting-sources", ""),
        ("--permission-mode", "dontAsk"),
        ("--model", MODEL),
        ("--effort", "high"),
    ):
        assert command[command.index(option) + 1] == value
    assert {"--strict-mcp-config", "--disable-slash-commands"} <= set(command)
    names = dict(entry.split("=", 1) for entry in interactive_guest.ENVIRONMENT)
    assert names["HTTPS_PROXY"] == "http://127.0.0.1:%d" % pilot_guest.PROXY_PORT
    # The connection stays the client's own TLS: nothing of ours is its server or signs for one.
    assert not [name for name in names if name.startswith(("ANTHROPIC_", "NODE_"))]
    assert not [name for name in names if "TOKEN" in name or "KEY" in name]


@MAC
@CONVERSATION
@pytest.mark.parametrize(
    ("said", "reason"),
    [
        pytest.param({"login": None}, "login-unverified", id="login-unanswered"),
        pytest.param({"login": {**SIGNED_IN, "loggedIn": False}}, "login-unverified", id="out"),
        pytest.param(
            {"login": {**SIGNED_IN, "authMethod": "api_key"}}, "login-unverified", id="api-key"
        ),
        pytest.param(
            {"login": {**SIGNED_IN, "subscriptionType": None}},
            "login-unverified",
            id="no-subscription",
        ),
        pytest.param({"session": None}, "isolation-unverified", id="session-unanswered"),
        pytest.param(
            {"session": {**ISOLATED, "tools": ["Bash"]}}, "isolation-unverified", id="tool"
        ),
        pytest.param(
            {"session": {**ISOLATED, "mcp_servers": [{"name": "x"}]}},
            "isolation-unverified",
            id="mcp",
        ),
        pytest.param(
            {"session": {**ISOLATED, "plugins": [{"name": "x"}]}},
            "isolation-unverified",
            id="plugin",
        ),
        pytest.param(
            {"session": {**ISOLATED, "apiKeySource": "ANTHROPIC_API_KEY"}},
            "isolation-unverified",
            id="key-source",
        ),
    ],
)
def test_a_guest_that_cannot_show_its_login_and_isolation_receives_nothing(
    prepared, operator, said, reason
):
    prepared.configure(report=json.dumps({"login": SIGNED_IN, "session": ISOLATED, **said}))

    refusal = operator(b"typed").finished()

    assert "Claude interactive route unavailable: " + reason in refusal
    assert prepared.received() == b""


@MAC
@CONVERSATION
@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        pytest.param("unidentified", "termination-unproven", id="vm-unidentified"),
        pytest.param("no-connection", "relay-unavailable", id="no-connection"),
        pytest.param("unguarded", "guarantee-missing: network", id="not-isolated"),
        pytest.param("stopped", "stopped; quota-exhausted", id="already-stopped"),
    ],
)
def test_a_guest_the_supervisor_cannot_hold_receives_nothing(
    prepared, operator, monkeypatch, broken, reason
):
    control = interactive_guest.Control()
    if broken == "unidentified":
        monkeypatch.setattr(containment, "VM_PROGRAM", "/not/the/virtual/machine")
    elif broken == "no-connection":
        monkeypatch.setattr(pilot_guest, "RELAY", "raise SystemExit(1)")
    elif broken == "unguarded":
        prepared.configure(guard="guarantee-missing: network")
    else:
        control.stop("quota-exhausted")

    assert reason in operator(b"typed", control=control).finished()

    assert prepared.received() == b""


@MAC
@CONVERSATION
@pytest.mark.parametrize(
    ("reply", "leaves"),
    [
        pytest.param("hang", False, id="silent"),
        # The viewer is gone: the guest has more to show than the screen will take.
        pytest.param("flood", True, id="screen-unread"),
    ],
)
def test_the_supervisor_stops_a_live_conversation_without_the_terminal(
    prepared, operator, reply, leaves
):
    prepared.configure(reply=reply, report=json.dumps({"login": SIGNED_IN, "session": ISOLATED}))
    journal = Journal(prepared)
    conversation = operator(leaves=leaves, ended=journal.ended)
    started = prepared.root / "started"
    assert settled(started.exists)
    if not leaves:
        time.sleep(0.3)  # the guest is silent and waiting; no terminal event will come

    conversation.control.stop("quota-exhausted")

    assert "stopped; quota-exhausted" in conversation.finished()
    # The original VM is proven gone, which the journal is told before cleanup.
    assert journal.entries == [("ended", False, False)]
    assert not alive(prepared.vm()) and "delete" in prepared.calls()


@MAC
@ISOLATION
def test_the_operator_signs_the_interactive_guest_in_to_its_own_volume(prepared, monkeypatch):
    prepared.configure(report=None)  # a sign-in guest asks its client nothing first
    asked, run = [], containment.run

    def recorded(*args, **kwargs):
        asked.append(kwargs["guest"])
        return run(*args, **kwargs)

    monkeypatch.setattr(containment, "run", recorded)
    keys, typed = os.pipe()
    os.close(typed)
    keyboard = os.dup(0)
    os.dup2(keys, 0)
    os.close(keys)
    monkeypatch.setattr(os, "isatty", lambda _: True)
    try:
        interactive_guest.sign_in(timeout=10)
    finally:
        os.dup2(keyboard, 0)
        os.close(keyboard)

    assert prepared.guest_command()[-4:] == list(pilot_guest.SIGN_IN)
    assert ("volume", "/login", interactive_guest.LOGIN_VOLUME, False) in asked[0].mounts


@ISOLATION
def test_only_the_client_and_the_sign_in_volume_outlive_the_guest():
    recipe = interactive_guest._guest()

    # The client read-only, the sign-in, and a temporary directory that ends with the VM.
    assert recipe.mounts == (
        ("tmpfs", "/tmp"),
        ("volume", "/client", interactive_guest.CLIENT_VOLUME, True),
        ("volume", "/login", interactive_guest.LOGIN_VOLUME, False),
    )


@MAC
@ISOLATION
def test_a_guest_configured_with_other_settings_is_refused_before_it_starts(prepared, operator):
    prepared.configure(drift={"add-environment": "CLAUDE_CODE_MAX_RETRIES=9"})

    refusal = operator(b"typed").finished()

    assert "guarantee-missing" in refusal
    assert prepared.received() == b""
    assert "start" not in prepared.calls()


@MAC
@CONVERSATION
def test_the_route_names_what_keeps_it_unavailable(prepared, operator):
    assert interactive_guest.unavailable() is None
    volumes_file = prepared.root / "volumes.json"
    found = json.loads(volumes_file.read_text())
    # The one-shot pilot's volumes are not a substitute.
    volumes_file.write_text(
        json.dumps({name.replace("interactive-claude", "pilot"): v for name, v in found.items()})
    )

    for said in (interactive_guest.unavailable() or "", operator(b"typed").finished()):
        assert "Claude interactive route unavailable: " in said and "guest-unprepared" in said
    assert prepared.received() == b""
    prepared.configure(service="stopped")
    assert "service-unavailable" in (interactive_guest.unavailable() or "")
