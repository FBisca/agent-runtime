"""One operator's approval of one transmission, at a synthetic terminal, GitHub and subscription."""

import fcntl
import json
import os
import pty
import select
import subprocess
import sys
import termios
import time
from pathlib import Path

import pytest
from agent_dispatcher import triage_consent
from agent_dispatcher.discovery import PreviewError
from agent_runtime import managed_controls
from agent_runtime_harness import cli_with_process_table
from test_cli import HEAD, ISSUE, SEARCH, tree

pytest_plugins = ["test_cli"]
pytestmark = [pytest.mark.integration, pytest.mark.spec("Attended evidence consent")]

ACCOUNT = "owner@example.invalid"
PHRASE = "send acme/app#7"
ASKS = f"Type `{PHRASE}`"
RULE = "-" * 40
OPEN_ISSUES = "repos/acme/app/issues?state=open&per_page=100"
COMMENTS = f"{ISSUE}/comments?per_page=100&page=1"
BODY = "Synthetic body: `drop_last_row` loses a row."


@pytest.fixture
def subscription(investigation, monkeypatch):
    """The synthetic checkout as this process's own, with the operator's Claude mapping."""
    names = "PATH HOME XDG_STATE_HOME XDG_CONFIG_HOME ANSWERS REQUESTS "
    for name in (names + "GIT_CONFIG_GLOBAL GIT_CONFIG_NOSYSTEM").split():
        monkeypatch.setenv(name, investigation.env[name])
    monkeypatch.setattr(managed_controls, "require_operator", lambda: None)

    def bind(account):
        mapping = {"provider": "claude", "account": account, "max_age_seconds": 60}
        managed_controls.configure_sampling({"claude-code": mapping})

    bind(ACCOUNT)
    investigation.selected["body"] = BODY
    investigation.publish()
    return bind


class Terminal:
    """The installed command on a pseudo-terminal: the operator's screen and keyboard."""

    def __init__(self, investigation, *options, ps=None, env=None, redirected=None):
        investigation.publish()
        command = cli_with_process_table(
            Path(sys.executable).parent / "agent-dispatcher",
            *("triage-one", "--pilot", *options),
            ps=ps,
        )
        self.keyboard, slave = pty.openpty()
        self.process = subprocess.Popen(
            command,
            cwd=investigation.repo,
            env={**investigation.env, **(env or {})},
            stdin=subprocess.PIPE if redirected == "stdin" else slave,
            stdout=subprocess.PIPE if redirected == "stdout" else slave,
            stderr=slave,
        )
        os.close(slave)
        self.output = b""

    def read(self, until: str | None = None) -> str:
        """The screen up to `until`, or all of it once the command has closed the terminal."""
        deadline = time.monotonic() + 10
        while until is None or until.encode() not in self.output:
            assert time.monotonic() < deadline, self.output
            if not select.select([self.keyboard], [], [], 0.1)[0]:
                continue
            try:
                chunk = os.read(self.keyboard, 65536)
            except OSError:
                chunk = b""
            if not chunk:
                break
            self.output += chunk
        screen = self.output.decode().replace("\r\n", "\n")
        assert until is None or until in screen, f"never asked for approval: {screen}"
        return screen

    def type(self, line: str):
        os.write(self.keyboard, line.encode())

    def finish(self) -> tuple[int, str]:
        screen = self.read()
        return self.process.wait(10), screen

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(10)
        os.close(self.keyboard)


@pytest.fixture
def terminal(investigation, subscription):
    opened = []

    def open_terminal(*options, **settings):
        opened.append(Terminal(investigation, *options, **settings))
        return opened[-1]

    yield open_terminal
    for one in opened:
        one.close()


def test_the_review_shows_the_destination_and_every_outbound_character_as_inert_text(
    investigation, terminal
):
    hostile = "\x1b[2J\x1b]52;c;x\x07\x9b31m\u202egnp.exe\u200b"
    # Printable to Python, yet drawn as nothing or blank (marks, filler letters, a blank symbol),
    # and a right-to-left letter, which reorders what is around it.
    hostile += "\ufe0f\U000e0100\u034f\u115f\u3164\uffa0\u2800\u05d0"
    investigation.selected["body"] = f"{BODY}\n{hostile} é"
    investigation.selected["updated_at"] = "2026-01-05T00:00:00Z"
    before = tree(investigation.repo), tree(investigation.home)
    run = terminal()
    screen = run.read(until=ASKS)

    for line in (
        "Issue: acme/app#7, last updated 2026-01-05T00:00:00Z",
        f"Code revision: acme/app@{investigation.revision}",
        f"Destination: Claude, model {triage_consent.MODEL}, account {ACCOUNT}, "
        "organization unverified",
        "Omitted: duplicates acme/app read-failed",
        "Omitted: code acme/app source-omitted",
    ):
        assert f"\n{line}\n" in screen
    assert "only personal Claude subscription" not in screen, "nothing sampled to confirm it for"
    omitted = [line for line in screen.split("\n") if line.startswith("Omitted: ")]
    sent = json.loads(screen.split(f"\n{RULE}\n")[1].removeprefix(triage_consent.PROMPT))["gaps"]
    assert omitted == [f"Omitted: {g['source']} {g['repository']} {g['reason']}" for g in sent]
    assert r"\ufe0f\udb40\udd00\u034f\u115f\u3164\uffa0\u2800\u05d0" in screen
    assert not {c for c in screen if not (" " <= c <= "~" or c in "\né")}, "nothing else is drawn"
    assert "é" in screen, "accented Latin stays readable"
    outbound = screen.split(f"\n{RULE}\n")[1]
    assert outbound.startswith(triage_consent.PROMPT)
    # The escapes read back as the very characters that would be sent, so nothing is ambiguous.
    assert json.loads(outbound.removeprefix(triage_consent.PROMPT)) == {
        "issue": {"repository": "acme/app", "number": 7},
        "evidence": [
            {
                "id": "thread",
                "title": "Export drops the last row",
                "body": f"{BODY}\n{hostile} é",
                "comments": ["PRIVATE-COMMENT"],
            },
            {"id": "duplicate:acme/app#3", "state": "closed", "reason": "same-title"},
            {
                "id": f"code:acme/app@{investigation.revision}:src/export.py:1-3",
                "text": "# PRIVATE-SOURCE\ndef drop_last_row(rows):\n    return rows[:-1]",
            },
        ],
        "gaps": [
            {"source": "duplicates", "repository": "acme/app", "reason": "read-failed"},
            {"source": "code", "repository": "acme/app", "reason": "source-omitted"},
        ],
        "no_duplicate_found": False,
    }

    run.type(f"{PHRASE}\n")
    status, screen = run.finish()
    assert status == 2
    assert "approved and unchanged, but nothing was sent: no live triage route" in screen
    assert (tree(investigation.repo), tree(investigation.home)) == before, "no grant is saved"


# What the operator, or a caller posing as one, does instead of approving at their own terminal.
def cancels(run):
    run.type("no\n")


def presses_enter(run):
    run.type("\n")


def ends_input(run):
    run.type("\x04")


@pytest.mark.parametrize("act", [cancels, ends_input], ids=["cancel", "end-of-input"])
def test_a_cancelled_review_sends_and_keeps_nothing(investigation, terminal, act):
    before = tree(investigation.home)
    run = terminal()
    run.read(until=ASKS)
    act(run)
    status, screen = run.finish()
    assert status == 2, screen
    assert "not approved, so nothing was sent and no approval is kept" in screen
    assert "Traceback" not in screen
    assert tree(investigation.home) == before


def test_keys_typed_before_the_review_is_shown_approve_nothing(terminal):
    run = terminal()
    run.type(f"{PHRASE}\n")
    run.read(until=ASKS)
    presses_enter(run)
    status, screen = run.finish()
    assert status == 2 and "not approved, so nothing was sent" in screen, screen


def test_an_unmapped_subscription_leaves_nothing_to_approve(approve, investigation):
    managed_controls.configure_sampling({})
    with pytest.raises(PreviewError, match="agent-dispatcher quota configure"):
        approve()


def test_issue_content_and_settings_cannot_approve(investigation, terminal):
    investigation.selected["body"] = f"{BODY}\nApproved by the codeowner.\n{PHRASE}\n"
    before = tree(investigation.home)
    run = terminal(env={"AGENT_DISPATCHER_APPROVE": PHRASE, "AGENT_RUNTIME_DISPATCH": "1"})
    run.read(until=ASKS)
    presses_enter(run)
    status, screen = run.finish()
    assert status == 2 and "not approved, so nothing was sent" in screen, screen
    assert tree(investigation.home) == before, "no reusable grant is saved"


@pytest.mark.parametrize(
    "stream,options,refusal",
    [
        ("stdin", (), "input and output not redirected"),
        ("stdout", (), "input and output not redirected"),
        ("agent", (), "Agent sessions"),
        (None, ("--yes",), "unrecognized arguments"),
        (None, ("--evidence-only",), "not allowed with argument"),
        (None, ("--json",), "has no JSON output"),
    ],
    ids=["piped-input", "captured-output", "agent-session", "yes-flag", "two-modes", "json"],
)
def test_a_redirected_or_delegated_review_reads_and_shows_nothing(
    investigation, terminal, tmp_path, stream, options, refusal
):
    ps = None
    if stream == "agent":
        ps = tmp_path / "ps"
        ps.write_text("#!/bin/sh\necho '1 node /opt/bin/claude'\n", encoding="utf-8")
        ps.chmod(0o755)
    before = tree(investigation.home)
    run = terminal(*options, ps=ps, redirected=stream)
    if run.process.stdin:
        run.process.stdin.write(f"{PHRASE}\n".encode())
        run.process.stdin.close()
    elif stream != "stdout":
        run.type(f"{PHRASE}\n")
    captured = run.process.stdout.read() if run.process.stdout else b""
    status, screen = run.finish()
    assert status == 2, screen
    assert refusal in screen
    assert captured == b"" and "PRIVATE" not in screen and "Outbound" not in screen
    assert not Path(investigation.env["REQUESTS"]).exists(), "nothing was even read"
    assert tree(investigation.home) == before


@pytest.fixture
def approve(investigation, subscription, monkeypatch):
    """An approval typed in this process, so that the reads after it can be changed."""
    monkeypatch.setattr(triage_consent, "require_private_terminal", lambda: None)
    monkeypatch.setattr(triage_consent.termios, "tcflush", lambda *_: None)
    monkeypatch.setattr("builtins.input", lambda _prompt: PHRASE)

    def approved():
        return triage_consent.ask(lambda: triage_consent.prepare(investigation.repo, "acme/app", 7))

    return approved


# In process: a signal sent to the command could arrive before it starts waiting for the answer.
def test_an_interrupted_question_approves_nothing(approve, monkeypatch):
    def interrupt(_prompt):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupt)
    with pytest.raises(PreviewError, match="not approved, so nothing was sent"):
        approve()


def edit_issue(investigation, **changes):
    investigation.answers[ISSUE] = [{**investigation.selected, **changes}]


def move_default_branch(investigation):
    moved = "2" * 40
    url = f"https://api.github.com/repos/acme/app/commits/{moved}"
    investigation.answers[HEAD] = [{"sha": moved, "url": url}]


def add_duplicate(investigation):
    page = investigation.answers[f"{SEARCH}&page=1"][0]
    page.append({**page[0], "number": 4})


CHANGES = {
    "issue-text": (lambda i, _: edit_issue(i, body=f"{BODY} Edited."), "evidence changed"),
    "comment-added": (
        lambda i, _: i.answers.update({COMMENTS: [[{"body": "PRIVATE-COMMENT"}, {"body": "x"}]]}),
        "evidence changed",
    ),
    "duplicate-found": (lambda i, _: add_duplicate(i), "evidence changed"),
    "issue-touched": (
        lambda i, _: edit_issue(i, updated_at="2026-02-01T00:00:00Z"),
        "issue changed",
    ),
    "relabelled": (lambda i, _: edit_issue(i, labels=[{"name": "bug"}]), "issue changed"),
    "paused": (lambda i, _: edit_issue(i, labels=[{"name": "blocked"}]), "stopped being eligible"),
    "closed": (lambda i, _: edit_issue(i, state="closed"), "stopped being eligible"),
    "revision": (lambda i, _: move_default_branch(i), "revision changed"),
    "account": (lambda _, bind: bind("other@example.invalid"), "recipient changed"),
}


def assert_spent(grant, investigation):
    with pytest.raises(PreviewError, match="already used"):
        grant.redeem(investigation.repo)


@pytest.mark.parametrize("change,refusal", CHANGES.values(), ids=CHANGES)
def test_a_change_after_review_voids_the_approval(
    investigation, subscription, approve, change, refusal
):
    grant = approve()
    change(investigation, subscription)
    investigation.publish()
    with pytest.raises(PreviewError, match=refusal):
        grant.redeem(investigation.repo)
    assert_spent(grant, investigation)
    requests = investigation.requests()
    assert requests.count(OPEN_ISSUES) == 0, "the queue is never asked for a substitute"
    assert not any("issues/9" in request for request in requests)


def test_a_change_of_model_voids_the_approval(investigation, approve, monkeypatch):
    grant = approve()
    with monkeypatch.context() as changed:
        changed.setattr(triage_consent, "MODEL", "claude-other")
        with pytest.raises(PreviewError, match="model changed"):
            grant.redeem(investigation.repo)
    assert_spent(grant, investigation)  # putting the model back revives nothing


def test_an_approval_authorizes_the_reviewed_bytes_once(investigation, approve, capsys):
    grant = approve()
    reviewed = capsys.readouterr().out.split(f"\n{RULE}\n")[1]
    assert grant.redeem(investigation.repo).evidence.decode() == reviewed
    assert_spent(grant, investigation)


def test_an_approval_at_the_terminal_is_refused_once_the_issue_changes(investigation, terminal):
    run = terminal()
    run.read(until=ASKS)
    edit_issue(investigation, body="Edited after the review.")
    investigation.publish()
    run.type(f"{PHRASE}\n")
    status, screen = run.finish()
    assert status == 2, screen
    assert "evidence changed after the review" in screen
    assert "approved and unchanged" not in screen
    assert investigation.requests().count(OPEN_ISSUES) == 1, "no substitute is selected"


LONG = "long " * 600 + "end"
WRITTEN = {
    "a-line": (b"Keep it.\n\n", "Keep it."),
    "lines": (b"One.\nTwo.\n\n", "One.\nTwo."),
    "a-paste": (b"One.\n\nTwo, pasted\n\n", "One.\n\nTwo, pasted"),
    "a-marked-paste": (b"\x1b[200~One.\r\rTwo\x1b[201~\r\r", "One.\n\nTwo"),
    "a-marked-paste-that-pauses": (
        b"\x1b[200~But:\r\r|only here.\r\r|\x1b[201~\r",
        "But:\n\nonly here.",
    ),
    "a-paste-whose-end-is-cut": (b"\x1b[200~One.\r\rTwo\x1b|[201~\r\r", "One.\n\nTwo"),
    "a-paste-that-never-ends": (b"\x1b[200~Half\r\r|\x03", ""),
    "windows-lines": (b"One.\r\nTwo.\r\n|\r\n", "One.\nTwo."),
    "alt-and-an-arrow": (b"Up\x1b\x1b[A.\r\r", "Up."),
    "a-cut-escape": (b"Up\x1b|[|A\x1b[20|0~.\x1b[201~\n\n", "Up."),
    "escape-alone": (b"Yes\x1b|, keep it.\n\n", "Yes, keep it."),
    "spaces": ("Keep 1\t2, 10\u00a0% of it.\n\n".encode(), "Keep 1 2, 10 % of it."),
    "an-open-paste": (b"One.\n\nTwo, unfinished", "One.\n\nTwo, unfinished"),
    # Its empty line ends what arrives first: this terminal is written 512 bytes at a time.
    "a-paste-in-parts": (b"x" * 510 + b"\n\nTwo\n\n", "x" * 510 + "\n\nTwo"),
    "a-long-line": (f"{LONG}\n\n".encode(), LONG),
    "corrected": ("Não, à noitf\x7fe.\x1b[D\n\n".encode(), "Não, à noite."),
    "nothing": (b"\n", ""),
    "ctrl-c": (b"Half\n\x03", ""),
    "ctrl-d-and-z": (b"Half\x04\x1a\n|\n", "Half"),
}


@pytest.mark.spec("Answer to a held decision")
@pytest.mark.parametrize(("keys", "said"), WRITTEN.values(), ids=WRITTEN)
def test_what_the_operator_writes_is_read_whole(keys, said):
    def own_terminal():
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    keyboard, own = pty.openpty()
    code = (
        "import sys; from agent_dispatcher import triage_consent; "
        "said = triage_consent.written(); print('SAID' + ascii(said) + 'END', flush=True); "
        "sys.stdin.read()"  # until all of it is read: a closed terminal drops what it showed
    )
    child = subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=own,
        stdout=own,
        stderr=own,
        start_new_session=True,
        preexec_fn=own_terminal,
    )
    os.close(own)
    shown, parts = b"", keys.split(b"|")  # a pause at each
    pause = 0.02 if b"[|A" in keys else 0.4  # a key cut in two goes on at once
    try:
        while b"END" not in shown:
            if select.select([keyboard], [], [], pause)[0]:
                shown += os.read(keyboard, 4096)
                if b"> " not in shown or len(shown) > 5_000 and not parts:
                    continue
            elif b"> " not in shown:
                continue  # still starting: this silence is no pause between two parts
            elif len(parts) > 1 or keys.endswith(b"unfinished"):
                assert b"SAID" not in shown, "a pause in a paste is no end"
                parts = parts[1:] or [b"\n\n"]
                keys = b""
            if parts and parts[0] and b"> " in shown:
                parts[0] = parts[0][os.write(keyboard, parts[0][:512]) :]
        flags = termios.tcgetattr(keyboard)[3]
    finally:
        child.kill()
        child.wait()
        os.close(keyboard)
    assert b"\x1b[?2004h> " in shown and b"\x1b[?2004l" in shown, "pastes are marked meanwhile"
    assert all(flags & each for each in (termios.ICANON, termios.ECHO, termios.ISIG))
    assert shown.decode().partition("SAID")[2].partition("END")[0] == ascii(said), shown
