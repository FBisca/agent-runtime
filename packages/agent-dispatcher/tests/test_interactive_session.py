"""The attended commands of interactive triage, against a fake hc, each route's offline guest and its
provider peer. The child the check opens is run here at a pseudo-terminal of the test's own."""

import json
import os
import sys
from types import SimpleNamespace

import pytest
from agent_dispatcher import cli, interactive_session, overview, triage_terminal
from agent_runtime import agent_runtime as runtime
from agent_runtime import interactive_channel, interactive_launch, pilot_guest
from agent_runtime import interactive_triage as interactive
from agent_runtime import managed_controls as controls
from guest_publisher import stand_in_publisher
from interactive_agents import CLAUDE, PI, agent  # noqa: F401
from test_interactive_pi import REPORT, Watching, prepared, sampled  # noqa: F401
from test_interactive_triage import Terminal, operator, states  # noqa: F401
from test_pilot_guest import sha256, stand_in  # noqa: F401
from test_ssh_approval import session  # noqa: F401
from test_triage_containment import MAC, machine  # noqa: F401
from test_triage_terminal import Hc

pytest_plugins = ["test_managed_admission"]
pytestmark = pytest.mark.integration

VERIFICATION = pytest.mark.spec("Separate interactive verification")
BOUNDARY = pytest.mark.spec("Inactive live triage boundary")
VISIBILITY = pytest.mark.spec("Herdr triage visibility")
REQUIRE_OPERATOR = controls.require_operator
CHECK = ["triage-interactive", "--check", "--desktop"]


@pytest.fixture
def hc(tmp_path, monkeypatch):
    """This process as the dispatcher's own terminal, t3, with the fake hc in a directory of its
    own: the fake container logs its calls under the same name."""
    root = tmp_path / "hc"
    root.mkdir()
    monkeypatch.setenv("PATH", f"{root}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HC_TERMINAL_ID", "t3")
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    return Hc(root)


def answering(operator):  # noqa: F811
    """The operator clicks Approve in the dialog."""
    operator.path.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"with open({str(operator.seen)!r}, 'a') as log:\n"
        "    log.write(json.dumps([sys.argv[-1], sorted(os.environ)]) + '\\n')\n"
        "print('Approve')\n",
        encoding="utf-8",
    )


def installed(argv):
    """The command as a child terminal's own program, writing to that terminal."""

    def program():
        sys.stdout = sys.stderr = open(1, "w", buffering=1, closefd=False)
        return cli.main(argv)

    return program


def rows(table):
    with controls.control_database() as db:
        assert db is not None
        return db.execute("SELECT * FROM %s" % table).fetchall()


@pytest.fixture
def guest(prepared, operator, monkeypatch):  # noqa: F811
    """The prepared Pi guest, whose client connects to the provider as soon as it can."""
    monkeypatch.setattr(interactive_channel, "Control", Watching)
    answering(operator)
    return prepared


@MAC
@VERIFICATION
@VISIBILITY
@pytest.mark.spec("Provider parity")
def test_the_check_opens_its_verified_child_which_holds_the_synthetic_session(
    agent,  # noqa: F811
    hc,
    operator,  # noqa: F811
    monkeypatch,
    capsys,
):
    monkeypatch.setattr(interactive_channel, "Control", Watching)
    answering(operator)
    guest = agent.machine
    assert cli.main(CHECK) == 0, capsys.readouterr().err

    out = capsys.readouterr().out
    (run,) = [call for call in hc.calls() if call[0] == "run"]
    name = run[run.index("--name") + 1]
    assert run[run.index("--parent") + 1] == "t3"
    program = run[run.index("--parent") + 2 :]
    assert program[:5] == [sys.executable, "-P", "-m", "agent_dispatcher.cli", "triage-interactive"]
    assignment = program[program.index("--attend") + 1]
    job = {"assignment_id": assignment, "repository": interactive.CHECK_REPOSITORY, "number": 1}
    assert name == triage_terminal.child_name({**job, "route": agent.provider})
    assert f"{name} at t9" in out, out
    assert operator.shown() == [], "the parent asks for no approval and holds nothing"

    guest.configure(reply="converses", report=agent.report())
    child = Terminal(installed(program[4:]))
    try:
        child.until(interactive_launch.CHECK_PROMPT.encode())  # answered, as the operator waits for
        child.type(b"triage acme/app#7\r")
        child.until(b"heard Which word")
        child.type(b"\x03")
        status = child.report(seconds=20)
    finally:
        child.discard()

    assert status == 0, child.shown
    assert f"{agent.name} answered and its guest is gone".encode() in child.shown
    assert f"Once {agent.name} has answered".encode() in child.shown
    prompt, follow_up = interactive_launch.CHECK_PROMPT, interactive_launch.CHECK_FOLLOW_UP
    assert guest.received() == f"{prompt}\0{follow_up}\r\x03".encode()
    assert states(assignment) == ["stopped"]
    assert rows("pilot") == []


@MAC
@pytest.mark.spec("Operator terminal approval")
def test_a_check_started_for_ssh_is_approved_once_from_the_phone(
    guest,
    hc,
    operator,  # noqa: F811
    session,  # noqa: F811
    capsys,
):
    assert cli.main(["triage-interactive", "--check"]) == 0, capsys.readouterr().err
    assert "agent-dispatcher approve" in capsys.readouterr().out
    (run,) = [call for call in hc.calls() if call[0] == "run"]
    program = run[run.index("--parent") + 2 :]

    def answer():
        child.until(b"cancels it)")
        child.shown = b""
        phone = Terminal(installed(["approve"]))
        try:
            phone.until(b"[y/N]")
            phone.type(b"y\n")
            assert phone.report() == 0, phone.shown
            assert b"Approved" in phone.shown
        finally:
            phone.discard()

    guest.configure(reply="converses", report=json.dumps(REPORT))
    child = Terminal(installed(program[4:]))
    try:
        answer()
        child.until(interactive_launch.CHECK_PROMPT.encode())
        child.type(b"\r")
        child.until(b"heard Which word")
        child.type(b"\x03")
        status = child.report()
    finally:
        child.discard()

    assert status == 0, child.shown
    assert operator.shown() == [], "no dialog was opened"


@pytest.mark.spec("Operator terminal approval")
@pytest.mark.parametrize(
    "argv,reason",
    [
        (["triage-interactive", "--ssh"], "--investigate"),
        (["triage-interactive", "--sign-in-pi", "--ssh"], "--ssh goes with"),
        (["triage-interactive", "--sign-in-claude", "--ssh"], "--ssh goes with"),
        pytest.param(["approve"], "nothing-pending", marks=MAC),
        pytest.param(["approve", "0123ab"], "as request 0123ab", marks=MAC),
    ],
)
def test_ssh_approval_refuses_what_has_nothing_to_approve(
    argv, reason, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert cli.main(argv) == 2
    out, err = capsys.readouterr()
    assert reason in err and out == "", err


def unprepared_pi_guest(monkeypatch):
    monkeypatch.setattr(pilot_guest, "_volume", lambda name: None)
    return CHECK, "--prepare-pi"


def unprepared_claude_guest(monkeypatch):
    # Pi's guest stands ready, and is no substitute for the route that was named.
    return [*CHECK, "--route", "claude-code/claude-sonnet-5-6@high"], "--prepare-claude"


def agent_session(monkeypatch):
    monkeypatch.setattr(controls, "require_operator", REQUIRE_OPERATOR)
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "node /opt/bin/claude"))
    return CHECK, "Agent sessions"


@pytest.mark.spec("Interactive assignment settlement")
def test_a_new_investigation_first_frees_the_slots_of_those_that_died(monkeypatch, capsys):
    monkeypatch.setattr(interactive_session, "_route", lambda *_given: {})
    monkeypatch.setattr(overview, "free_dead", lambda: ["triage-x"])
    monkeypatch.setattr(cli, "selection", lambda *_given: None)
    args = SimpleNamespace(issue=None, any=False)
    interactive_session._open_investigation(args, None)
    said = capsys.readouterr().out
    assert "container delete triage-x" in said and "Candidate: none" in said


def agent_investigates(monkeypatch):
    agent_session(monkeypatch)
    return ["triage-interactive", "--investigate"], "Agent sessions"


@MAC
@pytest.mark.spec("Start and review in Dispatcher")
@pytest.mark.parametrize("accept", [False, True])
def test_dispatcher_takes_the_check_decision_at_its_own_terminal(  # noqa: PLR0915
    accept,
    guest,
    hc,
    operator,  # noqa: F811
    session,  # noqa: F811
    monkeypatch,
    capsys,
):
    import termios

    from agent_dispatcher import overview, tui

    guest.configure(reply="converses", report=json.dumps(REPORT))
    assert cli.main(["triage-interactive", "--check"]) == 0, capsys.readouterr().err
    (run,) = [call for call in hc.calls() if call[0] == "run"]
    program = run[run.index("--parent") + 2 :]
    child = Terminal(installed(program[4:]))
    try:
        child.until(b"cancels it)")
        # The plans come from the home's ledgers, and one that waits would take the first Enter.
        monkeypatch.setenv("HOME", str(hc.root / "home"))
        monkeypatch.setenv("TERM", "xterm-256color")
        monkeypatch.setenv("LINES", "38")
        monkeypatch.setenv("COLUMNS", "60")
        monkeypatch.setattr(
            overview,
            "live_terminals",
            lambda: [{"address": "t9", "name": run[run.index("--name") + 1]}],
        )
        monkeypatch.setattr(tui, "read_queue", lambda: {"queue": None, "way_out": "offline"})

        def screen():
            if accept:
                mode = termios.tcgetattr(0)
                mode[0] &= ~termios.ICRNL
                mode[1] &= ~termios.OPOST
                termios.tcsetattr(0, termios.TCSANOW, mode)
            sys.stdin = open(0, closefd=False)
            return installed(["tui"])()

        phone = Terminal(screen)
        try:
            phone.until(b"once you approve")
            phone.until(b"no active plans")  # not the plans of whoever runs this
            phone.type(b"\r")
            phone.until(b"Review")
            phone.type(b"\r")
            phone.until(b"[y/N]")
            assert b"press Enter" in phone.shown and b"Ctrl+C" in phone.shown
            phone.type(b"y\r" if accept else b"\r")
            phone.until(b"Approved." if accept else b"Not approved")
            phone.type(b"q")
            assert phone.report() == 0
        finally:
            phone.discard()
        if accept:
            child.until(interactive_launch.CHECK_PROMPT.encode())
            child.shown = b""
            child.type(b"\x03")
            child.until(b"follow-up-unsent")
            assert child.report() == 2
        else:
            assert child.report() == 2
            assert rows("reservations") == []
        assert not operator.shown()
    finally:
        child.discard()


def agent_attends(monkeypatch):
    agent_session(monkeypatch)
    child = ["triage-interactive", "--attend", interactive.check_id()]
    return [*child, "--route", "pi-openai/openai-codex/gpt-6.1-sol@high"], "consent-unverified"


@MAC
@BOUNDARY
@pytest.mark.parametrize(
    "arrange",
    [
        unprepared_claude_guest,
        unprepared_pi_guest,
        agent_session,
        agent_investigates,
        agent_attends,
    ],
)
def test_a_check_that_cannot_run_opens_no_child_and_asks_for_no_approval(
    guest,
    hc,
    operator,  # noqa: F811
    monkeypatch,
    capsys,
    arrange,
):
    argv, reason = arrange(monkeypatch)

    assert cli.main(argv) == 2

    out, err = capsys.readouterr()
    assert reason in err and out == "", err
    assert [call for call in hc.calls() if call[0] == "run"] == []
    assert operator.shown() == []
    assert rows("reservations") == []


@MAC
@pytest.mark.spec("Connected interactive investigation")
@pytest.mark.parametrize(
    "offered",
    [("", "acme/app#7", "child-unverified"), ("t3", "acme/app", "--issue takes")],
    ids=["unnamed-terminal", "no-issue-number"],
)
def test_an_investigation_is_attended_only_at_a_named_terminal_for_one_issue(
    guest,
    hc,
    operator,  # noqa: F811
    monkeypatch,
    capsys,
    offered,
):
    terminal, issue, reason = offered
    monkeypatch.setenv("HC_TERMINAL_ID", terminal)
    argv = ["triage-interactive", "--attend", "triage-unattended", "--issue", issue]

    assert cli.main([*argv, "--route", "pi-openai/openai-codex/gpt-6.1-sol@high"]) == 2

    out, err = capsys.readouterr()
    assert reason in err and out == "", err
    assert operator.shown() == []
    assert rows("reservations") == []


@MAC
@pytest.mark.spec("Claude guest setup")
@pytest.mark.spec("Provider parity")
@pytest.mark.parametrize("facts", [CLAUDE, PI], ids=["claude", "pi"])
def test_only_the_operator_prepares_a_guest_and_signs_it_in(
    machine,  # noqa: F811
    pool,
    operator,  # noqa: F811
    tmp_path,
    monkeypatch,
    capsys,
    facts,
):
    publisher = stand_in_publisher(monkeypatch, tmp_path)
    publisher.release(facts["provider"], facts["file"], "9.9.8")
    publisher.release(facts["provider"], facts["file"], "9.9.9")
    module, option = facts["module"], facts["option"]
    prepare = ["triage-interactive", f"--prepare-{option}"]

    assert cli.main([*prepare, "9.9.8"]) == 0
    assert f"Installed {facts['name']} 9.9.8." in capsys.readouterr().out
    assert cli.main(prepare) == 0

    said = capsys.readouterr().out
    assert f"Installed {facts['name']} 9.9.9." in said and f"--sign-in-{option}" in said
    assert cli.main(["status"]) == 0
    assert f"Guest client: {facts['provider']} 9.9.9" in capsys.readouterr().out
    assert machine.volumes() == [module.CLIENT_VOLUME, module.LOGIN_VOLUME]
    before = machine.calls()
    # pytest's own input is no terminal, so no guest is started to sign in.
    assert cli.main(["triage-interactive", f"--sign-in-{option}"]) == 2
    assert "terminal-required" in capsys.readouterr().err
    agent_session(monkeypatch)
    assert cli.main(prepare) == 2
    assert "Agent sessions" in capsys.readouterr().err
    assert machine.calls() == before


@pytest.mark.spec("Claude guest setup")
@pytest.mark.parametrize("facts", [CLAUDE, PI], ids=["claude", "pi"])
def test_a_signed_in_guest_is_told_how_to_check_its_own_route(facts, monkeypatch, capsys):
    monkeypatch.setattr(facts["module"], "sign_in", lambda: None)
    assert cli.main(["triage-interactive", f"--sign-in-{facts['option']}"]) == 0
    route = f"{facts['provider']}/{facts['model']}@high"
    assert f"triage-interactive --check --route {route}." in capsys.readouterr().out
