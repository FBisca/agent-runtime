"""Exercise dispatcher commands with fake launchd and private operator state."""

import json
import os
import plistlib
import shlex
import subprocess

import pytest
from agent_dispatcher import cli, monitor
from agent_runtime import agent_runtime as runtime
from agent_runtime import managed_controls

pytestmark = [pytest.mark.integration, pytest.mark.spec("Operator-started quota monitor")]


def configure_routes():
    managed_controls.configure_sampling(
        {
            "claude-code": {
                "provider": "claude",
                "account": "private@example.invalid",
                "max_age_seconds": 300,
            }
        }
    )


@pytest.fixture
def service(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(runtime, "ps_entry", lambda pid: (1, "/bin/zsh"))
    configure_routes()
    managed_controls.operator_request("pause")
    fake = tmp_path / "launchctl"
    fake.write_text("""#!/bin/sh
echo "$@" >> "$HOME/calls"
case "$1" in
    print) test ! -f "$HOME/unreadable" || exit 5; test -f "$HOME/loaded" || exit 113;;
    bootstrap)
        test -f "$HOME/refuse" && exit 5
        touch "$HOME/loaded"
        if test -f "$HOME/hang"; then exec sleep 10; fi;;
    bootout) test ! -f "$HOME/stuck" && rm "$HOME/loaded";;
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
    assert "bootout " not in (service / "calls").read_text()


def test_stop_refuses_unreadable_service_state(service):
    assert cli.main(["start"]) == 0
    (service / "unreadable").touch()
    assert monitor.status() == "unknown"
    assert cli.main(["stop"]) == 2
    assert (service / "loaded").exists()
    assert list((service / "Library/LaunchAgents").glob("*.plist"))


def test_interrupt_during_bootstrap_undoes_the_new_login_job(service, monkeypatch):
    original = monitor.launchctl

    def interrupt(*args):
        result = original(*args)
        if args[0] == "bootstrap":
            raise KeyboardInterrupt
        return result

    monkeypatch.setattr(monitor, "launchctl", interrupt)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["start"])
    assert not list((service / "Library/LaunchAgents").glob("*.plist"))
    assert not (service / "loaded").exists()


def time_out_bootstrap(service, monkeypatch):
    """The fake accepts the job and then never answers, as launchd can."""
    (service / "hang").touch()
    run = monitor.subprocess.run

    def shortened(argv, **kwargs):
        if argv[1] == "bootstrap":
            kwargs["timeout"] = 1
        return run(argv, **kwargs)

    monkeypatch.setattr(monitor.subprocess, "run", shortened)


def test_a_timed_out_start_unloads_the_job_launchd_already_accepted(service, monkeypatch):
    time_out_bootstrap(service, monkeypatch)
    assert cli.main(["start"]) == 2
    assert not (service / "loaded").exists(), "a timed-out start must not orphan a loaded job"
    assert not list((service / "Library/LaunchAgents").glob("*.plist"))


def test_a_timed_out_start_that_cannot_unload_leaves_no_login_job(service, monkeypatch, capsys):
    time_out_bootstrap(service, monkeypatch)
    (service / "stuck").touch()
    assert cli.main(["start"]) == 2
    err = capsys.readouterr().err
    assert "bootout gui/" in err and "print gui/" in err
    assert "loaded without" in monitor.status()
    assert (service / "loaded").exists()
    assert not list((service / "Library/LaunchAgents").glob("*.plist"))


@pytest.mark.parametrize("action", ["start", "stop"])
def test_a_changed_environment_is_refused_with_the_recovery_commands(
    service, monkeypatch, capsys, action
):
    assert cli.main(["start"]) == 0
    (plist,) = (service / "Library/LaunchAgents").glob("*.plist")
    original = plist.read_bytes()
    state = os.environ["XDG_STATE_HOME"]
    monkeypatch.setenv("XDG_STATE_HOME", str(service / "moved"))
    # The new state directory has its own routes, so start reaches the ownership check.
    configure_routes()
    capsys.readouterr()
    assert cli.main([action]) == 2
    err = capsys.readouterr().err
    assert f"bootout gui/{os.getuid()}/{monitor.LABEL}" in err
    assert f"rm {shlex.quote(str(plist))}" in err
    assert (service / "loaded").exists() and plist.read_bytes() == original
    assert "bootout " not in (service / "calls").read_text()
    monkeypatch.setenv("XDG_STATE_HOME", state)
    assert cli.main(["stop"]) == 0


@pytest.mark.parametrize("action", ["start", "stop"])
def test_a_loaded_job_without_its_plist_is_refused_with_the_recovery_commands(
    service, capsys, action
):
    (service / "loaded").touch()
    assert cli.main([action]) == 2
    err = capsys.readouterr().err
    target = f"gui/{os.getuid()}/{monitor.LABEL}"
    assert f"print {target}" in err and f"bootout {target}" in err
    assert (service / "loaded").exists()
    assert "bootout " not in (service / "calls").read_text()


def said(**routes):
    """What a refresh prints of the routes it got to: one line for each."""
    names = {"claude": "claude-code", "pi": "pi-openai"}
    lines = [{"route": names[name], "attempt_reason": why} for name, why in routes.items()]
    return "".join(json.dumps(line) + "\n" for line in lines).encode()


GOOD, LATE = "ok", "collector-timeout"
SLOW = subprocess.TimeoutExpired("refresh", 1, output=said(pi=GOOD))


@pytest.mark.parametrize(
    ("ends", "asked", "code"),
    [
        ([(0, said(claude=GOOD, pi=GOOD))], ["all"], 0),
        ([(2, said(claude=GOOD, pi=LATE)), (0, said(pi=GOOD))], ["all", "pi-openai"], 0),
        ([(2, said(claude=LATE, pi=GOOD)), (2, said(claude=LATE))], ["all", "claude-code"], 2),
        ([(2, said(claude=LATE, pi=LATE)), (0, b"")], ["all", "all"], 0),
        ([SLOW, (0, said(claude=GOOD))], ["all", "claude-code"], 0),
        ([subprocess.TimeoutExpired("refresh", 1), (0, b"")], ["all", "all"], 0),
    ],
    ids=["read", "one-late", "one-signed-out", "both-late", "cut-after-one", "cut-before-any"],
)
def test_scheduled_command_only_refreshes_quota_and_tries_only_a_failed_route_once_more(
    monkeypatch, ends, asked, code
):
    """A reading stands for less than two intervals, so one that failed cannot wait for the next;
    a good one is not read again, as a failure would then hide it."""
    calls, left = [], list(ends)

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        ended = left.pop(0)
        if isinstance(ended, Exception):
            raise ended
        return subprocess.CompletedProcess(argv, *ended)

    monkeypatch.setattr(monitor.subprocess, "run", run)
    assert monitor.tick() == code
    command = ["-I", "-m", "agent_dispatcher.cli", "quota", "refresh", "--json", "--provider"]
    assert [argv[1:] for argv, _ in calls] == [[*command, which] for which in asked]
    assert sum(options["timeout"] for _, options in calls) < monitor.INTERVAL
