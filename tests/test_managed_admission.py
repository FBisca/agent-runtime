"""The durable pool seam, plus the runtime's last start/send boundary."""

import json
import multiprocessing
import os
import socket
import sqlite3
import time
from unittest import mock

import pytest
from agent_runtime import agent_runtime as runtime
from agent_runtime import hc_tools, profiles, usage, worker_launch
from agent_runtime import managed_admission as admission
from agent_runtime import managed_controls as controls
from agent_runtime import managed_triage as triage
from agent_runtime import triage_containment as containment
from agent_runtime.dispatch_store import Store
from test_managed_identity import bind, prove_unrelated_terminal

pytest_plugins = ["test_managed_identity"]
pytestmark = pytest.mark.integration

ISSUE = {"host": "github.com", "repository": "owner/project", "number": 17}
CONTAINER = containment.CONTAINER  # the installed one


@pytest.fixture
def pool(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    if containment.CONTAINER == CONTAINER and os.environ.get("AGENT_RUNTIME_LIVE_VM") != "1":
        # Reconciling removes a container, which must never be one of this Mac's.
        monkeypatch.setattr(containment, "CONTAINER", str(tmp_path / "no-container"))
    now = time.time()
    monkeypatch.setattr(controls, "require_operator", lambda: None)
    controls.operator_request("resume")
    routes = {"claude-code": "claude", "pi-openai": "codex"}
    controls.configure_sampling(
        {
            route: {"provider": provider, "account": "local", "max_age_seconds": 120}
            for route, provider in routes.items()
        }
    )
    controls.configure_quota({route: {"reserve_percent": 20} for route in routes})
    for route, provider in routes.items():
        controls.publish_observation(
            route,
            {
                "provider": provider,
                "account": "local",
                "observed_at": now,
                "short": {"used_percent": 10, "window_minutes": 300, "resets_at": now + 300},
                "weekly": {"used_percent": 10, "window_minutes": 10080, "resets_at": now + 604800},
            },
            started_at=now,
        )
    return tmp_path / "state"


def request(name, **changes):
    args = dict(
        issue=ISSUE,
        step="build",
        attempt=name,
        owner=name,
        route="claude-code",
        fingerprint=name,
        assignment_id=name,
        worker_id=name,
    )
    args.update(changes)
    return args


def compete(state, barrier, results, args):
    os.environ["XDG_STATE_HOME"] = str(state)
    barrier.wait(timeout=10)
    scoped = args.pop("triage", False)
    # Installed execution remains disabled; synthetic authority never comes from request arguments.
    switch = "triage_available" if scoped else "dispatch_available"
    try:
        with (
            mock.patch.object(controls, switch, return_value=True),
            mock.patch.object(controls, "require_operator"),
        ):
            if args.pop("registered", False):
                store = Store({"XDG_STATE_HOME": str(state)})
                team = store.team("scope", args["owner"], "generation")
                identity = store.register(
                    team,
                    args["worker_id"],
                    operation=(
                        args["owner"],
                        args.pop("operation_id", "build:implementation:1"),
                        args["fingerprint"],
                    ),
                )
                store.admit_managed(identity, {"issue": args["issue"]}, args["route"])
            elif args.pop("interactive", False):
                admission.admit_assignment(**args)
            elif scoped:
                triage.admit(**args)
            else:
                admission.reserve(**args)
    except (controls.ControlError, sqlite3.Error) as error:
        results.put(str(error))
    else:
        results.put("reserved")


def race(state, requests):
    ctx = multiprocessing.get_context("spawn")
    barrier, results = ctx.Barrier(len(requests)), ctx.Queue()
    processes = [
        ctx.Process(target=compete, args=(state, barrier, results, args)) for args in requests
    ]
    try:
        for process in processes:
            process.start()
        outcomes = [results.get(timeout=15) for _ in processes]
        for process in processes:
            process.join(timeout=10)
            assert process.exitcode == 0
        return outcomes
    finally:
        for process in processes:
            if process.is_alive():
                process.kill()
                process.join()
        results.close()


@pytest.mark.spec("Global issue and worker slots")
def test_repository_qualified_issues_race_for_one_global_issue_slot(pool):
    outcomes = race(
        pool,
        [request("one"), request("two", issue={**ISSUE, "repository": "another/project"})],
    )
    assert outcomes.count("reserved") == 1, "only one repository-qualified issue may reserve"
    assert sum("issue-slot-held" in result for result in outcomes) == 1
    assert admission.status()["slots_held"] == 1


@pytest.fixture
def managed_start(pool, caller, terminal, monkeypatch):
    harness, session = terminal
    with socket.socket(socket.AF_UNIX) as server:
        address = str(harness.dir / "hc.sock")
        server.bind(address)
        session.env["HC_TERMINAL_SOCKET"] = address
        bind(session.env, scope=hc_tools.hc_server(session.env))
        monkeypatch.setattr(controls, "dispatch_available", lambda: True)
        response, text = harness.call(session, "task", {"action": "create", "subject": "build"})
        assert not response["isError"], text
        task_id = response["structuredContent"]["task_id"]
        yield (
            harness,
            session,
            dict(
                kind="worker",
                cli="claude",
                name="w1",
                task="work",
                cwd=caller["HOME"],
                task_id=task_id,
                operation_id="build:implementation:1",
            ),
        )


def invoke(harness, session, verb, arguments, entrypoint, capsys):
    if entrypoint == "mcp":
        return harness.call(session, verb, arguments)
    with mock.patch.dict(os.environ, session.env, clear=True):
        code = runtime.main(["call", verb, "--json", json.dumps(arguments)])
    captured = capsys.readouterr()
    assert captured.out, captured.err
    response = json.loads(captured.out)
    if code == 0:
        return {"isError": False, "structuredContent": response}, captured.out
    assert code == 1, captured.err
    return response, captured.out


@pytest.mark.spec("Last safe boundary")
@pytest.mark.parametrize("entrypoint", ["mcp", "cli"])
@pytest.mark.parametrize(
    "backend,model,route",
    [("claude", None, "claude-code"), ("pi", "openai-codex/gpt-test", "pi-openai")],
    ids=["claude-code", "pi-openai"],
)
def test_fresh_admission_is_durable_before_the_first_launch_effect(
    managed_start, monkeypatch, entrypoint, capsys, backend, model, route
):
    harness, session, arguments = managed_start
    arguments.update(cli=backend)
    if model is not None:
        arguments["model"] = model
    snapshots = []
    real_run = hc_tools.run

    def run(argv, *args, **kwargs):
        if argv[:2] == ["hc", "run"]:
            snapshots.append(controls.operator_request("status"))
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(hc_tools, "run", run)
    response, text = invoke(harness, session, "spawn", arguments, entrypoint, capsys)
    assert not response["isError"], text
    assert len(snapshots) == 1, "fresh permitted work must reach the fake launch"
    before = snapshots[0]
    assert before["active_issue"] == ISSUE
    assert before["slots_held"] == 1, "a durable reservation must precede launch"
    assert (
        before["unresolved_operations"][0]["assignment_id"]
        == response["structuredContent"]["assignment_id"]
    )
    assert before["unresolved_operations"][0]["route"] == route


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize("used,admitted", [(2, True), (9, False)], ids=["below", "at-the-limit"])
def test_admission_counts_the_day_across_a_weekly_reset(pool, monkeypatch, used, admitted):
    monkeypatch.setattr(controls, "dispatch_available", lambda: True)
    midnight = (time.time() // 86400 + 1) * 86400
    reset = midnight + 3600
    clock = [midnight]
    monkeypatch.setattr(controls.time, "time", lambda: clock[0])
    controls.configure_quota({"claude-code": {"daily_limit_percent": 15, "timezone": "UTC"}})
    for at, shown, window in (
        (midnight, 90, reset),
        (reset - 30, 96, reset),
        (reset + 30, used, reset + 604800),
    ):
        clock[0] = at
        controls.publish_observation(
            "claude-code",
            {
                "provider": "claude",
                "account": "local",
                "observed_at": at,
                "short": {"used_percent": 10, "window_minutes": 300, "resets_at": at + 300},
                "weekly": {"used_percent": shown, "window_minutes": 10080, "resets_at": window},
            },
            started_at=at,
        )
    if admitted:
        assert admission.reserve(**request("after-reset"))
    else:
        with pytest.raises(admission.AdmissionError, match="daily-limit-reached"):
            admission.reserve(**request("after-reset"))


@pytest.mark.spec("Last safe boundary")
@pytest.mark.parametrize("entrypoint", ["mcp", "cli"])
def test_selected_subscription_cannot_borrow_another_routes_quota(
    managed_start, entrypoint, capsys
):
    harness, session, arguments = managed_start
    controls.configure_quota(
        {"claude-code": {"reserve_percent": 20}, "pi-openai": {"reserve_percent": 95}}
    )
    providers = controls.operator_request("status")["providers"]
    assert providers["claude-code"]["quota"]["available"] is True
    assert providers["pi-openai"]["quota"]["reason"] == "weekly-reserve-reached"
    arguments.update(cli="pi", model="openai-codex/gpt-test")
    response, text = invoke(harness, session, "spawn", arguments, entrypoint, capsys)
    assert not harness.runs("run"), "held Pi work must not launch using eligible Claude quota"
    assert response["isError"] and "weekly-reserve-reached" in text
    status = controls.operator_request("status")
    assert status["active_issue"] is None
    assert status["slots_held"] == 0
    assert status["unresolved_operations"] == []


@pytest.mark.spec("Last safe boundary")
def test_fresh_resume_reserves_before_send_without_counting_a_worker_twice(
    managed_start, monkeypatch
):
    harness, session, arguments = managed_start
    response, text = harness.call(session, "spawn", arguments)
    assert not response["isError"], text
    before_send = []
    real_hc = hc_tools.hc

    def hc(argv, *args, **kwargs):
        if argv[0] == "send":
            before_send.append(admission.status())
        return real_hc(argv, *args, **kwargs)

    monkeypatch.setattr(hc_tools, "hc", hc)
    response, text = harness.call(
        session,
        "resume",
        {
            "name": "w1",
            "task": "review",
            "task_id": arguments["task_id"],
            "operation_id": "build:review:1",
        },
    )
    assert not response["isError"], text
    assert len(before_send) == 1
    assert before_send[0]["slots_held"] == 1, "resuming one AI worker must not count it twice"
    assert response["structuredContent"]["assignment_id"] in {
        row["assignment_id"] for row in before_send[0]["unresolved_operations"]
    }, "the new resume reservation must already be durable at send"


@pytest.mark.spec("Last safe boundary")
def test_profile_substitution_cannot_launch_on_an_unavailable_route(managed_start, monkeypatch):
    harness, session, arguments = managed_start
    controls.configure_quota(
        {"claude-code": {"reserve_percent": 20}, "pi-openai": {"reserve_percent": 95}}
    )
    assert not controls.operator_request("status")["providers"]["pi-openai"]["quota"]["available"]
    config = harness.dir / "profiles.json"
    config.write_text(json.dumps({"profiles": {"subscription": {"cli": "claude", "env": {}}}}))
    session.env["AGENT_RUNTIME_PROFILES"] = str(config)
    arguments["cli"] = "subscription"

    def substitute(*_args, **_kwargs):
        # Selection was Claude; the launcher's later read would select a quota-held Pi route.
        config.write_text(json.dumps({"profiles": {"subscription": {"cli": "pi", "env": {}}}}))
        return None

    monkeypatch.setattr(usage, "base_commit", substitute)
    response, text = harness.call(session, "spawn", arguments)
    assert not harness.runs("run"), "a changed profile must not launch its substituted route"
    assert response["isError"] and "profile-changed" in text
    assert admission.status()["slots_held"] == 0


@pytest.mark.spec("Last safe boundary")
def test_profile_substitution_after_admission_is_refused_before_ai_exec(managed_start, monkeypatch):
    harness, session, arguments = managed_start
    # This fake terminal launches no process from which a startup diagnostic could arrive.
    monkeypatch.setattr(worker_launch, "PROFILE_STARTUP_WINDOW_SECONDS", 0)
    controls.configure_quota(
        {"claude-code": {"reserve_percent": 20}, "pi-openai": {"reserve_percent": 95}}
    )
    config = harness.dir / "profiles.json"
    config.write_text(json.dumps({"profiles": {"subscription": {"cli": "claude", "env": {}}}}))
    session.env["AGENT_RUNTIME_PROFILES"] = str(config)
    arguments["cli"] = "subscription"
    response, text = harness.call(session, "spawn", arguments)
    assert not response["isError"], text
    program = harness.runs("run")[0][10:]
    assert program[0].endswith("agent-runtime-profile")
    # The terminal is already open, but the AI exec must still be fenced against a later edit.
    config.write_text(json.dumps({"profiles": {"subscription": {"cli": "pi", "env": {}}}}))
    with mock.patch.object(profiles.os, "execvpe") as execute:
        try:
            profiles.launch(program[1:], session.env)
        except profiles.ProfileError as error:
            assert "profile-changed" in str(error)
        assert not execute.called, "a late profile edit must never exec the substituted AI route"


@pytest.mark.spec("Last safe boundary")
@pytest.mark.parametrize("entrypoint", ["mcp", "cli"])
def test_dormant_worker_gets_no_assignment_after_quota_expires(
    managed_start, monkeypatch, entrypoint, capsys
):
    harness, session, arguments = managed_start
    response, text = harness.call(session, "spawn", arguments)
    assert not response["isError"], text
    now = controls.time.time()
    monkeypatch.setattr(controls.time, "time", lambda: now + 121)
    response, text = invoke(
        harness,
        session,
        "resume",
        {
            "name": "w1",
            "task": "review",
            "task_id": arguments["task_id"],
            "operation_id": "build:review:1",
        },
        entrypoint,
        capsys,
    )
    assert not harness.runs("send"), "an expired allowance must prevent every resume task send"
    assert response["isError"] and "sample-stale" in text
    assert admission.status()["slots_held"] == 1, "refusal must not consume another reservation"


@pytest.mark.spec("Runtime managed identity")
@pytest.mark.spec("Last safe boundary")
def test_disabled_managed_admission_leaves_same_route_manual_work_available(
    managed_start, monkeypatch
):
    harness, session, arguments = managed_start
    monkeypatch.setattr(controls, "dispatch_available", lambda: False)
    controls.operator_request("pause")
    response, text = harness.call(session, "spawn", arguments)
    assert response["isError"] and "operator-paused" in text
    assert not harness.runs("run"), "installed managed dispatch stays disabled"
    prove_unrelated_terminal(monkeypatch)
    session.env["HC_TERMINAL_ID"] = "t2"
    session.state.clear()
    arguments.pop("task_id")
    response, text = harness.call(session, "spawn", arguments)
    assert not response["isError"], (
        "the same route and repository stay available to manual sessions: " + text
    )
    assert len(harness.runs("run")) == 1
    assert admission.status()["slots_held"] == 0


@pytest.mark.spec("Global issue and worker slots")
def test_reviewer_and_implementer_race_for_the_last_worker_slot(pool):
    with mock.patch.object(controls, "dispatch_available", return_value=True):
        admission.reserve(**request("existing"))
    outcomes = race(pool, [request("reviewer"), request("implementer")])
    assert outcomes.count("reserved") == 1, "exactly one new worker obtains the remaining slot"
    assert sum("worker-slots-held" in result for result in outcomes) == 1
    assert admission.status()["slots_held"] == 2


@pytest.mark.spec("Global issue and worker slots")
@pytest.mark.parametrize("second_attempt", ["1", "2"], ids=["same-attempt", "different-attempt"])
def test_two_owners_cannot_launch_the_same_logical_attempt(pool, second_attempt):
    outcomes = race(
        pool,
        [
            request("owner-one", registered=True),
            request(
                "owner-two", registered=True, operation_id="build:implementation:" + second_attempt
            ),
        ],
    )
    assert outcomes.count("reserved") == 1, "at most one owner may launch the logical attempt"
    assert sum("logical-attempt-held" in result for result in outcomes) == 1, (
        "the losing owner receives an actionable logical-work refusal"
    )
    assert admission.status()["slots_held"] == 1


def interactive_request(name, route, **changes):
    """One approved interactive assignment asking for the shared pool."""
    provider = {"claude-code": "claude", "pi-openai": "codex"}[route]
    args = dict(
        interactive=True,
        issue=ISSUE,
        assignment_id=name,
        route=route,
        recipient={"provider": provider, "account": "local", "organization": None},
        fingerprint=name,
    )
    args.update(changes)
    return args


@pytest.mark.spec("Supervised interactive assignment spending")
@pytest.mark.parametrize("contest", ["same-issue", "another-issue", "last-slot"])
def test_two_providers_contend_for_shared_capacity_and_one_assignment_wins(pool, contest):
    claude = interactive_request("claude", "claude-code")
    rival, refusal, held = interactive_request("pi", "pi-openai"), "logical-attempt-held", 1
    if contest == "another-issue":
        rival["issue"], refusal = {**ISSUE, "number": 18}, "issue-slot-held"
    elif contest == "last-slot":
        with mock.patch.object(controls, "dispatch_available", return_value=True):
            admission.reserve(**request("existing"))
        rival, refusal, held = request("reviewer", route="pi-openai"), "worker-slots-held", 2
    outcomes = race(pool, [claude, rival])
    assert outcomes.count("reserved") == 1, outcomes
    assert sum(refusal in result for result in outcomes) == 1, outcomes
    assert admission.status()["slots_held"] == held
