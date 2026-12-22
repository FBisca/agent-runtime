"""Operator intent and cleared holds at the managed delegation boundary."""

import pytest
from agent_runtime import managed_admission as admission
from agent_runtime import managed_controls as controls
from test_managed_admission import ISSUE, request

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
