"""Managed recovery through the durable pool and fake terminal boundary."""

import socket
import sqlite3
from contextlib import nullcontext
from pathlib import Path

import pytest
from agent_runtime import hc_boundary, hc_tools, usage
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
                raise hc_tools.CommandNotStarted("cannot run hc: missing executable")
            return 1, "", '{"error":{"kind":"name_taken","message":"launch refused"}}'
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

        def changed_after_lookup(worker_id, *, assignment_id=None):
            route = real_route(worker_id, assignment_id=assignment_id)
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
@pytest.mark.parametrize(
    "failure", ["send-response-lost", "post-send-bind", "server-error-looks-like-missing-binary"]
)
def test_ambiguous_resume_retains_capacity_until_positive_reconciliation(
    managed_start, monkeypatch, failure
):
    harness, session, arguments = managed_start
    response, text = harness.call(session, "spawn", arguments)
    assert not response["isError"], text
    if failure != "post-send-bind":
        real_hc = hc_tools.hc

        def lose_response(argv, *args, **kwargs):
            answer = real_hc(argv, *args, **kwargs)
            if argv[0] == "send":
                message = (
                    "cannot run post-send bookkeeping"
                    if failure == "server-error-looks-like-missing-binary"
                    else "send timed out after delivery"
                )
                raise hc_tools.ToolError(message)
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
    replay, text = harness.call(
        session, "resume", {"name": "w1", "task": "review", "operation_id": "build:review:1"}
    )
    assert not replay["isError"], text
    found = replay["structuredContent"]
    assert found["state"] in ("pending", "unknown"), "a held send is not settled: %r" % found
    assert "stays held" in found["reason"] and "stop name=w1" in found["reason"], found
    assert "new operation_id" not in found["reason"], found
    assert len(harness.runs("send")) == 1


@pytest.mark.spec("Idempotent recovery")
@pytest.mark.parametrize("restart_at", ["before-request", "after-kill"])
def test_stop_on_a_restarted_socket_cannot_settle_the_original_incarnation(
    managed_start, monkeypatch, restart_at
):
    harness, session, arguments = managed_start
    response, text = harness.call(session, "spawn", arguments)
    assert not response["isError"], text
    before = admission.status()
    socket_path = session.env["HC_TERMINAL_SOCKET"]
    real_hc = hc_tools.hc
    with socket.socket(socket.AF_UNIX) as restarted:

        def replace_socket():
            Path(socket_path).unlink()
            restarted.bind(socket_path)

        def restart_after_kill(argv, *args, **kwargs):
            answer = real_hc(argv, *args, **kwargs)
            if argv[0] == "kill":
                replace_socket()
            return answer

        if restart_at == "before-request":
            replace_socket()
        else:
            monkeypatch.setattr(hc_tools, "hc", restart_after_kill)
        response, text = harness.call(session, "stop", {"name": "w1"})
        assert not harness.runs("rm"), "an unrelated server incarnation must never receive remove"
        assert len(harness.runs("kill")) == (1 if restart_at == "after-kill" else 0)
        assert response["isError"], text
    assert admission.status() == before, (
        "a recycled terminal on another hc incarnation cannot prove the original work stopped"
    )


@pytest.mark.spec("Safe capacity release")
def test_retried_stop_cannot_settle_a_new_spawn_before_its_first_effect(managed_start, monkeypatch):
    harness, session, arguments = managed_start
    first, text = harness.call(session, "spawn", arguments)
    assert not first["isError"], text
    stopped, text = harness.call(session, "stop", {"name": "w1"})
    assert not stopped["isError"], text
    snapshots = []
    real_run, real_hc = hc_tools.run, hc_tools.hc

    def old_terminal_gone(argv, *args, **kwargs):
        if argv[0] == "get" and argv[1] in ("w1", first["structuredContent"]["address"]):
            raise hc_tools.ToolError('{"error":{"kind":"not_found"}}')
        return real_hc(argv, *args, **kwargs)

    def stop_before_launch(argv, *args, **kwargs):
        if argv[:2] == ["hc", "run"]:
            before = admission.status()
            with monkeypatch.context() as patch:
                patch.setattr(hc_tools, "hc", old_terminal_gone)
                retry, text = harness.call(session, "stop", {"name": "w1"})
            assert not retry["isError"], text
            snapshots.append((before, admission.status()))
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(hc_tools, "run", stop_before_launch)
    current, text = harness.call(
        session, "spawn", dict(arguments, operation_id="build:implementation:2")
    )
    assert not current["isError"], text
    assert len(snapshots) == 1
    assert snapshots[0][1] == snapshots[0][0], (
        "old-terminal absence must not settle an unlaunched generation"
    )
    assert (
        Store(session.env).assignment_info(current["structuredContent"]["assignment_id"])["state"]
        == "bound"
    )


@pytest.mark.spec("Idempotent recovery")
@pytest.mark.parametrize("returncode", [-9, 1], ids=["killed-client", "transport-error"])
def test_nonzero_launch_without_positive_refusal_keeps_uncertain_authority(
    managed_start, monkeypatch, returncode
):
    harness, session, arguments = managed_start
    real_run = hc_tools.run

    def lose_launch_reply(argv, *args, **kwargs):
        answer = real_run(argv, *args, **kwargs)
        if argv[:2] == ["hc", "run"]:
            return returncode, "", ""
        return answer

    monkeypatch.setattr(hc_tools, "run", lose_launch_reply)
    response, text = harness.call(session, "spawn", arguments)
    assert response["isError"], text
    assert len(harness.runs("run")) == 1, (
        "the fake server started the worker before losing its reply"
    )
    held = admission.status()
    assert held["slots_held"] == 1, "nonzero process exit is not positive proof of no launch"
    assignment = held["unresolved_operations"][0]["assignment_id"]
    assert Store(session.env).assignment_info(assignment)["state"] == "pending"
    with pytest.raises(admission.AdmissionError, match="issue-slot-held"):
        admission.reserve(**request("replacement", issue={**ISSUE, "number": 18}))


@pytest.mark.spec("Idempotent recovery")
def test_pool_loss_before_resume_admission_still_settles_the_transferred_claim(
    managed_start, monkeypatch
):
    harness, session, arguments = managed_start
    first, text = harness.call(session, "spawn", arguments)
    assert not first["isError"], text
    registrations, reads = [], []
    real_register = Store.register

    def unavailable(*_args, **_kwargs):
        reads.append(True)
        raise controls.ControlError("managed control storage is unavailable; restore its access")

    def register_then_lose_pool(store, *args, **kwargs):
        identity = real_register(store, *args, **kwargs)
        registrations.append(identity)
        monkeypatch.setattr(controls, "control_database", unavailable)
        return identity

    with monkeypatch.context() as patch:
        patch.setattr(Store, "register", register_then_lose_pool)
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
    assert response["isError"], text
    store = Store(session.env)
    assert store.assignment_info(registrations[0]["assignment_id"])["state"] == "failed", (
        "pool loss before admission must not strand registered work"
    )
    actor = store.actor(hc_tools.hc_server(session.env), "t0", None, session.state["identity"][1])
    task = store.task(actor, "list", {})["tasks"][0]
    assert task["assignment_id"] == first["structuredContent"]["assignment_id"]
    assert len(reads) == 1, "no reservation was made, so failure cleanup must not reopen the pool"
    assert not harness.runs("send")


def replay_with_recreated_pool(harness, session, verb, args):
    path = controls.state_path()
    saved = path.with_name(path.name + ".original")
    path.rename(saved)
    try:
        controls.operator_request("resume")
        return harness.call(session, verb, args)
    finally:
        path.unlink(missing_ok=True)
        saved.rename(path)


def assert_release_recovers(harness, session, verb, args, effect, arguments):
    replay, text = harness.call(session, verb, args)
    assert not replay["isError"], text
    expected = 1 if effect == "resume-unsent" else 0
    held = admission.status()
    assert len(held["unresolved_operations"]) == expected, (
        "durable no-effect proof must reclaim each generation after storage recovers"
    )
    assert held["slots_held"] == expected
    if effect.startswith("spawn"):
        fresh, text = harness.call(
            session, "spawn", dict(arguments, operation_id="build:implementation:2")
        )
        assert not fresh["isError"], text
        before = admission.status()
        replay, text = harness.call(session, verb, args)
        assert not replay["isError"], text
        assert admission.status() == before, (
            "replayed release proof must not settle the replacement"
        )


@pytest.mark.spec("Safe capacity release")
@pytest.mark.parametrize(
    "effect", ["spawn-refused", "spawn-missing", "spawn-authority-missing", "resume-unsent", "stop"]
)
def test_release_failure_cannot_skip_local_assignment_and_task_settlement(
    managed_start, monkeypatch, effect
):
    harness, session, arguments = managed_start
    if effect in ("resume-unsent", "stop"):
        first, text = harness.call(session, "spawn", arguments)
        assert not first["isError"], text
    real_run, real_hc = hc_tools.run, hc_tools.hc
    original_pool = controls.control_database

    def unavailable(*_args, **_kwargs):
        if effect == "spawn-authority-missing":
            return nullcontext(None)
        raise controls.ControlError("managed control storage is unavailable; restore its access")

    def refuse_spawn(argv, *args, **kwargs):
        if argv[:2] == ["hc", "run"]:
            monkeypatch.setattr(controls, "control_database", unavailable)
            if effect == "spawn-missing":
                raise hc_tools.CommandNotStarted("cannot run hc: missing executable")
            return 1, "", '{"error":{"kind":"name_taken"}}'
        return real_run(argv, *args, **kwargs)

    def lose_pool(argv, *args, **kwargs):
        if argv[0] == "send":
            monkeypatch.setattr(controls, "control_database", unavailable)
            return '{"sent":false}'
        answer = real_hc(argv, *args, **kwargs)
        if argv[0] == "rm":
            monkeypatch.setattr(controls, "control_database", unavailable)
        return answer

    with monkeypatch.context() as patch:
        patch.setattr(hc_tools, "run", refuse_spawn)
        patch.setattr(hc_tools, "hc", lose_pool)
        if effect.startswith("spawn"):
            verb, args, key = "spawn", arguments, arguments["operation_id"]
        elif effect == "resume-unsent":
            key = "build:review:1"
            verb, args = (
                "resume",
                {
                    "name": "w1",
                    "task": "review",
                    "task_id": arguments["task_id"],
                    "operation_id": key,
                },
            )
        else:
            verb, args, key = "stop", {"name": "w1"}, arguments["operation_id"]
        response, text = harness.call(session, verb, args)
    assert response["isError"], text
    if effect != "spawn-authority-missing":
        assert "unavailable" in text
    store = Store(session.env)
    operation = store.operation(hc_tools.operation_owner(session.env, "t0"), key)
    assert operation["state"] == "failed", "release failure must not bypass local settlement"
    actor = store.actor(hc_tools.hc_server(session.env), "t0", None, session.state["identity"][1])
    task = store.task(actor, "list", {})["tasks"][0]
    if effect == "resume-unsent":
        assert task["assignment_id"] == first["structuredContent"]["assignment_id"]
    else:
        assert (task["status"], task["owner"]) == ("pending", None)
    monkeypatch.setattr(controls, "control_database", original_pool)
    missing = (
        replay_with_recreated_pool(harness, session, verb, args)
        if effect == "spawn-authority-missing"
        else None
    )
    assert_release_recovers(harness, session, verb, args, effect, arguments)
    if missing is not None:
        assert missing[0]["isError"] and "reservation" in missing[1], missing[1]
    assert not admission.release(
        operation["assignment_id"],
        operation["worker_id"],
        evidence="stopped" if effect == "stop" else "never-started",
        require_authority=True,
    ), "a proven prior settlement remains idempotent"


@pytest.mark.spec("Last safe boundary")
@pytest.mark.parametrize(
    "prior,backend,model",
    [
        ("stopped", "claude", None),
        ("never-started", "pi", "openai-codex/gpt-test"),
        ("legacy", "claude", None),
    ],
)
def test_released_history_does_not_pin_a_new_launch_or_its_continuations(
    managed_start, monkeypatch, prior, backend, model
):
    harness, session, arguments = managed_start
    if prior == "never-started":
        real_run = hc_tools.run

        def no_binary(argv, *args, **kwargs):
            if argv[:2] == ["hc", "run"]:
                raise hc_tools.CommandNotStarted("cannot run hc: missing executable")
            return real_run(argv, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(hc_tools, "run", no_binary)
            response, text = harness.call(session, "spawn", arguments)
        assert response["isError"], text
    else:
        response, text = harness.call(session, "spawn", arguments)
        assert not response["isError"], text
        if prior == "legacy":
            with sqlite3.connect(controls.state_path()) as db:
                db.execute("ALTER TABLE reservations DROP COLUMN subscription")
                db.execute("PRAGMA user_version=5")
            controls.operator_request("resume")
        response, text = harness.call(session, "stop", {"name": "w1"})
        assert not response["isError"], text
    assert admission.status()["slots_held"] == 0
    if backend == "claude":
        remap_subscription()
    fresh = dict(arguments, cli=backend, operation_id="build:implementation:2")
    if model is not None:
        fresh["model"] = model
    response, text = harness.call(session, "spawn", fresh)
    assert not response["isError"], (
        "a released incarnation cannot pin a fresh qualified spawn: " + text
    )
    resumed, text = harness.call(
        session, "resume", {"name": "w1", "task": "review", "operation_id": "build:review:2"}
    )
    assert not resumed["isError"], (
        "continuations must use the current incarnation, not historical routes: " + text
    )
    assert len(harness.runs("send")) == 1
    assert admission.status()["slots_held"] == 1


@pytest.mark.spec("Idempotent recovery")
def test_fresh_spawn_cannot_reuse_a_worker_with_unresolved_incarnation(managed_start):
    harness, session, arguments = managed_start
    response, text = harness.call(session, "spawn", arguments)
    assert not response["isError"], text
    before = admission.status()
    competing = dict(arguments, operation_id="build:another-assignment:1")
    competing.pop("task_id")
    response, text = harness.call(session, "spawn", competing)
    assert response["isError"], (
        "a fresh spawn must not share an unresolved worker incarnation's slot"
    )
    assert len(harness.runs("run")) == 1
    assert admission.status() == before


@pytest.mark.spec("Safe capacity release")
def test_missing_reused_name_checks_each_historical_terminal_independently(
    managed_start, monkeypatch
):
    harness, session, arguments = managed_start
    first, text = harness.call(session, "spawn", arguments)
    assert not first["isError"], text
    stopped, text = harness.call(session, "stop", {"name": "w1"})
    assert not stopped["isError"], text
    real_hc = hc_tools.hc

    def replacement_address(argv, *args, **kwargs):
        if argv[:2] == ["get", "w1"]:
            return '{"name":"w1","address":"replacement-terminal","parent":"t0","status":"idle"}'
        return real_hc(argv, *args, **kwargs)

    monkeypatch.setattr(hc_tools, "hc", replacement_address)
    second, text = harness.call(
        session, "spawn", dict(arguments, operation_id="build:implementation:2")
    )
    assert not second["isError"], text
    assert second["structuredContent"]["address"] != first["structuredContent"]["address"]
    probed = []

    def already_gone(argv, *args, **kwargs):
        if argv[0] == "get" and argv[1] in (
            "w1",
            first["structuredContent"]["address"],
            "replacement-terminal",
        ):
            probed.append(argv[1])
            raise hc_tools.ToolError('{"error":{"kind":"not_found"}}')
        return real_hc(argv, *args, **kwargs)

    monkeypatch.setattr(hc_tools, "hc", already_gone)
    stopped, text = harness.call(session, "stop", {"name": "w1"})
    assert not stopped["isError"], text
    assert admission.status()["slots_held"] == 0, (
        "released history must not hide the exited current incarnation"
    )
    assert "replacement-terminal" in probed
    admission.reserve(**request("replacement-issue", issue={**ISSUE, "number": 18}))


@pytest.mark.spec("Safe capacity release")
@pytest.mark.parametrize("pause", ["lookup", "dispatch-recorded"])
def test_stopped_continuation_cannot_send_to_a_new_incarnation_after_lookup(
    managed_start, monkeypatch, pause
):
    harness, session, arguments = managed_start
    first, text = harness.call(session, "spawn", arguments)
    assert not first["isError"], text
    real_continuation, real_hc = Store.managed_continuation, hc_tools.hc
    real_mark = Store.mark_resume
    replacement, send_targets, old_assignments = [], [], []

    def new_terminal(argv, *args, **kwargs):
        if replacement and argv[:2] == ["get", "w1"]:
            return '{"name":"w1","address":"new-pi-terminal","parent":"t0","status":"idle"}'
        if argv[0] == "send":
            send_targets.append(argv[1])
            if replacement and argv[1] == first["structuredContent"]["address"]:
                raise hc_tools.ToolError('{"error":{"kind":"not_found"}}')
        return real_hc(argv, *args, **kwargs)

    def replace_original():
        stopped, text = harness.call(session, "stop", {"name": "w1"})
        assert not stopped["isError"], text
        replacement.append(None)
        fresh, text = harness.call(
            session,
            "spawn",
            dict(
                arguments,
                cli="pi",
                model="openai-codex/gpt-test",
                operation_id="build:replacement:1",
            ),
        )
        assert not fresh["isError"], text
        replacement[0] = fresh["structuredContent"]

    def replace_after_lookup(store, identity, address):
        continuation = real_continuation(store, identity, address)
        old_assignments.append(identity["assignment_id"])
        if pause == "lookup":
            replace_original()
        return continuation

    def replace_after_dispatch(store, *args, **kwargs):
        real_mark(store, *args, **kwargs)
        if pause == "dispatch-recorded":
            replace_original()

    monkeypatch.setattr(hc_tools, "hc", new_terminal)
    monkeypatch.setattr(Store, "managed_continuation", replace_after_lookup)
    monkeypatch.setattr(Store, "mark_resume", replace_after_dispatch)
    response, text = harness.call(
        session,
        "resume",
        {"name": "w1", "task": "old Claude review", "operation_id": "build:late-review:1"},
    )
    assert not harness.runs("send"), (
        "an already stopped continuation cannot authorize a task for its replacement"
    )
    assert response["isError"], text
    held = admission.status()
    assert held["slots_held"] == 1
    assert [row["assignment_id"] for row in held["unresolved_operations"]] == [
        replacement[0]["assignment_id"]
    ]
    assert held["unresolved_operations"][0]["route"] == "pi-openai"
    assert send_targets == (
        [first["structuredContent"]["address"]] if pause == "dispatch-recorded" else []
    )
    store = Store(session.env)
    store.bind(
        old_assignments[0], first["structuredContent"]["address"], hc_tools.hc_server(session.env)
    )
    with pytest.raises(StoreError, match="stale"):
        store.publish(
            hc_tools.hc_server(session.env),
            first["structuredContent"]["address"],
            "t0",
            old_assignments[0],
            "late completion",
            "complete",
        )
    assert (
        real_continuation(store, replacement[0], replacement[0]["address"])
        == replacement[0]["assignment_id"]
    )
    assert not admission.release(
        old_assignments[0], replacement[0]["worker_id"], evidence="stopped"
    )
    assert admission.status() == held


@pytest.mark.spec("Safe capacity release")
@pytest.mark.parametrize("observed", ["captured", "unverified", "replacement"])
def test_delayed_managed_stop_cannot_kill_a_reused_name(managed_start, monkeypatch, observed):
    harness, session, arguments = managed_start
    first, text = harness.call(session, "spawn", arguments)
    assert not first["isError"], text
    old_address = first["structuredContent"]["address"]
    real_hc = hc_tools.hc
    phase, replacement, touched = ["original"], [], []

    def replaced_during_lookup(argv, *args, **kwargs):
        if argv[:2] == ["get", "w1"]:
            if phase[0] == "replacement":
                return '{"name":"w1","address":"new-stop-terminal","parent":"t0","status":"idle"}'
            answer = real_hc(argv, *args, **kwargs)
            if phase[0] == "original":
                phase[0] = "interleaving"
                stopped, text = harness.call(session, "stop", {"name": "w1"})
                assert not stopped["isError"], text
                phase[0] = "replacement"
                fresh, text = harness.call(
                    session, "spawn", dict(arguments, operation_id="build:implementation:2")
                )
                assert not fresh["isError"], text
                replacement.append(fresh["structuredContent"])
                if observed == "unverified":
                    return '{"name":"w1","parent":"t0","status":"idle"}'
                if observed == "replacement":
                    return (
                        '{"name":"w1","address":"new-stop-terminal","parent":"t0","status":"idle"}'
                    )
            return answer
        if replacement and argv[0] in ("kill", "rm"):
            if argv[1] in ("w1", "new-stop-terminal"):
                touched.append(argv[1])
            if argv[1] == old_address:
                raise hc_tools.ToolError('{"error":{"kind":"not_found"}}')
        return real_hc(argv, *args, **kwargs)

    monkeypatch.setattr(hc_tools, "hc", replaced_during_lookup)
    stopped, text = harness.call(session, "stop", {"name": "w1"})
    assert not touched, (
        "a delayed stop must never resolve its destructive effects through the reused name"
    )
    if observed == "unverified":
        assert stopped["isError"] and "address" in text, text
    elif observed == "replacement":
        assert stopped["isError"] and "captured" in text, text
    else:
        assert not stopped["isError"], text
    held = admission.status()
    assert [row["assignment_id"] for row in held["unresolved_operations"]] == [
        replacement[0]["assignment_id"]
    ]
    assert (
        Store(session.env).managed_continuation(replacement[0], replacement[0]["address"])
        == replacement[0]["assignment_id"]
    )


@pytest.mark.spec("Safe capacity release")
def test_recreated_dispatch_store_keeps_verified_managed_stop_ownership(managed_start):
    harness, session, arguments = managed_start
    Store(session.env).path.unlink()
    fresh = dict(arguments)
    fresh.pop("task_id")
    started, text = harness.call(session, "spawn", fresh)
    assert not started["isError"], text
    assert admission.status()["slots_held"] == 1
    stopped, text = harness.call(session, "stop", {"name": "w1"})
    assert not stopped["isError"], text
    assert admission.status()["slots_held"] == 0, (
        "either verified durable authority must retain managed stop ownership"
    )


@pytest.mark.spec("Idempotent recovery")
@pytest.mark.parametrize("restart_at", ["before-request", "worker-lookup", "before-send"])
def test_managed_resume_refuses_a_detected_server_change_without_resending(
    managed_start, monkeypatch, restart_at
):
    harness, session, arguments = managed_start
    first, text = harness.call(session, "spawn", arguments)
    assert not first["isError"], text
    before = admission.status()
    real_hc, real_mark = hc_tools.hc, Store.mark_resume
    changed = []
    with socket.socket(socket.AF_UNIX) as restarted:

        def replace_socket():
            Path(session.env["HC_TERMINAL_SOCKET"]).unlink()
            restarted.bind(session.env["HC_TERMINAL_SOCKET"])
            changed.append(True)

        def get_from_original(argv, *args, **kwargs):
            answer = real_hc(argv, *args, **kwargs)
            if restart_at == "worker-lookup" and not changed and argv[:2] == ["get", "w1"]:
                replace_socket()
            return answer

        def mark_then_restart(store, *args, **kwargs):
            real_mark(store, *args, **kwargs)
            if restart_at == "before-send" and not changed:
                replace_socket()

        monkeypatch.setattr(hc_boundary, "hc", get_from_original)
        monkeypatch.setattr(hc_tools, "hc", get_from_original)
        monkeypatch.setattr(Store, "mark_resume", mark_then_restart)
        resume = {"name": "w1", "task": "review", "operation_id": "build:review:1"}
        if restart_at == "before-request":
            replace_socket()
        response, text = harness.call(session, "resume", resume)
        assert changed, "the socket replacement must actually occur"
        assert not harness.runs("send"), (
            "server replacement cannot inherit the original send destination"
        )
        assert response["isError"] and "server" in text, text
        assert admission.status() == before, "only the new proven-unsent reservation may be settled"
        replay, text = harness.call(session, "resume", resume)
        if restart_at == "before-request":
            assert not replay["isError"] and replay["structuredContent"]["state"] == "failed", text
        else:
            assert replay["isError"], text
        assert not harness.runs("send"), (
            "an incarnation mismatch must not turn a retry into a resend"
        )
        assert admission.status() == before
