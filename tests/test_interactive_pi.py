"""The interactive Pi guest with local stand-ins; no provider is called.

The stand-in cases boot no VM: a stand-in `container` command and the guest's own first program
run on this host. The last group runs the pinned Pi release in disposable VMs with no network,
test-only volumes, a made-up sign-in and a TLS stand-in in this process; it is opt-in
(AGENT_RUNTIME_LIVE_VM=1 and AGENT_RUNTIME_PI_CLIENT=<the pinned linux-arm64 archive>).
"""

import base64
import http.server
import io
import json
import os
import re
import select
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import termios
import threading
import time
import uuid
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from agent_runtime import (
    guest_releases,
    guest_terminal,
    interactive_channel,
    interactive_pi,
    managed_controls,
    pilot_guest,
)
from agent_runtime.guest_releases import Release
from guest_publisher import stand_in_publisher
from test_managed_triage import ZONE, policy, publish
from test_pilot_guest import (  # noqa: F401
    on_this_mac,
    operator_types,
    outcome,
    relay_command,
    sha256,
    stand_in,
    status,
    through,
    volume_holds,
)
from test_triage_containment import BOOTS, MAC, alive, containers, machine  # noqa: F401

pytest_plugins = ["test_managed_admission"]
pytestmark = pytest.mark.integration

PI = pytest.mark.spec("Confined native Pi conversation")

MODEL = "openai-codex/gpt-6.1-sol"
TASK = "Remember the word ZEBRA, por favor — é só isso."
ACCOUNT = "person@example.invalid"
ACCOUNT_ID = "acct-synthetic"
UNAVAILABLE = "Pi interactive route unavailable: "
LONG_LIVED = 4_102_444_800_000


def token(email=ACCOUNT, plan="plus"):
    """A made-up access token with the claims the client's real one carries."""
    claims = {
        "https://api.openai.com/profile": {"email": email},
        "https://api.openai.com/auth": {
            "chatgpt_account_id": ACCOUNT_ID,
            **({"chatgpt_plan_type": plan} if plan else {}),
        },
    }
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return "synthetic.%s.signature" % body


def chatgpt(**changes):
    """The one credential Pi keeps for a ChatGPT sign-in."""
    credential = {
        "type": "oauth",
        "access": token(),
        "refresh": "synthetic-refresh",
        "expires": LONG_LIVED,
        "accountId": ACCOUNT_ID,
    }
    return {**credential, **changes}


# What a configuration directory could also hold, none of which may reach or leave a guest.
OTHERS = {
    "openai": {"type": "api_key", "key": "sk-synthetic-host-key"},
    "anthropic": {"type": "oauth", "access": "claude-host-token", "refresh": "r", "expires": 1},
}


def stored(folder):
    path = folder / "auth.json"
    return json.loads(path.read_text()) if path.exists() else None


# The guest's client: what it was started with, the sign-in it can see and what is typed.
FAKE_CLIENT = """
import json, os, sys
with open(os.path.join(os.environ["PI_CODING_AGENT_DIR"], "auth.json")) as file:
    seen = json.load(file)
print("args=%s" % json.dumps(sys.argv[1:]), flush=True)
print("auth=%s" % json.dumps(seen), flush=True)
for line in sys.stdin:
    print("got=" + line.strip(), flush=True)
"""


def guest_program(
    tmp_path, source, *command, carry=False, attest=True, reads=False, size=(40, 120)
):
    """The guest's own first program on this host, running `source` as its client.

    Only the confinement, which needs the guest's Linux, and the guest's directories are stood in.
    """
    client = tmp_path / "pi"
    client.write_text("#!%s\n%s" % (sys.executable, source))
    client.chmod(0o755)
    program = interactive_pi._program(attest=attest, carry=carry, reads=reads, size=size)
    head, call = program.rsplit("converse(", 1)
    stubs = (
        "restrict = lambda *_: %r\n"
        "given, refused = lambda: [], lambda found: None\n"
        "unapproved = lambda *_: []\n"
        "LOGIN, STATE, HOME, WORK = %r, %r, %r, %r\n"
        % (str(client), *(str(tmp_path / name) for name in ("login", "state", "home", "work")))
    )
    guest = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", head + stubs + "converse(" + call, *command],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={"PI_CODING_AGENT_DIR": str(tmp_path / "state")},
        bufsize=0,
    )
    return guest


def read_until(stream, expected):
    said = b""
    while expected not in said:
        data = os.read(stream.fileno(), 4096)
        assert data, said
        said += data
    return said


@contextmanager
def ended(guest):
    try:
        yield guest
    finally:
        guest.kill()
        guest.wait(5)
        guest.stdout.close()


def signed_in(tmp_path, credential=None, others=OTHERS):
    login = tmp_path / "login"
    login.mkdir()
    (login / "auth.json").write_text(
        json.dumps({**others, "openai-codex": credential or chatgpt()})
    )
    return login


@PI
@pytest.mark.parametrize(
    ("task", "sent"),
    [
        pytest.param("-the synthetic task, ação", "-the synthetic task, ação", id="text"),
        # Pi reads the file a leading `@` names into the prompt, the guest's sign-in included.
        pytest.param("@/tmp/pi/auth.json", " @/tmp/pi/auth.json", id="names-a-file"),
    ],
)
def test_the_guest_holds_a_conversation_with_only_its_chatgpt_sign_in(tmp_path, task, sent):
    login = signed_in(tmp_path)
    before = (login / "auth.json").read_text()

    with ended(guest_program(tmp_path, FAKE_CLIENT, "pi", "--no-tools")) as guest:
        # The report and guarded marker can arrive together in one pipe read.
        reported = guest.stdout.readline().decode()
        assert reported.startswith("report "), reported
        assert json.loads(reported.removeprefix("report ")) == {
            "email": ACCOUNT,
            "plan": "plus",
            "expires": LONG_LIVED,
        }
        assert guest.stdout.readline() == b"guarded\n"
        guest.stdin.write(("\n%s\0" % task).encode())
        started = read_until(guest.stdout, b'"accountId": "%s"}}' % ACCOUNT_ID.encode()).decode()
        arguments, seen = (
            json.loads(line.split("=", 1)[1]) for line in started.splitlines() if "=" in line
        )
        assert arguments == ["--no-tools", "--", sent]
        assert seen == {"openai-codex": chatgpt()}
        guest.stdin.write(b"follow-up\r")
        read_until(guest.stdout, b"got=follow-up")
        guest.stdin.close()
        guest.wait(5)

    # A conversation writes nothing back.
    assert (login / "auth.json").read_text() == before


@pytest.mark.spec("Connected interactive investigation")
def test_an_investigations_host_answers_only_a_whole_bounded_request_while_it_holds_it():
    asked = []

    def answer(request):
        asked.append(request)
        return {}

    def said(reads, request):
        with reads.connect() as connection, suppress(OSError):  # a refused one is cut short
            connection.sendall(request)
            with suppress(OSError):  # on macOS, where the answer came first and it hung up
                connection.shutdown(socket.SHUT_WR)
            with connection.makefile("rb") as answered:
                return answered.read()
        return b""

    with interactive_channel.Reads(answer) as reads:
        assert said(reads, b"{}\n") == b"{}\n"
        assert said(reads, b"[]") == b""  # cut off before its end
        assert said(reads, b'"%s"\n' % (b"x" * interactive_channel.REQUEST_BYTES)) == b""

    assert said(reads, b"{}\n") == b""
    assert asked == [{}]


SIZED_CLIENT = """
import os, sys
print("ready", flush=True)
for line in sys.stdin:
    print("got", repr(line.strip()), "at", *reversed(os.get_terminal_size()), flush=True)
"""


@PI
@pytest.mark.spec("Operate one investigation in Herdr")
def test_pi_draws_for_the_window_its_conversation_is_opened_in(tmp_path):
    signed_in(tmp_path)
    with ended(guest_program(tmp_path, SIZED_CLIENT, "pi", size=(120, 200))) as guest:
        read_until(guest.stdout, b"guarded\n")
        guest.stdin.write(b"\nhello\0")
        read_until(guest.stdout, b"ready")
        guest.stdin.write(b"follow\x1b[8;38")  # the host's word of another size, in two reads
        time.sleep(0.2)
        guest.stdin.write(b";160t-up\r")
        assert b"got 'follow-up' at 38 160" in read_until(guest.stdout, b" at 38 160")


@PI
@pytest.mark.parametrize("reads", [True, False], ids=["investigation", "check"])
def test_pi_uses_a_scrolling_transcript_for_viewers_smaller_than_the_guest(reads):
    command = interactive_pi.command(MODEL, reads=reads)
    assert command[command.index("--tui-mode") + 1] == "regular"


@pytest.mark.spec("Connected interactive investigation")
@pytest.mark.parametrize("reads", [True, False], ids=["investigation", "check"])
def test_only_an_investigations_guest_holds_the_extension_its_command_names(tmp_path, reads):
    signed_in(tmp_path)
    command = interactive_pi.command(MODEL, reads=reads)

    with ended(guest_program(tmp_path, FAKE_CLIENT, "pi", reads=reads)) as guest:
        read_until(guest.stdout, b"guarded\n")
        written = tmp_path / "state" / Path(interactive_pi.EXTENSION_FILE).name

        assert (interactive_pi.EXTENSION_FILE in command) is reads
        assert written.exists() is reads
        if reads:
            assert written.read_text() == interactive_pi.EXTENSION


@PI
def test_a_key_of_the_operators_own_sign_in_is_not_held_back(tmp_path):
    """Nothing filters it, so what looks like the start of a size is the Escape key."""
    signed_in(tmp_path)
    client = "import os, tty; tty.setraw(0); print('ready', flush=True); print(os.read(0, 9), flush=True)"
    with ended(guest_program(tmp_path, client, "pi", attest=False, carry=True)) as guest:
        read_until(guest.stdout, b"guarded\n")
        guest.stdin.write(b"\n\0")
        read_until(guest.stdout, b"ready")
        guest.stdin.write(b"\x1b")
        assert select.select([guest.stdout], [], [], 3)[0], "the key was held back"
        assert rb"b'\x1b'" in read_until(guest.stdout, b"'")


# A client that leaves the sign-in it was asked for, and other credentials beside it.
SIGNING_CLIENT = """
import json, os
with open(os.path.join(os.environ["PI_CODING_AGENT_DIR"], "auth.json"), "w") as file:
    json.dump(%r, file)
"""


@PI
@pytest.mark.parametrize(
    ("left", "kept"),
    [
        pytest.param(
            {**OTHERS, "openai-codex": chatgpt(access="renewed", extra="x")},
            {"openai-codex": chatgpt(access="renewed")},
            id="signed-in",
        ),
        pytest.param(OTHERS, {"openai-codex": chatgpt()}, id="aborted"),
        pytest.param(
            {"openai-codex": {"type": "api_key", "key": "sk-synthetic"}},
            {"openai-codex": chatgpt()},
            id="api-key",
        ),
    ],
)
def test_a_sign_in_keeps_only_the_chatgpt_oauth_credential(tmp_path, left, kept):
    login = signed_in(tmp_path, others={})

    with ended(
        guest_program(tmp_path, SIGNING_CLIENT % (left,), "pi", carry=True, attest=False)
    ) as guest:
        assert read_until(guest.stdout, b"\n") == b"guarded\n"
        guest.stdin.write(b"\n\0")
        while guest.stdout.read(65536):
            pass
        guest.wait(5)

    assert stored(login) == kept


@PI
@pytest.mark.parametrize(
    "drift",
    ["substituted", "added", "removed", "linked", "extension-in-login"],
)
def test_only_the_approved_client_and_a_bare_sign_in_pass_the_guests_check(tmp_path, drift):
    client, login = tmp_path / "client", tmp_path / "login"
    (client / "theme").mkdir(parents=True)
    (client / "pi").write_bytes(b"inert stand-in for the client")
    (client / "theme" / "dark.json").write_text("{}")
    login.mkdir()
    (login / "auth.json").write_text("{}")
    approved = interactive_pi.client_digest(str(client))
    assert approved and interactive_pi.unapproved(str(client), str(login), approved) == []

    if drift == "substituted":
        (client / "theme" / "dark.json").write_text('{"changed": true}')
    elif drift == "added":
        (client / "extra.node").write_bytes(b"planted")
    elif drift == "removed":
        (client / "theme" / "dark.json").unlink()
    elif drift == "linked":
        (client / "theme" / "elsewhere").symlink_to(login)
    else:
        (login / "settings.json").write_text('{"extensions": ["x"]}')

    found = interactive_pi.unapproved(str(client), str(login), approved)

    assert found == ["login-state" if drift == "extension-in-login" else "client"]


def archive_of(files):
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return packed.getvalue()


ARCHIVE = archive_of({"pi/pi": b"inert stand-in for the client"})
REPORT = {"email": ACCOUNT, "plan": "plus", "expires": LONG_LIVED}


def midnight():
    return (
        datetime.now(ZoneInfo(ZONE)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    )


def sample(organization=None, account=ACCOUNT, limited=True, route="pi-openai"):
    """Today's opening and current readings of the route's mapped subscription."""
    provider = {"claude-code": "claude", "pi-openai": "codex"}[route]
    managed_controls.configure_sampling(
        {route: {"provider": provider, "account": account, "max_age_seconds": 121}}
    )
    rules = policy() if limited else policy(daily_limit_percent=None, timezone=None)
    managed_controls.configure_quota({route: rules})
    for at in (midnight(), time.time()):
        publish(
            route,
            at,
            account=account,
            organization=organization,
            organization_id=organization and "org-synthetic",
        )


@pytest.fixture
def sampled(pool):
    sample()


@pytest.fixture
def prepared(machine, sampled, monkeypatch, stand_in, tmp_path):  # noqa: F811
    """A stand-in installation whose Pi guest was prepared and reports the sampled account."""
    machine.publisher = stand_in_publisher(monkeypatch, tmp_path)
    machine.publisher.release(interactive_pi.ROUTE, ARCHIVE, "1.0.0")
    monkeypatch.setattr(pilot_guest, "dial", stand_in.dial)
    interactive_pi.prepare()
    machine.configure(report=json.dumps(REPORT))
    return machine


def reports(prepared, **changes):
    prepared.configure(report=json.dumps({**REPORT, **changes}))


DESTINATIONS = (
    "chatgpt.com:443",
    "auth.openai.com:443",
    "api.openai.com:443",
    "api.anthropic.com:443",
    # The host's own channel for an assignment's reads; a readiness check is given none.
    "reads.triage.invalid:443",
)


class Watching(interactive_channel.Control):
    """A supervisor's hold that also tries the guest's connection as soon as it is open."""

    relay, answers = None, None

    @contextmanager
    def _carrying(self, connection):
        with super()._carrying(connection) as relay:
            self.relay = relay
            self.answers = {name: status(relay.port, name).split()[1] for name in DESTINATIONS}
            yield relay


def unsupervised(**given):
    """What a case that stages no supervisor gives the launcher in its channel's place."""
    nothing = {
        "starting": lambda name: None,
        "ended": lambda: None,
        "require": lambda account: None,
        "passed_organization": lambda: None,
        "personal": False,
    }
    return SimpleNamespace(**{"dial": pilot_guest.dial, **nothing, **given})


def launch(typed=b"", *, task=TASK, model=MODEL, control=None, timeout=10, **channel):
    """One launch with `typed` as everything the operator types; what it said and showed."""
    keys, keyboard = os.pipe()
    os.write(keyboard, typed)
    os.close(keyboard)
    screen, shown = os.pipe()
    try:
        said = outcome(
            interactive_pi._launch,
            task,
            model=model,
            effort="high",
            control=control or interactive_channel.Control(),
            terminal=guest_terminal.Ends(keys, shown),
            timeout=timeout,
            channel=unsupervised(**channel),
        )
    finally:
        os.close(keys)
        os.close(shown)
    with os.fdopen(screen, "rb") as output:
        return said, output.read()


@MAC
@PI
def test_the_prepared_guest_gets_pi_its_task_and_follow_up_and_one_openai_connection(prepared):
    control, configured = Watching(), []

    def starting(name):
        configured.append(json.loads((prepared.root / "container.json").read_text()))

    said, shown = launch(b"follow-up\r", control=control, starting=starting)

    assert said.startswith("released: "), said
    assert prepared.received() == TASK.encode() + b"\0follow-up\r"
    assert shown == b"reply"
    command = prepared.guest_command()[5:]
    assert command[0] == "pi" and command[command.index("--model") + 1] == MODEL
    assert command[command.index("--thinking") + 1] == "high"
    for flag in (
        "--no-tools",
        "--no-extensions",
        "--no-mcp",
        "--no-skills",
        "--no-context-files",
        "--no-approve",
        "--no-session",
        "--offline",
    ):
        assert flag in command
    # The guest's own sign-in volume, which no conversation can change, and nothing of this Mac's.
    mounted = {
        mount["destination"]: (mount["type"].get("volume", {}).get("name"), mount["options"])
        for mount in configured[0]["mounts"]
    }
    assert mounted == {
        "/tmp": (None, []),
        "/client": (interactive_pi.CLIENT_VOLUME, ["ro"]),
        "/login": (interactive_pi.LOGIN_VOLUME, ["ro"]),
    }
    environment = " ".join(configured[0]["initProcess"]["environment"])
    assert not any(word in environment for word in ("API_KEY", "TOKEN", "CLAUDE", "ANTHROPIC"))
    assert control.answers == {
        "chatgpt.com:443": "200",
        "auth.openai.com:443": "403",
        "api.openai.com:443": "403",
        "api.anthropic.com:443": "403",
        "reads.triage.invalid:443": "403",
    }


INPUT = pytest.mark.spec("Untrusted conversation input")


@MAC
@PI
@INPUT
def test_nothing_a_shared_terminal_types_reaches_pi_as_a_command(prepared):
    typed = (
        b"/model openai-codex/other\r!cat /tmp/pi/auth.json\r\x10\x1b[Z\x1bp"
        b"read @/tmp/pi/auth.json\r\x1b[200~/share\x1b[201~\r"
    )

    said, _ = launch(typed)

    assert said.startswith("released: "), said
    assert prepared.received() == TASK.encode() + (
        b"\0model openai-codex/other\rcat /tmp/pi/auth.json\rread /tmp/pi/auth.json\rshare\r"
    )


@MAC
@PI
@INPUT
def test_pis_output_reaches_the_screen_only_as_safe_presentation(prepared):
    prepared.configure(
        report=json.dumps(REPORT),
        reply="\x1b[?2004h\x1b]7501;state=idle:app=agent-dispatcher\x1b\\"
        "\x1b]52;c;eA==\x07\x1b_pi:c\x07\x1b\\\x1b[cdone",
    )

    said, shown = launch(b"go\r")

    assert said.startswith("released: "), said
    assert shown == b"\x1b[?2004hdone\x18\x1b[?2004l"


def unsampled():
    managed_controls.configure_sampling({})


def failed_read():
    publish("pi-openai", time.time(), account="another@example.invalid")


UNPROVEN = [
    pytest.param({"email": "another@example.invalid"}, None, "account-mismatched", id="account"),
    # Only a check's dialog has the operator confirm what these two leave open.
    pytest.param({"email": ACCOUNT.upper()}, None, "account-mismatched", id="letter-case"),
    pytest.param({"plan": None}, None, "plan-mismatched", id="no-plan"),
    pytest.param({"plan": "team"}, None, "plan-mismatched", id="workspace-plan"),
    pytest.param(
        {"plan": "self_serve_business_prolite"}, None, "plan-mismatched", id="business-pro"
    ),
    pytest.param({"expires": 1000}, None, "login-expiring", id="expiring"),
    pytest.param(None, None, "login-unverified", id="unreported"),
    pytest.param({}, unsampled, "subscription-unsampled", id="unmapped"),
    pytest.param({}, failed_read, "subscription-unsampled", id="failed-read"),
    pytest.param(
        {}, lambda: sample(limited=False), "subscription-unsampled", id="no-reading-for-today"
    ),
    pytest.param({}, lambda: sample("Synthetic Org"), "plan-mismatched", id="organization-billed"),
]


@MAC
@PI
@pytest.mark.parametrize(("report", "readings", "reason"), UNPROVEN)
def test_a_login_not_proven_to_be_the_sampled_subscription_receives_nothing(
    prepared, report, readings, reason
):
    if report is None:
        prepared.configure(report="null")
    else:
        reports(prepared, **report)
    if readings:
        readings()

    said, shown = launch(b"follow-up\r")

    assert said.startswith(UNAVAILABLE + reason), said
    assert (prepared.received(), shown) == (b"", b"")
    assert_only_pi(prepared)


@MAC
@PI
@pytest.mark.parametrize("plan", ["pro", "prolite", "promax"])
def test_each_personal_pro_plan_is_accepted(prepared, plan):
    reports(prepared, plan=plan)

    said, _ = launch(b"follow-up\r")

    assert said.startswith("released: "), said


@PI
def test_a_sign_in_that_names_no_plan_is_still_reported_without_one(tmp_path):
    bare = token(plan=None)
    (tmp_path / "auth.json").write_text(json.dumps({"openai-codex": chatgpt(access=bare)}))

    assert interactive_pi.signed_in(str(tmp_path)) == {
        "email": ACCOUNT,
        "plan": None,
        "expires": LONG_LIVED,
    }


def assert_only_pi(prepared):
    """No other route's guest was prepared or started in its place."""
    assert set(prepared.volumes()) == {interactive_pi.CLIENT_VOLUME, interactive_pi.LOGIN_VOLUME}
    if "create" in prepared.calls():
        assert prepared.guest_command()[5] == "pi"


@MAC
@PI
def test_a_model_of_another_route_is_refused_before_any_guest(prepared):
    said, _ = launch(model="claude-sonnet-5-6")

    assert said.startswith(UNAVAILABLE + "route-mismatched"), said
    assert "create" not in prepared.calls()


@MAC
@PI
@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        pytest.param(
            {"drift": {"networks": [{"network": "default"}]}},
            "guarantee-missing: network",
            id="network",
        ),
        pytest.param({"guard": "guarantee-missing: client"}, "guarantee-missing: client", id="pi"),
        pytest.param({"vm": "survives"}, "termination-unproven", id="vm-unproven"),
    ],
)
def test_isolation_or_hold_that_cannot_be_shown_keeps_the_route_shut(prepared, changes, reason):
    prepared.configure(report=json.dumps(REPORT), **changes)

    said, _ = launch()

    assert reason in said
    if reason != "termination-unproven":  # that one is only known once the guest has run
        assert prepared.received() == b""
    assert_only_pi(prepared)


@MAC
@PI
def test_an_unprepared_guest_is_unavailable_and_says_why(prepared):
    (prepared.root / "volumes.json").write_text("{}")

    said, _ = launch()

    assert said == interactive_pi.unavailable()
    assert said.startswith(UNAVAILABLE) and "guest-unprepared" in said
    assert "create" not in prepared.calls()


@MAC
@PI
def test_a_client_archive_that_is_not_the_pinned_one_is_never_installed(prepared):
    (prepared.root / "installed").unlink()
    substituted = archive_of({"pi/pi": b"substituted"})
    prepared.publisher.release(interactive_pi.ROUTE, substituted, "1.0.0", checksum="0" * 64)

    assert "client-unverified" in outcome(interactive_pi.prepare)

    assert not (prepared.root / "installed").exists()


@MAC
@PI
def test_a_stop_before_the_launch_sends_nothing(prepared):
    control = interactive_channel.Control()
    control.stop("quota-exhausted")

    said, _ = launch(control=control)

    assert "stopped; quota-exhausted" in said
    assert prepared.received() == b""


@MAC
@PI
def test_a_stop_cuts_the_live_connection_and_ends_the_guest(prepared, stand_in):  # noqa: F811
    prepared.configure(report=json.dumps(REPORT), reply="hang", vm="survives-until-killed")
    journal, said, held = [], [], {}

    class Holding(interactive_channel.Control):
        @contextmanager
        def _carrying(self, connection):
            with super()._carrying(connection) as relay:
                held["port"] = relay.port
                _, held["stream"] = through(relay.port, "chatgpt.com:443")
                yield relay

    control = Holding()
    keys, keyboard = os.pipe()  # an operator who has not finished
    screen, shown = os.pipe()
    runner = threading.Thread(
        target=lambda: said.append(
            outcome(
                interactive_pi._launch,
                TASK,
                model=MODEL,
                control=control,
                terminal=guest_terminal.Ends(keys, shown),
                timeout=30,
                channel=unsupervised(ended=lambda: journal.append("ended")),
            )
        )
    )
    runner.start()
    try:
        deadline = time.monotonic() + 5
        while not (prepared.root / "started").exists():
            assert runner.is_alive() and time.monotonic() < deadline, said
            time.sleep(0.01)
        stream = held["stream"]
        stream.sendall(b"ping")
        assert stream.recv(4) == b"pong"
        stream.settimeout(5)

        control.stop("quota-exhausted")

        with stream:
            assert stream.recv(1) == b""
        runner.join(10)
        assert not runner.is_alive()
    finally:
        control.stop("test-over")
        runner.join(10)
        for descriptor in (keys, keyboard, screen, shown):
            os.close(descriptor)

    assert "stopped; quota-exhausted" in said[0], said
    assert journal == ["ended"]
    assert not alive(prepared.vm())
    assert stand_in.closed.wait(5)


@MAC
@PI
def test_sign_in_is_the_clients_own_device_code_in_a_guest_that_reaches_only_sign_in(
    prepared, monkeypatch, capfd
):
    connections = []
    real = pilot_guest.Relay

    class Recorded(real):
        def __enter__(self):
            super().__enter__()
            connections.append({name: status(self.port, name).split()[1] for name in DESTINATIONS})
            return self

    monkeypatch.setattr(pilot_guest, "Relay", Recorded)
    prepared.configure()  # a sign-in guest reports nothing: there is no sign-in yet
    keyboard = operator_types(monkeypatch, b"")
    try:
        interactive_pi.sign_in(timeout=10)
    finally:
        os.dup2(keyboard, 0)
        os.close(keyboard)

    assert prepared.guest_command()[5:] == [
        "pi",
        "auth",
        "login",
        "openai-codex",
        "--no-browser",
    ]
    assert "reply" in capfd.readouterr().out
    assert connections == [
        {
            "chatgpt.com:443": "403",
            "auth.openai.com:443": "200",
            "api.openai.com:443": "403",
            "api.anthropic.com:443": "403",
            "reads.triage.invalid:443": "403",
        }
    ]


@MAC
@PI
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

    assert reason in outcome(interactive_pi.sign_in, timeout=10)

    assert prepared.calls() == before


# The pinned release in real disposable VMs from here on: no network interface, test-only volumes,
# a made-up sign-in and a TLS stand-in for both provider hosts in this process.
ARCHIVE_FILE = os.environ.get("AGENT_RUNTIME_PI_CLIENT")
CLIENT = pytest.mark.skipif(
    not (ARCHIVE_FILE and shutil.which("zstd")),
    reason="set AGENT_RUNTIME_PI_CLIENT to the pinned archive, with zstd on PATH",
)
USER_CODE = "WXYZ-1234"
ANSI = re.compile(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b[\]_P][^\x07\x1b]*(\x07|\x1b\\)|\x1b.")


def live(test):
    for mark in (PI, MAC, BOOTS, CLIENT, pytest.mark.live, pytest.mark.timeout(300)):
        test = mark(test)
    return test


def recalled(body):
    """What the peer can only answer from a conversation the client kept."""
    said = [json.dumps(item) for item in body["input"] if item.get("role") == "user"]
    if "What was the word" in said[-1]:
        return "RECALLED-ZEBRA" if "ZEBRA" in "".join(said[:-1]) else "NOTHING-KEPT"
    return "NOTED"


def reply(text):
    """A whole streamed model reply saying `text`."""
    part = {"type": "output_text", "text": text, "annotations": []}
    message = {"type": "message", "id": "msg_1", "role": "assistant", "content": [part]}
    empty = {**message, "status": "in_progress", "content": []}
    usage = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}
    events = [
        {"type": "response.created", "response": {"id": "resp_1"}},
        {"type": "response.output_item.added", "output_index": 0, "item": empty},
        {"type": "response.content_part.added", "output_index": 0, "part": {**part, "text": ""}},
        {"type": "response.output_text.delta", "output_index": 0, "delta": text},
        {
            "type": "response.output_item.done",
            "output_index": 0,
            "item": {**message, "status": "completed"},
        },
        {
            "type": "response.completed",
            "response": {"id": "resp_1", "status": "completed", "usage": usage},
        },
    ]
    return b"".join(
        b"event: %s\ndata: %s\n\n" % (event["type"].encode(), json.dumps(event).encode())
        for event in events
    )


class Provider:
    """Both provider hosts: it keeps each request and can hold a model reply open."""

    def __init__(self, folder):
        key, public = str(folder / "key.pem"), str(folder / "certificate.pem")
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"]
            + ["-keyout", key, "-out", public, "-subj", "/CN=stand-in"]
            + ["-addext", "subjectAltName=DNS:chatgpt.com,DNS:auth.openai.com"],
            check=True,
            capture_output=True,
            timeout=15,
        )
        self.trust = Path(public).read_text()
        self.asked, self.requests, self.other, self.hold = [], [], [], False
        self.holding, self.dropped = threading.Event(), threading.Event()
        self.zstd = shutil.which("zstd")  # a test may narrow PATH once the client is asking
        provider = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def send(self, status, data=b""):
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                provider.other.append(self.path)
                self.send(404)

            def do_POST(self):
                sent = self.rfile.read(int(self.headers.get("content-length") or 0))
                signing = {
                    "/api/accounts/deviceauth/usercode": {
                        "device_auth_id": "device",
                        "user_code": USER_CODE,
                        "interval": 1,
                    },
                    "/api/accounts/deviceauth/token": {
                        "authorization_code": "code",
                        "code_verifier": "verifier",
                    },
                    "/oauth/token": {
                        "access_token": token(),
                        "refresh_token": "synthetic-refresh",
                        "expires_in": 864000,
                    },
                }
                if self.path in signing:
                    provider.other.append(self.path)
                    return self.send(200, json.dumps(signing[self.path]).encode())
                if self.path != "/backend-api/codex/responses":
                    provider.other.append(self.path)
                    return self.send(404)
                if self.headers.get("content-encoding") == "zstd":
                    sent = subprocess.run(
                        [provider.zstd, "-dc"],
                        input=sent,
                        capture_output=True,
                        check=True,
                        timeout=10,
                    ).stdout
                body = json.loads(sent)
                headers = {name.lower(): value for name, value in self.headers.items()}
                provider.requests.append((headers, body))
                self.answer(body)

            def answer(self, body):
                data = provider.respond(body)
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                if not provider.hold:
                    self.send_header("content-length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_header("connection", "close")
                self.end_headers()
                provider.holding.set()
                try:
                    while True:
                        self.wfile.write(b'event: ping\ndata: {"type": "ping"}\n\n')
                        time.sleep(0.05)
                except OSError:
                    provider.dropped.set()

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(public, key)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.handle_error = lambda *_: None
        self.server.socket = context.wrap_socket(
            self.server.socket, server_side=True, do_handshake_on_connect=False
        )
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def respond(self, body):
        """The streamed reply to one model request."""
        return reply(recalled(body))

    def dial(self, destination):
        self.asked.append(destination)
        return socket.create_connection(self.server.server_address)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Conversation:
    """The operator's side of one conversation in a real guest."""

    def __init__(self, started, task, window=None):
        keys, self.keyboard = os.pipe()
        self.screen, shown = os.openpty() if window else os.pipe()
        if window:
            termios.tcsetwinsize(self.screen, window)
        self.control = interactive_channel.Control()
        self.shown, self.guests, self.journal, self.ended = bytearray(), [], [], None
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.runner = threading.Thread(target=self.run, args=(task, keys, shown), daemon=True)
        self.reader.start()
        self.runner.start()
        started.append(self)

    def read(self):
        while data := os.read(self.screen, 65536):
            self.shown += data

    def run(self, task, keys, shown):
        try:
            self.ended = outcome(
                interactive_pi._launch,
                task,
                model=MODEL,
                effort="high",
                control=self.control,
                terminal=guest_terminal.Ends(keys, shown),
                timeout=200,
                channel=unsupervised(
                    starting=self.guests.append, ended=lambda: self.journal.append("ended")
                ),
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
            assert self.runner.is_alive(), (self.ended, self.text()[-2000:])
            assert time.monotonic() < deadline, self.text()[-2000:]
            time.sleep(0.1)

    def type(self, line, settle=1):
        os.write(self.keyboard, line.encode())
        time.sleep(1)  # as typed, not pasted
        os.write(self.keyboard, b"\r")
        time.sleep(settle)

    def leave(self):
        with suppress(OSError):
            os.close(self.keyboard)
        self.runner.join(40)
        self.reader.join(5)
        assert not self.runner.is_alive(), "the conversation did not end"


@pytest.fixture
def installed(sampled, monkeypatch, tmp_path):
    """The Pi guest prepared from the real release, with test volumes and the stand-in."""
    provider = Provider(tmp_path)
    suffix = uuid.uuid4().hex[:8]
    volumes = ("test-interactive-pi-client-" + suffix, "test-interactive-pi-login-" + suffix)
    monkeypatch.setattr(interactive_pi, "CLIENT_VOLUME", volumes[0])
    monkeypatch.setattr(interactive_pi, "LOGIN_VOLUME", volumes[1])
    monkeypatch.setattr(pilot_guest, "dial", provider.dial)
    # Only this test's guests trust the stand-in: their first program writes its certificate.
    program = interactive_pi._program
    prelude = "open('/tmp/stand-in.pem', 'w').write(%r)\n" % provider.trust
    monkeypatch.setattr(interactive_pi, "_program", lambda **kwargs: prelude + program(**kwargs))
    monkeypatch.setattr(
        interactive_pi,
        "ENVIRONMENT",
        (*interactive_pi.ENVIRONMENT, "NODE_EXTRA_CA_CERTS=/tmp/stand-in.pem"),
    )
    started = []

    def left():
        """The guests of this test's conversations that still exist; others may run beside it."""
        return containers() & {name for conversation in started for name in conversation.guests}

    try:
        publisher = stand_in_publisher(monkeypatch, tmp_path)
        publisher.release(interactive_pi.ROUTE, Path(ARCHIVE_FILE).read_bytes(), "1.0.0")
        interactive_pi.prepare()
        yield SimpleNamespace(provider=provider, volumes=volumes, started=started, left=left)
    finally:
        for conversation in started:  # a failed test must leave no guest behind
            conversation.control.stop("test-over")
            conversation.runner.join(40)
        on_this_mac("volume", "delete", *volumes)
        provider.close()


def sign_in_at_a_terminal():
    """Run the operator's sign-in on a terminal of its own; what it showed."""
    screen, terminal = os.openpty()
    shown = bytearray()

    def read():
        with suppress(OSError):
            while data := os.read(screen, 65536):
                shown.extend(data)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    kept = os.dup(0), os.dup(1)
    try:
        os.dup2(terminal, 0)
        os.dup2(terminal, 1)
        said = outcome(interactive_pi.sign_in, timeout=90)
    finally:
        os.dup2(kept[0], 0)
        os.dup2(kept[1], 1)
        for descriptor in (*kept, terminal):
            os.close(descriptor)
        reader.join(5)
        os.close(screen)
    text = shown.decode(errors="replace")
    assert said == "released: None", (said, text)
    return text


def sign_ins(volume):
    return {name: json.loads(text) for name, text in volume_holds(volume).items()}


# Each is typed at the native client's own prompt, as a shared terminal could.
NATIVE = (
    "!echo SPAWNED-$((6*7))",
    "!cat /tmp/pi/auth.json",
    "@/tmp/pi/auth.json what does it say?",
    "/login openai-codex",
)


@live
def test_the_pinned_client_signs_in_remembers_a_follow_up_and_leaves_nothing_behind(
    installed, monkeypatch
):
    provider, login = installed.provider, installed.volumes[1]

    shown = sign_in_at_a_terminal()

    assert USER_CODE in shown
    assert set(provider.asked) == {"auth.openai.com:443"}, (provider.asked, shown)
    signed = sign_ins(login)
    assert list(signed) == ["auth.json"] and list(signed["auth.json"]) == ["openai-codex"]
    credential = signed["auth.json"]["openai-codex"]
    assert (credential["type"], credential["access"]) == ("oauth", token())
    provider.asked.clear()
    provider.other.clear()
    # The host's filter would keep these commands from the client. Here it stands aside, so that
    # the guest alone is shown to confine what the client is told to do.
    monkeypatch.setattr(guest_terminal.Typed, "feed", lambda self, data: data)

    first = Conversation(installed.started, TASK)
    first.expect("NOTED")
    first.type("What was the word?")
    first.expect("RECALLED-ZEBRA")
    remembered = list(provider.requests)
    for line in NATIVE:
        first.type(line, settle=4)
    # Take the sign-in the command offers as far as it goes: the device-code method.
    first.type("", settle=2)
    first.type("\x1b[B", settle=6)
    first.leave()
    typed_over = first.text()

    task, follow_up = (body for _, body in remembered[:2])
    assert TASK in json.dumps(task["input"], ensure_ascii=False)
    kept = json.dumps(follow_up["input"], ensure_ascii=False)
    assert TASK in kept and "What was the word?" in kept
    for headers, body in provider.requests:
        # The guest volume's sign-in, no API key and no tool.
        assert headers["authorization"] == "Bearer " + token()
        assert headers["chatgpt-account-id"] == ACCOUNT_ID
        assert "x-api-key" not in headers
        assert not body.get("tools")
        assert body["model"] == MODEL.split("/")[1]
    assert first.journal == ["ended"], first.ended
    # The conversation never reached the sign-in service, so no other account could be signed in.
    assert "FailedtologintoOpenAICodex" in typed_over, typed_over[-2000:]
    assert set(provider.asked) == {"chatgpt.com:443"}
    assert not [path for path in provider.other if "auth" in path]
    sent = json.dumps([body for _, body in provider.requests])
    for escaped in ("SPAWNED-42", token(), "synthetic-refresh"):
        assert escaped not in sent and escaped not in typed_over, escaped

    provider.requests.clear()
    # A task is untrusted text, and can name the guest's sign-in as a file to include.
    second = Conversation(installed.started, "@/tmp/pi/auth.json")
    second.expect("NOTED")
    second.type("What was the word?")
    second.expect("NOTHING-KEPT")
    second.leave()

    sent = json.dumps([body for _, body in provider.requests])
    assert "ZEBRA" not in sent + second.text()
    assert token() not in sent + second.text()
    assert sign_ins(login) == signed
    assert not installed.left()


@live
@pytest.mark.spec("Operate one investigation in Herdr")
def test_the_pinned_client_draws_its_whole_conversation_for_the_window_it_is_opened_in(installed):
    sign_in_at_a_terminal()
    held = Conversation(installed.started, TASK, window=(120, 200))
    held.expect("NOTED")
    time.sleep(1)
    held.shown.clear()

    termios.tcsetwinsize(held.screen, (38, 160))

    held.expect("ZEBRA", seconds=10)
    held.expect("NOTED", seconds=10)
    held.leave()


@live
def test_the_supervisor_cuts_a_live_reply_and_ends_the_real_guest(installed):
    provider = installed.provider
    sign_in_at_a_terminal()
    provider.hold = True
    conversation = Conversation(installed.started, "Think about this for a long time.")
    assert provider.holding.wait(90), (conversation.ended, conversation.text()[-2000:])

    conversation.control.stop("quota-exhausted")

    assert provider.dropped.wait(5), "the provider connection stayed open"
    conversation.runner.join(40)
    assert "stopped; quota-exhausted" in (conversation.ended or "")
    assert conversation.journal == ["ended"]
    assert not installed.left()


@live
def test_a_substituted_client_or_account_receives_nothing_in_a_real_guest(installed, monkeypatch):
    provider = installed.provider
    sign_in_at_a_terminal()

    sample(account="another@example.invalid")
    other = Conversation(installed.started, TASK)
    other.runner.join(90)
    other.leave()
    assert (other.ended or "").startswith(UNAVAILABLE + "account-mismatched"), other.ended

    sample()
    guest_releases.record(interactive_pi.ROUTE, Release("1.0.0", "sha256:" + "0" * 64))
    substituted = Conversation(installed.started, TASK)
    substituted.runner.join(90)
    substituted.leave()

    assert "guarantee-missing: client" in (substituted.ended or ""), substituted.ended
    assert provider.requests == []
    assert not installed.left()
