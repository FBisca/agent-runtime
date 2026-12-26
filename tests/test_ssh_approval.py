"""Terminal approvals over the real socket and PTYs with a controlled ancestry."""

import os
import signal
import socket
import termios
import threading
import time

import pytest
from agent_runtime import agent_runtime as runtime
from agent_runtime import interactive_triage as interactive
from agent_runtime import managed_controls as controls
from agent_runtime import ssh_approval
from test_interactive_triage import (
    ID,
    PHRASE,
    SCOPE,
    Terminal,
    boot,  # noqa: F401
    operator,  # noqa: F401
    provider,  # noqa: F401
)
from test_triage_containment import MAC

pytest_plugins = ["test_managed_admission"]
pytestmark = [pytest.mark.integration, pytest.mark.spec("Operator terminal approval"), MAC]

TEXT = "Issue: acme/app#7\nModel: synthetic"
MONITOR = 2_000_000  # a pid no process has


class Asking:
    """The asking terminal: its question runs on a thread, and `said` is what it printed."""

    def __init__(self, question):
        self.said, self.outcome, self.printed = [], [], threading.Event()
        self.thread = threading.Thread(target=self._run, args=(question,), daemon=True)
        self.thread.start()

    def _run(self, question):
        try:
            self.outcome.append(question(self.announce))
        except controls.ControlError as error:
            self.outcome.append(error)
        finally:
            self.printed.set()

    def announce(self, line):
        self.said.append(line)
        self.printed.set()

    def waiting(self):
        assert self.printed.wait(8) and self.said, self.outcome
        self.printed.clear()
        return self

    def result(self, seconds=8):
        self.thread.join(seconds)
        assert not self.thread.is_alive(), "it is still waiting for an answer"
        return self.outcome[0]


def asking(seconds=300, text=TEXT):
    return Asking(lambda say: ssh_approval.ask("this check", text, say, seconds=seconds)).waiting()


def sockets():
    return list(ssh_approval._sockets().values())


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


class Session:
    """The process table of an operator terminal this test process stands for."""

    def __init__(self, monkeypatch):
        self.table, self.peer = {}, {}
        self.real = ssh_approval._process
        shell = self.real(os.getpid())
        self.table[os.getpid()] = shell._replace(parent=MONITOR, tty="??", args="sshd-session: me")
        self.table[MONITOR] = shell._replace(parent=1, uid=0, tty="??", args="sshd-session: me")
        monkeypatch.setattr(ssh_approval, "_process", self.process)

    def process(self, pid):
        return self.table[pid] if pid in self.table else self.real(pid)._replace(**self.peer)


@pytest.fixture
def session(monkeypatch):
    return Session(monkeypatch)


def approver(code=None, before=lambda: None):
    """`agent-dispatcher approve` as the program of a terminal of its own."""

    def program():
        # A run in the background of a shell hands down an ignored SIGINT; a login shell does not.
        signal.signal(signal.SIGINT, signal.default_int_handler)
        before()
        try:
            return ssh_approval.approve(code)
        except controls.ControlError as error:
            return "refused: %s" % error

    return Terminal(program)


def test_the_operator_reads_the_question_and_y_answers_it_once(session):
    question = asking()
    assert "agent-dispatcher approve" in question.said[0], "said before anything answered"
    phone = approver()
    try:
        phone.until(b"[y/N]")
        assert b"acme/app#7\r\nModel: synthetic" in phone.shown
        phone.type(b"y\n")
        assert question.result() is True
        assert "pproved" in phone.report()
    finally:
        phone.discard()
    assert sockets() == []
    with pytest.raises(controls.ControlError, match="nothing-pending"):
        ssh_approval.approve()


@pytest.mark.parametrize(("keys", "approved"), [(b"y\r", True), (b"\r", False), (b"\x03", False)])
def test_review_handles_return_and_restores_a_terminal_without_newline_translation(
    session, keys, approved
):
    question = asking()

    def review():
        signal.signal(signal.SIGINT, signal.default_int_handler)
        mode = termios.tcgetattr(0)
        mode[0] &= ~termios.ICRNL
        mode[1] &= ~termios.OPOST
        termios.tcsetattr(0, termios.TCSANOW, mode)
        before = termios.tcgetattr(0)
        answer = ssh_approval.approve()
        return answer, termios.tcgetattr(0) == before

    phone = Terminal(review)
    try:
        phone.until(b"[y/N]")
        assert b"acme/app#7\r\nModel: synthetic" in phone.shown
        phone.type(keys)
        answer, restored = phone.report()
        assert restored and ("Approved." if approved else "Not approved") in answer
        assert question.result() is approved
    finally:
        phone.discard()


def answered(typed=b"y\n", code=None, before=lambda: None):
    """What the operator's own terminal says once `typed` answered the prompt."""
    phone = approver(code, before)
    try:
        phone.until(b"[y/N]")
        phone.type(typed)
        return phone.report()
    finally:
        phone.discard()


@pytest.mark.parametrize("typed", [b"n\n", b"\n", b"yep\n", b"\x03", b"\x04"])
def test_any_other_answer_approves_nothing(session, typed):
    question = asking()

    assert "Not approved" in answered(typed)

    assert question.result() is False
    assert sockets() == []


def test_an_unanswered_question_ends_and_says_so_at_both_terminals(session):
    question = asking(seconds=1)
    phone = approver()
    try:
        phone.until(b"[y/N]")
        assert "nobody answered" in str(question.result())
        assert "no longer waiting" in phone.report()
    finally:
        phone.discard()
    assert sockets() == []


def test_the_asking_terminal_can_cancel(session):
    def program():
        signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            return ssh_approval.ask(
                "this check", TEXT, lambda line: os.write(1, line.encode()), seconds=60
            )
        except controls.ControlError as error:
            return str(error)

    child = Terminal(program)
    try:
        child.until(b"cancels it)")
        child.type(b"\x03")
        assert "cancelled here" in child.report()
    finally:
        child.discard()
    assert sockets() == []


def above(**changes):
    def change(session):
        session.table[os.getpid()] = session.table[os.getpid()]._replace(**changes)

    return change


def answering(**changes):
    return lambda session: session.peer.update(changes)


@pytest.mark.parametrize(
    "arrange,reason",
    [
        (answering(uid=0), "does not say what is answering"),
        (answering(foreground=0), "foreground"),
        (answering(tty="??"), "foreground"),
        (above(args="claude"), "under an agent"),
        (lambda session: session.table.update({MONITOR: None}), "ancestors"),
    ],
    ids=["other-user", "background", "no-terminal", "agent", "unreadable-ancestor"],
)
def test_an_unproven_operator_is_shown_nothing(session, arrange, reason):
    question = asking()
    table = dict(session.table)
    arrange(session)
    stranger = approver()
    try:
        assert reason in stranger.report()
        assert b"acme/app" not in stranger.shown
    finally:
        stranger.discard()

    session.table, session.peer = table, {}
    assert "Approved" in answered(), "the question stayed open for the operator"
    assert question.result() is True


@pytest.mark.parametrize("parent", ["herdr-core", "Ghostty", "sshd-session"])
def test_any_regular_foreground_terminal_can_approve(session, parent):
    above(args=parent)(session)
    question = asking()
    assert "Approved" in answered()
    assert question.result() is True


def test_a_session_that_stops_being_the_operators_cannot_complete_an_answer(session):
    question = asking()
    phone = approver()
    try:
        phone.until(b"[y/N]")
        session.peer.update(foreground=0)
        phone.type(b"y\n")
        assert "not taken" in phone.report()
    finally:
        phone.discard()

    session.peer.clear()
    answered(b"n\n")
    assert question.result() is False


def test_input_that_is_not_the_terminals_approves_nothing(session, monkeypatch):
    monkeypatch.setenv("AGENT_DISPATCHER_APPROVE", "y")

    def piped():
        read, write = os.pipe()
        os.write(write, b"y\n" * 9)
        os.dup2(read, 0)

    def replays():
        """A peer that answers without having been asked this question."""
        with ssh_approval._pending(None) as connection:
            ssh_approval._receive(connection)
            ssh_approval._send(connection, {"asked": "0" * 64, "approve": True})
            return ssh_approval._receive(connection).decode()

    question = asking()
    peer = Terminal(replays)
    try:
        assert peer.report() == ""
    finally:
        peer.discard()

    assert "Not approved" in answered(b"n\n", before=piped)
    assert question.result() is False


@pytest.mark.parametrize(
    "line",
    [
        b'{"text": "Issue: acme/app#7',
        b'{"text": "Issue: \\u001b]52;c;aGk=\\u0007"}\n',
        b'{"text": ""}\n',
        b'{"refused": "\\u001b[2Jno"}\n',
        b'["text"]\n',
    ],
    ids=["partial", "escape", "empty", "escape-in-refusal", "not-a-question"],
)
def test_a_malformed_question_never_reaches_the_answering_terminal(line):
    with ssh_approval._listening() as (listener, _):
        phone = approver()
        try:
            connection, _ = listener.accept()
            with connection:
                connection.sendall(line)
            outcome = phone.report()
        finally:
            phone.discard()
    assert outcome.startswith("refused: ") and outcome.isprintable(), outcome
    assert phone.shown == b""


def test_a_connected_peer_that_keeps_sending_cannot_outlast_the_question(session):
    def trickles():
        with ssh_approval._pending(None) as connection:
            for _ in range(60):
                connection.sendall(b" ")
                time.sleep(0.1)

    question = asking(seconds=1)
    peer = Terminal(trickles)
    try:
        assert "nobody answered" in str(question.result(seconds=3))
    finally:
        peer.discard()


def test_the_instruction_names_this_installations_own_command_too(session, monkeypatch, tmp_path):
    folder = tmp_path / "one install"
    folder.mkdir()
    (folder / "agent-dispatcher").touch()
    monkeypatch.setattr("sys.executable", str(folder / "python"))
    question = asking(seconds=1)
    assert "\n  agent-dispatcher approve\n" in question.said[0]
    assert f"\n  '{folder}/agent-dispatcher' approve\n" in question.said[0]
    question.result()


def test_of_several_questions_only_the_named_one_is_answered(session):
    first, second = asking(text="Issue: one"), asking(text="Issue: two")
    codes = [one.said[0].split("(request ")[1][:6] for one in (first, second)]
    left = ssh_approval._socket("0123ab")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as killed:
        killed.bind(str(left))
    os.utime(left, (1, 1))

    with pytest.raises(controls.ControlError, match="Several") as several:
        ssh_approval.approve()
    assert all(code in str(several.value) for code in codes) and "0123ab" not in str(several.value)

    assert "Approved" in answered(code=codes[1])
    assert second.result() is True and first.thread.is_alive()
    third = asking()
    assert not left.exists(), "a killed asker's socket is cleared by the next question"
    for code in (codes[0], third.said[0].split("(request ")[1][:6]):
        answered(b"n\n", code=code)
    assert first.result() is False and third.result() is False


@pytest.mark.usefixtures("pool", "boot")
def test_a_check_is_approved_and_verified_over_ssh_without_a_dialog(
    session,
    operator,  # noqa: F811
    provider,  # noqa: F811
):
    asked = Asking(
        lambda say: interactive.review_check("claude-code", SCOPE.model, SCOPE.effort, ssh=say)
    )
    asked.waiting()
    phone = approver()
    try:
        phone.until(b"[y/N]")
        assert b"Only synthetic inputs" in phone.shown and b"Click" not in phone.shown
        phone.type(b"y\n")
        phone.report()
    finally:
        phone.discard()
    grant = asked.result()
    assert isinstance(grant, interactive.Grant) and grant.synthetic
    assert operator.shown() == []


@pytest.mark.usefixtures("pool")
@pytest.mark.parametrize("typed", [b"y\n", b"n\n"])
def test_a_private_scope_is_shown_whole_and_approved_with_y_alone(
    session,
    operator,  # noqa: F811
    typed,
):
    asked = Asking(lambda say: interactive.review(lambda: SCOPE, ssh=say)).waiting()
    phone = approver()
    try:
        phone.until(b"[y/N]")
        for part in (
            ID,
            SCOPE.model,
            "owner@example.invalid",
            "acme/app#7",
            "acme/lib@" + "2" * 40,
        ):
            assert part.encode() in phone.shown, part
        assert PHRASE.encode() not in phone.shown
        phone.type(typed)
        phone.report()
    finally:
        phone.discard()

    outcome = asked.result()
    if typed == b"y\n":
        assert outcome.approved()["assignment_id"] == ID and not outcome.synthetic
    else:
        assert "consent-unverified" in str(outcome)
    assert operator.shown() == []


@pytest.mark.spec("Operator override")
@pytest.mark.usefixtures("pool", "boot")
@pytest.mark.parametrize(
    "stranger", [above(args="claude"), answering(tty="??"), answering(foreground=0)]
)
def test_only_the_operators_own_terminal_runs_past_a_limit(session, provider, stranger):  # noqa: F811
    controls.operator_request("pause")
    asked = Asking(
        lambda say: interactive.review_check("claude-code", SCOPE.model, SCOPE.effort, ssh=say)
    ).waiting()
    table = dict(session.table)
    stranger(session)  # an agent, a script without a terminal, redirected or background input
    refused = approver()
    try:
        assert "refused" in refused.report()
        assert b"LIMITS" not in refused.shown
    finally:
        refused.discard()
    assert not asked.outcome, "someone else's answer was taken"

    session.table, session.peer = table, {}
    phone = approver()
    try:
        phone.until(b"[y/N]")
        assert b"operator-paused" in phone.shown and b"run it anyway" in phone.shown
        phone.type(b"y\n")
        phone.report()
    finally:
        phone.discard()
    with interactive.supervise(asked.result(), stop=lambda: None, dial=provider.dial) as held:
        held.starting("triage-guest")
        held.require("local")
        held.dial("api.anthropic.com:443").close()
        held.ended()


def test_an_agent_cannot_ask(session, operator, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "claude"))
    said = []
    with pytest.raises(interactive.Refused, match="only you can approve"):
        interactive.review(lambda: SCOPE, ssh=said.append)
    assert said == [] and sockets() == []


START = {"assignment": ID, "issue": "acme/app#7", "provider": "claude-code"}


def offered(start=START, about=None):
    return Asking(
        lambda say: ssh_approval.ask("this run", TEXT, say, seconds=60, start=start, about=about)
    ).waiting()


def chosen(start=START, act=None):
    """What answering for `start` says, from a program in the foreground of its own terminal."""

    def program():
        code = next(iter(ssh_approval._sockets()))
        try:
            return act(code) if act else ssh_approval.answer(code, start)
        except controls.ControlError as error:
            return "refused: %s" % error

    screen = Terminal(program)
    try:
        return screen.report(), screen.shown
    finally:
        screen.discard()


def test_the_run_the_operator_chose_is_approved_without_being_asked(session):
    question = offered()
    assert chosen() == (True, b""), "nothing is drawn over the screen it was chosen on"
    assert question.result() is True


@pytest.mark.parametrize(
    "offer",
    [
        None,
        {**START, "assignment": "triage-" + "f" * 32},
        {**START, "issue": "acme/app#8"},
        {**START, "provider": "pi-openai"},
    ],
    ids=["review-only", "other-assignment", "other-issue", "other-agent"],
)
def test_a_choice_answers_no_other_question_and_leaves_it_to_its_review(session, offer):
    question = offered(offer)
    assert chosen()[0] is False
    assert question.thread.is_alive(), "the question still waits for its Review"
    answered(b"n\n")
    assert question.result() is False


PAST = {**START, "limits": {"spending": "sample-stale", "capacity": "issue-slot-held"}}


@pytest.mark.spec("Operator override")
def test_a_question_can_be_read_first_and_then_answered_for_the_limits_it_named(session):
    question = offered(PAST, {"gaps": ["too-long"]})
    read = {"text": TEXT, "start": PAST, "about": {"gaps": ["too-long"]}}
    assert chosen(act=ssh_approval.question)[0] == read
    assert question.thread.is_alive(), "reading it answers nothing"

    assert chosen(START)[0] is False, "the choice of an agent passes no limit"
    fewer = {**START, "limits": {"spending": "sample-stale"}}
    assert chosen(fewer)[0] is False, "nor does the approval of other limits"
    assert question.thread.is_alive()

    assert chosen(PAST) == (True, b"")
    assert question.result() is True


@pytest.mark.spec("Operator override")
def test_a_question_that_was_read_can_be_refused(session):
    question = offered(PAST)
    assert chosen(act=lambda code: ssh_approval.answer(code, START, yes=False))[0] is False
    assert question.thread.is_alive(), "a refusal is for the very question too"
    assert chosen(act=lambda code: ssh_approval.answer(code, PAST, yes=False))[0] is True
    assert question.result() is False


@pytest.mark.spec("Operator override")
@pytest.mark.parametrize("act", [ssh_approval.question, None], ids=["read", "answer"])
@pytest.mark.parametrize(
    "arrange", [above(args="claude"), answering(foreground=0)], ids=["agent", "background"]
)
def test_only_the_operator_reads_or_passes_a_limit(session, arrange, act):
    question = offered(PAST)
    table = dict(session.table)
    arrange(session)
    assert "refused: " in str(chosen(PAST, act)[0])
    session.table, session.peer = table, {}
    assert question.thread.is_alive()
    answered(b"n\n")
    assert question.result() is False


def test_a_question_that_could_redraw_the_screen_is_not_read(session):
    question = asking(text="Issue: acme/app#7\x1b[2J")
    assert "could redraw" in str(chosen(act=ssh_approval.question)[0])
    assert question.thread.is_alive()


@pytest.mark.parametrize(
    "arrange", [above(args="claude"), answering(foreground=0)], ids=["agent", "background"]
)
def test_a_choice_from_anyone_but_the_operator_approves_nothing(session, arrange):
    question = offered()
    table = dict(session.table)
    arrange(session)
    assert "refused: " in str(chosen()[0])
    session.table, session.peer = table, {}
    answered(b"n\n")
    assert question.result() is False
