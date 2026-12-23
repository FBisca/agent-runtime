"""One approval of one interactive assignment, at a stand-in for the Mac's approval dialog."""

import io
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest
from agent_runtime import agent_runtime as runtime
from agent_runtime import interactive_triage as interactive
from agent_runtime import managed_build

pytestmark = [pytest.mark.integration, pytest.mark.spec("Assignment scope consent")]

ID = "triage-synthetic"
PHRASE = "approve acme/app#7"
APP, LIB = "1" * 40, "2" * 40
SCOPE = interactive.Scope(
    assignment_id=ID,
    repository="acme/app",
    number=7,
    issue={"state": "open", "labels": [], "updated_at": "2026-01-05T00:00:00Z"},
    provider="claude-code",
    model="claude-sonnet-5-6",
    effort="high",
    recipient={"account": "owner@example.invalid", "organization": None},
    revisions=(("acme/app", APP), ("acme/lib", LIB)),
)


class Operator:
    """The dialog program: it draws nothing, records what it was given and answers as told."""

    def __init__(self, folder):
        self.path = folder / "osascript"
        self.seen = folder / "dialogs.jsonl"
        self.answers(PHRASE)

    def answers(self, line: str, status: int = 0):
        self.path.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            f"with open({str(self.seen)!r}, 'a') as log:\n"
            "    log.write(json.dumps([sys.argv[-1], sorted(os.environ)]) + '\\n')\n"
            f"print({line!r})\n"
            f"sys.exit({status})\n",
            encoding="utf-8",
        )
        self.path.chmod(0o755)

    def dialogs(self) -> list[list]:
        if not self.seen.exists():
            return []
        return [json.loads(line) for line in self.seen.read_text().splitlines()]

    def shown(self) -> list[str]:
        return [text for text, _ in self.dialogs()]


@pytest.fixture
def operator(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "/bin/sh"))
    dialog = Operator(tmp_path)
    monkeypatch.setattr(interactive, "OSASCRIPT", str(dialog.path))
    return dialog


def test_only_the_approved_assignment_reads_inside_its_scope_until_it_ends(operator):
    grant = interactive.review(lambda: SCOPE)
    with pytest.raises(interactive.Refused, match="assignment-not-started"):
        grant.authorize(ID)
    grant.claim(ID)
    for read in ((), ("Acme/App", APP), ("acme/lib", LIB), ("acme/lib",)):
        grant.authorize(ID, *read)
    for assignment, *read in (
        ("triage-other",),
        (ID, "acme/other"),
        (ID, "acme/app", LIB),
        (ID, None, APP),
    ):
        with pytest.raises(interactive.Refused):
            grant.authorize(assignment, *read)
    grant.authorize(ID, "acme/app", APP)  # asking outside the scope costs the approval nothing
    grant.end()
    with pytest.raises(interactive.Refused, match="ended"):
        grant.authorize(ID)
    assert len(operator.shown()) == 1, "no read asked the operator again"


@pytest.mark.parametrize(
    "bypass", ["cancelled", "another-phrase", "no-dialog", "agent-session", "typed-at-terminal"]
)
def test_nothing_but_the_operators_dialog_approves(operator, monkeypatch, bypass):
    # What another HC client or a caller can reach: the shared terminal and the environment.
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{PHRASE}\n" * 3))
    monkeypatch.setenv("AGENT_DISPATCHER_APPROVE", PHRASE)
    if bypass == "cancelled":
        operator.answers(PHRASE, status=1)
    elif bypass == "another-phrase":
        operator.answers("approve acme/app#8")
    elif bypass == "no-dialog":
        operator.path.unlink()
    elif bypass == "agent-session":
        monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "claude"))
    else:
        operator.answers("")
    with pytest.raises(interactive.Refused):
        interactive.review(lambda: SCOPE)
    assert bool(operator.shown()) == (bypass not in ("no-dialog", "agent-session"))
    for _, environment in operator.dialogs():
        assert not {"PATH", "HOME", "AGENT_DISPATCHER_APPROVE"} & set(environment)


@pytest.mark.parametrize(
    "change",
    [
        {"issue": {**SCOPE.issue, "state": "closed"}},
        {"revisions": (("acme/app", APP),)},
        {"effort": "max"},
        {"recipient": {**SCOPE.recipient, "account": "other@example.invalid"}},
        "build",
        "unreadable",
    ],
    ids=["issue", "scope", "effort", "recipient", "build", "unreadable"],
)
@pytest.mark.parametrize("running", [False, True], ids=["before-launch", "while-running"])
def test_any_change_after_approval_voids_the_grant_for_good(operator, monkeypatch, change, running):
    changed = []

    def current():
        if not changed:
            return SCOPE
        if change == "unreadable":
            raise OSError("synthetic source unreadable")
        return SCOPE if change == "build" else replace(SCOPE, **change)

    grant = interactive.review(current)
    if running:
        grant.claim(ID)
        grant.authorize(ID)
    built = managed_build.unchanged
    changed.append(True)
    if change == "build":
        monkeypatch.setattr(managed_build, "unchanged", lambda: "another build")
    with pytest.raises(interactive.Refused):
        grant.authorize(ID) if running else grant.claim(ID)
    changed.clear()
    monkeypatch.setattr(managed_build, "unchanged", built)
    with pytest.raises(interactive.Refused, match="void"):
        grant.authorize(ID) if running else grant.claim(ID)


def test_one_approval_cannot_be_claimed_twice_during_the_scope_reread(operator):
    entered, finish = Event(), Event()

    def current():
        if not entered.is_set():
            entered.set()
            assert finish.wait(10), "the first claim was not released"
        return SCOPE

    # Only the first claim pauses, not the initial approval or a competing caller.
    entered.set()
    grant = interactive.review(current)
    entered.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(grant.claim, ID)
        try:
            assert entered.wait(10), "the first claim never reached the scope check"
            with pytest.raises(interactive.Refused, match="approval-spent"):
                grant.claim(ID)
            with pytest.raises(interactive.Refused, match="assignment-not-started"):
                grant.authorize(ID)
        finally:
            finish.set()
        first.result()
    grant.authorize(ID)


def test_one_approval_starts_its_own_assignment_once(operator):
    grant = interactive.review(lambda: SCOPE)
    with pytest.raises(interactive.Refused):
        grant.claim("triage-replacement")
    grant.claim(ID)
    for again in (ID, "triage-replacement"):
        with pytest.raises(interactive.Refused):
            grant.claim(again)
