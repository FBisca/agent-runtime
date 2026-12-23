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
from agent_runtime import managed_controls
from agent_runtime_harness import cli_with_process_table

pytestmark = pytest.mark.integration


@pytest.fixture
def operator_environment(tmp_path, monkeypatch):
    home = tmp_path / "home"
    # An in-process status must not find the caller's installed quota monitor.
    monkeypatch.setenv("HOME", str(home))
    binaries = tmp_path / "bin"
    binaries.mkdir()
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_STATE_HOME": str(home / "state"),
        "PATH": str(binaries),
    }
    return home, env


@pytest.mark.spec("All-use daily allowance")
def test_reloading_policy_after_restart_retains_daily_usage(
    operator_environment, monkeypatch, capsys
):
    _, env = operator_environment
    monkeypatch.setenv("XDG_STATE_HOME", env["XDG_STATE_HOME"])
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "/bin/sh"))
    midnight = 1772928000.0  # 2026-03-08 00:00 UTC
    clock = [midnight]
    monkeypatch.setattr(managed_controls.time, "time", lambda: clock[0])
    policy = {"pi-openai": {"daily_limit_percent": 15, "timezone": "UTC"}}
    managed_controls.configure_sampling(
        {
            "pi-openai": {
                "provider": "codex",
                "account": "operator@example.invalid",
                "max_age_seconds": 120,
            }
        }
    )
    managed_controls.configure_quota(policy)
    for observed, used in ((midnight, 20), (midnight + 3600, 35)):
        clock[0] = observed
        managed_controls.publish_observation(
            "pi-openai",
            {
                "provider": "codex",
                "account": "operator@example.invalid",
                "observed_at": observed,
                "short": {"used_percent": 20, "window_minutes": 300, "resets_at": observed + 300},
                "weekly": {
                    "used_percent": used,
                    "window_minutes": 10080,
                    "resets_at": midnight + 86400,
                },
            },
            started_at=observed,
        )
    assert cli.main(["status"]) == 0
    assert "quota: held (daily-limit-reached)" in capsys.readouterr().out
    restarted = subprocess.run(
        [
            sys.executable,
            "-c",
            "from agent_runtime import managed_controls as c, agent_runtime as r; "
            "from agent_dispatcher import cli; "
            "r.ps_entry=lambda pid: (1, '/bin/sh'); "
            f"c.time.time=lambda: {clock[0]!r}; c.configure_quota({policy!r}); "
            "raise SystemExit(cli.main(['status', '--json']))",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert restarted.returncode == 0, restarted.stderr
    quota = json.loads(restarted.stdout)["providers"]["pi-openai"]["quota"]
    assert quota.get("daily_used_percent") == 15, "restart must retain today's subscription usage"
    assert quota["state"] == "held"


@pytest.mark.spec("Operator controls")
@pytest.mark.parametrize(
    "command", [("agent-dispatcher", "resume", "--json"), ("agent-runtime", "controls", "resume")]
)
def test_path_substituted_process_evidence_cannot_authorize_resume(
    tmp_path, operator_environment, monkeypatch, command
):
    _, env = operator_environment
    monkeypatch.setenv("XDG_STATE_HOME", env["XDG_STATE_HOME"])
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "/bin/sh"))
    paused = managed_controls.operator_request("pause")
    before = managed_controls.state_path().read_bytes()
    marker = tmp_path / "substituted-ps-called"
    fake_ps = Path(env["PATH"]) / "ps"
    fake_ps.write_text(
        f"#!{sys.executable}\nfrom pathlib import Path\n"
        f"Path({str(marker)!r}).touch()\nprint('1 /bin/sh')\n",
        encoding="utf-8",
    )
    fake_ps.chmod(0o755)
    # This is a shell, not a model launch: its argv identifies a synthetic agent ancestor. Python cannot
    # stand in: a macOS framework build restarts itself under its own path. The `exit` keeps the shell
    # there as the parent, where a lone command would replace it.
    executable = Path(sys.executable).parent / command[0]
    result = subprocess.run(
        [
            str(tmp_path / "claude"),
            "-c",
            '"$@"; exit $?',
            "claude",
            str(executable),
            *command[1:],
        ],
        executable="/bin/bash",
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 2, "caller PATH must not authorize an agent's operator request"
    assert "Agent sessions" in result.stderr
    assert "plain terminal" in result.stderr
    assert not marker.exists(), "process evidence must not execute a caller-supplied ps"
    assert managed_controls.operator_request("status") == paused
    assert managed_controls.state_path().read_bytes() == before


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
        cli_with_process_table(dispatcher, action, "--json"),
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
