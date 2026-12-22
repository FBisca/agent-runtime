"""Local control commands through the public runtime boundary."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from agent_dispatcher import cli
from agent_runtime import agent_runtime as runtime

pytestmark = pytest.mark.integration


@pytest.fixture
def operator_environment(tmp_path):
    home = tmp_path / "home"
    binaries = tmp_path / "bin"
    binaries.mkdir()
    # A synthetic plain-terminal ancestor avoids depending on the test runner's host harness.
    ps = binaries / "ps"
    ps.write_text(f"#!{sys.executable}\nprint('1 /bin/sh')\n", encoding="utf-8")
    ps.chmod(0o755)
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_STATE_HOME": str(home / "state"),
        "PATH": str(binaries),
    }
    return home, env


@pytest.mark.spec("Operator controls")
@pytest.mark.parametrize(
    "action,intent", [("pause", "paused"), ("drain", "draining"), ("resume", "running")]
)
def test_operator_intent_survives_restart_and_a_different_checkout(
    tmp_path, operator_environment, action, intent
):
    home, env = operator_environment
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    dispatcher = Path(sys.executable).parent / "agent-dispatcher"
    changed = subprocess.run(
        [str(dispatcher), action, "--json"],
        cwd=first,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert changed.returncode == 0, changed.stderr
    assert json.loads(changed.stdout)["operator_intent"] == intent
    runtime = Path(sys.executable).parent / "agent-runtime"
    restarted = subprocess.run(
        [str(runtime), "controls", "status"],
        cwd=second,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert restarted.returncode == 0, restarted.stderr
    status = json.loads(restarted.stdout)
    assert status == json.loads(changed.stdout)
    assert status["dispatch_enabled"] is False, "resume must not enable a disabled pool"
    state_files = list(home.rglob("*.sqlite3"))
    assert len(state_files) == 1, "all checkouts must share one durable control pool"
    assert stat.S_IMODE(state_files[0].stat().st_mode) == 0o600
    assert stat.S_IMODE(state_files[0].parent.stat().st_mode) == 0o700


@pytest.mark.spec("Operator controls")
def test_new_installation_status_is_disabled_without_creating_a_pool(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    assert cli.main(["status", "--json"]) == 0
    out, err = capsys.readouterr()
    status = json.loads(out)
    assert status.get("mode") == "disabled", "new installation must report disabled"
    assert status["dispatch_enabled"] is False
    assert status["active_issue"] is None
    assert status["slots_held"] == 0
    assert status["unresolved_operations"] == []
    assert status["providers"] == {}
    assert err == ""
    assert cli.main(["status"]) == 0
    out, err = capsys.readouterr()
    assert "Mode: disabled" in out
    assert "Operator intent: stopped" in out
    assert "agent-dispatcher run-once --dry-run" in out
    assert err == ""
    assert not home.exists(), "a status read must not create a pool or its directory"


@pytest.mark.spec("Operator controls")
@pytest.mark.parametrize("ancestry", ["agent", "unreadable", "cycle"])
def test_operator_refusal_is_actionable_without_creating_state(
    tmp_path, monkeypatch, capsys, ancestry
):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    entries = {
        "agent": lambda _pid: (1, "claude --model opus"),
        "unreadable": lambda _pid: None,
        "cycle": lambda pid: (pid, "/bin/sh"),
    }
    monkeypatch.setattr(runtime, "ps_entry", entries[ancestry])
    assert cli.main(["resume", "--json"]) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "plain terminal" in err
    assert "Traceback" not in err
    assert not (tmp_path / "state").exists()
