"""The attended Pi exception from the installed command to the end of the child's session."""

import json

import pytest
from agent_dispatcher import cli
from agent_runtime import interactive_launch
from test_interactive_exception import (  # noqa: F401
    REPORT,
    clock,
    guest,
    later,
    limits,
    machine,
    operator,
    prepared,
    rows,
    sampled,
    stand_in,
)
from test_interactive_session import CHECK, installed
from test_interactive_session import hc as hc
from test_interactive_triage import Terminal
from test_triage_containment import MAC

pytest_plugins = ["test_managed_admission"]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.spec("Attended missing-baseline exception"),
    MAC,
]


def opened(hc):  # noqa: F811
    return [call for call in hc.calls() if call[0] == "run"]


def test_the_check_routes_to_pi_and_holds_the_whole_session_on_the_exception(
    guest,  # noqa: F811
    hc,  # noqa: F811
    operator,  # noqa: F811
    capsys,
):
    assert cli.main(CHECK) == 0, capsys.readouterr().err

    assert operator.shown() == [] and rows("interactive_exception") == []
    (call,) = opened(hc)
    guest.configure(reply="converses", report=json.dumps(REPORT))
    child = Terminal(installed(call[call.index("triage-interactive") :]))
    try:
        child.until(interactive_launch.CHECK_PROMPT.encode())  # answered, as the operator waits for
        child.type(b"\r")
        child.until(b"heard Which word")
        child.type(b"\x03")
        status = child.report(seconds=20)
    finally:
        child.discard()

    assert status == 0, child.shown
    assert guest.received().startswith(interactive_launch.CHECK_PROMPT.encode())
    assert [row[-1] for row in rows("interactive_check")] == ["verified"]
    assert len(rows("interactive_exception")) == 1
    capsys.readouterr()
    assert cli.main(CHECK) == 2
    assert "exception-spent" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv,arrange,reason",
    [
        (["triage-interactive", "--investigate"], None, "daily-baseline-missing"),
        ([*CHECK, "--route", "claude-code/claude-sonnet-5-6@high"], None, "route-closed"),
        (CHECK, lambda _: limits(reserve_percent=29), "30 percent"),
        (CHECK, later(organization="Acme"), "organization-unverified"),
        (CHECK, later(weekly=70), "weekly-reserve-reached"),
    ],
    ids=["private", "claude", "another-reserve", "named", "reserve-reached"],
)
def test_anything_it_does_not_cover_opens_no_child(
    guest,  # noqa: F811
    hc,  # noqa: F811
    clock,  # noqa: F811
    capsys,
    argv,
    arrange,
    reason,
):
    if arrange:
        arrange(clock)

    assert cli.main(argv) == 2

    out, err = capsys.readouterr()
    assert reason in err and out == "", err
    assert opened(hc) == [] and rows("interactive_exception") == []
