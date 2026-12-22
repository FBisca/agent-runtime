"""The control path through installed wheels, with a fake hc and process table behind it."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from agent_runtime_harness import cli_with_process_table
from tools_harness import FAKE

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
        """A `spawn` tool call from the sub-Lead's session to the installed MCP server."""
        env = dict(self.env, HC_TERMINAL_ID=self.SUB_LEAD, AGENT_RUNTIME_DISPATCH="1")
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
