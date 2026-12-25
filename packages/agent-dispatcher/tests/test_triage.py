"""A local proposal through a restricted test worker, on synthetic evidence and a synthetic pool."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import agent_dispatcher
import agent_runtime
import pytest
from agent_dispatcher import (
    cli,
    controls,
    discovery,
    triage,
    triage_consent,
    triage_evidence,
    triage_sources,
)
from agent_dispatcher.discovery import PreviewError
from agent_runtime import managed_controls, managed_triage, pilot_guest, triage_containment
from test_attended_exception import NOON
from test_cli import tree
from test_managed_triage import (
    GUEST_REPORT,
    IDENTITY,
    LOGIN,
    READY,
    SESSION,
    prove,
    publish,
    rebooted,
    reopen_day,
    states,
    upgrade,
    vm,
)
from test_triage_containment import MAC, alive

pytest_plugins = [
    "test_managed_triage",
    "test_attended_exception",
    "test_cli",
    "test_triage_containment",
]
pytestmark = [pytest.mark.integration, pytest.mark.spec("Isolated proposal rehearsal")]

REVISION = "2" * 40
CODE_ID = f"code:acme/app@{REVISION}:src/export.py:1-2"
GOOD = {
    "outcome": "proposal",
    "labels": ["bug"],
    "next_step": "Reproduce the export with two rows.",
    "citations": ["thread", CODE_ID],
    "missing_checks": ["No test run."],
}

# The substitute for a worker: it records all it was handed, then answers what the test chose.
WORKER = """
import json, os, sys
log, reply, status = sys.argv[1:]
received = sys.stdin.buffer.read()
handles = 0
for descriptor in range(3, 256):
    try:
        os.fstat(descriptor)
    except OSError:
        continue
    handles += 1
# Names only: were isolation to break, the values would be the operator's own credentials.
seen = {"stdin": received.decode(), "names": sorted(os.environ), "cwd": os.getcwd(),
        "files": os.listdir("."), "home": os.path.expanduser("~"), "handles": handles,
        "own": {name: os.environ.get(name) for name in ("HOME", "TMPDIR", "PATH")}}
with open(log, "a") as out:
    out.write(json.dumps(seen) + "\\n")
with open(reply, "rb") as answer:
    sys.stdout.buffer.write(answer.read())
sys.exit(int(status))
"""


class Worker:
    def __init__(self, root):
        self.log, self.reply = root / "seen", root / "reply"

    def argv(self, reply=GOOD, status=0):
        self.reply.write_bytes(reply if isinstance(reply, bytes) else json.dumps(reply).encode())
        files = [str(self.log), str(self.reply), str(status)]
        return [sys.executable, "-I", "-S", "-c", WORKER, *files]

    def launches(self):
        return (
            [json.loads(line) for line in self.log.read_text().splitlines()]
            if self.log.exists()
            else []
        )


@pytest.fixture
def worker(tmp_path):
    return Worker(tmp_path)


def synthetic_packet(gaps=(triage_evidence.Gap("duplicates", "acme/other", "bound-reached"),)):
    evidence = triage_evidence.Evidence(
        triage_evidence.Thread("Export drops the last row", "Synthetic body.", ("A comment.",)),
        (triage_evidence.Candidate("acme/other", 3, "closed", "similar-title"),),
        gaps,
        triage_evidence.Stamp("open", (), None),
    )
    excerpt = triage_sources.Excerpt("acme/app", REVISION, "src/export.py", 1, 2, "def export():")
    return triage_evidence.packet("acme/app", 7, evidence, triage_sources.Code((excerpt,), ()))


def propose(argv, built=None):
    return triage.propose(built or synthetic_packet(), account="local", argv=argv, timeout=10)


def test_one_bounded_input_reaches_a_worker_that_inherits_nothing(
    rehearsal, worker, tmp_path, monkeypatch
):
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    (checkout / "secret.txt").write_text("synthetic")
    monkeypatch.chdir(checkout)
    for name in ("GH_TOKEN", "ANTHROPIC_API_KEY", "SSH_AUTH_SOCK", "HC_TERMINAL_ID"):
        monkeypatch.setenv(name, "SYNTHETIC-INHERITED")
    propose(worker.argv())
    assert len(worker.launches()) == 1, "one input reaches one worker"
    seen = worker.launches()[0]
    assert json.loads(seen["stdin"]) == {
        "issue": {"repository": "acme/app", "number": 7},
        "evidence": [
            {
                "id": "thread",
                "title": "Export drops the last row",
                "body": "Synthetic body.",
                "comments": ["A comment."],
            },
            {"id": "duplicate:acme/other#3", "state": "closed", "reason": "similar-title"},
            {"id": CODE_ID, "text": "def export():"},
        ],
        "gaps": [{"source": "duplicates", "repository": "acme/other", "reason": "bound-reached"}],
        "no_duplicate_found": False,
    }
    # The interpreter and macOS may add their own locale variables.
    inherited = set(seen["names"]) - {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}
    assert inherited == {"HOME", "TMPDIR", "PATH"}, "no credential, terminal or agent variable"
    assert seen["own"]["PATH"] == "", "no command, HC or MCP program resolves by name"
    assert seen["home"] == seen["own"]["TMPDIR"] == seen["own"]["HOME"]
    assert seen["files"] == [], "an empty directory, not the checkout"
    assert not seen["cwd"].startswith(str(checkout.resolve()))
    assert seen["handles"] == 1, "only the lifetime pipe besides its input and output"
    assert list(states().values()) == ["stopped"]


def runtime_that_shares_the_rehearsal_authority(monkeypatch):
    monkeypatch.delattr(managed_triage, "require_rehearsal")


def over_the_bound(monkeypatch):
    monkeypatch.setattr(triage, "INPUT_BYTES", 100)


def older_runtime(monkeypatch):
    monkeypatch.delattr(managed_triage, "WORKER_VERSION")


def nothing_to_cite(monkeypatch):
    """A withheld thread, with no possible duplicate and no related code."""
    withheld = triage_evidence.Gap("thread", "acme/app", "sensitive-content")
    return triage_evidence.Packet("acme/app", 7, None, (), False, (), (withheld,))


# Collecting again would build the same packet, so the way out is a person.
BY_HAND = r".*triage acme/app#7 by hand"


@pytest.mark.parametrize(
    "arrange,refusal",
    [
        (over_the_bound, r"\(oversized-input\)" + BY_HAND),
        (nothing_to_cite, r"\(no-citable-evidence\)" + BY_HAND),
        (older_runtime, "upgrade agent-runtime"),
        (runtime_that_shares_the_rehearsal_authority, "upgrade agent-runtime"),
        (None, "pool-disabled"),
    ],
    ids=[
        "input-over-its-bound",
        "nothing-to-cite",
        "runtime-that-hands-down-its-environment",
        "runtime-that-shares-the-rehearsal-authority",
        "not-admitted",
    ],
)
def test_an_investigation_that_cannot_be_admitted_reaches_no_worker(
    daily, worker, monkeypatch, arrange, refusal
):
    built = None
    if arrange:
        monkeypatch.setattr(managed_triage.controls, "triage_available", lambda: True)
        built = arrange(monkeypatch)
    with pytest.raises((triage.Refused, controls.ControlError), match=refusal):
        propose(worker.argv(), built)
    assert worker.launches() == []
    assert states() == {}


@pytest.fixture
def github(tmp_path, monkeypatch):
    """A `gh` that records every call, so that a write, or any request, would show."""
    calls = tmp_path / "gh-calls"
    program = tmp_path / "bin" / "gh"
    program.parent.mkdir()
    program.write_text(f'#!/bin/sh\necho "$@" >> {calls}\n')
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{program.parent}{os.pathsep}{os.environ['PATH']}")
    return calls


@pytest.mark.parametrize(
    "gaps,missing",
    [
        ((triage_evidence.Gap("duplicates", "acme/other", "bound-reached"),), ["No test run."]),
        ((), []),
    ],
    ids=["incomplete-evidence", "complete-evidence"],
)
def test_a_cited_reply_becomes_a_local_proposal_and_nothing_more(
    rehearsal, worker, github, gaps, missing
):
    reply = {**GOOD, "missing_checks": missing}
    assert propose(worker.argv(reply), synthetic_packet(gaps)) == {
        "outcome": "proposal",
        "issue": {"repository": "acme/app", "number": 7},
        "labels": ["bug"],
        "next_step": "Reproduce the export with two rows.",
        "evidence": ["thread", CODE_ID],
        "missing_checks": missing,
        "gaps": [
            {"source": g.source, "repository": g.repository, "reason": g.reason} for g in gaps
        ],
        "complete": not gaps,
    }
    assert not github.exists(), "a proposal is not published"


# Every refused reply carries this, so that an echo of raw output would show.
RAW = "PRIVATE-RAW"
MARKED = {**GOOD, "next_step": RAW}


def reply(**changes):
    return {**MARKED, **changes}


def without(field):
    return {key: value for key, value in MARKED.items() if key != field}


REFUSALS = {
    "not-json": (f"{RAW} not json".encode(), "malformed"),
    "not-utf-8": (RAW.encode() + b"\xff", "malformed"),
    "nested-beyond-parsing": (b"[" * 30_000, "malformed"),
    "not-an-object": ([RAW], "malformed"),
    "field-missing": (without("citations"), "malformed"),
    "field-added": (reply(complete=True), "malformed"),
    "citation-is-not-text": (reply(citations=[{"id": RAW}]), "malformed"),
    "terminal-escape": (reply(next_step=RAW + "\x1b[2J"), "malformed"),
    "label-repeated": (reply(labels=[RAW, RAW]), "malformed"),
    "next-step-over-its-length": (reply(next_step=RAW + "x" * 2_000), "malformed"),
    # Valid but for its size.
    "oversized": (json.dumps(MARKED).encode() + b" " * 40_000, "oversized"),
    "unknown-evidence": (reply(citations=["thread", f"code:{RAW}"]), "unknown-evidence"),
    "cites-nothing": (reply(citations=[]), "uncited"),
    "claims-completion": (reply(outcome="completed"), "unsupported-completion"),
    "claims-nothing-is-missing": (reply(missing_checks=[]), "unsupported-completion"),
}


def assert_refused_once_without_echo(argv, reason, worker, github):
    with pytest.raises(triage.Refused, match=rf"\({reason}\)") as refused:
        propose(argv)
    assert RAW not in "".join(traceback.format_exception(refused.value))
    assert len(worker.launches()) == 1, "no other worker is tried"
    assert list(states().values()) == ["stopped"]
    assert not github.exists()


@pytest.mark.parametrize("answer,reason", REFUSALS.values(), ids=REFUSALS)
def test_an_unacceptable_reply_is_refused_without_echoing_it(
    rehearsal, worker, github, answer, reason
):
    assert_refused_once_without_echo(worker.argv(answer), reason, worker, github)


def test_a_worker_that_fails_yields_no_proposal(rehearsal, worker, github):
    assert_refused_once_without_echo(worker.argv(MARKED, status=1), "worker-failed", worker, github)


OPEN_ISSUES = "repos/acme/app/issues?state=open&per_page=100"


@pytest.fixture
def sources(investigation, monkeypatch):
    """The synthetic checkout and GitHub as this process's own, beside the synthetic pool."""
    investigation.selected["body"] = "Synthetic body: `drop_last_row` loses a row."
    investigation.publish()
    for name in ("PATH", "HOME", "XDG_CONFIG_HOME", "ANSWERS", "REQUESTS"):
        monkeypatch.setenv(name, investigation.env[name])
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"):
        monkeypatch.setenv(name, investigation.env[name])
    return investigation


@pytest.fixture
def started(monkeypatch):
    """Every program the rehearsal starts, in order."""
    programs = []

    class Recorded(subprocess.Popen):
        def __init__(self, args, *rest, **options):
            programs.append(Path(args[0]).name)
            super().__init__(args, *rest, **options)

    monkeypatch.setattr(subprocess, "Popen", Recorded)
    return programs


def reservations():
    """Each attempt's reservation and its state."""
    with closing(sqlite3.connect(managed_controls.state_path())) as db:
        return dict(db.execute("SELECT id,state FROM reservations").fetchall())


def rows():
    """All the pool store holds, so that a queue or a schedule kept anywhere in it would show."""
    with closing(sqlite3.connect(managed_controls.state_path())) as db:
        names = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        return {name: db.execute(f"SELECT * FROM {name}").fetchall() for (name,) in names}


def rehearse(sources, argv):
    return triage.rehearse(sources.repo, account="local", argv=argv, timeout=10)


@pytest.mark.spec("Inactive live triage boundary")
@pytest.mark.spec("Legacy triage separation")
def test_a_rehearsal_from_selection_to_shutdown_leaves_only_one_local_proposal(
    rehearsal, pool, sources, started, worker, monkeypatch
):
    monkeypatch.setattr(discovery, "subprocess", subprocess)  # it counts the programs that start
    code = f"code:acme/app@{sources.revision}:src/export.py:1-3"
    files = tree(sources.repo), tree(sources.home), set(tree(pool))
    before = rows()
    proposal = rehearse(sources, worker.argv({**GOOD, "citations": ["thread", code]}))
    assert proposal == {
        "outcome": "proposal",
        "issue": {"repository": "acme/app", "number": 7},
        "labels": ["bug"],
        "next_step": "Reproduce the export with two rows.",
        "evidence": ["thread", code],
        "missing_checks": ["No test run."],
        "gaps": [
            {"source": "duplicates", "repository": "acme/app", "reason": "read-failed"},
            {"source": "code", "repository": "acme/app", "reason": "source-omitted"},
        ],
        "complete": False,
    }
    assert all(request.startswith("repos/") for request in sources.requests()), "reads only"
    # No launchctl, crontab or at, no second worker, and nothing runs once the worker ended.
    interpreter = Path(sys.executable).name
    assert set(started) == {"git", "gh", interpreter}
    assert started.count(interpreter) == 1 and started[-1] == interpreter
    assert (tree(sources.repo), tree(sources.home), set(tree(pool))) == files, "nothing kept"
    assert not Path(worker.launches()[0]["home"]).exists()
    after = rows()
    assert list(states().values()) == ["stopped"], "the one attempt is settled"
    assert {**after, "reservations": []} == before, "no backlog, schedule or changed permission"


@pytest.mark.spec("Legacy triage separation")
def test_a_failed_rehearsal_is_not_retried(rehearsal, sources, worker):
    with pytest.raises(triage.Refused, match="worker-failed"):
        rehearse(sources, worker.argv(status=1))
    assert len(worker.launches()) == 1
    assert sources.requests().count(OPEN_ISSUES) == 1, "one selection, no replacement"
    assert list(states().values()) == ["stopped"]


@pytest.mark.spec("Legacy triage separation")
def test_a_rehearsal_with_nothing_eligible_starts_no_worker(rehearsal, sources, worker):
    sources.answers[OPEN_ISSUES] = [[[]]]
    sources.publish()
    assert rehearse(sources, worker.argv()) is None
    assert worker.launches() == []
    assert states() == {}


EXCHANGE = pytest.mark.spec("Bounded pilot exchange")
HANDOFF = pytest.mark.spec("Attended Claude runner handoff")
# The availability rule itself, captured before a fixture opens the route by patching it.
AVAILABLE = managed_controls.triage_available
RULE = "-" * 40


@pytest.fixture
def keyboard(monkeypatch):
    """A synthetic terminal whose operator types the phrase each prompt asks for.

    `asked` holds those phrases in order and `prompts` the whole questions; `says` what the
    operator types instead of one.
    """
    keys = SimpleNamespace(asked=[], prompts=[], says={})

    def typed(prompt):
        phrase = prompt.split("`")[1]
        keys.asked.append(phrase)
        keys.prompts.append(prompt)
        return keys.says.get(phrase, phrase)

    monkeypatch.setattr(triage_consent, "require_private_terminal", lambda: None)
    monkeypatch.setattr(triage_consent.termios, "tcflush", lambda *_: None)
    monkeypatch.setattr(os, "isatty", lambda _: True)
    monkeypatch.setattr("builtins.input", typed)
    return keys


@pytest.fixture
def approve(sources, keyboard, capsys):
    """Approve the one eligible issue at a synthetic terminal: the grant and the bytes reviewed."""

    def approved():
        grant = triage_consent.ask(
            lambda: triage_consent.prepare(sources.repo, "acme/app", 7),
            approval=triage.approve_private,
        )
        return grant, capsys.readouterr().out.split(f"\n{RULE}\n")[1].encode()

    return approved


def exchange(grant, sources):
    return triage.exchange(grant, sources.repo, timeout=10)


@pytest.fixture
def pilot_proven(authority):
    """A verified readiness check of the very command a pilot runs, on identified readings."""
    prove()


# A synthetic pool that admits, a runner signed in to its account and a boot with a name.
ADMITTED = pytest.mark.usefixtures("authority", "signed_in", "boot")


# The installed build's guest: prepared volumes, and a client that reports for itself.
GUEST = pytest.mark.usefixtures("authority", "boot", "guest")


def reports(**changes):
    """What the client in the stand-in guest says of its login and its session."""
    return json.dumps({**GUEST_REPORT, **changes})


@pytest.fixture
def guest(machine, monkeypatch):
    """A stand-in installation with its guest prepared. Nothing about the live route is patched.

    What a test configures accumulates, so the guest keeps reporting unless a test says otherwise.
    """
    volumes = {
        name: {pilot_guest.LABEL: "1"}
        for name in (pilot_guest.CLIENT_VOLUME, pilot_guest.LOGIN_VOLUME)
    }
    (machine.root / "volumes.json").write_text(json.dumps(volumes))
    plain, kept = machine.configure, {"report": reports()}

    def configure(**changes):
        kept.update(changes)
        plain(**kept)

    configure()
    monkeypatch.setattr(machine, "configure", configure)
    monkeypatch.setattr(pilot_guest, "ready", READY, raising=False)
    return machine


@EXCHANGE
@HANDOFF
@GUEST
@MAC
def test_the_test_receiver_observes_the_reviewed_packet_exactly_once(
    pilot_proven, approve, sources, machine
):
    machine.configure(reply=json.dumps({**GOOD, "citations": ["thread"]}))
    grant, reviewed = approve()

    exchange(grant, sources)

    assert machine.received() == reviewed
    # The guest is asked for this command and no other: no tool, server, setting or saved session.
    assert machine.guest_command()[5:] == [
        "claude",
        "--print",
        "--safe-mode",
        "--tools",
        "",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--model",
        "claude-sonnet-5-6",
    ]
    with pytest.raises(PreviewError, match="already used"):
        exchange(grant, sources)
    assert [machine.calls().count(step) for step in ("create", "start")] == [1, 1]
    assert "delete" in machine.calls(), "the guest and what it logged are removed"
    assert list(states().values()) == ["stopped"]


PILOT_MARKED = {**MARKED, "citations": ["thread"]}
PILOT_REFUSALS = {
    "uncited": ({**PILOT_MARKED, "citations": []}, 0, "uncited"),
    "cites-unreviewed-evidence": (
        {**PILOT_MARKED, "citations": ["thread", CODE_ID]},
        0,
        "unknown-evidence",
    ),
    "malformed": (f"{RAW} not json".encode(), 0, "malformed"),
    "too-large": (json.dumps(PILOT_MARKED).encode() + b" " * 40_000, 0, "oversized"),
    "claims-completion": (
        {**PILOT_MARKED, "outcome": "completed"},
        0,
        "unsupported-completion",
    ),
    "claims-nothing-is-missing": (
        {**PILOT_MARKED, "missing_checks": []},
        0,
        "unsupported-completion",
    ),
    "worker-failed": (PILOT_MARKED, 1, "worker-failed"),
}


@pytest.mark.usefixtures("pilot_proven")
@EXCHANGE
@ADMITTED
@pytest.mark.parametrize("answer,status,reason", PILOT_REFUSALS.values(), ids=PILOT_REFUSALS)
def test_an_unacceptable_pilot_reply_is_refused_without_echo_or_replacement(
    approve, sources, monkeypatch, capsys, answer, status, reason
):
    raw = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
    asked = []
    stand_in = vm("returns-ended", asked, reply=raw, status=status)
    monkeypatch.setattr(pilot_guest, "_launch", stand_in)
    grant, _ = approve()

    with pytest.raises(
        triage.Refused, match=rf"\({reason}\).*triage acme/app#7 by hand"
    ) as refused:
        exchange(grant, sources)

    assert RAW not in "".join(traceback.format_exception(refused.value))
    assert RAW not in "".join(capsys.readouterr())
    assert len(asked) == 1, "no replacement is started"
    assert list(states().values()) == ["stopped"]


@EXCHANGE
@ADMITTED
def test_a_transport_that_fails_is_not_retried(pilot_proven, approve, sources, monkeypatch):
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("fails-started", asked))
    grant, reviewed = approve()

    with pytest.raises(controls.ControlError, match="agent-dispatcher reconcile"):
        exchange(grant, sources)

    assert asked == [reviewed]
    assert list(states().values()) == ["reserved"], "uncertain capacity stays held"
    (hold,) = controls.request("status")["unresolved_operations"]
    with pytest.raises(controls.ControlError, match="stays held"):
        controls.reconcile(hold["reservation_id"])
    rebooted(monkeypatch)  # proof that the guest is gone
    assert controls.reconcile(hold["reservation_id"])["released"] is True
    assert controls.reconcile(hold["reservation_id"])["released"] is False, "released once"


def no_live_route(monkeypatch):
    monkeypatch.setattr(managed_controls, "triage_available", lambda: False)


def runtime_that_takes_the_digest_on_trust(monkeypatch):
    monkeypatch.delattr(managed_triage, "evidence_digest")


def runtime_that_binds_no_organization(monkeypatch):
    monkeypatch.delattr(managed_triage, "require_route")


def runtime_with_no_pilot_gate(monkeypatch):
    monkeypatch.delattr(managed_triage, "require_pilot")


def runtime_that_keeps_older_proof(monkeypatch):
    monkeypatch.delattr(managed_triage, "begin_check")


def empty_evidence(monkeypatch):
    empty = {"issue": {"repository": "acme/app", "number": 7}, "evidence": [], "gaps": []}
    monkeypatch.setattr(triage_evidence, "model_input", lambda _built: empty)


@EXCHANGE
@ADMITTED
@pytest.mark.parametrize(
    "arrange,refusal",
    [
        (no_live_route, "pool-disabled"),
        (runtime_that_takes_the_digest_on_trust, "upgrade agent-runtime"),
        (runtime_that_binds_no_organization, "upgrade agent-runtime"),
        (runtime_with_no_pilot_gate, "upgrade agent-runtime"),
        (runtime_that_keeps_older_proof, "upgrade agent-runtime"),
        (empty_evidence, r"\(no-citable-evidence\)" + BY_HAND),
    ],
    ids=[
        "installed-build",
        "older-runtime",
        "no-organization-binding",
        "no-pilot-gate",
        "no-supersession",
        "empty-evidence",
    ],
)
def test_an_approval_that_cannot_be_admitted_sends_nothing(
    approve, sources, monkeypatch, arrange, refusal
):
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))
    # What changes the evidence has to be in the review; the rest changes after the approval.
    reviewed = arrange is empty_evidence
    if reviewed:
        arrange(monkeypatch)
    grant, _ = approve()
    if not reviewed:
        arrange(monkeypatch)

    with pytest.raises((triage.Refused, controls.ControlError), match=refusal):
        exchange(grant, sources)

    assert asked == []
    assert states() == {}


@EXCHANGE
@ADMITTED
def test_a_cited_reply_to_the_approved_evidence_is_shown_as_a_local_proposal(
    pool, pilot_proven, approve, sources, monkeypatch
):
    code = f"code:acme/app@{sources.revision}:src/export.py:1-3"
    # Printable to Python, and right-to-left: shown as an escape so it cannot reorder the line.
    answer = {**GOOD, "labels": ["bug", "\u05d0"], "citations": ["thread", code]}
    stand_in = vm("returns-ended", reply=json.dumps(answer).encode())
    monkeypatch.setattr(pilot_guest, "_launch", stand_in)
    grant, _ = approve()
    files = tree(sources.repo), tree(sources.home), set(tree(pool))
    before = rows()

    proposal = exchange(grant, sources)

    assert proposal == {
        "outcome": "proposal",
        "issue": {"repository": "acme/app", "number": 7},
        "labels": ["bug", "\u05d0"],
        "next_step": "Reproduce the export with two rows.",
        "evidence": ["thread", code],
        "missing_checks": ["No test run."],
        "gaps": [
            {"source": "duplicates", "repository": "acme/app", "reason": "read-failed"},
            {"source": "code", "repository": "acme/app", "reason": "source-omitted"},
        ],
        "complete": False,
    }
    assert triage.render(proposal).splitlines() == [
        "Proposal only. Nothing was published.",
        "Issue: acme/app#7",
        "Labels: bug, \\u05d0",
        "Next step: Reproduce the export with two rows.",
        "Cites: thread",
        f"Cites: {code}",
        "Missing check: No test run.",
        "Coverage: incomplete",
        "Gap: duplicates acme/app read-failed",
        "Gap: code acme/app source-omitted",
    ]
    assert all(request.startswith("repos/") for request in sources.requests()), "reads only"
    assert (tree(sources.repo), tree(sources.home), set(tree(pool))) == files, "nothing kept"
    stored = managed_controls.state_path().read_bytes()
    for raw in (b"Synthetic body", b"PRIVATE-", b"Reproduce the export"):
        assert raw not in stored, "neither the packet nor the reply is stored"
    kept = {"reservations": [], "containment": [], "pilot": [], "attested": []}
    assert {**rows(), **kept} == {**before, **kept}
    assert list(states().values()) == ["stopped"]


READINESS = pytest.mark.spec("Pilot readiness check")
# All a readiness check may ever send besides the instructions, written out here in full.
EXAMPLE = {
    "issue": {"repository": "synthetic-example/readiness-check", "number": 1},
    "evidence": [
        {
            "id": "thread",
            "title": "Synthetic example: an export drops its last row",
            "body": "This is a fixed example that checks the pilot. It describes no real "
            "repository or issue.",
            "comments": [],
        }
    ],
    "gaps": [],
    "no_duplicate_found": True,
}


@READINESS
@HANDOFF
@pytest.mark.usefixtures("daily", "boot", "guest")
@MAC
def test_a_readiness_check_sends_only_the_fixed_example_and_unlocks_nothing(
    pool, sources, keyboard, started, machine, monkeypatch, capsys
):
    monkeypatch.chdir(sources.repo)
    reply = {**GOOD, "citations": ["thread"], "missing_checks": []}
    machine.configure(reply=json.dumps(reply))
    keyboard.says["verified"] = "no"  # the operator does not vouch for what was shown
    before = rows()

    status = cli.main(["triage-one", "--check-pilot"])

    out, err = capsys.readouterr()
    assert status == 0, err
    assert f"\n{RULE}\n" in out, "the example is shown before it is sent"
    reviewed = out.split(f"\n{RULE}\n")[1]
    assert machine.received() == reviewed.encode(), "the guest receives what was shown, no more"
    # Once, in one prepared guest, with its one connection, as the fixed command.
    assert [machine.calls().count(step) for step in ("create", "start", "exec")] == [1, 1, 1]
    command = [*triage.PILOT_COMMAND, triage_consent.MODEL]
    assert machine.guest_command()[-len(command) :] == command
    assert reviewed == triage_consent.PROMPT + json.dumps(EXAMPLE, indent=2)
    assert f"account local, organization {IDENTITY}\n" in out
    assert "Next step: Reproduce the export with two rows." in out
    assert not Path(sources.env["REQUESTS"]).exists(), "nothing of GitHub is read"
    assert not {"git", "gh"} & set(started), "nothing of the checkout is read"
    kept = {"reservations": [], "containment": [], "pilot": [], "attested": []}
    assert {**rows(), **kept} == {**before, **kept}, "no grant or permission is stored"
    assert "Nothing was recorded" in out
    assert list(states().values()) == ["stopped"]
    # The interactive command is no second way to the same receiver.
    assert cli.main(["triage-interactive"]) == 2
    capsys.readouterr()
    assert machine.calls().count("create") == 1
    assert machine.received() == reviewed.encode()
    keyboard.asked.clear()
    assert cli.main(["triage-one", "--pilot"]) == 2
    assert "readiness-unverified" in capsys.readouterr().err
    assert keyboard.asked == [], "no approval is asked for what cannot be sent"
    assert machine.calls().count("create") == 1, "the private route stays closed"


@pytest.mark.spec("Attended discontinuity exception")
@pytest.mark.usefixtures("attended_day")
def test_the_readiness_command_warns_and_takes_the_exceptions_own_phrase(
    keyboard, monkeypatch, capsys
):
    asked = []
    monkeypatch.setattr(triage_containment, "boot_session", lambda: "boot")
    monkeypatch.setattr(managed_triage, "effective_login", lambda _: dict(LOGIN))
    reply = json.dumps({**GOOD, "citations": ["thread"], "missing_checks": []}).encode()
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked, reply=reply))

    status = cli.main(["triage-one", "--check-pilot"])

    out, err = capsys.readouterr()
    assert status == 0, err
    assert asked == [out.split(f"\n{RULE}\n")[1].encode()] == [managed_triage.READINESS_PAYLOAD]
    assert "can exceed the 15 point daily allowance" in out
    assert keyboard.asked == ["exceed the daily allowance on 2026-12-23", "verified"]
    assert CONFIRMS in keyboard.prompts[0]
    assert "Readiness recorded" in out

    keyboard.asked.clear()
    assert cli.main(["triage-one", "--check-pilot"]) == 2
    assert "exception-spent" in capsys.readouterr().err
    assert keyboard.asked == [] and len(asked) == 1
    assert NOON == time.time(), "the whole exchange happened on the exception's day"


PILOT = pytest.mark.spec("Inactive live triage boundary")
SINGLE = pytest.mark.spec("Single-subscription pilot matching")
CONFIRMS = "confirming it is your only personal Claude subscription"


def readings_name_no_organization():
    """What the collector gives today: no organization name and no id."""
    reopen_day(None, None, unique=None)


@HANDOFF
@PILOT
@SINGLE
@GUEST
@MAC
@pytest.mark.parametrize(
    "arrange,organization",
    [(lambda: None, IDENTITY), (readings_name_no_organization, "unverified")],
    ids=["organization-identified", "organization-missing"],
)
def test_the_private_command_makes_one_attempt_only_after_a_verified_check(
    sources, keyboard, machine, monkeypatch, capsys, arrange, organization
):
    arrange()
    monkeypatch.chdir(sources.repo)
    machine.configure(reply=json.dumps({**GOOD, "citations": ["thread"]}))

    assert cli.main(["triage-one", "--pilot"]) == 2
    assert "readiness-unverified" in capsys.readouterr().err
    assert machine.calls().count("create") == 0, "nothing private starts before the verified check"
    keyboard.asked.clear()

    assert cli.main(["triage-one", "--check-pilot"]) == 0
    checked = capsys.readouterr().out
    assert "Readiness recorded" in checked
    assert f"account local, organization {organization}, model" in checked
    status = cli.main(["triage-one", "--pilot"])

    out, err = capsys.readouterr()
    assert status == 0, err
    assert machine.received() == out.split(f"\n{RULE}\n")[1].encode(), "what was shown, no more"
    assert "Proposal only. Nothing was published.\nIssue: acme/app#7\n" in out
    assert "The one private pilot is spent" in out
    # A declaration is asked for only where the readings cannot settle the organization.
    declared = organization == "unverified"
    assumption = "Assumption: account local is your only personal Claude subscription."
    assert (assumption in checked, assumption in out) == (declared, declared)
    sends = [prompt for prompt in keyboard.prompts if "Type `send " in prompt]
    assert [CONFIRMS in prompt for prompt in sends] == [declared, declared], sends
    keyboard.asked.clear()
    assert cli.main(["triage-one", "--pilot"]) == 2
    assert "pilot-spent" in capsys.readouterr().err
    assert keyboard.asked == [], "no approval is asked for a second attempt"
    assert cli.main(["triage-interactive"]) == 2, "nor does the bare interactive command start one"
    assert "starts only with --investigate" in capsys.readouterr().err
    assert machine.calls().count("create") == 2, "the check and the one private attempt"
    assert list(states().values()) == ["stopped", "stopped"]


def conflicting_organization_readings(monkeypatch):
    publish("claude-code", time.time(), organization="Another Organization")


@PILOT
@ADMITTED
@pytest.mark.parametrize(
    "arrange,refusal",
    [
        (empty_evidence, "no-citable-evidence"),
        (conflicting_organization_readings, "organization-unverified"),
    ],
    ids=["unsendable-evidence", "organization-conflicting"],
)
def test_the_private_command_asks_no_approval_for_what_could_not_be_sent(
    pilot_proven, sources, keyboard, monkeypatch, capsys, arrange, refusal
):
    monkeypatch.chdir(sources.repo)
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))
    arrange(monkeypatch)

    assert cli.main(["triage-one", "--pilot"]) == 2

    assert refusal in capsys.readouterr().err
    assert keyboard.asked == [] and asked == [] and states() == {}


def unapproved_image(machine, monkeypatch):
    machine.configure(image="sha256:" + "0" * 64)


def no_worker_in_the_guest(machine, monkeypatch):
    machine.configure(guard="guard-failed: FileNotFoundError")


def a_restriction_not_refused(machine, monkeypatch):
    machine.configure(guard="guarantee-missing: process")


def a_network_configured(machine, monkeypatch):
    machine.configure(drift={"networks": [{"network": "default"}]})


def login_unreadable(machine, monkeypatch):
    machine.configure(report=reports(login=None))


def nothing_reported(machine, monkeypatch):
    machine.configure(report=None)


def another_organization(machine, monkeypatch):
    machine.configure(report=reports(login={**LOGIN, "orgName": "Another Organization"}))


def organization_left_out(machine, monkeypatch):
    """The readings identify the organization, so what the login leaves out is not excused."""
    machine.configure(report=reports(login={**LOGIN, "orgName": None, "orgId": None}))


def a_tool_available(machine, monkeypatch):
    machine.configure(report=reports(session={**SESSION, "tools": ["Bash"]}))


def an_mcp_server_configured(machine, monkeypatch):
    servers = [{"name": "anything", "status": "connected"}]
    machine.configure(report=reports(session={**SESSION, "mcp_servers": servers}))


def guest_not_prepared(machine, monkeypatch):
    (machine.root / "volumes.json").unlink()
    monkeypatch.setattr(managed_controls, "triage_available", AVAILABLE)


def organization_conflicting(machine, monkeypatch):
    publish("claude-code", time.time(), organization="Another Organization")


def budget_spent(machine, monkeypatch):
    publish("claude-code", time.time(), weekly=100)


@pytest.mark.usefixtures("pilot_proven")
@READINESS
@HANDOFF
@GUEST
@MAC
@pytest.mark.parametrize(
    "arrange,reason",
    [
        (unapproved_image, "image-changed"),
        (no_worker_in_the_guest, "guard-failed"),
        (a_restriction_not_refused, "guarantee-missing: process"),
        (a_network_configured, "guarantee-missing: network"),
        (login_unreadable, "login-unverified"),
        (another_organization, "login-unverified"),
        (organization_left_out, "login-unverified"),
        (organization_conflicting, "organization-unverified"),
        (budget_spent, "reserve-reached"),
        (nothing_reported, "login-unverified"),
        (a_tool_available, "tools-unverified"),
        (an_mcp_server_configured, "tools-unverified"),
        (guest_not_prepared, "pool-disabled"),
    ],
    ids=[
        "build",
        "worker-build",
        "tool-restriction",
        "containment",
        "identity",
        "organization",
        "organization-left-out",
        "organization-conflicting",
        "budget",
        "no-report",
        "a-tool",
        "an-mcp-server",
        "unprepared",
    ],
)
def test_what_cannot_be_established_leaves_readiness_unproven_and_private_evidence_unsent(
    approve, sources, machine, monkeypatch, capsys, arrange, reason
):
    arrange(machine, monkeypatch)
    # On the older proof first: the private route runs the same checks itself, and without a live
    # route it takes no approval at all.
    with pytest.raises((PreviewError, controls.ControlError), match=reason):
        grant, _ = approve()
        exchange(grant, sources)

    status = cli.main(["triage-one", "--check-pilot"])

    out, err = capsys.readouterr()
    assert status == 2 and "readiness unproven" in err and reason in err, err
    assert "Proposal" not in out
    assert machine.received() == b"", "neither the example nor the private packet is handed over"
    assert set(states().values()) <= {"stopped", "never-started"}


@pytest.mark.spec("Pilot subscription verification")
@GUEST
@MAC
def test_a_refused_handoff_still_reports_the_cleanup_it_could_not_finish(
    pilot_proven, approve, sources, machine, monkeypatch
):
    machine.configure(delete="fails")
    login_unreadable(machine, monkeypatch)
    grant, _ = approve()

    with pytest.raises(
        controls.ControlError,
        match=r"login-unverified.*cleanup-failed.*container delete triage-",
    ):
        exchange(grant, sources)

    assert machine.received() == b""


@HANDOFF
@pytest.mark.spec("Attended evidence consent")
@SINGLE
@ADMITTED
@pytest.mark.parametrize(
    "arrange,later",
    [
        (lambda: None, {"organization": "Another Organization"}),
        (readings_name_no_organization, {}),
        # A strict approval is never turned into a confirmation nobody was asked for.
        (lambda: None, {"organization_id": None}),
    ],
    ids=["another-organization", "confirmed-then-named", "identified-then-incomplete"],
)
def test_a_billing_organization_that_changes_after_the_review_voids_the_approval(
    approve, sources, monkeypatch, arrange, later
):
    arrange()
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))
    grant, _ = approve()
    publish("claude-code", time.time(), **later)

    with pytest.raises(PreviewError, match="recipient changed"):
        exchange(grant, sources)

    assert asked == [] and states() == {}


def test_the_runtime_holds_exactly_what_a_readiness_check_shows_and_runs():
    stamp = triage_evidence.Stamp("open", (), None)
    shown = triage_consent.transmission(triage.EXAMPLE, stamp, None, {})

    assert shown.evidence == managed_triage.READINESS_PAYLOAD
    assert [*triage.PILOT_COMMAND, shown.model] == list(managed_triage.READINESS_COMMAND)


def test_pilot_authority_admits_no_rehearsal_and_holds_no_slot_for_one(authority, worker):
    with pytest.raises(controls.ControlError, match="rehearsal-disabled"):
        propose(worker.argv())

    assert worker.launches() == []
    assert states() == {}


def declined_at_the_review(keyboard, monkeypatch):
    keyboard.says["send synthetic-example/readiness-check#1"] = "no"


def declined_after_the_result(keyboard, monkeypatch):
    keyboard.says["verified"] = "no"


def unreadable_login(keyboard, monkeypatch):
    monkeypatch.setattr(managed_triage, "effective_login", lambda _: None)


@PILOT
@ADMITTED
@pytest.mark.parametrize(
    "newer,status",
    [(declined_at_the_review, 2), (declined_after_the_result, 0), (unreadable_login, 2)],
    ids=["declined-to-send", "declined-to-verify", "failed"],
)
def test_the_private_command_is_refused_after_a_newer_check_proved_nothing(
    sources, keyboard, monkeypatch, capsys, newer, status
):
    monkeypatch.chdir(sources.repo)
    reply = json.dumps({**GOOD, "citations": ["thread"], "missing_checks": []}).encode()
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked, reply=reply))
    assert cli.main(["triage-one", "--check-pilot"]) == 0
    assert "Readiness recorded" in capsys.readouterr().out

    with monkeypatch.context() as patch:
        newer(keyboard, patch)
        assert cli.main(["triage-one", "--check-pilot"]) == status
    keyboard.says.clear()
    keyboard.asked.clear()
    capsys.readouterr()

    assert cli.main(["triage-one", "--pilot"]) == 2
    assert "readiness-unverified" in capsys.readouterr().err
    assert keyboard.asked == [], "no approval is asked for what cannot be sent"


@PILOT
@ADMITTED
def test_a_build_that_changes_at_the_prompt_voids_the_private_attempt(
    pilot_proven, sources, keyboard, monkeypatch, capsys
):
    monkeypatch.chdir(sources.repo)
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))

    def upgraded_while_waiting(prompt):
        upgrade(monkeypatch, "agent_dispatcher")
        return prompt.split("`")[1]

    monkeypatch.setattr("builtins.input", upgraded_while_waiting)

    assert cli.main(["triage-one", "--pilot"]) == 2

    assert "build-changed" in capsys.readouterr().err
    assert asked == []


LOADED_THEN_UPGRADED = """
import sys
from pathlib import Path
import agent_dispatcher
Path(agent_dispatcher.__file__).with_name('cli.py').write_text('# upgraded')
from agent_runtime import managed_build
print(managed_build.unchanged())
"""


@pytest.mark.spec("Pilot readiness check")
def test_the_loaded_build_is_taken_before_any_dispatcher_module_loads(tmp_path):
    for package in (agent_runtime, agent_dispatcher):
        source = Path(package.__file__).parent
        shutil.copytree(source, tmp_path / source.name)

    result = subprocess.run(
        [sys.executable, "-B", "-S", "-c", LOADED_THEN_UPGRADED],
        env={"PYTHONPATH": str(tmp_path)},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.stdout == "None\n", result.stderr


def channel_alive(machine):
    """Whether the process holding the guest's one connection still runs."""
    return alive(int((machine.root / "channel").read_text()))


@HANDOFF
@GUEST
@MAC
@pytest.mark.parametrize("ending", ["completes", "overruns", "outlives-its-kill"])
def test_a_private_attempt_releases_its_slot_once_and_only_on_proof_of_its_end(
    sources, keyboard, machine, monkeypatch, capsys, ending
):
    monkeypatch.chdir(sources.repo)
    answer = json.dumps({**GOOD, "citations": ["thread"]})
    machine.configure(reply=answer)
    assert cli.main(["triage-one", "--check-pilot"]) == 0, capsys.readouterr().err
    capsys.readouterr()
    monkeypatch.setattr(cli, "ATTEMPT_SECONDS", 10 if ending == "completes" else 1)
    if ending != "completes":
        machine.configure(reply="hang", vm="survives" if ending == "outlives-its-kill" else "ends")
    ends = []
    recorded = managed_triage._ended

    def observed(reservation):
        ends.append((alive(machine.vm()), channel_alive(machine)))
        recorded(reservation)

    monkeypatch.setattr(managed_triage, "_ended", observed)
    before = set(reservations())

    status = cli.main(["triage-one", "--pilot"])

    out, err = capsys.readouterr()
    assert status == (0 if ending == "completes" else 2), err
    assert machine.received().startswith(triage_consent.PROMPT.encode())
    (hold,) = set(reservations()) - before
    assert not channel_alive(machine), "the connection ends with the attempt, however it ends"
    if ending == "outlives-its-kill":
        assert "termination-unproven" in err and ends == []
        assert reservations()[hold] == "reserved"
        with pytest.raises(controls.ControlError, match="restart this Mac"):
            controls.reconcile(hold)
        monkeypatch.setattr(triage_containment, "boot_session", lambda: "a-later-boot")
        assert controls.reconcile(hold)["released"] is True
    else:
        assert ends == [(False, False)], "guest and connection were gone before the release"
    assert reservations()[hold] == "stopped"
    assert controls.reconcile(hold)["released"] is False
