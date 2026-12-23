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
from agent_runtime import dispatch_store, managed_admission, managed_controls
from agent_runtime.dispatch_store import Store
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
    # This is Python, not a model launch: its argv identifies a synthetic agent ancestor.
    agent = tmp_path / "claude"
    agent.symlink_to(sys.executable)
    executable = Path(sys.executable).parent / command[0]
    result = subprocess.run(
        [
            str(agent),
            "-c",
            "import subprocess,sys; sys.exit(subprocess.call(sys.argv[1:]))",
            str(executable),
            *command[1:],
        ],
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


def hold_slot(assignment, step):
    """Take one shared slot the way an admitted launch does, without the admission checks."""
    with managed_controls.control_database(write=True) as db:
        return managed_admission.claim_slots(
            db,
            issue={"host": "github.com", "repository": "owner/project", "number": 17},
            step=step,
            attempt=assignment + ":1",
            owner=assignment,
            route="claude-code",
            fingerprint=assignment,
            assignment_id=assignment,
            worker_id=assignment,
            subscription="{}",
        )


def described_slot(reservation, assignment, step, started_at, address):
    return {
        "reservation_id": reservation,
        "assignment_id": assignment,
        "repository": "owner/project",
        "number": 17,
        "step": step,
        "route": "claude-code",
        "started_at": started_at,
        "address": address,
    }


def held_slots(capsys):
    assert cli.main(["status", "--json"]) == 0
    return json.loads(capsys.readouterr().out)["unresolved_operations"]


@pytest.mark.spec("Held slot detail")
def test_a_held_slot_names_its_work_and_terminal(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    clock = [1000.0]
    monkeypatch.setattr(managed_controls.time, "time", lambda: clock[0])
    store = Store(os.environ)
    # A worker's terminal and a sub-Lead's are recorded in different tables.
    lead = store.register_lead("team", "lead", ("owner", "build:lead:1", "lead"))["assignment_id"]
    store.lead_opened(lead, "hc://lead-terminal")
    store.record_launch("worker", "hc://worker-terminal")
    first = hold_slot("worker", "build")
    clock[0] = 2000.0
    second = hold_slot(lead, "review")

    assert held_slots(capsys) == [
        described_slot(first, "worker", "build", 1000.0, "hc://worker-terminal"),
        described_slot(second, lead, "review", 2000.0, "hc://lead-terminal"),
    ]


@pytest.mark.spec("Held slot detail")
@pytest.mark.parametrize("dispatch", ["absent", "without-this-attempt"])
def test_a_held_triage_attempt_has_a_null_address(tmp_path, monkeypatch, capsys, dispatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(managed_controls.time, "time", lambda: 1000.0)
    if dispatch != "absent":
        Store(os.environ).record_launch("another", "hc://another-terminal")
    reservation = hold_slot("triage-attempt", "triage")

    assert held_slots(capsys) == [
        described_slot(reservation, "triage-attempt", "triage", 1000.0, None)
    ]
    assert dispatch != "absent" or not dispatch_store.store_path(os.environ).exists(), (
        "a status read must not create the dispatch store"
    )


@pytest.mark.spec("Held slot detail")
def test_unreadable_terminals_keep_the_slots_listed_and_say_why(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    reservation = hold_slot("worker", "build")
    path = dispatch_store.store_path(os.environ)
    path.write_bytes(b"not a database")

    (hold,) = held_slots(capsys)

    assert hold["reservation_id"] == reservation
    assert hold.get("address", "missing") is None
    assert str(path) in hold.get("address_error", ""), "name the store that could not be read"
    assert "retry" in hold["address_error"], "say the way out"


# What Herdr runs on a Mac: the app, the daemon that keeps terminals alive and its launchd parent.
HERDR_APP = "/Applications/Herdr.app/Contents/MacOS/Herdr"
HERDR_HOLD = (
    "/Users/operator/.local/share/herdr-core/active/Herdr Core.app/Contents/MacOS/herdr-core "
    "hold --socket /Users/operator/.local/state/herdr-core/default/default.holder.sock"
)
HERDR_LAUNCHD = "/Users/operator/.local/bin/herdr-core --hc-launchd /tmp/hc-launchd/ready"


@pytest.mark.spec("Operator frontends")
@pytest.mark.parametrize(
    "chain",
    [
        pytest.param(["/bin/sh -c agent-dispatcher pause", HERDR_APP], id="herdr-app"),
        pytest.param(["/bin/zsh -l", HERDR_HOLD, HERDR_LAUNCHD], id="herdr-core"),
    ],
)
def test_herdr_without_an_agent_passes_the_operator_check(tmp_path, monkeypatch, capsys, chain):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    pids = [os.getppid(), *range(900001, 900000 + len(chain))]
    table = {
        pid: (parent, args) for pid, parent, args in zip(pids, [*pids[1:], 1], chain, strict=True)
    }
    monkeypatch.setattr(runtime, "ps_entry", table.get)

    assert cli.main(["pause", "--json"]) == 0, capsys.readouterr().err
    assert json.loads(capsys.readouterr().out)["operator_intent"] == "paused"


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
