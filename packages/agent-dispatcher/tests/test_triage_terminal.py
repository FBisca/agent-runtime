"""The terminal of an interactive assignment: the child opened for it and the status the host
reports there. `hc` is faked and the terminal is a pseudo-terminal of the test's own."""

import json
import os
import re
import select
import sys
import termios
import time

import pytest
from agent_dispatcher import controls, triage_terminal

pytestmark = pytest.mark.integration

CHILD = pytest.mark.spec("Herdr triage visibility")
INPUT = pytest.mark.spec("Untrusted conversation input")
JOB = {
    "assignment_id": "triage-a",
    "repository": "acme/Kalios_App.web",
    "number": 7,
    "route": "claude-code",
    "phase": "preparing",
}
PROGRAM = ["/usr/bin/true", "attend"]

# Answers as hc does: `run` opens t9 under the given name, which `get t9` then shows.
FAKE_HC = """#!%s
import json, os, sys
root = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(root, "calls"), "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
with open(os.path.join(root, "answers.json")) as file:
    answers = json.load(file)
if sys.argv[1] == "run":
    if answers.get("refused"):
        sys.exit('{"error": {"kind": "name_taken"}}')
    with open(os.path.join(root, "name"), "w") as file:
        file.write(sys.argv[sys.argv.index("--name") + 1])
    print(json.dumps({"address": "t9"}))
elif sys.argv[2] == "t3":
    print(json.dumps({"address": "t3", "parent": None, "name": "dispatcher", "state": "live"}))
else:
    with open(os.path.join(root, "name")) as file:
        child = {"address": "t9", "parent": "t3", "name": file.read(), "state": "live"}
    print(json.dumps({**child, **answers.get("child", {})}))
"""


class Hc:
    def __init__(self, root):
        self.root = root
        program = root / "hc"
        program.write_text(FAKE_HC % sys.executable)
        program.chmod(0o755)
        self.answers()

    def answers(self, **answers):
        (self.root / "answers.json").write_text(json.dumps(answers))

    def calls(self):
        log = self.root / "calls"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@pytest.fixture
def hc(tmp_path, monkeypatch):
    """This process as the dispatcher's own terminal, t3."""
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HC_TERMINAL_ID", "t3")
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    return Hc(tmp_path)


def refusal(action, *args, **kwargs):
    try:
        return "launched: %r" % (action(*args, **kwargs),)
    except controls.ControlError as error:
        return str(error)


@CHILD
def test_a_launched_assignment_is_this_terminals_child_named_by_task_issue_and_agent(hc):
    launched = triage_terminal.launch(JOB, PROGRAM)

    name = launched["child"]
    assert launched == {**JOB, "address": "t9", "child": name}
    assert re.fullmatch(r"triage-kalios_app-we-7-claude-[0-9a-f]{2}", name), name
    opened = next(call for call in hc.calls() if call[0] == "run")
    assert opened[-len(PROGRAM) :] == PROGRAM
    options = dict(zip(opened, opened[1:]))
    assert (options["--parent"], options["--name"]) == ("t3", name)
    assert "--bg" in opened and "--no-notify" in opened
    # Another assignment of the same issue is another child.
    other = triage_terminal.child_name({**JOB, "assignment_id": "triage-b"})
    assert other != name
    long = {**JOB, "repository": "acme/" + "x" * 90, "number": 123456, "route": "pi-openai"}
    assert re.fullmatch(r"triage-x+-123456-pi-[0-9a-f]{2}", triage_terminal.child_name(long))
    assert len(triage_terminal.child_name(long)) == 32
    # The one it was opened with stays its own, however a later Dispatcher names them.
    assert triage_terminal.child_name({**JOB, "child": "claude-web-7-0a1b2c"}) == (
        "claude-web-7-0a1b2c"
    )


@CHILD
@pytest.mark.parametrize(
    ("run", "name"),
    [("triage", "triage"), ("check", "check"), ("planning", "plan"), ("building", "build")],
)
def test_a_terminals_name_begins_with_its_task(run, name):
    named = triage_terminal.named(f"{run}-0123456789ab", "acme/app-android", 826, "claude")
    assert re.fullmatch(f"{name}-app-android-826-claude-[0-9a-f]{{2}}", named)


@CHILD
@pytest.mark.parametrize(
    "shown",
    [
        pytest.param({"parent": "t1"}, id="another-terminals"),
        pytest.param({"parent": None}, id="nobodys"),
        pytest.param({"name": "someone-else"}, id="another-name"),
        pytest.param({"address": "t8"}, id="another-address"),
    ],
)
def test_a_child_that_hc_does_not_show_as_this_one_is_not_an_address_to_open(hc, shown):
    hc.answers(child=shown)

    said = refusal(triage_terminal.launch, JOB, PROGRAM)

    assert "hc ls" in said and "t9" in said, said
    # What is not shown to be ours is left alone.
    assert not [call for call in hc.calls() if call[0] in ("kill", "rm")]


@CHILD
def test_a_terminal_hc_refuses_to_open_launches_nothing(hc):
    hc.answers(refused=True)

    assert "name_taken" in refusal(triage_terminal.launch, JOB, PROGRAM)


@CHILD
def test_outside_an_hc_terminal_nothing_is_opened(hc, monkeypatch):
    monkeypatch.delenv("HC_TERMINAL_ID")

    said = refusal(triage_terminal.launch, JOB, PROGRAM)

    assert "hc run" in said, said
    assert hc.calls() == []


@pytest.mark.spec("Operate one investigation in Herdr")
@pytest.mark.parametrize("typed", [b"\x1d", b"\x1b[93;5u", b"\x1b[93:125;69:1u", b"\x1b[27;5;93~"])
def test_return_key_reaches_only_the_inner_hc_attachment(hc, terminal, typed):
    import threading

    screen, own = terminal
    before = termios.tcgetattr(own)
    (hc.root / "hc").write_text(
        f"#!{sys.executable}\nimport os,tty\n"
        "tty.setraw(0,tty.TCSANOW)\n"
        f"with open({str(hc.root / 'input')!r},'wb') as out:\n"
        "    out.write(os.read(0,128))\n"
    )
    os.write(screen, b"\n\x1b")  # typed at the screen before it, and no key for the agent
    keys = threading.Timer(0.3, os.write, (screen, b"hello" + typed))
    keys.start()
    try:
        triage_terminal.attach("t9", keyboard=own)
    finally:
        keys.join()
    assert (hc.root / "input").read_bytes() == b"hello\x1c"
    after = termios.tcgetattr(own)
    after[3] &= ~getattr(termios, "PENDIN", 0)
    assert after == before


@pytest.mark.spec("Operate one investigation in Herdr")
def test_a_conversation_that_cannot_be_opened_says_why(hc, terminal):
    (hc.root / "hc").write_text(
        "#!/bin/sh\necho 'warned first' >&2\necho 't9 is gone' >&2\necho 'hint: see hc ls' >&2\nexit 1\n"
    )

    with pytest.raises(ValueError, match="t9 is gone") as refused:
        triage_terminal.attach("t9", keyboard=terminal[1])

    assert "warned first" not in str(refused.value)


@pytest.mark.spec("Every step in the agent's own session")
def test_the_session_follows_the_size_of_the_window_it_is_shown_in(hc, terminal):
    import threading

    screen, own = terminal
    (hc.root / "hc").write_text(
        f"#!{sys.executable}\nimport os,signal,time\n"
        "def now(*_):\n"
        f"    open({str(hc.root / 'size')!r},'w').write(str(tuple(os.get_terminal_size(0))))\n"
        "    os._exit(0)\n"
        "signal.signal(signal.SIGWINCH, now)\n"
        f"open({str(hc.root / 'ready')!r},'w').close()\n"
        "time.sleep(10)\n"
    )

    def turned():
        while not (hc.root / "ready").exists():
            time.sleep(0.01)
        termios.tcsetwinsize(screen, (20, 91))

    window = threading.Thread(target=turned)
    window.start()
    triage_terminal.attach("t9", keyboard=own)
    window.join()
    assert (hc.root / "size").read_text() == "(91, 20)"


def read_all(descriptor):
    shown = b""
    while select.select([descriptor], [], [], 0.2)[0]:
        shown += os.read(descriptor, 4096)
    return shown


WORKING = b"\x1b]7501;state=working:app=agent-dispatcher\x1b\\"
IDLE = b"\x1b]7501;state=idle:app=agent-dispatcher\x1b\\"


@pytest.fixture
def terminal():
    screen, own = os.openpty()
    yield screen, own
    os.close(screen)
    os.close(own)


@INPUT
@pytest.mark.parametrize("failure", [None, ValueError], ids=["ends", "fails"])
def test_the_host_reports_the_status_around_a_conversation_at_a_raw_terminal(terminal, failure):
    screen, own = terminal
    before, during = termios.tcgetattr(own), []

    def converse(joined):
        assert joined == (own, own)
        during.append(termios.tcgetattr(own)[3] & (termios.ICANON | termios.ECHO))
        os.write(own, b"guest")
        if failure:
            raise failure("gone")
        return "result"

    try:
        said = triage_terminal.attend(converse, terminal=(own, own))
    except ValueError:
        said = "raised"

    assert said == ("raised" if failure else "result")
    # Nothing typed is echoed or edited by this terminal: it goes to the filter as it was typed.
    assert during == [0]
    after = termios.tcgetattr(own)
    # macOS marks input to be read again (PENDIN) once lines are edited anew; nothing else differs.
    after[3] &= ~getattr(termios, "PENDIN", 0)
    assert after == before
    assert read_all(screen) == WORKING + b"guest" + IDLE


@pytest.mark.spec("Dispatcher TUI")
def test_what_is_written_beside_a_conversation_does_not_reach_its_terminal(terminal):
    """As macOS does in the copy of this process that starts a helper, before its output is caught."""
    screen, own = terminal
    kept = os.dup(2)
    os.dup2(own, 2)
    try:
        triage_terminal.attend(lambda _: os.write(2, b"MallocStackLogging"), terminal=(own, own))
        os.write(2, b"the reason it ended")
    finally:
        os.dup2(kept, 2)
        os.close(kept)
    assert read_all(screen) == WORKING + IDLE + b"the reason it ended"


@pytest.mark.spec("Interactive assignment settlement")
@pytest.mark.parametrize("failure", [None, ValueError], ids=["ends", "fails"])
def test_a_terminal_closed_under_a_conversation_leaves_its_outcome(failure):
    screen, own = os.openpty()

    def converse(joined):
        os.close(screen)
        if failure:
            raise failure("the conversation's own")
        return "result"

    try:
        said = triage_terminal.attend(converse, terminal=(own, own))
    except (ValueError, OSError, termios.error) as error:
        said = repr(error)
    finally:
        os.close(own)

    assert said == ('ValueError("the conversation\'s own")' if failure else "result")
