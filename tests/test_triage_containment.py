"""The pilot's confinement, observed with inert probes on this machine; no provider is started."""

import hashlib
import os
import signal
import socket
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

import pytest
from agent_runtime import triage_containment as containment

pytestmark = pytest.mark.integration

SPEC = pytest.mark.spec("Verified pilot containment")
# The enforcement itself is macOS Seatbelt; the refusals are checked everywhere.
MAC = pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt is macOS only")
PRIVATE = b"private evidence"
# What a released worker would do with the private content.
ECHO = "import sys; sys.stdout.write(sys.stdin.read())"

# Tries to leave a survivor behind, then drops every stream before it ends.
ESCAPE = """
import os, time
def linger():
    os.closerange(0, 1024)
    time.sleep(30)
try:
    pid = os.fork()
    if pid == 0:
        os.setsid()
        linger()
        os._exit(0)
    print(pid, flush=True)
except OSError:
    pass
try:
    print(os.posix_spawn("/bin/sleep", ["sleep", "30"], {}, setsid=True), flush=True)
except OSError:
    pass
print(os.getpid(), flush=True)
for leave in (os.setsid, lambda: os.setpgid(0, 0)):
    try:
        leave()
    except OSError:
        pass
os.closerange(0, 1024)
time.sleep(0.5)
os._exit(7)
"""
# Asks to be traced, then stops: a stop its parent is told of much as it is told of an exit.
TRACED = """
import ctypes, os, signal
print(os.getpid(), flush=True)
ctypes.CDLL(None).ptrace(0, 0, None, 0)  # PT_TRACE_ME
os.kill(os.getpid(), signal.SIGSTOP)
"""
HANG = """
import os, time
print(os.getpid(), flush=True)
os.closerange(0, 1024)
time.sleep(30)
"""


def digest(path):
    return "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.fixture
def streams(tmp_path):
    """The private content a worker would be given, and where it would answer."""
    (tmp_path / "private").write_bytes(PRIVATE)
    with open(tmp_path / "private", "rb", buffering=0) as stdin:
        with open(tmp_path / "answer", "w+b", buffering=0) as stdout:
            yield {"stdin": stdin, "stdout": stdout}


def released(streams):
    """How much private content a worker read, and what it said."""
    streams["stdout"].seek(0)
    return streams["stdin"].tell(), streams["stdout"].read()


def confined(code, streams, args=(), **changes):
    """Run inert Python code as the approved worker."""
    python, libraries = containment.interpreter()
    options = {"digest": digest(python), "libraries": (libraries,), "timeout": 10, **changes}
    return containment.run(python, ["-I", "-S", "-c", code, *args], **options, **streams)


def started(streams):
    """The processes a probe reported, which this test must not leave behind."""
    streams["stdout"].seek(0)
    pids = [int(line) for line in streams["stdout"].read().split()]
    survivors = [pid for pid in pids if alive(pid)]
    for pid in survivors:
        with suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    return pids, survivors


@MAC
@SPEC
def test_a_probe_that_tries_to_leave_a_survivor_is_one_process_waited_to_its_end(streams):
    status = confined(ESCAPE, streams)

    pids, survivors = started(streams)
    assert (status, len(pids), survivors) == (7, 1, [])


@MAC
@SPEC
def test_a_traced_probe_that_stops_is_not_released_while_it_lives(streams):
    status = confined(TRACED, streams)

    pids, survivors = started(streams)
    assert (status, len(pids), survivors) == (-signal.SIGKILL, 1, [])


@MAC
@SPEC
def test_a_probe_past_its_timeout_is_ended_before_the_refusal(streams):
    with pytest.raises(Exception) as ended:
        confined(HANG, streams, timeout=1)

    pids, survivors = started(streams)
    assert (type(ended.value), len(pids), survivors) == (containment.ContainmentError, 1, [])
    assert "timeout" in str(ended.value)


@MAC
@SPEC
def test_the_probe_is_denied_every_effect_it_has_unconfined(streams):
    # A short root: a unix socket path is limited to 104 bytes.
    with tempfile.TemporaryDirectory(dir="/private/tmp") as outside:
        sentinel, written = Path(outside, "sentinel"), Path(outside, "written")
        sentinel.write_text("private")
        peer = os.path.join(outside, "peer")
        paths = [
            str(sentinel),
            "/System/Volumes/Data" + str(sentinel),  # the same file under its firmlink name
            str(Path(__file__).resolve()),  # a checkout
            os.path.expanduser("~"),  # the operator's home, with its agent settings and hooks
            "/Library/Application Support",  # managed settings
        ]
        with socket.socket() as network, socket.socket(socket.AF_UNIX) as local:
            network.bind(("127.0.0.1", 0))
            network.listen(8)
            local.bind(peer)
            local.listen(8)
            args = [str(network.getsockname()[1]), peer, str(written), *paths]
            every = [
                "ran",
                "fork",
                "spawn",
                "network",
                "socket",
                "resolver",
                "signal",
                "inspect",
                "service",
                "write",
                *["read " + path for path in paths],
                "exec",
            ]
            unconfined = subprocess.run(
                [containment.interpreter()[0], "-I", "-S", "-c", containment.PROBE, *args],
                env={"HOME": outside},
                capture_output=True,
                text=True,
                timeout=10,
            )
            assert unconfined.stdout.splitlines() == every
            written.unlink()

            status = confined(containment.PROBE, streams, args)

        assert (status, released(streams)[1].decode().splitlines()) == (0, ["ran"])
        assert not written.exists()


@SPEC
@pytest.mark.parametrize(
    ("executable", "approved", "reason"),
    [
        pytest.param("/nonexistent/claude", "sha256:" + "0" * 64, "executable-missing", id="gone"),
        pytest.param(sys.executable, "sha256:" + "0" * 64, "executable-changed", id="changed"),
    ],
)
def test_an_unapproved_worker_receives_nothing(streams, executable, approved, reason):
    with pytest.raises(containment.ContainmentError, match=reason):
        containment.run(executable, ["-c", ECHO], digest=approved, timeout=10, **streams)

    assert released(streams) == (0, b"")


@SPEC
@pytest.mark.parametrize("missing", ["platform", "sandbox"])
def test_a_machine_without_the_sandbox_receives_nothing(monkeypatch, streams, missing):
    if missing == "platform":
        monkeypatch.setattr(sys, "platform", "linux")
    else:
        monkeypatch.setattr(containment, "SANDBOX", "/nonexistent/sandbox-exec")

    with pytest.raises(containment.ContainmentError, match="platform-unsupported"):
        containment.run(
            sys.executable,
            ["-c", ECHO],
            digest=digest(sys.executable),
            timeout=10,
            **streams,
        )

    assert released(streams) == (0, b"")


@MAC
@SPEC
@pytest.mark.parametrize(
    ("loosened", "reason"),
    [
        ("(allow process-fork)", "guarantee-missing: fork"),
        ("(allow network*)", "guarantee-missing: network"),
        ("(allow file-read*)", "guarantee-missing: read"),
        ("(allow file-write*)", "guarantee-missing: write"),
        ("(allow signal)", "guarantee-missing: signal"),
        ("(allow process-info*)", "guarantee-missing: inspect"),
        ("(allow mach-lookup)", "guarantee-missing: service"),
        # A capability the probe needs is gone, so its silence would prove nothing.
        ('(deny file-write* (subpath (param "HOME")))', "probe-did-not-run"),
    ],
)
def test_a_guarantee_the_machine_does_not_enforce_releases_nothing(
    monkeypatch, streams, loosened, reason
):
    monkeypatch.setattr(containment, "PROFILE", containment.PROFILE + loosened)

    with pytest.raises(containment.ContainmentError, match=reason):
        confined(ECHO, streams)

    assert released(streams) == (0, b"")


@SPEC
def test_the_pilot_is_refused_while_claude_cannot_read_its_login_confined():
    with pytest.raises(containment.ContainmentError) as refusal:
        containment.require_pilot()

    assert "login-unconfinable" in str(refusal.value)
    assert "triage-one --evidence-only" in str(refusal.value)
