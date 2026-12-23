"""What the pinned client does on a path that never reads its sign-in: why the route is closed.

Opt-in (AGENT_RUNTIME_LIVE_VM=1 and AGENT_RUNTIME_CLAUDE_CLIENT=<the pinned linux-arm64 binary>):
one disposable offline guest, a made-up sign-in and a stand-in provider inside it. Run it again
for a new client: the route may only open once these stop holding or a control covers them.
"""

import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from agent_runtime import pilot_guest
from agent_runtime import triage_containment as containment
from test_pilot_guest import sha256
from test_triage_containment import BOOTS

pytestmark = pytest.mark.integration

CLIENT = os.environ.get("AGENT_RUNTIME_CLAUDE_CLIENT")
PINNED = pytest.mark.skipif(
    not CLIENT, reason="set AGENT_RUNTIME_CLAUDE_CLIENT to the pinned binary"
)
SPEC = pytest.mark.spec("Inactive live triage boundary")


def live(test):
    for mark in (SPEC, BOOTS, PINNED, pytest.mark.live, pytest.mark.timeout(240)):
        test = mark(test)
    return test


@pytest.fixture(scope="module")
def seen(tmp_path_factory):
    """What the probe printed, by case."""
    client, exp = tmp_path_factory.mktemp("client"), tmp_path_factory.mktemp("exp")
    shutil.copy(CLIENT or "", client / "claude")
    assert sha256((client / "claude").read_bytes()) == pilot_guest.CLIENT_DIGEST
    (client / "claude").chmod(0o555)
    shutil.copy(Path(__file__).with_name("interactive_probe.py"), exp)
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"]
        + ["-keyout", str(exp / "key.pem"), "-out", str(exp / "certificate.pem")]
        + ["-subj", "/CN=stand-in", "-addext", "subjectAltName=DNS:api.anthropic.com"],
        check=True,
        capture_output=True,
        timeout=15,
    )
    (exp / "key.pem").chmod(0o644)  # the guest's user reads it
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


@live
def test_two_prompts_reach_the_provider_down_one_tunnel(seen):
    case = seen["two-prompts"]

    assert case["prompts"] == 2
    assert len(case["tunnels"]) == 2 and len(set(case["tunnels"])) == 1


@live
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


@live
def test_only_a_client_setting_stops_the_re_send_of_a_cut_reply(seen):
    assert len(seen["cut"]["tunnels"]) == 1


@live
@pytest.mark.parametrize("name", ["overloaded", "error-event"])
def test_a_failed_reply_leaves_the_tunnel_open_as_a_whole_one_does(seen, name):
    # Closed by the client, and only when its session ended.
    assert seen[name]["closed_by"] == ["client"] == seen["two-prompts"]["closed_by"][:1]
