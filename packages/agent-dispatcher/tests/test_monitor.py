"""Exercise dispatcher commands with fake launchd and private operator state."""

import plistlib

import pytest
from agent_dispatcher import cli, monitor
from agent_runtime import agent_runtime as runtime
from agent_runtime import managed_controls

pytestmark = [pytest.mark.integration, pytest.mark.spec("Operator-started quota monitor")]


@pytest.fixture
def service(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(runtime, "ps_entry", lambda pid: (1, "/bin/zsh"))
    managed_controls.configure_sampling(
        {
            "claude-code": {
                "provider": "claude",
                "account": "private@example.invalid",
                "max_age_seconds": 300,
            }
        }
    )
    managed_controls.operator_request("pause")
    fake = tmp_path / "launchctl"
    fake.write_text("""#!/bin/sh
echo "$@" >> "$HOME/calls"
case "$1" in
    print) test -f "$HOME/loaded";;
    bootstrap) test ! -f "$HOME/refuse" && touch "$HOME/loaded";;
    bootout) rm "$HOME/loaded";;
    *) exit 1;;
esac
""")
    fake.chmod(0o700)
    monkeypatch.setattr(monitor, "LAUNCHCTL", str(fake))
    monkeypatch.setattr(monitor.sys, "platform", "darwin")
    return tmp_path


def test_start_is_idempotent_and_only_schedules_sampling(service, capsys):
    before = managed_controls.operator_request("status")
    assert cli.main(["start"]) == 0
    assert cli.main(["start"]) == 0
    (plist,) = (service / "Library/LaunchAgents").glob("*.plist")
    job = plistlib.loads(plist.read_bytes())
    assert job["RunAtLoad"] and job["StartInterval"] == 180
    assert job["ProgramArguments"][-1] == "agent_dispatcher.monitor"
    assert job["EnvironmentVariables"]["XDG_STATE_HOME"] == str(service / "state")
    assert "private@example.invalid" not in str(job)
    capsys.readouterr()
    assert cli.main(["status"]) == 0
    assert "Quota monitor: loaded" in capsys.readouterr().out
    assert (service / "calls").read_text().count("bootstrap ") == 1
    assert managed_controls.operator_request("status") == before


def test_stop_unloads_only_the_owned_job_and_keeps_settings(service):
    before = managed_controls.operator_request("status")
    assert cli.main(["start"]) == 0
    (plist,) = (service / "Library/LaunchAgents").glob("*.plist")
    original = plist.read_bytes()
    plist.write_bytes(b"other")
    assert cli.main(["stop"]) == 2
    assert (service / "loaded").exists() and plist.read_bytes() == b"other"
    plist.write_bytes(original)
    assert cli.main(["stop"]) == 0
    assert cli.main(["stop"]) == 0
    assert not (service / "loaded").exists() and not plist.exists()
    assert managed_controls.operator_request("status") == before


def test_untrusted_or_failed_start_leaves_no_login_job(service, monkeypatch):
    folder = service / "Library/LaunchAgents"
    with monkeypatch.context() as m:
        m.setattr(runtime, "ps_entry", lambda pid: (1, "/bin/claude"))
        assert cli.main(["start"]) == 2
        assert not folder.exists() and not (service / "calls").exists()
    (service / "refuse").touch()
    assert cli.main(["start"]) == 2
    assert not list(folder.glob("*.plist"))


def test_scheduled_command_only_refreshes_quota(monkeypatch):
    from subprocess import CompletedProcess

    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return CompletedProcess(argv, 2)

    monkeypatch.setattr(monitor.subprocess, "run", run)
    assert monitor.tick() == 2
    ((argv, options),) = calls
    assert argv[1:] == ["-I", "-m", "agent_dispatcher.cli", "quota", "refresh", "--provider", "all"]
    assert options["timeout"] < 180
