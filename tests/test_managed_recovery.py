"""Managed recovery through the durable pool and fake terminal boundary."""

import socket
import sqlite3
from pathlib import Path

import pytest
from agent_runtime import hc_tools, usage
from agent_runtime import managed_admission as admission
from agent_runtime import managed_controls as controls
from agent_runtime.dispatch_store import Store, StoreError
from test_managed_admission import ISSUE, invoke, request

pytest_plugins = ["test_managed_admission"]
pytestmark = pytest.mark.integration


@pytest.mark.spec("Idempotent recovery")
@pytest.mark.parametrize("verb", ["spawn", "resume"])
def test_owner_retry_replays_without_another_effect_or_reservation(managed_start, verb):
    harness, session, arguments = managed_start
    first, text = harness.call(session, "spawn", arguments)
    assert not first["isError"], text
    if verb == "resume":
        arguments = {
            "name": "w1",
            "task": "review",
            "task_id": arguments["task_id"],
            "operation_id": "build:review:1",
        }
        first, text = harness.call(session, verb, arguments)
        assert not first["isError"], text
    before = admission.status()
    effects = (len(harness.runs("run")), len(harness.runs("send")))
    again, text = harness.call(session, verb, arguments)
    assert not again["isError"], "lost-response retry must replay: " + text
    assert (
        again["structuredContent"]["assignment_id"] == first["structuredContent"]["assignment_id"]
    )
    assert again["structuredContent"]["replayed"] is True
    assert (len(harness.runs("run")), len(harness.runs("send"))) == effects
    assert admission.status() == before, "replay must not consume another reservation"
    assert (
        Store(session.env).operation(
            hc_tools.operation_owner(session.env, "t0"),
            arguments["operation_id"],
        )["assignment_id"]
        == first["structuredContent"]["assignment_id"]
    )


@pytest.mark.spec("Idempotent recovery")
def test_conflicting_retry_preserves_the_original_reservation(managed_start):
    harness, session, arguments = managed_start
    first, text = harness.call(session, "spawn", arguments)
    assert not first["isError"], text
    before = admission.status()
    conflict, text = harness.call(session, "spawn", dict(arguments, task="different work"))
    assert conflict["isError"] and "conflict" in text, (
        "a reserved operation must reject changed work"
    )
    assert admission.status() == before
    assert len(harness.runs("run")) == 1
    assert not harness.runs("send")


@pytest.mark.spec("Idempotent recovery")
def test_restart_unknown_after_send_keeps_replacement_work_blocked(
    managed_start, monkeypatch, capsys
):
    harness, session, arguments = managed_start
    started, text = harness.call(session, "spawn", arguments)
    assert not started["isError"], text
    real_hc = hc_tools.hc

    def crash_after_send(argv, *args, **kwargs):
        answer = real_hc(argv, *args, **kwargs)
        if argv[0] == "send":
            raise SystemExit("process crashed after send")
        return answer

    monkeypatch.setattr(hc_tools, "hc", crash_after_send)
    with pytest.raises(SystemExit, match="crashed after send"):
        harness.call(
            session,
            "resume",
            {"name": "w1", "task": "review", "operation_id": "build:review:1"},
        )
    before = admission.status()
    assert len(before["unresolved_operations"]) == 2
    socket_path = session.env["HC_TERMINAL_SOCKET"]
    Path(socket_path).unlink()
    with socket.socket(socket.AF_UNIX) as restarted:
        restarted.bind(socket_path)
        session.state = dict(session.state)
        lookup, text = invoke(
            harness, session, "operation", {"operation_id": "build:review:1"}, "cli", capsys
        )
        assert not lookup["isError"], text
        assert lookup["structuredContent"]["state"] == "unknown"
        assert admission.status() == before, (
            "unknown lookup is not evidence that send never happened"
        )
        with pytest.raises(admission.AdmissionError, match="issue-slot-held"):
            admission.reserve(**request("replacement", issue={**ISSUE, "number": 18}))
    assert admission.status() == before


@pytest.mark.spec("Safe capacity release")
@pytest.mark.parametrize("failure", ["refused", "missing-binary"])
def test_confirmed_no_launch_reclaims_capacity_once(managed_start, monkeypatch, failure):
    harness, session, arguments = managed_start
    real_run = hc_tools.run

    def no_launch(argv, *args, **kwargs):
        if argv[:2] == ["hc", "run"]:
            if failure == "missing-binary":
                raise hc_tools.ToolError("cannot run hc: missing executable")
            return 1, "", "launch refused"
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(hc_tools, "run", no_launch)
    response, text = harness.call(session, "spawn", arguments)
    assert response["isError"], text
    assert admission.status()["slots_held"] == 0, (
        "confirmed no-launch must reclaim its worker capacity"
    )
    assert admission.status()["active_issue"] is None
    # Retrying the failed operation replays failure, rather than releasing another worker's slot.
    replacement = admission.reserve(**request("replacement"))
    again, text = harness.call(session, "spawn", arguments)
    assert not again["isError"], text
    assert again["structuredContent"]["state"] == "failed"
    assert admission.status()["slots_held"] == 1
    assert (
        admission.status()["unresolved_operations"][0]["assignment_id"]
        == replacement["assignment_id"]
    )


@pytest.mark.spec("Safe capacity release")
@pytest.mark.parametrize("wait_for", ["decision", "merge", "release"])
@pytest.mark.parametrize("terminal_state", ["present", "already-gone"])
def test_waiting_issue_releases_only_after_all_attempts_are_stopped(
    managed_start, wait_for, terminal_state, monkeypatch
):
    harness, session, arguments = managed_start
    response, text = harness.call(session, "spawn", arguments)
    assert not response["isError"], text
    identity = response["structuredContent"]
    other = admission.reserve(**request("other-attempt"))
    store = Store(session.env)
    store.publish(
        hc_tools.hc_server(session.env),
        identity["address"],
        "t0",
        identity["assignment_id"],
        "waiting for " + wait_for,
        "decision" if wait_for == "decision" else "blocked",
    )
    page, text = harness.call(session, "receive_events", {"timeout": 0})
    assert not page["isError"], text
    assert admission.status()["slots_held"] == 2, "waiting and idle are not stop evidence"
    if terminal_state == "already-gone":
        real_hc = hc_tools.hc

        def absent(argv, *args, **kwargs):
            if argv[0] == "get" and argv[1] in ("w1", identity["address"]):
                raise hc_tools.ToolError('{"error":{"kind":"not_found"}}')
            return real_hc(argv, *args, **kwargs)

        monkeypatch.setattr(hc_tools, "hc", absent)
    stopped, text = harness.call(
        session, "stop", {"name": "w1", "receipt": page["structuredContent"]["receipt"]}
    )
    assert not stopped["isError"], text
    assert admission.status()["slots_held"] == 1, "a confirmed stop must release only that worker"
    with pytest.raises(admission.AdmissionError, match="issue-slot-held"):
        admission.reserve(**request("replacement", issue={**ISSUE, "number": 18}))
    assert admission.release(other["assignment_id"], "other-attempt", evidence="stopped") is True
    assert admission.release(other["assignment_id"], "other-attempt", evidence="stopped") is False
    admission.reserve(**request("replacement", issue={**ISSUE, "number": 18}))
    assert admission.status()["active_issue"] == {**ISSUE, "number": 18}


@pytest.mark.spec("Safe capacity release")
def test_superseded_completion_cannot_release_the_current_generation(managed_start):
    harness, session, arguments = managed_start
    first, text = harness.call(session, "spawn", arguments)
    assert not first["isError"], text
    old = first["structuredContent"]
    resumed, text = harness.call(
        session, "resume", {"name": "w1", "task": "review", "operation_id": "build:review:1"}
    )
    assert not resumed["isError"], text
    current = resumed["structuredContent"]
    with pytest.raises(StoreError, match="stale"):
        Store(session.env).publish(
            hc_tools.hc_server(session.env),
            old["address"],
            "t0",
            old["assignment_id"],
            "late completion",
            "complete",
        )
    # Even authoritative delayed evidence for the old generation settles only that reservation.
    admission.release(old["assignment_id"], old["worker_id"], evidence="stopped")
    held = admission.status()
    assert held["slots_held"] == 1, "old-generation reconciliation must not free the current worker"
    assert [row["assignment_id"] for row in held["unresolved_operations"]] == [
        current["assignment_id"]
    ]


def remap_subscription():
    now = controls.time.time()
    controls.configure_sampling(
        {"claude-code": {"provider": "claude", "account": "replacement", "max_age_seconds": 120}}
    )
    controls.publish_observation(
        "claude-code",
        {
            "provider": "claude",
            "account": "replacement",
            "observed_at": now,
            "short": {"used_percent": 10, "window_minutes": 300, "resets_at": now + 300},
            "weekly": {"used_percent": 10, "window_minutes": 10080, "resets_at": now + 604800},
        },
        started_at=now,
    )
    assert controls.operator_request("status")["providers"]["claude-code"]["quota"]["available"]


@pytest.mark.spec("Last safe boundary")
@pytest.mark.parametrize("remap_at", ["before-resume", "after-route-lookup"])
def test_resume_cannot_use_fresh_quota_from_a_remapped_subscription(
    managed_start, monkeypatch, remap_at
):
    harness, session, arguments = managed_start
    response, text = harness.call(session, "spawn", arguments)
    assert not response["isError"], text
    before = admission.status()
    if remap_at == "before-resume":
        remap_subscription()
    else:
        real_route = admission.worker_route

        def changed_after_lookup(worker_id):
            route = real_route(worker_id)
            remap_subscription()
            return route

        monkeypatch.setattr(admission, "worker_route", changed_after_lookup)
    refused, text = harness.call(
        session, "resume", {"name": "w1", "task": "review", "operation_id": "build:review:1"}
    )
    assert refused["isError"] and "subscription" in text, (
        "a worker cannot switch subscribed accounts"
    )
    assert not harness.runs("send")
    assert admission.status() == before


@pytest.mark.spec("Idempotent recovery")
def test_pre_effect_operation_lookup_failure_releases_registered_task(managed_start, monkeypatch):
    harness, session, arguments = managed_start
    registered = []

    def lose_operations_before_admission(_cwd, _env):
        store = Store(session.env)
        with store.transaction() as db:
            registered.extend(row[0] for row in db.execute("SELECT id FROM assignments"))
            db.execute("DROP TABLE operations")
        return None

    monkeypatch.setattr(usage, "base_commit", lose_operations_before_admission)
    response, text = harness.call(session, "spawn", arguments)
    assert response["isError"] and "operations" in text
    assert registered, "the failure must happen after registration"
    store = Store(session.env)
    assert store.assignment_info(registered[0])["state"] == "failed", (
        "known pre-effect failures must not strand pending assignments"
    )
    actor = store.actor(hc_tools.hc_server(session.env), "t0", None, session.state["identity"][1])
    task = store.task(actor, "list", {})["tasks"][0]
    assert task["status"] == "pending" and task["owner"] is None
    assert not harness.runs("run")
    assert admission.status()["slots_held"] == 0


@pytest.mark.spec("Idempotent recovery")
@pytest.mark.spec("Last safe boundary")
def test_legacy_migration_preserves_replay_but_cannot_infer_subscription(managed_start):
    harness, session, arguments = managed_start
    started, text = harness.call(session, "spawn", arguments)
    assert not started["isError"], text
    identity = started["structuredContent"]
    before = admission.status()
    # Model the prior installed schema, not a row written with current account evidence.
    with sqlite3.connect(controls.state_path()) as db:
        db.execute("ALTER TABLE reservations DROP COLUMN subscription")
        db.execute("PRAGMA user_version=5")
        original = db.execute("SELECT * FROM reservations").fetchall()
    assert admission.status() == before, "legacy status remains read-only and conservative"
    controls.operator_request("resume")
    with sqlite3.connect(controls.state_path()) as db:
        migrated = db.execute("SELECT * FROM reservations").fetchall()
    assert [row[:-1] for row in migrated] == original, "migration must preserve reservation history"
    assert all(row[-1] is None for row in migrated), "historical subscriptions remain unverified"
    replay, text = harness.call(session, "spawn", arguments)
    assert not replay["isError"], text
    assert replay["structuredContent"]["assignment_id"] == identity["assignment_id"]
    refused, text = harness.call(
        session, "resume", {"name": "w1", "task": "review", "operation_id": "build:review:1"}
    )
    assert refused["isError"] and "subscription" in text, (
        "today's mapping cannot prove a historical subscription"
    )
    assert not harness.runs("send")
    assert admission.status() == before, "unverified historical capacity remains held"


@pytest.mark.spec("Global issue and worker slots")
def test_distinct_assignments_and_authoritatively_released_attempts_remain_admissible(
    pool, monkeypatch
):
    monkeypatch.setattr(controls, "dispatch_available", lambda: True)
    store = Store({"XDG_STATE_HOME": str(pool)})
    team = store.team("scope", "owner", "generation")
    first_key = ("owner", "build:implementation:1", "fingerprint")
    first = store.register(team, "implementer", operation=first_key)
    store.admit_managed(first, {"issue": ISSUE}, "claude-code")
    reviewer = store.register(team, "reviewer", operation=("other", "build:review:1", "review"))
    refusal = None
    try:
        store.admit_managed(reviewer, {"issue": ISSUE}, "claude-code")
    except admission.AdmissionError as error:
        refusal = str(error)
    assert refusal is None, (
        "distinct logical assignments within one step must remain possible: %s" % refusal
    )
    assert admission.status()["slots_held"] == 2
    admission.release(first["assignment_id"], first["worker_id"], evidence="stopped")
    next_attempt = store.register(
        team, "replacement", operation=("third-owner", "build:implementation:2", "retry")
    )
    store.admit_managed(next_attempt, {"issue": ISSUE}, "claude-code")
    assert admission.status()["slots_held"] == 2
    replay = store.register(team, "implementer", operation=first_key)
    assert replay["_replay"] is True and replay["assignment_id"] == first["assignment_id"]


@pytest.mark.spec("Safe capacity release")
@pytest.mark.parametrize("failure", ["pre-send", "confirmed-unsent"])
def test_confirmed_no_send_releases_only_the_new_reservation(managed_start, monkeypatch, failure):
    harness, session, arguments = managed_start
    response, text = harness.call(session, "spawn", arguments)
    assert not response["isError"], text
    before = admission.status()
    if failure == "pre-send":

        def fail_mark(*_args, **_kwargs):
            raise sqlite3.OperationalError("mark unavailable before send")

        monkeypatch.setattr(Store, "mark_resume", fail_mark)
    else:
        real_hc = hc_tools.hc

        def unsent(argv, *args, **kwargs):
            if argv[0] == "send":
                return '{"sent":false}'
            return real_hc(argv, *args, **kwargs)

        monkeypatch.setattr(hc_tools, "hc", unsent)
    response, text = harness.call(
        session, "resume", {"name": "w1", "task": "review", "operation_id": "build:review:1"}
    )
    assert response["isError"], text
    assert admission.status() == before, "confirmed no-send must settle only the new generation"


@pytest.mark.spec("Idempotent recovery")
@pytest.mark.parametrize("failure", ["send-response-lost", "post-send-bind"])
def test_ambiguous_resume_retains_capacity_until_positive_reconciliation(
    managed_start, monkeypatch, failure
):
    harness, session, arguments = managed_start
    response, text = harness.call(session, "spawn", arguments)
    assert not response["isError"], text
    if failure == "send-response-lost":
        real_hc = hc_tools.hc

        def lose_response(argv, *args, **kwargs):
            answer = real_hc(argv, *args, **kwargs)
            if argv[0] == "send":
                raise hc_tools.ToolError("send timed out after delivery")
            return answer

        monkeypatch.setattr(hc_tools, "hc", lose_response)
    else:

        def fail_bind(*_args, **_kwargs):
            raise sqlite3.OperationalError("binding unavailable after send")

        monkeypatch.setattr(Store, "bind", fail_bind)
    response, text = harness.call(
        session, "resume", {"name": "w1", "task": "review", "operation_id": "build:review:1"}
    )
    assert response["isError"], text
    assert len(harness.runs("send")) == 1
    assert len(admission.status()["unresolved_operations"]) == 2, (
        "ambiguous sends keep their durable reservation"
    )
    with pytest.raises(admission.AdmissionError, match="logical-attempt-held"):
        admission.reserve(**request("replacement", attempt="review:2"))


@pytest.mark.spec("Idempotent recovery")
def test_stop_on_a_restarted_socket_cannot_settle_the_original_incarnation(managed_start):
    harness, session, arguments = managed_start
    response, text = harness.call(session, "spawn", arguments)
    assert not response["isError"], text
    before = admission.status()
    socket_path = session.env["HC_TERMINAL_SOCKET"]
    Path(socket_path).unlink()
    with socket.socket(socket.AF_UNIX) as restarted:
        restarted.bind(socket_path)
        response, text = harness.call(session, "stop", {"name": "w1"})
        assert not response["isError"], text
    assert admission.status() == before, (
        "a recycled terminal on another hc incarnation cannot prove the original work stopped"
    )
