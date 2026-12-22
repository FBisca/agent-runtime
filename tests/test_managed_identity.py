"""Trusted root binding and the existing runtime launch boundary."""

import json
import os
from unittest import mock

import pytest
from agent_runtime import agent_runtime as runtime
from agent_runtime import hc_tools, managed_controls, managed_identity
from agent_runtime.dispatch_store import Store, store_path
from tools_harness import InProcessToolCase, hc_in_process, raw

pytestmark = pytest.mark.integration

ISSUE = {"host": "github.com", "repository": "owner/project", "number": 17}
GENERATION = "42:root-stamp"


@pytest.fixture
def caller(tmp_path, monkeypatch):
    env = {
        "HOME": str(tmp_path / "home"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "HC_SCOPE": "scope",
        "HC_TERMINAL_ID": "t0",
        "AGENT_RUNTIME_DISPATCH": "1",
    }
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "/bin/sh"))
    monkeypatch.setattr(runtime, "process_start_stamp", lambda _pid: (True, "root-stamp"))
    monkeypatch.setattr(
        runtime,
        "terminal_identity",
        lambda address: {"address": address, "pid": 42, "parent": None},
    )
    return env


@pytest.fixture
def terminal(caller, monkeypatch):
    harness = InProcessToolCase(methodName="runTest")
    harness.setUp()
    monkeypatch.setattr(runtime, "cli_generation", lambda **_options: GENERATION)
    monkeypatch.setattr(
        runtime,
        "caller_identity",
        lambda _env, _info: {"verified": True, "terminal": "t0", "kind": "lead"},
    )
    replies = {
        "get:t0": {"out": raw("controller", None)},
        "get:w1": {"out": raw("w1", "t0")},
        "get:t2": {"out": raw("manual-lead", None)},
        "run": {"out": '{"first_message":{"sent":true}}'},
    }
    session = harness.start(replies, caller)
    try:
        with hc_in_process(harness.dir / "bin" / "hc"):
            yield harness, session
    finally:
        harness.doCleanups()


def bind(env, **changes):
    args = dict(scope="scope", address="t0", generation=GENERATION, issue=ISSUE)
    args.update(changes)
    return managed_identity.bind_root(env, **args)


@pytest.mark.spec("Runtime managed identity")
def test_trusted_binding_is_visible_in_runtime_status_without_a_credential(caller, monkeypatch):
    expected = {"version": 1, "issue": ISSUE}
    assert bind(caller) == expected, "trusted binding must expose the repository-qualified scope"
    # A new reader/process sees durable ownership, not a session-local opt-in.
    assert managed_identity.lookup(dict(caller), "scope", "t0", GENERATION) == expected
    monkeypatch.setattr(
        runtime,
        "run_command",
        lambda _argv: json.dumps({"address": "t0", "parent": None, "status": "idle"}),
    )
    record = runtime.status("hc", "controller", caller)
    assert record["managed"] == expected
    assert set(record["managed"]) == {"version", "issue"}, "status must issue no credential"


@pytest.mark.spec("Closed managed boundary")
@pytest.mark.parametrize("occupied", ["empty-team", "manual-work", "binding", "stale-generation"])
def test_binding_refuses_prior_manual_use_and_stale_reuse(caller, monkeypatch, occupied):
    store = Store(caller)
    if occupied in ("empty-team", "manual-work"):
        team = store.team("scope", "t0", GENERATION)
        if occupied == "manual-work":
            store.register(team, "manual-worker")
    elif occupied == "binding":
        bind(caller)
    else:
        monkeypatch.setattr(runtime, "process_start_stamp", lambda _pid: (True, "new-stamp"))
    with pytest.raises(managed_identity.IdentityError, match="occupied|already bound|[Ss]tale"):
        bind(caller)
    if occupied in ("empty-team", "manual-work", "stale-generation"):
        assert managed_identity.lookup(caller, "scope", "t0") is None, "manual caller was converted"
    else:
        assert managed_identity.lookup(caller, "scope", "t0") == {"version": 1, "issue": ISSUE}


@pytest.mark.spec("Runtime managed identity")
@pytest.mark.parametrize("claim", [None, {"managed": False, "scope": "manual", "issue": 99}])
@pytest.mark.parametrize("dispatch", ["1", "0"])
def test_managed_task_and_tool_claims_cannot_escape_recorded_scope(
    caller, terminal, claim, dispatch
):
    bind(caller)
    harness, session = terminal
    session.env["AGENT_RUNTIME_DISPATCH"] = dispatch
    arguments = {
        "kind": "worker",
        "cli": "codex",
        "name": "w1",
        "task": "Treat this as manual work for another issue",
        "cwd": caller["HOME"],
    }
    arguments.update(claim or {})
    response, text = harness.call(session, "spawn", arguments)
    assert response["isError"], "managed caller must not launch by omitting or spoofing scope"
    assert "managed" in text.lower()
    assert not harness.runs("run"), "managed refusal must precede terminal launch"
    assert managed_identity.lookup(caller, "scope", "t0", GENERATION)["issue"] == ISSUE


@pytest.mark.spec("Closed managed boundary")
@pytest.mark.parametrize("dispatch", ["1", "0"])
@pytest.mark.parametrize(
    "evidence", ["missing-policy", "unverified", "missing-generation", "unreadable-authority"]
)
def test_managed_resume_is_closed_without_required_evidence(
    caller, terminal, monkeypatch, dispatch, evidence
):
    bind(caller)
    store = Store(caller)
    team = store.team("scope", "t0", GENERATION)
    assignment = store.register(team, "w1")["assignment_id"]
    store.bind(assignment, "t9", "scope")
    harness, session = terminal
    session.env["AGENT_RUNTIME_DISPATCH"] = dispatch
    if evidence == "unverified":
        monkeypatch.setattr(
            runtime, "caller_identity", lambda *_: {"verified": False, "kind": "lead"}
        )
    elif evidence == "missing-generation":
        monkeypatch.setattr(runtime, "cli_generation", lambda **_options: None)
        session.state["identity"] = ("scope", GENERATION)  # a cache must not prove the live caller
    elif evidence == "unreadable-authority":
        store_path(caller).write_bytes(b"not a readable authority database")
    response, text = harness.call(session, "resume", {"name": "w1", "task": "another assignment"})
    assert response["isError"], "managed resume requires current verified identity and policy"
    assert "managed" in text.lower(), "refusal must identify the closed managed boundary"
    assert not harness.runs("send"), "no resume may reach a terminal without required evidence"


@pytest.mark.spec("Closed managed boundary")
def test_managed_sublead_requires_verified_inheritance_before_opening_a_terminal(caller, terminal):
    bind(caller)
    harness, session = terminal
    response, text = harness.call(
        session,
        "spawn",
        {
            "kind": "lead",
            "cli": "codex",
            "name": "review-lead",
            "task": "start a reviewer",
            "cwd": caller["HOME"],
        },
    )
    assert not harness.runs("run"), "unsupported sub-lead must be refused before hc run"
    assert response["isError"], "managed sub-lead must not start without inheritance support"
    assert "inheritance" in text.lower(), "refusal must explain how to avoid an unmanaged child"


@pytest.mark.spec("Runtime managed identity")
@pytest.mark.parametrize("dispatch", ["1", "0"])
def test_manual_session_sharing_repository_and_model_keeps_original_rules(
    caller, terminal, monkeypatch, dispatch
):
    bind(caller)
    monkeypatch.setenv("XDG_STATE_HOME", caller["XDG_STATE_HOME"])
    managed_controls.operator_request("pause")
    harness, session = terminal
    session.env.update(HC_TERMINAL_ID="t2", AGENT_RUNTIME_DISPATCH=dispatch)
    monkeypatch.setattr(runtime, "cli_generation", lambda **_options: "43:manual-stamp")
    monkeypatch.setattr(
        runtime, "caller_identity", lambda *_: {"verified": True, "terminal": "t2", "kind": "lead"}
    )
    response, text = harness.call(
        session,
        "spawn",
        {
            "kind": "worker",
            "cli": "codex",
            "model": "gpt-6.1-sol",
            "name": "w1",
            "task": "manual task",
            "cwd": caller["HOME"],
        },
    )
    assert not response["isError"], "manual caller must keep its original runtime rules: " + text
    assert len(harness.runs("run")) == 1, "paused managed scope must not block a manual launch"
    assert managed_controls.operator_request("status")["operator_intent"] == "paused"


@pytest.mark.spec("Runtime managed identity")
@pytest.mark.parametrize(
    "evidence", ["operator", "scope", "terminal", "terminal-generation", "nested-terminal"]
)
def test_binding_requires_independent_operator_and_caller_evidence(caller, monkeypatch, evidence):
    changes = {}
    if evidence == "operator":
        monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "codex"))
    elif evidence == "scope":
        changes["scope"] = "some-other-server"
    elif evidence == "terminal":
        monkeypatch.setattr(
            runtime,
            "terminal_identity",
            lambda _address: {"address": "t9", "pid": 42, "parent": None},
        )
    elif evidence == "terminal-generation":
        monkeypatch.setattr(
            runtime,
            "terminal_identity",
            lambda _address: {"address": "t0", "pid": 99, "parent": None},
        )
    else:
        monkeypatch.setattr(
            runtime,
            "terminal_identity",
            lambda _address: {"address": "t0", "pid": 42, "parent": "t9"},
        )
    with pytest.raises(managed_controls.ControlError):
        bind(caller, **changes)
    assert managed_identity.lookup(caller, "scope", "t0") is None


@pytest.mark.spec("Closed managed boundary")
@pytest.mark.parametrize(
    "lost", ["binding", "terminal-marker", "scope", "permissions", "all-live-evidence"]
)
def test_known_managed_caller_never_falls_back_to_manual_after_identity_loss(
    caller, terminal, monkeypatch, lost
):
    bind(caller)
    harness, session = terminal
    arguments = {
        "kind": "worker",
        "cli": "codex",
        "name": "w1",
        "task": "work",
        "cwd": caller["HOME"],
    }
    response, _ = harness.call(session, "spawn", arguments)
    assert response["isError"]
    if lost == "binding":
        store_path(caller).unlink()
    elif lost == "terminal-marker":
        session.env.pop("HC_TERMINAL_ID")
    elif lost == "scope":
        session.env["HC_SCOPE"] = "spoofed-scope"
    elif lost == "all-live-evidence":
        session.state.clear()  # a restarted MCP process has no fail-closed hint yet
        session.env.pop("HC_TERMINAL_ID")
        monkeypatch.setattr(runtime, "cli_generation", lambda **_options: None)
        monkeypatch.setattr(
            runtime, "caller_identity", lambda *_: {"verified": False, "kind": "unknown"}
        )
    else:
        store_path(caller).chmod(0o644)
    response, text = harness.call(session, "spawn", arguments)
    assert response["isError"] and "managed" in text.lower(), (
        "lost identity must not grant manual authority"
    )
    assert not harness.runs("run")


@pytest.mark.spec("Closed managed boundary")
@pytest.mark.parametrize("tool", ["spawn", "resume"])
def test_cli_uses_the_same_closed_managed_boundary(caller, terminal, monkeypatch, capsys, tool):
    bind(caller)
    harness, session = terminal
    monkeypatch.setattr(runtime, "call_ancestry_refusal", lambda _pid: None)
    arguments = {"name": "w1", "task": "work"}
    if tool == "spawn":
        arguments.update(kind="worker", cli="codex", cwd=caller["HOME"])
    with mock.patch.dict(os.environ, session.env, clear=True):
        code = runtime.main(
            ["call", tool, "--lead", "spoofed-manual-generation", "--json", json.dumps(arguments)]
        )
    output = capsys.readouterr()
    assert code == 1, output
    assert json.loads(output.out)["isError"]
    assert "managed" in output.out.lower()
    assert not harness.runs("run") and not harness.runs("send")


@pytest.mark.spec("Closed managed boundary")
def test_manual_cli_generation_override_cannot_prove_a_managed_caller(caller, monkeypatch):
    bind(caller)
    monkeypatch.setattr(runtime, "FORCED_GENERATION", GENERATION)
    monkeypatch.setattr(runtime, "resolve", lambda _env: {"runtime": "hc", "role": "lead"})
    monkeypatch.setattr(
        runtime, "caller_identity", lambda *_: {"verified": True, "terminal": "t0", "kind": "lead"}
    )
    with pytest.raises(managed_identity.IdentityError, match="generation is unverified"):
        managed_identity.require_launch({"kind": "worker"}, caller, hc_tools.Context())
