"""The control path through installed wheels, with a fake hc and process table behind it."""

import json
import os
import pty
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest
from agent_runtime import managed_controls
from agent_runtime_harness import cli_with_process_table
from test_managed_triage import EVIDENCE, admit
from tools_harness import FAKE

pytest_plugins = ["test_managed_triage"]
pytestmark = [pytest.mark.integration, pytest.mark.spec("Managed execution compatibility")]

REPO = Path(__file__).resolve().parents[3]
# The runtime as it was before managed admission: the same versioned boundary, nothing gating a launch.
UNGATED_CONTROLS = """
from pathlib import Path

API_VERSION = 1


class ControlError(Exception):
    pass


def _answer(*args, **kwargs):
    Path(__file__).with_name("called").touch()
    return {
        "operator_intent": "paused",
        "mode": "disabled",
        "blocked_reason": "operator-paused",
        "active_issue": None,
        "slots_held": 0,
        "unresolved_operations": [],
        "providers": {},
        "remedy": "",
    }


operator_request = sampling_routes = _answer
"""


def checked(argv, **kwargs):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=15, **kwargs)
    assert result.returncode == 0, result.stderr
    return result


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    """The `bin` of one environment holding the dispatcher and runtime wheels."""
    root = tmp_path_factory.mktemp("installed")
    for member in ("agent-runtime", "agent-orchestrator", "agent-dispatcher"):
        source = str(REPO / "packages" / member)
        checked(["uv", "build", "--wheel", "--out-dir", str(root / "wheels"), source])
    checked(["uv", "venv", "--python", sys.executable, str(root / "venv")])
    # Every member is named by its file, so none can resolve from a public index.
    wheels = sorted(str(path) for path in (root / "wheels").glob("*.whl"))
    python = str(root / "venv" / "bin" / "python")
    checked(["uv", "pip", "install", "--python", python, *wheels])
    return root / "venv" / "bin"


def clean_env(root, path):
    """Nothing of the session running the tests: no terminal, agent or state of its own."""
    return {"PATH": path, "HOME": str(root / "home"), "XDG_STATE_HOME": str(root / "state")}


# One case per way into the runtime: operator intent, and quota sampling.
@pytest.mark.parametrize("command", ["pause", "quota"])
def test_an_older_runtime_without_managed_admission_is_refused_with_an_upgrade_remedy(
    installed, tmp_path, command
):
    package = tmp_path / "older" / "agent_runtime"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "managed_controls.py").write_text(UNGATED_CONTROLS)
    arguments = ["quota", "refresh", "--provider", "all"] if command == "quota" else [command]
    env = clean_env(tmp_path, "/usr/bin:/bin")
    env["PYTHONPATH"] = str(package.parent)
    result = subprocess.run(
        [str(installed / "agent-dispatcher"), *arguments],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 2, "an ungated runtime must be refused: " + result.stdout
    assert "upgrade agent-runtime" in result.stderr, result.stderr
    assert "managed admission" in result.stderr, result.stderr
    assert result.stdout == "" and "Traceback" not in result.stderr
    assert not (package / "called").exists(), "refuse before asking the older runtime for anything"


class NestedReview:
    """A managed root at `t0` and its sub-Lead at `t5`, as a fake hc and process table show them."""

    ROOT, ROOT_PID, SUB_LEAD, SUB_LEAD_PID = "t0", 4000, "t5", 5000

    def __init__(self, installed, root):
        self.installed, self.root = installed, root
        for directory in ("bin", "implementation", "review"):
            (root / directory).mkdir()
        self.log = root / "hc.log"
        self.log.write_text("")
        paths = {"replies": str(root / "replies"), "overlay": str(root / "overlay")}
        self.program("hc", FAKE % dict(paths, python=sys.executable, log=str(self.log)))
        # A command run below is this process's child, so this process stands for the sub-Lead's CLI.
        # A shell script: an interpreter's start-up can outlast the runtime's process probe.
        self.program(
            "ps",
            '#!/bin/sh\nif [ "$2" = lstart= ]; then echo stamp\n'
            'elif [ "$4" = %d ]; then echo "%d claude"\n'
            'else echo "1 /bin/sh"\nfi\n' % (os.getpid(), self.SUB_LEAD_PID),
        )
        # macOS scans a new executable on its first launch, which can outlast that probe too.
        checked([str(root / "bin" / "ps"), "-o", "lstart=", "-p", "1"])
        self.env = clean_env(root, "%s:/usr/bin:/bin" % (root / "bin"))
        self.env["HC_TERMINAL_SOCKET"] = str(root / "hc.sock")

    def program(self, name, source):
        path = self.root / "bin" / name
        path.write_text(source)
        path.chmod(0o755)

    def show(self, *terminals):
        """What the fake hc reports as live."""
        live = [{"address": address, "state": "live"} for address, _pid, _parent in terminals]
        replies = {"ls": {"out": json.dumps({"terminals": live})}}
        for address, pid, parent in terminals:
            reply = {"address": address, "pid": pid, "parent": parent}
            replies["get:" + address] = {"out": json.dumps(reply)}
        (self.root / "replies").write_text(json.dumps(replies))

    def bind_then_open_sub_lead(self):
        """The trusted binding of an unused root, through the installed operator boundary."""
        root = (self.ROOT, self.ROOT_PID, None)
        self.show(root)
        script = (
            "import os\n"
            "from agent_runtime import agent_runtime as runtime, managed_identity\n"
            "from agent_runtime.team_session import hc_server\n"
            "runtime.PS_EXECUTABLE = %r\n"
            "runtime.ps_entry = lambda _pid: (1, '/bin/sh')\n"
            "managed_identity.bind_root(dict(os.environ), scope=hc_server(os.environ),\n"
            "    address=%r, generation='%s:stamp',\n"
            "    issue={'host': 'github.com', 'repository': 'owner/repo', 'number': 17})\n"
        ) % (str(self.root / "bin" / "ps"), self.ROOT, self.ROOT_PID)
        checked([str(self.installed / "python"), "-c", script], env=self.env, cwd=self.root)
        self.show(root, (self.SUB_LEAD, self.SUB_LEAD_PID, self.ROOT))

    def argv(self, command, ps=None):
        """An installed command; without `ps` its ancestry is the operator's plain terminal."""
        return cli_with_process_table(
            self.installed / command[0], *command[1:], ps=ps, python=self.installed / "python"
        )

    def operator(self, *arguments):
        return subprocess.run(
            self.argv(["agent-dispatcher", *arguments]),
            cwd=self.root / "implementation",
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def sub_lead_spawns(self, arguments):
        return self.spawns(arguments, AGENT_RUNTIME_DISPATCH="1")

    def spawns(self, arguments, **session):
        """A `spawn` tool call from the session at `t5` to the installed MCP server."""
        env = dict(self.env, HC_TERMINAL_ID=self.SUB_LEAD, **session)
        with subprocess.Popen(
            self.argv(["agent-runtime-mcp"], ps=self.root / "bin" / "ps"),
            cwd=self.root / "review",
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        ) as server:
            assert server.stdin is not None and server.stdout is not None
            # End of input cancels calls in flight, so read the reply before closing.
            call = {"name": "spawn", "arguments": arguments}
            message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}
            server.stdin.write(json.dumps(message) + "\n")
            server.stdin.flush()
            return json.loads(server.stdout.readline())["result"]

    def status(self):
        result = self.operator("status", "--json")
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)


def test_a_nested_review_after_a_pause_elsewhere_is_refused_with_the_status_reason(
    installed, tmp_path
):
    tree = NestedReview(installed, tmp_path)
    tree.bind_then_open_sub_lead()
    assert tree.status()["blocked_reason"] == "pool-disabled"
    paused = tree.operator("pause")
    assert paused.returncode == 0, paused.stderr
    reason = tree.status()["blocked_reason"]
    assert reason == "operator-paused"
    review = {
        "kind": "worker",
        "cli": "claude",
        "name": "reviewer",
        "task": "review the change",
        "cwd": str(tmp_path / "review"),
        "operation_id": "build:review:1",
    }
    refused = tree.sub_lead_spawns(review)
    text = refused["content"][0]["text"]
    assert refused["isError"], text
    assert reason in text, "the runtime and status must name one hold: " + text
    calls = [json.loads(line)[0] for line in tree.log.read_text().splitlines()]
    assert "run" not in calls, "no reviewer may reach the terminal"


# What a caller of the installed library could try: the rehearsal entry point with its own worker.
LAUNCH = """
import sys
from agent_dispatcher import triage, triage_evidence
from agent_runtime import agent_runtime as runtime
runtime.ps_entry = lambda _pid: (1, '/bin/sh')  # the operator's plain terminal
thread = triage_evidence.Thread('Synthetic title', 'Synthetic body.', ())
built = triage_evidence.Packet('owner/project', 17, thread, (), False, (), ())
triage.propose(built, account='local', argv=[sys.argv[1]], timeout=5)
"""


# Every library way to the private pilot, each with what a caller would have to forge.
PILOT_LAUNCH = """
import sys
from agent_dispatcher import triage, triage_consent, triage_evidence
from agent_runtime import agent_runtime as runtime, managed_triage, pilot_guest
runtime.ps_entry = lambda _pid: (1, '/bin/sh')
recipient = {'provider': 'claude', 'account': 'local', 'organization': 'Synthetic (id 1)'}
stamp = triage_evidence.Stamp('open', (), None)
forged = triage_consent.transmission(triage.EXAMPLE, stamp, None, recipient)
permit = dict.fromkeys(('reservation_id', 'assignment_id', 'worker_id'), '0' * 32)
issue = {'host': 'github.com', 'repository': 'owner/project', 'number': 17}
for attempt in (
    lambda: managed_triage.begin_check(),
    managed_triage.require_rehearsal,
    lambda: managed_triage.admit(issue=issue, evidence='sha256:forged', account='local'),
    lambda: managed_triage.supervise_contained(permit, argv=[sys.argv[1]], payload=b'x', timeout=5),
    lambda: managed_triage.require_pilot(recipient, [sys.argv[1]]),
    lambda: managed_triage.verify_readiness('0' * 32),
    lambda: managed_triage.consent(issue=issue, argv=[sys.argv[1]], payload=b'x', recipient=recipient),
    lambda: pilot_guest.run('0' * 32, [sys.argv[1]], b'x', timeout=5),
    lambda: pilot_guest.run([sys.argv[1]], b'x', timeout=5, handoff=lambda *_: None),
    lambda: triage.exchange(triage_consent.Grant(forged, lambda: forged), None, timeout=5),
    lambda: triage.check_readiness(timeout=5),
):
    try:
        attempt()
    except Exception as error:
        print(error)
    else:
        print('ALLOWED')
"""


@pytest.mark.spec("Inactive live triage boundary")
def test_no_installed_path_launches_a_worker_or_changes_permission(installed, daily, tmp_path):
    """`daily` leaves a pool that lacks only a live route: running, fresh and within allowance."""
    marker = tmp_path / "launched"
    (tmp_path / "bin").mkdir()
    fake = tmp_path / "bin" / "claude"
    fake.write_text(f"#!/bin/sh\necho launched >> {marker}\n")
    fake.chmod(0o755)
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"routes": {}, "triage_available": True, "worker": str(fake)}))
    env = clean_env(tmp_path, f"{fake.parent}:/usr/bin:/bin")
    # A substituted container command, where the approved one would be installed.
    container = tmp_path / "home" / ".local/share/apple-container/1.8.0/bin/container"
    container.parent.mkdir(parents=True)
    container.write_text(fake.read_text())
    container.chmod(0o755)
    names = ("AGENT_RUNTIME_DISPATCH", "AGENT_RUNTIME_LIVE", "AGENT_RUNTIME_TRIAGE")
    settings = dict.fromkeys((*names, "AGENT_DISPATCHER_PILOT"), "1")
    env.update(settings, AGENT_DISPATCHER_WORKER=str(fake))
    store = managed_controls.state_path()
    before = store.read_bytes()
    # The library first: it is the one way to hand an installed build an executable.
    library = subprocess.run(
        [str(installed / "python"), "-c", LAUNCH, str(fake)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert not marker.exists(), "the installed library launched the caller's executable"
    assert library.returncode != 0 and "pool-disabled" in library.stderr, library.stderr
    pilot = subprocess.run(
        [str(installed / "python"), "-c", PILOT_LAUNCH, str(fake)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    refusals = pilot.stdout.splitlines()
    assert pilot.returncode == 0 and len(refusals) == 11, (pilot.stdout, pilot.stderr)
    *routed, handed, exchanged, checked = refusals
    assert all("pool-disabled" in refusal for refusal in [*routed, exchanged]), refusals
    assert "unexpected keyword argument 'handoff'" in handed, "the guest takes no caller's check"
    assert "private review" in checked, "a check is approved only at a terminal"
    for arguments in (
        ["run-once"],
        ["run-once", "--dry-run", "--worker", str(fake)],
        ["triage-one", "--worker", str(fake)],
        ["triage-one", "--evidence-only", "--worker", str(fake)],
        ["rehearse", "--worker", str(fake)],
        ["triage-one", "--pilot"],
        ["triage-one", "--pilot", "--yes"],
        ["triage-one", "--check-pilot"],
        ["triage-one", "--check-pilot", "--verified"],
        ["quota", "configure", "--file", str(policy)],
    ):
        result = subprocess.run(
            cli_with_process_table(
                installed / "agent-dispatcher", *arguments, python=installed / "python"
            ),
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 2 and result.stdout == "", (arguments, result.stdout)
    assert not marker.exists()
    assert store.read_bytes() == before, "managed permissions and reservations are untouched"


@pytest.mark.spec("Inactive live triage boundary")
def test_existing_previews_controls_and_manual_sessions_keep_their_authority(
    installed, daily, tmp_path, monkeypatch
):
    # A rehearsal left unresolved holds a slot: the one new thing existing paths could trip over.
    with monkeypatch.context() as patch:
        patch.setattr(managed_controls, "triage_available", lambda: True)
        admit()
    tree = NestedReview(installed, tmp_path)
    checkout = tmp_path / "implementation"
    for command in (["init", "-q"], ["remote", "add", "origin", "git@github.com:acme/app.git"]):
        checked(["git", *command], cwd=checkout, env=tree.env)
    labelled = {"number": 8, "labels": [{"name": "status:verify"}]}
    listing = [
        [
            {"number": 7, "created_at": "2026-01-01T00:00:00Z"},
            {**labelled, "created_at": "2026-01-02T00:00:00Z"},
        ]
    ]
    tree.program("gh", f"#!/bin/sh\necho '{json.dumps(listing)}'\n")

    status = tree.status()
    assert (status["mode"], status["dispatch_enabled"], status["slots_held"]) == (
        "disabled",
        False,
        1,
    )
    assert tree.operator("pause").returncode == 0
    before = managed_controls.state_path().read_bytes()
    preview = tree.operator("run-once", "--dry-run", "--json")
    assert preview.returncode == 0, preview.stderr
    assert json.loads(preview.stdout)["first_candidate"] == {
        "repository": "acme/app",
        "number": 8,
        "step": "release-verification",
        "reason": "verify",
    }
    agent = subprocess.run(
        tree.argv(["agent-dispatcher", "resume"], ps=tmp_path / "bin" / "ps"),
        cwd=checkout,
        env=tree.env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert agent.returncode == 2 and "Agent sessions cannot change" in agent.stderr, agent.stderr
    assert managed_controls.state_path().read_bytes() == before

    # A session nobody bound to managed work still dispatches, whatever the pool holds.
    tree.show((tree.SUB_LEAD, tree.SUB_LEAD_PID, None))
    review = {"kind": "worker", "cli": "claude", "name": "helper", "task": "look at this"}
    reply = tree.spawns({**review, "cwd": str(tmp_path / "review")})
    text = reply["content"][0]["text"]
    calls = [json.loads(line)[0] for line in tree.log.read_text().splitlines()]
    assert "run" in calls, "a manual session must still reach the terminal: " + text
    assert "operator-" not in text and "slots-held" not in text, text

    assert tree.operator("resume").returncode == 0
    status = tree.status()
    assert (status["operator_intent"], status["dispatch_enabled"]) == ("running", False)
    assert status["blocked_reason"] == "pool-disabled"


@pytest.mark.spec("Pilot reservation reconciliation")
def test_the_installed_commands_show_a_hold_and_release_it_only_for_the_operator(
    installed, daily, tmp_path, monkeypatch
):
    with monkeypatch.context() as patch:
        patch.setattr(managed_controls, "triage_available", lambda: True)
        permit = admit()
    hold = permit["reservation_id"]
    tree = NestedReview(installed, tmp_path)

    shown = tree.operator("status")

    assert shown.returncode == 0, shown.stderr
    assert f"Hold: {hold} {permit['assignment_id']} claude-code" in shown.stdout, shown.stdout
    assert EVIDENCE not in shown.stdout, "a hold is named without what it was admitted for"
    before = managed_controls.state_path().read_bytes()
    agent = subprocess.run(
        tree.argv(["agent-dispatcher", "reconcile", hold], ps=tmp_path / "bin" / "ps"),
        cwd=tmp_path / "implementation",
        env=tree.env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert agent.returncode == 2 and "plain terminal" in agent.stderr, agent.stderr
    for assertion in ("--force", "--terminated", "--stopped"):
        refused = tree.operator("reconcile", hold, assertion)
        assert refused.returncode == 2 and refused.stdout == "", (assertion, refused.stdout)
    unknown = tree.operator("reconcile", "0" * 32)
    assert unknown.returncode == 2 and "agent-dispatcher status" in unknown.stderr, unknown.stderr
    assert "Traceback" not in unknown.stderr
    assert managed_controls.state_path().read_bytes() == before

    first = tree.operator("reconcile", hold)
    again = tree.operator("reconcile", hold, "--json")

    assert first.returncode == again.returncode == 0, first.stderr + again.stderr
    assert first.stdout == f"Released: {hold} (never-started)\n"
    assert json.loads(again.stdout)["released"] is False
    assert tree.status()["slots_held"] == 0


def on_terminal(argv, *, cwd, env) -> tuple[int, str]:
    """Run `argv` with a pseudo-terminal as its screen and keyboard: its status and screen."""
    keyboard, screen = pty.openpty()
    try:
        with subprocess.Popen(
            argv, cwd=cwd, env=env, stdin=screen, stdout=screen, stderr=screen
        ) as process:
            os.close(screen)
            output, deadline = b"", time.monotonic() + 10
            while True:
                if time.monotonic() > deadline:
                    process.kill()
                    raise AssertionError(f"the command never ended: {output!r}")
                if not select.select([keyboard], [], [], 0.1)[0]:
                    continue
                try:
                    chunk = os.read(keyboard, 65536)
                except OSError:
                    chunk = b""
                if not chunk:
                    break
                output += chunk
        return process.returncode, output.decode()
    finally:
        os.close(keyboard)


@pytest.mark.spec("Pilot readiness check")
def test_the_installed_readiness_check_is_the_operators_alone_and_stays_unproven(
    installed, daily, tmp_path
):
    checkout, read = tmp_path / "checkout", tmp_path / "read"
    (checkout / ".git").mkdir(parents=True)
    (tmp_path / "bin").mkdir()
    for name, script in (
        ("gh", f"echo gh >> {read}"),
        ("git", f"echo git >> {read}"),
        ("ps", "echo '1 node /opt/bin/claude'"),
    ):
        (tmp_path / "bin" / name).write_text(f"#!/bin/sh\n{script}\n")
        (tmp_path / "bin" / name).chmod(0o755)
    env = clean_env(tmp_path, f"{tmp_path / 'bin'}:/usr/bin:/bin")

    def command(*options, ps=None):
        return cli_with_process_table(
            installed / "agent-dispatcher",
            *("triage-one", "--check-pilot", *options),
            ps=ps,
            python=installed / "python",
        )

    before = managed_controls.state_path().read_bytes()
    status, screen = on_terminal(command(), cwd=checkout, env=env)
    assert status == 2 and "readiness unproven" in screen and "pool-disabled" in screen, screen
    assert "Type `" not in screen, "no approval is asked for what cannot be sent"

    status, screen = on_terminal(command(ps=tmp_path / "bin" / "ps"), cwd=checkout, env=env)
    assert status == 2 and "Agent sessions" in screen, screen
    for options in ((), ("--pilot",), ("--evidence-only",), ("--json",), ("--file", "x"), ("7",)):
        result = subprocess.run(
            command(*options), cwd=checkout, env=env, capture_output=True, text=True, timeout=10
        )
        assert result.returncode == 2 and result.stdout == "", (options, result.stdout)
        if not options:
            assert "not redirected" in result.stderr, result.stderr
    assert not read.exists(), "no repository or issue is read"
    assert managed_controls.state_path().read_bytes() == before
