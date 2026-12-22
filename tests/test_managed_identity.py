"""Trusted root binding and the existing runtime launch boundary."""

import json
import multiprocessing
import os
import sqlite3
from contextlib import closing
from unittest import mock

import pytest
from agent_runtime import agent_runtime as runtime
from agent_runtime import hc_tools, managed_controls, managed_exclusion, managed_identity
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
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(managed_exclusion, "ROOT", tmp_path)
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "/bin/sh"))
    monkeypatch.setattr(runtime, "live_terminal_addresses", lambda: ["t0"])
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
    monkeypatch.setattr(os, "getppid", lambda: 101)
    monkeypatch.setattr(runtime, "ps_entry", lambda pid: (42 if pid == 101 else 1, "/bin/sh"))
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
        "records": True,
    }
    session = harness.start(replies, caller)
    try:
        with hc_in_process(harness.dir / "bin" / "hc"):
            yield harness, session
    finally:
        harness.doCleanups()


def prove_unrelated_terminal(monkeypatch):
    monkeypatch.setattr(runtime, "cli_generation", lambda **_options: "43:manual-stamp")
    monkeypatch.setattr(runtime, "ancestry", lambda: ([101, 43], True))
    monkeypatch.setattr(
        runtime,
        "process_start_stamp",
        lambda pid: (True, "manual-stamp" if pid == 43 else "root-stamp"),
    )
    monkeypatch.setattr(
        runtime,
        "terminal_identity",
        lambda address: {"address": address, "pid": 43 if address == "t2" else 42, "parent": None},
    )
    monkeypatch.setattr(
        runtime, "caller_identity", lambda *_: {"verified": True, "terminal": "t2", "kind": "lead"}
    )


def bind(env, **changes):
    args = dict(scope="scope", address="t0", generation=GENERATION, issue=ISSUE)
    args.update(changes)
    return managed_identity.bind_root(env, **args)


@pytest.fixture
def competing_binding(caller):
    bound = []

    def attempt():
        if bound:
            return
        bound.append(None)
        try:
            bind(caller)
        except managed_identity.IdentityError as error:
            assert "occupied" in str(error)
            bound[0] = False
        else:
            bound[0] = True

    return bound, attempt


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
@pytest.mark.parametrize(
    "live_addresses", [[], None], ids=["finished-recycled-pid", "unreadable-listing"]
)
def test_binding_requires_positive_live_terminal_evidence(caller, monkeypatch, live_addresses):
    monkeypatch.setattr(runtime, "live_terminal_addresses", lambda: live_addresses)
    # hc get still has the stale address/pid shape, and that pid now has a valid current stamp.
    with pytest.raises(managed_identity.IdentityError):
        bind(caller)
    assert managed_identity.lookup(caller, "scope", "t0") is None


@pytest.mark.spec("Closed managed boundary")
@pytest.mark.parametrize("entrypoint", ["mcp", "cli"])
@pytest.mark.parametrize("database", ["missing", "recreated"])
def test_binding_loss_does_not_authorize_a_fresh_controller_call(
    caller, terminal, monkeypatch, capsys, entrypoint, database
):
    bind(caller)
    store_path(caller).unlink()
    if database == "recreated":
        Store(caller)
    harness, session = terminal
    session.state.clear()
    monkeypatch.setattr(runtime, "cli_generation", lambda **_options: None)
    monkeypatch.setattr(runtime, "call_ancestry_refusal", lambda _pid: None)
    arguments = {
        "kind": "worker",
        "cli": "codex",
        "name": "w1",
        "task": "work",
        "cwd": caller["HOME"],
    }
    if entrypoint == "cli":
        with mock.patch.dict(os.environ, session.env, clear=True):
            code = runtime.main(
                ["call", "spawn", "--lead", "controller", "--json", json.dumps(arguments)]
            )
        text = capsys.readouterr().out
        refused = code != 0
    else:
        response, text = harness.call(session, "spawn", arguments)
        refused = response["isError"]
    assert not harness.runs("run"), (
        "loss of the dispatch store must not authorize a fresh managed caller"
    )
    assert refused and "managed" in text.lower()


@pytest.mark.spec("Closed managed boundary")
@pytest.mark.parametrize("scope_hint", [None, "another-scope"])
def test_plain_controller_cannot_escape_binding_by_losing_its_scope_hint(
    caller, terminal, monkeypatch, scope_hint
):
    bind(caller)
    harness, session = terminal
    session.state.clear()
    session.env.pop("HC_SCOPE")
    if scope_hint is not None:
        session.env["HC_SCOPE"] = scope_hint
    monkeypatch.setattr(runtime, "cli_generation", lambda **_options: None)
    monkeypatch.setattr(runtime, "ancestry", lambda: ([101, 42], True))
    response, text = harness.call(
        session,
        "spawn",
        {"kind": "worker", "cli": "codex", "name": "w1", "task": "work", "cwd": caller["HOME"]},
    )
    assert not harness.runs("run"), (
        "a bound controller process cannot become manual when a scope hint disappears"
    )
    assert response["isError"] and "managed" in text.lower()


@pytest.mark.spec("Closed managed boundary")
def test_plain_call_refuses_scope_loss_with_truncated_ancestry(
    caller, terminal, monkeypatch, capsys
):
    bind(caller)
    harness, session = terminal
    session.state.clear()
    session.env.pop("HC_SCOPE")
    monkeypatch.setattr(os, "getppid", lambda: 100)
    monkeypatch.setattr(runtime, "hc_get", lambda _address: {"pid": 42})
    monkeypatch.setattr(
        runtime,
        "ps_entry",
        lambda pid: (pid + 1 if 100 <= pid < 120 else 42 if pid == 120 else 1, "/bin/sh"),
    )
    monkeypatch.setattr(runtime, "cli_generation", lambda **_options: None)
    monkeypatch.setattr(
        runtime,
        "caller_identity",
        lambda *_: {"verified": False, "kind": "lead", "unread": "process ancestry is incomplete"},
    )
    assert runtime.call_ancestry_refusal(42) is None
    assert runtime.ancestry()[1] is False
    with mock.patch.dict(os.environ, session.env, clear=True):
        code = runtime.main(
            [
                "call",
                "spawn",
                "--lead",
                "plain-controller",
                "--json",
                json.dumps(
                    {
                        "kind": "worker",
                        "cli": "codex",
                        "name": "w1",
                        "task": "work",
                        "cwd": caller["HOME"],
                    }
                ),
            ]
        )
    output = capsys.readouterr()
    assert not harness.runs("run"), "unresolved managed ownership must refuse before launch"
    assert code == 1 and "managed" in output.out.lower(), output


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


@pytest.mark.spec("Closed managed boundary")
def test_binding_does_not_convert_a_live_manual_legacy_team(caller, terminal, monkeypatch):
    harness, session = terminal
    session.env["AGENT_RUNTIME_DISPATCH"] = "0"
    response, text = harness.call(
        session,
        "spawn",
        {
            "kind": "worker",
            "cli": "codex",
            "name": "w1",
            "task": "manual task",
            "cwd": caller["HOME"],
        },
    )
    assert not response["isError"], text
    assert Store(caller).owned_team("scope", "t0", GENERATION) is None
    # Simulate a pre-upgrade legacy team or dispatch-store loss: no manual claim
    # or structured team may mask the live-child ownership check.
    store_path(caller).unlink()
    assert managed_identity.bindings(caller) == []
    monkeypatch.setattr(runtime, "live_terminal_addresses", lambda: ["t0", "t9"])
    monkeypatch.setattr(
        runtime,
        "terminal_identity",
        lambda address: {
            "address": address,
            "pid": 42 if address == "t0" else 99,
            "parent": None if address == "t0" else "t0",
        },
    )
    with pytest.raises(managed_identity.IdentityError, match="occupied"):
        bind(caller)
    assert managed_identity.lookup(caller, "scope", "t0") is None
    response, text = harness.call(session, "resume", {"name": "w1", "task": "more manual work"})
    assert not response["isError"], text
    assert len(harness.runs("send")) == 1, (
        "refused binding must leave the manual legacy team usable"
    )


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
@pytest.mark.parametrize(
    "interleaving",
    [
        "actor-registration",
        "legacy-launch",
        "binding-before-store",
        "scope-loss-actor-registration",
        "scope-loss-incomplete-actor-registration",
        "scope-loss-binding-before-claim",
        "scope-loss-unread-actor-registration",
    ],
)
def test_manual_start_and_root_binding_cannot_both_win(
    caller, terminal, monkeypatch, interleaving, competing_binding
):
    harness, session = terminal
    bound, bind_between_checks = competing_binding

    incomplete = interleaving == "scope-loss-incomplete-actor-registration"
    if interleaving in (
        "scope-loss-actor-registration",
        "scope-loss-incomplete-actor-registration",
        "scope-loss-binding-before-claim",
        "scope-loss-unread-actor-registration",
    ):
        session.env.pop("HC_SCOPE")
        monkeypatch.setattr(runtime, "cli_generation", lambda **_options: None)
    if interleaving in ("scope-loss-binding-before-claim", "scope-loss-unread-actor-registration"):
        monkeypatch.setattr(runtime, "ancestry", lambda: ([101, 42], True))
    if interleaving == "scope-loss-unread-actor-registration":
        monkeypatch.setattr(
            runtime,
            "caller_identity",
            lambda *_: {
                "verified": True,
                "terminal": "t0",
                "kind": "lead",
                "unread": "t2 is silent",
            },
        )
    if incomplete:
        monkeypatch.setattr(runtime, "ancestry", lambda: ([101], False))
        monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "/bin/sh"))
        monkeypatch.setattr(
            runtime,
            "caller_identity",
            lambda *_: {"verified": False, "kind": "lead", "unread": "ancestry is incomplete"},
        )
    if interleaving in (
        "actor-registration",
        "scope-loss-actor-registration",
        "scope-loss-incomplete-actor-registration",
        "scope-loss-unread-actor-registration",
    ):
        original = Store.actor

        def actor(store, *args, **kwargs):
            bind_between_checks()
            return original(store, *args, **kwargs)

        monkeypatch.setattr(Store, "actor", actor)
    elif interleaving == "scope-loss-binding-before-claim":
        original = managed_identity.claim_manual

        def claim_manual(*args, **kwargs):
            bind_between_checks()
            return original(*args, **kwargs)

        monkeypatch.setattr(managed_identity, "claim_manual", claim_manual)
    elif interleaving == "legacy-launch":
        session.env["AGENT_RUNTIME_DISPATCH"] = "0"
        original = hc_tools.run

        def run(argv, *args, **kwargs):
            if argv[:2] == ["hc", "run"]:
                bind_between_checks()
            return original(argv, *args, **kwargs)

        monkeypatch.setattr(hc_tools, "run", run)
    else:

        def store(*args, **kwargs):
            bind_between_checks()
            return Store(*args, **kwargs)

        monkeypatch.setattr(hc_tools.dispatch, "Store", store)
    response, text = harness.call(
        session,
        "spawn",
        {"kind": "worker", "cli": "codex", "name": "w1", "task": "work", "cwd": caller["HOME"]},
    )
    if incomplete:
        assert not harness.runs("run"), "an incomplete first claim must refuse before launch"
        assert response["isError"] and "ownership" in text.lower(), text
        assert not bound, "incomplete ownership must refuse before actor registration"
        return
    assert bound, "the deterministic interleaving must reach the competing bind"
    assert not (bound[0] and harness.runs("run")), (
        "a committed managed binding must fence a prior manual launch decision"
    )
    if bound[0]:
        assert response["isError"] and "managed" in text.lower()
    else:
        assert not response["isError"], text
        assert len(harness.runs("run")) == 1


def bind_from_process(env, connection, pause, lock_root):
    def live_terminal_addresses():
        if pause:
            connection.send("probing")
            connection.recv()
        return ["t0"]

    # The binding authority is real; only the external hc/process evidence is faked.
    with (
        mock.patch.object(managed_exclusion, "ROOT", lock_root),
        mock.patch.object(runtime, "ps_entry", lambda _pid: (1, "/bin/sh")),
        mock.patch.object(runtime, "process_start_stamp", lambda _pid: (True, "root-stamp")),
        mock.patch.object(runtime, "live_terminal_addresses", live_terminal_addresses),
        mock.patch.object(
            runtime,
            "terminal_identity",
            lambda address: {"address": address, "pid": 42, "parent": None},
        ),
    ):
        try:
            bind(env)
            connection.send((True, None))
        except Exception as error:  # report a child failure instead of hanging the caller
            connection.send((False, str(error)))
        finally:
            connection.close()


@pytest.fixture
def binding_process(caller, tmp_path):
    processes = []
    context = multiprocessing.get_context("spawn")

    def start(pause=False):
        parent, child = context.Pipe()
        process = context.Process(target=bind_from_process, args=(caller, child, pause, tmp_path))
        process.start()
        child.close()
        processes.append((process, parent))
        return process, parent

    yield start
    for process, connection in processes:
        if process.is_alive():
            process.terminate()
        process.join(timeout=5)
        connection.close()
        assert not process.is_alive(), "binding process did not finish"


@pytest.mark.spec("Runtime managed identity")
@pytest.mark.spec("Closed managed boundary")
@pytest.mark.parametrize("home_override", [False, True], ids=["same-home", "different-home"])
def test_legacy_launch_excludes_a_cross_process_binding_without_persistent_state(
    caller, terminal, monkeypatch, binding_process, tmp_path, home_override
):
    harness, session = terminal
    session.env.update(AGENT_RUNTIME_DISPATCH="0", HC_SCOPE="different-scope-hint")
    if home_override:
        home = tmp_path / "other-home"
        home.mkdir()
        session.env["HOME"] = str(home)
    original = hc_tools.run
    attempts = []

    def run(argv, *args, **kwargs):
        if argv[:2] == ["hc", "run"]:
            process, result = binding_process()
            assert result.poll(5), "binding waited behind an in-flight legacy launch"
            attempts.append(result.recv())
            process.join(timeout=5)
        return original(argv, *args, **kwargs)

    monkeypatch.setattr(hc_tools, "run", run)
    response, text = harness.call(
        session, "spawn", {"kind": "worker", "name": "w1", "task": "work", "cwd": caller["HOME"]}
    )
    assert not response["isError"], text
    assert attempts and attempts[0][0] is False, (
        "a racing binder must refuse before launch finishes"
    )
    assert "occupied" in attempts[0][1].lower()
    assert not store_path(caller).parent.exists(), "legacy launch must create no persistent state"
    assert len(harness.runs("run")) == 1


@pytest.mark.spec("Runtime managed identity")
@pytest.mark.spec("Closed managed boundary")
def test_inherited_parent_mismatch_is_refused_before_a_racing_binding(
    caller, terminal, monkeypatch, binding_process
):
    harness, session = terminal
    session.env["AGENT_RUNTIME_DISPATCH"] = "0"
    prove_unrelated_terminal(monkeypatch)  # Proven t2, but the inherited effect parent is t0.
    original = hc_tools.run
    attempts = []

    def run(argv, *args, **kwargs):
        if argv[:2] == ["hc", "run"]:
            process, result = binding_process()
            assert result.poll(5), "binding did not finish during the mismatched launch"
            attempts.append(result.recv())
            process.join(timeout=5)
        return original(argv, *args, **kwargs)

    monkeypatch.setattr(hc_tools, "run", run)
    response, text = harness.call(
        session, "spawn", {"kind": "worker", "name": "w1", "task": "work", "cwd": caller["HOME"]}
    )
    assert not harness.runs("run"), (
        "verified t2 must not launch under inherited t0; competing binding: %r" % attempts
    )
    assert response["isError"] and "terminal" in text.lower(), text
    assert not attempts, "reject conflicting identity before the launch-first race hook"
    assert not store_path(caller).parent.exists(), "refusal must create no legacy runtime state"


@pytest.mark.spec("Runtime managed identity")
@pytest.mark.spec("Closed managed boundary")
def test_an_inflight_binding_excludes_legacy_effects_before_its_commit(
    caller, terminal, binding_process
):
    harness, session = terminal
    session.env["AGENT_RUNTIME_DISPATCH"] = "0"
    process, result = binding_process(pause=True)
    assert result.poll(5), "binding did not reach its live ownership probe"
    assert result.recv() == "probing"
    arguments = {"kind": "worker", "name": "w1", "task": "work", "cwd": caller["HOME"]}
    response, text = harness.call(session, "spawn", arguments)
    # Always release the child before testing the outcome, including on the red implementation.
    result.send("continue")
    assert result.poll(5), "binding did not finish"
    bound, error = result.recv()
    process.join(timeout=5)
    assert not harness.runs("run"), "an in-flight binding must exclude legacy effects"
    assert response["isError"] and "occupied" in text.lower(), text
    assert bound, error
    response, text = harness.call(session, "spawn", arguments)
    assert response["isError"] and "managed" in text.lower(), text
    assert not harness.runs("run"), "the committed binding must keep the legacy caller closed"


def exclusion_objects(root):
    return list(root.glob("agent-runtime-owner-*"))


@pytest.mark.spec("Runtime managed identity")
@pytest.mark.parametrize("failure", [False, True], ids=["normal", "launch-error"])
def test_legacy_exclusion_cleans_up_without_runtime_state(
    caller, terminal, monkeypatch, tmp_path, failure
):
    harness, session = terminal
    session.env["AGENT_RUNTIME_DISPATCH"] = "0"
    original = hc_tools.run

    def run(argv, *args, **kwargs):
        if argv[:2] == ["hc", "run"]:
            assert len(exclusion_objects(tmp_path)) == 1, "launch needs live transient exclusion"
            if failure:
                raise hc_tools.ToolError("simulated launch failure")
        return original(argv, *args, **kwargs)

    monkeypatch.setattr(hc_tools, "run", run)
    response, text = harness.call(
        session, "spawn", {"kind": "worker", "name": "w1", "task": "work", "cwd": caller["HOME"]}
    )
    assert response["isError"] is failure, text
    if failure:
        assert "simulated launch failure" in text
    assert not exclusion_objects(tmp_path), "normal and exceptional exits must retire exclusion"
    assert not store_path(caller).parent.exists(), "legacy exclusion must create no runtime state"


@pytest.mark.spec("Closed managed boundary")
def test_abrupt_binding_death_reuses_the_exclusion_without_split_ownership(
    caller, monkeypatch, binding_process, tmp_path
):
    process, result = binding_process(pause=True)
    assert result.poll(5), "binding did not acquire its exclusion"
    assert result.recv() == "probing"
    (path,) = exclusion_objects(tmp_path)
    inode = path.stat().st_ino
    with pytest.raises(managed_identity.IdentityError, match="occupied"):
        bind(caller)
    assert path.stat().st_ino == inode, "a contender must not unlink the holder's object"
    process.kill()
    process.join(timeout=5)
    assert not process.is_alive()
    original = runtime.live_terminal_addresses

    def probe():
        assert path.stat().st_ino == inode, "recover the dead owner's inode, never split ownership"
        return original()

    monkeypatch.setattr(runtime, "live_terminal_addresses", probe)
    assert bind(caller)["issue"] == ISSUE
    assert not exclusion_objects(tmp_path), "recovery must retire the orphaned transient object"


@pytest.mark.spec("Runtime managed identity")
def test_only_the_last_shared_holder_retires_transient_exclusion(caller, tmp_path):
    with managed_exclusion.hold(GENERATION):
        (path,) = exclusion_objects(tmp_path)
        inode = path.stat().st_ino
        with managed_exclusion.hold(GENERATION):
            assert path.stat().st_ino == inode
        assert path.stat().st_ino == inode, "another shared holder still owns this exclusion"
        with pytest.raises(managed_exclusion.ExclusionError, match="occupied"):
            with managed_exclusion.hold(GENERATION, binding=True):
                pytest.fail("a binder entered a shared launch exclusion")
    assert not exclusion_objects(tmp_path)


@pytest.mark.spec("Closed managed boundary")
@pytest.mark.parametrize("interference", ["symlink", "permissions", "replacement"])
def test_transient_exclusion_never_follows_or_removes_another_object(
    caller, tmp_path, interference
):
    with managed_exclusion.hold(GENERATION):
        (path,) = exclusion_objects(tmp_path)
    target = tmp_path / "other-object"
    target.mkdir(mode=0o700)
    sentinel = target / "keep"
    sentinel.write_text("untouched")
    if interference == "replacement":
        with pytest.raises(managed_exclusion.ExclusionError, match="replaced"):
            with managed_exclusion.hold(GENERATION):
                path.rename(tmp_path / "held-object")
                target.rename(path)
        sentinel = path / "keep"
    else:
        if interference == "symlink":
            path.symlink_to(target, target_is_directory=True)
        else:
            path.mkdir(mode=0o755)
        with pytest.raises(managed_exclusion.ExclusionError):
            with managed_exclusion.hold(GENERATION):
                pytest.fail("unsafe preexisting exclusion was accepted")
        assert path.exists(), "never remove an unsafe preexisting object"
    assert sentinel.read_text() == "untouched"


@pytest.mark.spec("Runtime managed identity")
@pytest.mark.parametrize("managed_roots", [False, True], ids=["no-roots", "unrelated-root"])
def test_manual_identity_probes_leave_other_store_writers_available(
    caller, terminal, monkeypatch, managed_roots
):
    if managed_roots:
        bind(caller)
    harness, session = terminal
    session.env["HC_TERMINAL_ID"] = "t2"
    monkeypatch.setattr(runtime, "cli_generation", lambda **_options: "43:manual-stamp")
    monkeypatch.setattr(runtime, "ancestry", lambda: ([101, 43], True))
    monkeypatch.setattr(
        runtime, "caller_identity", lambda *_: {"verified": True, "terminal": "t2", "kind": "lead"}
    )
    monkeypatch.setattr(
        runtime,
        "terminal_identity",
        lambda address: {"address": address, "pid": 43 if address == "t2" else 42, "parent": None},
    )
    Store(caller)
    seen, blocked = set(), []

    def probing(name, original):
        def probe(*args, **kwargs):
            seen.add(name)
            # A zero-wait independent writer deterministically detects lock ownership;
            # no stalled subprocess, sleep or five-second timeout is needed.
            with closing(
                sqlite3.connect(store_path(caller), timeout=0, isolation_level=None)
            ) as db:
                try:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("INSERT OR IGNORE INTO manual_callers VALUES ('other-scope','t99')")
                    db.commit()
                except sqlite3.OperationalError as error:
                    if "locked" not in str(error):
                        raise
                    blocked.append(name)
            return original(*args, **kwargs)

        return probe

    for name in (
        "caller_identity",
        "ancestry",
        "cli_generation",
        "terminal_identity",
        "process_start_stamp",
        "ps_entry",
        "live_terminal_addresses",
    ):
        monkeypatch.setattr(runtime, name, probing(name, getattr(runtime, name)))
    response, text = harness.call(
        session,
        "spawn",
        {"kind": "worker", "cli": "codex", "name": "w1", "task": "work", "cwd": caller["HOME"]},
    )
    assert not blocked, "identity probes held the dispatch write lock: " + repr(blocked)
    assert {"caller_identity", "terminal_identity", "process_start_stamp"} <= seen
    assert not response["isError"], text
    assert len(harness.runs("run")) == 1


@pytest.mark.spec("Closed managed boundary")
@pytest.mark.parametrize("tool", ["message", "report"])
def test_legacy_terminal_send_cannot_start_another_managed_ai_turn(caller, terminal, tool):
    bind(caller)
    harness, session = terminal
    session.env["AGENT_RUNTIME_DISPATCH"] = "0"
    if tool == "report":
        session.env["HC_TERMINAL_ID"] = "t1"  # a marker cannot authorize sending to an AI parent
    response, text = harness.call(session, tool, {"to": "w1", "text": "start another task"})
    assert not harness.runs("send"), "legacy terminal send must not bypass managed admission"
    assert response["isError"] and "managed" in text.lower()


@pytest.mark.spec("Closed managed boundary")
def test_managed_structured_messages_remain_in_the_durable_inbox(caller, terminal):
    bind(caller)
    store = Store(caller)
    team = store.team("scope", "t0", GENERATION)
    assignment = store.register(team, "w1")["assignment_id"]
    store.bind(assignment, "t9", "scope")
    harness, session = terminal
    response, text = harness.call(session, "message", {"to": "w1", "text": "record an observation"})
    assert not response["isError"], "structured messages are not terminal sends: " + text
    assert response["structuredContent"]["message_id"]
    assert not harness.runs("send")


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
@pytest.mark.parametrize("binding_time", ["before-start", "during-start"])
def test_manual_session_sharing_repository_and_model_keeps_original_rules(
    caller, terminal, monkeypatch, binding_process, dispatch, binding_time
):
    if binding_time == "before-start":
        bind(caller)
    monkeypatch.setenv("XDG_STATE_HOME", caller["XDG_STATE_HOME"])
    managed_controls.operator_request("pause")
    harness, session = terminal
    session.env.update(HC_TERMINAL_ID="t2", AGENT_RUNTIME_DISPATCH=dispatch)
    prove_unrelated_terminal(monkeypatch)
    bound, pending = [], None
    if binding_time == "during-start" and dispatch == "0":
        process, pending = binding_process(pause=True)
        assert pending.poll(5), "unrelated binding did not reach its live occupancy probe"
        assert pending.recv() == "probing"
    elif binding_time == "during-start":
        original = managed_identity.claim_manual

        def claim_manual(*args, **kwargs):
            bound.append(bind(caller))
            return original(*args, **kwargs)

        monkeypatch.setattr(managed_identity, "claim_manual", claim_manual)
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
    if pending is not None:
        pending.send("continue")
        assert pending.poll(5), "unrelated binding did not finish"
        completed, error = pending.recv()
        process.join(timeout=5)
        assert completed, error
        bound.append(completed)
    if binding_time == "during-start":
        assert bound, "the unrelated binding must actually run"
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
