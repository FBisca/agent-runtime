"""What an agent in a place hands in, and what the program that supervises it says to that."""

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest
from agent_runtime import hand_in, mcp_server, pi_mcp, place

pytestmark = [pytest.mark.integration, pytest.mark.spec("An agent hands in through a tool")]
REAL_HOME = os.environ.get("HOME", "")


@pytest.fixture
def opened(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in ("home", "work", "in"):
        (tmp_path / name).mkdir()

    def make(**extra):
        file = place.create(tmp_path / "place", sandbox=["srt"], work=[tmp_path / "work"], **extra)
        return {place.VARIABLE: str(file)}, tmp_path / "in"

    return make


def tools(env):
    said = mcp_server.handle({"id": 1, "method": "tools/list"}, env)
    return [each["name"] for each in said["result"]["tools"]]


def called(env, name, **arguments):
    params = {"name": name, "arguments": arguments}
    return mcp_server.handle({"id": 1, "method": "tools/call", "params": params}, env)


def test_only_a_run_that_takes_something_offers_it(opened, tmp_path):
    env, _ = opened()
    assert "hand_in" not in tools(env) and "hand_in" not in tools({})
    assert "unknown tool" in called(env, "hand_in", what="x", content={})["error"]["message"]


@pytest.mark.parametrize("team", [True, False])
def test_an_agent_without_a_team_has_this_tool_alone(opened, tmp_path, team):
    env, _ = opened(hands_in=tmp_path / "in", team=team)
    assert (tools(env) == ["hand_in"]) is not team
    assert ("spawn" in tools(env)) is team
    if not team:
        assert "unknown tool" in called(env, "spawn", kind="lead")["error"]["message"]
    said = json.loads((tmp_path / "place" / "place.json").read_text())
    assert list(said["servers"]) == ["agent-runtime"], "both clients find it by that"


def test_what_is_handed_in_is_answered_by_the_program_that_takes_it(opened, tmp_path):
    env, into = opened(hands_in=tmp_path / "in", team=False)

    def takes():
        for kept, says in ((False, "it has no reason"), (True, "kept")):
            while not (found := hand_in.waiting(into)):
                time.sleep(0.01)
            ((name, what, content),) = found
            hand_in.answer(into, name, f"{what} {content['action']}: {says}", kept)
            assert not hand_in.waiting(into), "it is answered once"

    taker = threading.Thread(target=takes, daemon=True)
    taker.start()
    first, second = (
        called(env, "hand_in", what="decision", content={"action": "retry"})["result"]
        for _ in range(2)
    )
    taker.join(5)
    assert (first["isError"], first["content"][0]["text"]) == (
        True,
        "decision retry: it has no reason",
    )
    assert (second["isError"], second["content"][0]["text"]) == (False, "decision retry: kept")
    assert not list(into.iterdir())


def test_what_nobody_takes_comes_back(opened, tmp_path, monkeypatch):
    env, into = opened(hands_in=tmp_path / "in")
    monkeypatch.setattr(hand_in, "ANSWER_SECONDS", 0.05)
    said = called(env, "hand_in", what="decision", content={})["result"]
    assert said["isError"] and "nobody took it" in said["content"][0]["text"]
    assert not list(into.iterdir())
    assert called(env, "hand_in", what="decision", content="retry")["result"]["isError"]


def clean(tmp_path, env):
    """The real client's surroundings, with settings of its own and without a login."""
    left = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC", "HC_"))}
    own = {"HOME": REAL_HOME, "CLAUDE_CONFIG_DIR": str(tmp_path / "claude")}
    return {**left, **own, "PI_CODING_AGENT_DIR": str(tmp_path / "pi"), **env}


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("pi") is None, reason="needs Pi")
def test_the_real_pi_gives_a_leader_this_tool_alone(opened, tmp_path):
    env, _ = opened(hands_in=tmp_path / "in", team=False)
    env = clean(tmp_path, env)
    pi_mcp.ensure(env)
    pi = Path(shutil.which("pi") or "").resolve()
    env["PI_OFFLINE"] = "1"
    said = subprocess.run(
        [pi, "mcp", "list", "--json"], cwd=tmp_path / "work", env=env, capture_output=True,
        text=True, timeout=50,
    )  # fmt: skip
    print(said.stdout, said.stderr)
    assert '"hand_in"' in said.stdout and '"spawn"' not in said.stdout


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("claude") is None, reason="needs Claude")
def test_the_real_claude_gives_a_leader_this_tool_alone(opened, tmp_path):
    env, _ = opened(hands_in=tmp_path / "in", team=False)
    said = place.load(env)
    assert said is not None
    given = ["claude", "-p", "--verbose", "--output-format", "stream-json", "go"]
    program = place.arguments(said, "claude", given)
    at = program.index("--settings")  # the sandbox of this place is made up
    env = clean(tmp_path, env) | {
        "ANTHROPIC_API_KEY": "none",
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:9",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }
    with subprocess.Popen(
        [*program[:at], *program[at + 2 :]], cwd=tmp_path / "work", env=env, text=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as claude:  # fmt: skip
        assert claude.stdout is not None
        try:
            begins = next(line for line in claude.stdout if '"subtype":"init"' in line)
        finally:
            claude.kill()
    ours = [each for each in json.loads(begins)["tools"] if each.startswith("mcp__")]
    assert ours == ["mcp__plugin_agent-runtime_agent-runtime__hand_in"]


@pytest.mark.integration
def test_an_installed_runtime_starts_its_own_server(opened, tmp_path, monkeypatch):
    """The installer's shim on the PATH may lead to an older checkout, whose server has no such tool."""
    installed = tmp_path / "site-packages" / "agent_runtime" / "pi_mcp.py"
    monkeypatch.setattr(pi_mcp, "__file__", str(installed))
    shim = tmp_path / "agent-runtime-mcp"
    shim.write_text("#!/bin/sh\nexit 1\n")
    shim.chmod(0o700)
    env, _ = opened(hands_in=tmp_path / "in", team=False)
    said = json.loads((tmp_path / "place" / "place.json").read_text())["servers"]["agent-runtime"]
    done = subprocess.run(
        [said["command"], *said["args"]], input='{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}\n',
        env={**os.environ, **said["env"], **env, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
        cwd=tmp_path, capture_output=True, text=True, timeout=15,
    )  # fmt: skip
    listed = json.loads(done.stdout)["result"]["tools"]
    assert [tool["name"] for tool in listed] == ["hand_in"]
