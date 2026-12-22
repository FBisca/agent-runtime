"""Operator intent and cleared holds at the managed delegation boundary."""

import socket
import sqlite3
from pathlib import Path

import pytest
from agent_runtime import hc_tools
from agent_runtime import managed_admission as admission
from agent_runtime import managed_controls as controls
from agent_runtime.dispatch_store import Store
from test_managed_admission import ISSUE, invoke, request
from test_managed_descendants import GONE

pytest_plugins = ["test_managed_descendants"]
pytestmark = pytest.mark.integration

OTHER_ISSUE = {**ISSUE, "number": 18}


def observe_weekly(used_percent):
    """A newer Claude reading, as an operator refresh would publish it."""
    now = controls.time.time()
    controls.publish_observation(
        "claude-code",
        {
            "provider": "claude",
            "account": "local",
            "observed_at": now,
            "short": {"used_percent": 10, "window_minutes": 300, "resets_at": now + 300},
            "weekly": {
                "used_percent": used_percent,
                "window_minutes": 10080,
                "resets_at": now + 604800,
            },
        },
        started_at=now,
    )


@pytest.mark.spec("Pause and drain semantics")
@pytest.mark.parametrize(
    "requester,verb", [("controller", "spawn"), ("controller", "resume"), ("sub", "spawn")]
)
def test_pause_withholds_the_next_review_without_interrupting_the_implementer(
    tree, requester, verb
):
    implementer = "sub" if requester == "sub" else "w1"
    tree.started(implementer, kind="lead" if implementer == "sub" else "worker")
    before = admission.status()
    controls.operator_request("pause")
    tree.become(requester)
    if verb == "spawn":
        response, text = tree.start("rev", step="review")
    else:
        response, text = tree.call(
            "resume", name=implementer, task="review", operation_id="build:review:1"
        )
    assert response["isError"] and "operator-paused" in text, (
        "pause must withhold a review: " + text
    )
    assert tree.launched() == [implementer]
    for effect in ("send", "kill", "rm"):
        assert not tree.harness.runs(effect), "pause must not touch the work in flight"
    assert admission.status() == before, "the implementer keeps its reservation"
    if implementer == "w1":
        tree.become("w1")
        response, text = tree.call("report", kind="complete", text="implemented")
        assert not response["isError"], "a paused implementer must still finish: " + text


@pytest.mark.spec("Pause and drain semantics")
def test_drain_admits_only_continuations_of_the_active_issue(tree):
    tree.started("sub", kind="lead")
    controls.operator_request("drain")
    with pytest.raises(admission.AdmissionError, match="operator-draining"):
        admission.reserve(**request("new-issue", issue=OTHER_ISSUE))
    tree.become("sub")
    response, text = tree.start("rev")
    assert not response["isError"], "drain must let the active issue's review start: " + text
    response, text = tree.call(
        "resume", name="rev", task="review again", operation_id="build:followup:1"
    )
    assert not response["isError"], "drain must let the active issue's worker resume: " + text
    response, text = tree.start("third")
    assert response["isError"] and "worker-slots-held" in text, "drain keeps the limit: " + text
    controls.configure_quota({"claude-code": {"reserve_percent": 95}})
    response, text = tree.call("resume", name="rev", task="once more", operation_id="build:held:1")
    assert response["isError"] and "reserve-reached" in text, "drain keeps quota holds: " + text
    assert len(tree.harness.runs("send")) == 1


@pytest.mark.spec("Pause and drain semantics")
def test_a_drained_issue_with_no_live_work_stays_stopped_until_resume(tree):
    tree.started("w1")
    controls.operator_request("drain")
    response, text = tree.harness.call(tree.session, "stop", {"name": "w1"})
    assert not response["isError"], text
    assert admission.status()["slots_held"] == 0
    observe_weekly(10)
    response, text = tree.start("w2", step="review")
    assert response["isError"] and "operator-draining" in text, (
        "a drained issue must not be re-entered: " + text
    )
    with pytest.raises(admission.AdmissionError, match="operator-draining"):
        admission.reserve(**request("new-issue", issue=OTHER_ISSUE))
    assert tree.launched() == ["w1"]
    assert controls.operator_request("status")["operator_intent"] == "draining"
    controls.operator_request("resume")
    tree.started("w2", step="after-resume")


@pytest.mark.spec("Safe return to work")
def test_recovered_quota_leaves_a_manual_pause_in_place(pool, monkeypatch):
    monkeypatch.setattr(controls, "dispatch_available", lambda: True)
    observe_weekly(90)
    controls.operator_request("pause")
    observe_weekly(10)
    status = controls.operator_request("status")
    assert status["providers"]["claude-code"]["quota"]["available"] is True
    assert status["operator_intent"] == "paused", "fresh quota must not lift a manual pause"
    with pytest.raises(admission.AdmissionError, match="operator-paused"):
        admission.reserve(**request("after-recovery"))
    assert admission.status()["slots_held"] == 0


@pytest.mark.spec("Safe return to work")
def test_a_fresh_sample_clears_a_sole_quota_hold_without_operator_resume(pool, monkeypatch):
    monkeypatch.setattr(controls, "dispatch_available", lambda: True)
    observe_weekly(90)
    with pytest.raises(admission.AdmissionError, match="weekly-reserve-reached"):
        admission.reserve(**request("held"))
    observe_weekly(10)
    refusal = None
    try:
        admission.reserve(**request("held"))
    except admission.AdmissionError as error:
        refusal = str(error)
    assert refusal is None, "a cleared quota hold needs no manual resume: %s" % refusal
    assert admission.status()["slots_held"] == 1


@pytest.mark.spec("Safe return to work")
def test_a_returning_issue_waits_while_another_holds_the_slot(pool, monkeypatch):
    monkeypatch.setattr(controls, "dispatch_available", lambda: True)
    waiting = admission.reserve(**request("waiting"))
    admission.release(waiting["assignment_id"], "waiting", evidence="stopped")
    other = admission.reserve(**request("other", issue=OTHER_ISSUE))
    before = admission.status()
    refusal = ""
    try:
        admission.reserve(**request("returning"))
    except admission.AdmissionError as error:
        refusal = str(error)
    assert "issue-slot-held" in refusal, "a returning issue must wait for capacity: " + refusal
    assert admission.status() == before
    admission.release(other["assignment_id"], "other", evidence="stopped")
    admission.reserve(**request("returning"))
    assert admission.status()["active_issue"] == ISSUE


def lookup(tree, capsys, operation_id):
    arguments = {"operation_id": operation_id}
    response, text = invoke(tree.harness, tree.session, "operation", arguments, "cli", capsys)
    assert not response["isError"], text
    return response["structuredContent"]


def lose_launch_reply(monkeypatch, error):
    """The fake server receives `hc run`; the client never learns what came of it."""
    real_run = hc_tools.run

    def run(argv, *args, **kwargs):
        answer = real_run(argv, *args, **kwargs)
        if argv[:2] == ["hc", "run"]:
            raise hc_tools.ToolError(error)
        return answer

    monkeypatch.setattr(hc_tools, "run", run)


def held_assignments():
    return [row["assignment_id"] for row in admission.status()["unresolved_operations"]]


def assert_held_guidance(text, name, *, recorded):
    (assignment,) = held_assignments()
    assert "stays held" in text and "Do not retry" in text, text
    assert assignment in text, "name the unresolved work: " + text
    assert "work on" not in text, "no launch argument is repeated: " + text
    for claim in ("was removed", "spawn it again", "new operation_id"):
        assert claim not in text, text
    assert ("stop name=%s" % name in text) is recorded, text
    assert ("operator" in text) is not recorded, text


@pytest.mark.spec("Idempotent recovery")
@pytest.mark.spec("Truthful managed recovery guidance")
@pytest.mark.parametrize(
    "kind,failure,recorded",
    [
        ("lead", "hc run timed out after 30s", False),
        ("lead", "cancelled", False),
        ("lead", "not-sent", True),
        ("worker", "hc run timed out after 30s", False),
        ("worker", "not-sent", True),
        ("lead", "echoed-command", False),
        ("worker", "echoed-command", False),
        ("lead", "echoed-command-unended", False),
    ],
    ids=[
        "lead-timeout",
        "lead-cancelled",
        "lead-unsent",
        "worker-timeout",
        "worker-unsent",
        "lead-echoed-command",
        "worker-echoed-command",
        "lead-echoed-command-unended",
    ],
)
def test_an_unconfirmed_launch_stays_held_and_never_advises_a_retry(
    tree, monkeypatch, capsys, kind, failure, recorded
):
    name = "sub" if kind == "lead" else "w1"
    if failure == "not-sent":
        tree.show(run={"out": '{"first_message":{"sent":false}}'})
    elif failure.startswith("echoed-command"):
        tree.show(run={"rc": 1, "err": "connection lost running: claude work on " + name})
        if failure.endswith("unended"):

            def full(*_args, **_kwargs):
                raise sqlite3.OperationalError("disk I/O error")

            monkeypatch.setattr(Store, "end_launch", full)
    else:
        lose_launch_reply(monkeypatch, failure)
    response, text = tree.start(name, kind=kind)
    assert response["isError"], text
    assert_held_guidance(text, name, recorded=recorded)
    if failure.endswith("unended"):
        assert "disk I/O error" in text, "the store failure stays diagnosable: " + text
    assert admission.status()["slots_held"] == 1
    found = lookup(tree, capsys, "build:%s:1" % name)
    assert found["state"] in ("pending", "unknown"), "the launch is not settled: %r" % found
    assert_held_guidance(found.get("reason", ""), name, recorded=recorded)
    launched = tree.launched()
    response, text = tree.start(name, kind=kind)
    assert not response["isError"], text
    replay = response["structuredContent"]
    assert replay["state"] == found["state"] and replay["reason"] == found["reason"], replay
    assert tree.launched() == launched


@pytest.mark.spec("Safe capacity release")
@pytest.mark.spec("Managed worker launch evidence")
@pytest.mark.parametrize("kind", ["lead", "worker"])
@pytest.mark.parametrize("recorded", [True, False], ids=["address-recorded", "address-unknown"])
def test_stopping_an_unconfirmed_launch_names_the_slot_it_cannot_confirm(
    tree, monkeypatch, capsys, recorded, kind
):
    name = "sub" if kind == "lead" else "w1"
    if recorded:
        tree.show(run={"out": '{"first_message":{"sent":false}}'})
    else:
        lose_launch_reply(monkeypatch, "hc run timed out after 30s")
    response, text = tree.start(name, kind=kind)
    assert response["isError"], text
    assignment = admission.status()["unresolved_operations"][0]["assignment_id"]
    tree.show(**{name: GONE})
    response, text = tree.call("stop", name=name)
    assert not response["isError"], text
    if recorded:
        assert admission.status()["slots_held"] == 0 and assignment not in text, (
            "the recorded terminal of the %s is confirmed gone: %s" % (kind, text)
        )
        found = lookup(tree, capsys, "build:%s:1" % name)
        assert found["state"] == "failed" and not found.get("address"), found
    else:
        assert admission.status()["slots_held"] == 1
        assert assignment in text and "no recorded address" in text, (
            "stop must not read as settled while the slot is held: " + text
        )
        assert not text.startswith("stopped ") and "operator" in text, (
            "nothing confirmed a stop: " + text
        )


def assert_inspection_only(text, assignment, reason):
    assert assignment in text and reason in text, "name the work and why: " + text
    assert "operator" in text, "direct the caller to inspection: " + text
    for promise in ("stop name=", "before retrying", "and retry", "new operation_id"):
        assert promise not in text, "no retry or release is promised: " + text
    assert "work on" not in text, "no launch argument is repeated: " + text


def lose_owner(tree, owner, replacement):
    """Make the hc server that started the held work another one, or none."""
    path = Path(tree.session.env["HC_TERMINAL_SOCKET"])
    path.unlink()
    if owner == "replaced":
        replacement.bind(str(path))


@pytest.mark.spec("Truthful managed recovery guidance")
@pytest.mark.parametrize("owner", ["replaced", "missing"])
@pytest.mark.parametrize("held", ["worker", "lead", "resume"])
def test_a_replay_without_the_original_owner_sends_the_held_work_to_the_operator(
    tree, monkeypatch, capsys, held, owner
):
    name = "sub" if held == "lead" else "w1"
    if held == "resume":
        tree.started(name)
        real_hc = hc_tools.hc

        def lose_send(argv, *args, **kwargs):
            if argv[0] == "send":
                raise hc_tools.ToolError("connection lost")
            return real_hc(argv, *args, **kwargs)

        monkeypatch.setattr(hc_tools, "hc", lose_send)
        before = held_assignments()
        operation_id = "build:review:1"
        replay = dict(tool="resume", name=name, task="work on review", operation_id=operation_id)
        response, text = tree.call(**replay)
    else:
        tree.show(run={"out": '{"first_message":{"sent":false}}'})
        before, operation_id = [], "build:%s:1" % name
        response, text = tree.start(name, kind=held)
    assert response["isError"], text
    (assignment,) = [found for found in held_assignments() if found not in before]
    launched, pool = tree.launched(), admission.status()
    with socket.socket(socket.AF_UNIX) as replacement:
        lose_owner(tree, owner, replacement)
        found = lookup(tree, capsys, operation_id)
        assert (found["state"], found["assignment_id"]) == ("unknown", assignment), found
        assert_inspection_only(found["reason"], assignment, "hc server")
        if held == "resume":
            response, text = tree.call(**replay)
        else:
            response, text = tree.start(name, kind=held)
    assert response["isError"], text
    assert_inspection_only(text, assignment, "hc server")
    assert tree.launched() == launched and admission.status() == pool


@pytest.mark.spec("Truthful managed recovery guidance")
@pytest.mark.parametrize("owner", ["replaced", "missing"])
@pytest.mark.parametrize("kind", ["worker", "lead"])
@pytest.mark.parametrize("answer", ["gone", "unreachable"])
def test_a_stop_without_the_original_owner_claims_nothing_and_offers_no_retry(
    tree, kind, owner, answer
):
    name = "sub" if kind == "lead" else "w1"
    tree.show(run={"out": '{"first_message":{"sent":false}}'})
    response, text = tree.start(name, kind=kind)
    assert response["isError"], text
    (assignment,) = held_assignments()
    effects = tree.effects()
    with socket.socket(socket.AF_UNIX) as replacement:
        lose_owner(tree, owner, replacement)
        unreachable = {"rc": 1, "err": "cannot connect to the hc server"}
        tree.show(**{name: GONE if answer == "gone" else unreachable})
        response, text = tree.call("stop", name=name)
    assert response["isError"] is (answer == "unreachable"), text
    assert_inspection_only(text, assignment, "hc server")
    assert not text.startswith("stopped "), "nothing confirmed a stop: " + text
    assert held_assignments() == [assignment] and tree.effects() == effects


@pytest.mark.spec("Truthful managed recovery guidance")
@pytest.mark.parametrize("kind", ["worker", "lead"])
def test_a_refused_stop_of_an_unaddressed_launch_names_the_held_work(tree, monkeypatch, kind):
    name = "sub" if kind == "lead" else "w1"
    lose_launch_reply(monkeypatch, "hc run timed out after 30s")
    response, text = tree.start(name, kind=kind)
    assert response["isError"], text
    (assignment,) = held_assignments()
    response, text = tree.call("stop", name=name)
    assert response["isError"], text
    assert_inspection_only(text, assignment, "no recorded address")
    assert held_assignments() == [assignment] and not tree.effects()

    def unreadable(*_args, **_kwargs):
        raise controls.ControlError("managed control storage is unavailable")

    monkeypatch.setattr(controls, "control_database", unreadable)
    response, text = tree.call("stop", name=name)
    assert response["isError"] and "captured" in text, "keep the refusal itself: " + text
    assert "operator" in text and "unavailable" in text, "say why nothing is listed: " + text
