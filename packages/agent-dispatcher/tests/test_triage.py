"""A local proposal through a restricted test worker, on synthetic evidence and a synthetic pool."""

import json
import os
import sys
import traceback

import pytest
from agent_dispatcher import controls, triage, triage_evidence, triage_sources
from agent_runtime import managed_triage
from test_managed_triage import states

pytest_plugins = ["test_managed_triage"]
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


def investigation(gaps=(triage_evidence.Gap("duplicates", "acme/other", "bound-reached"),)):
    evidence = triage_evidence.Evidence(
        triage_evidence.Thread("Export drops the last row", "Synthetic body.", ("A comment.",)),
        (triage_evidence.Candidate("acme/other", 3, "closed", "similar-title"),),
        gaps,
        triage_evidence.Stamp("open", (), None),
    )
    excerpt = triage_sources.Excerpt("acme/app", REVISION, "src/export.py", 1, 2, "def export():")
    return triage_evidence.packet("acme/app", 7, evidence, triage_sources.Code((excerpt,), ()))


def propose(argv, built=None):
    return triage.propose(built or investigation(), account="local", argv=argv, timeout=10)


def test_one_bounded_input_reaches_a_worker_that_inherits_nothing(
    authority, worker, tmp_path, monkeypatch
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


def over_the_bound(monkeypatch):
    monkeypatch.setattr(triage, "INPUT_BYTES", 100)


def older_runtime(monkeypatch):
    monkeypatch.delattr(managed_triage, "WORKER_VERSION")


@pytest.mark.parametrize(
    "arrange,refusal",
    [
        (over_the_bound, "oversized-input"),
        (older_runtime, "upgrade agent-runtime"),
        (None, "pool-disabled"),
    ],
    ids=["input-over-its-bound", "runtime-that-hands-down-its-environment", "not-admitted"],
)
def test_an_investigation_that_cannot_be_admitted_reaches_no_worker(
    daily, worker, monkeypatch, arrange, refusal
):
    if arrange:
        monkeypatch.setattr(managed_triage.controls, "triage_available", lambda: True)
        arrange(monkeypatch)
    with pytest.raises((triage.Refused, controls.ControlError), match=refusal):
        propose(worker.argv())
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
    authority, worker, github, gaps, missing
):
    reply = {**GOOD, "missing_checks": missing}
    assert propose(worker.argv(reply), investigation(gaps)) == {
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
    authority, worker, github, answer, reason
):
    assert_refused_once_without_echo(worker.argv(answer), reason, worker, github)


def test_a_worker_that_fails_yields_no_proposal(authority, worker, github):
    assert_refused_once_without_echo(worker.argv(MARKED, status=1), "worker-failed", worker, github)
