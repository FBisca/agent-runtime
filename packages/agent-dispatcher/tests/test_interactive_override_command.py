"""Running past a limit, from the installed command to the end of the child's session."""

import json

import pytest
from agent_dispatcher import cli
from agent_runtime import interactive_launch
from agent_runtime import managed_controls as controls
from test_interactive_pi import REPORT, prepared, sampled  # noqa: F401
from test_interactive_session import guest, hc, installed, rows  # noqa: F401
from test_interactive_triage import Terminal, operator  # noqa: F401
from test_pilot_guest import stand_in  # noqa: F401
from test_ssh_approval import session  # noqa: F401
from test_triage_containment import MAC, machine  # noqa: F401

pytest_plugins = ["test_managed_admission"]
pytestmark = [pytest.mark.integration, pytest.mark.spec("Operator override"), MAC]
CHECK = ["triage-interactive", "--check"]
PI = ["--route", "pi-openai/openai-codex/gpt-6.1-sol@high"]


def answered_at_a_phone(child, *shown):
    """The operator reads the pending question in a terminal of their own and answers y."""
    child.until(b"cancels it)")
    child.shown = b""
    phone = Terminal(installed(["approve"]))
    try:
        phone.until(b"[y/N]")
        for part in shown:
            assert part in phone.shown, phone.shown
        phone.type(b"y\n")
        assert phone.report() == 0, phone.shown
    finally:
        phone.discard()


def test_a_route_the_operator_names_runs_past_the_limits_they_read(
    guest,  # noqa: F811
    hc,  # noqa: F811
    session,  # noqa: F811
    capsys,
):
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": "UTC"}})
    controls.operator_request("pause")
    guest.configure(reply="converses", report=json.dumps(REPORT))
    assert cli.main([*CHECK, *PI]) == 0, capsys.readouterr().err
    (run,) = [call for call in hc.calls() if call[0] == "run"]
    child = Terminal(installed(run[run.index("--parent") + 6 :]))
    try:
        answered_at_a_phone(child, b"daily-baseline-missing", b"operator-paused", b"run it anyway")
        child.until(interactive_launch.CHECK_PROMPT.encode())
        child.type(b"\r")
        child.until(b"heard Which word")
        child.type(b"\x03")
        answered_at_a_phone(child, b"attest")
        assert child.report(seconds=20) == 0, child.shown
    finally:
        child.discard()
    assert [row[-1] for row in rows("interactive_check")] == ["verified"]
    capsys.readouterr()
    assert cli.main(["status", "--json"]) == 0
    (job,) = json.loads(capsys.readouterr().out)["interactive_jobs"]
    assert job["passed_limits"] == "daily-baseline-missing, operator-paused"
    assert cli.main(["status"]) == 0
    assert "ran past daily-baseline-missing, operator-paused" in capsys.readouterr().out


@pytest.mark.spec("Triage route selection")
@pytest.mark.parametrize("extra", [[], [*PI, "--desktop"]], ids=["no-route-named", "dialog"])
def test_a_limit_refuses_what_the_operator_did_not_name_in_their_terminal(
    guest,  # noqa: F811
    hc,  # noqa: F811
    capsys,
    extra,
):
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": "UTC"}})
    assert cli.main([*CHECK, *extra]) == 2
    out, err = capsys.readouterr()
    assert "daily-baseline-missing" in err and out == "", err
    assert ("name the route with --route" in err) == (not extra)
    assert [call for call in hc.calls() if call[0] == "run"] == []
