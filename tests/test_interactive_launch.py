"""The launcher of an interactive readiness check, against each route's offline guest and
provider peers."""

import os
import threading
import time
from functools import partial
from types import SimpleNamespace

import pytest
from agent_runtime import interactive_channel, interactive_launch, interactive_pi, pilot_guest
from agent_runtime import interactive_triage as interactive
from agent_runtime import managed_admission as admission
from agent_runtime import managed_controls as controls
from agent_runtime import triage_containment as containment
from interactive_agents import agent  # noqa: F401
from test_interactive_pi import Watching
from test_interactive_triage import CLICK, operator, states  # noqa: F401
from test_managed_triage import policy, publish
from test_pilot_guest import stand_in  # noqa: F401
from test_triage_containment import MAC, machine  # noqa: F401

pytest_plugins = ["test_managed_admission"]
pytestmark = pytest.mark.integration

VERIFICATION = pytest.mark.spec("Separate interactive verification")
BOUNDARY = pytest.mark.spec("Inactive live triage boundary")
SPENDING = pytest.mark.spec("Supervised interactive assignment spending")
PRIVATE = b"triage acme/app#7 with PRIVATE-EVIDENCE"
# What a launch takes from its supervised channel besides `starting`.
SUPERVISED = ("dial", "ended", "require", "organization", "passed_organization", "personal")


def approve(operator, agent):  # noqa: F811
    operator.answers(CLICK)
    return interactive.review_check(agent.provider, agent.model, "high")


def private_grant(operator, agent):  # noqa: F811
    """An approval of a private scope, which this launcher has no use for."""
    scope = interactive.Scope(
        assignment_id="triage-private",
        repository="acme/app",
        number=7,
        issue={"state": "open"},
        provider=agent.provider,
        model=agent.model,
        effort="high",
        recipient={**controls.sampling_routes()[agent.provider], "organization": None},
        revisions=(("acme/app", "1" * 40),),
    )
    operator.answers("approve acme/app#7")
    return interactive.review(lambda: scope)


def run(grant, typed, launch=interactive_launch.check):
    """A launch at a terminal of its own where `typed` is all that is ever typed."""
    keys, keyboard = os.pipe()
    os.write(keyboard, typed)
    os.close(keyboard)
    screen, shown = os.pipe()
    try:
        return launch(grant, terminal=(keys, shown), timeout=10), ""
    except controls.ControlError as error:
        return None, str(error)
    finally:
        for descriptor in (keys, shown, screen):
            os.close(descriptor)


@pytest.fixture
def guest(agent, operator, monkeypatch):  # noqa: F811
    """The prepared guest, whose client connects to the provider as soon as it can."""
    monkeypatch.setattr(interactive_channel, "Control", Watching)
    return agent.machine


@MAC
@VERIFICATION
@SPENDING
def test_a_check_gives_the_client_only_the_fixed_prompt_and_follow_up_on_its_supervised_channel(
    guest,
    operator,  # noqa: F811
    agent,  # noqa: F811
):
    grant = approve(operator, agent)

    reservation, said = run(grant, PRIVATE + b"\r" + PRIVATE + b"\r\x03")

    assert said == ""
    prompt, follow_up = interactive_launch.CHECK_PROMPT, interactive_launch.CHECK_FOLLOW_UP
    assert prompt and follow_up
    # Each Enter after the first, and every other key but Ctrl+C, is dropped.
    assert guest.received() == f"{prompt}\0{follow_up}\r\x03".encode()
    # Its own reservation, settled on the record of the VM the channel was given.
    assert states(grant.approved()["assignment_id"]) == ["stopped"]
    operator.answers(CLICK)
    interactive.verify_check(reservation)  # only a supervised hand-over and dial can be verified


@MAC
@BOUNDARY
@VERIFICATION
@pytest.mark.parametrize("offered", ["private-grant", "check-grant", "unprepared-guest"])
def test_a_launcher_takes_only_its_own_kind_of_grant_of_a_prepared_route(
    guest,
    operator,  # noqa: F811
    monkeypatch,
    agent,  # noqa: F811
    offered,
):
    launch = interactive_launch.check
    if offered == "private-grant":
        grant, reason = private_grant(operator, agent), "not-a-readiness-check"
    elif offered == "check-grant":  # a synthetic approval cannot carry a private task
        grant, reason = approve(operator, agent), "not-an-assignment"
        launch = partial(interactive_launch.investigate, task=PRIVATE.decode(), serve=dict)
    else:
        grant = approve(operator, agent)
        monkeypatch.setattr(pilot_guest, "_volume", lambda name: None)
        reason = "guest-unprepared"

    reservation, said = run(grant, b"\r\x03", launch)

    assert reservation is None and reason in said, said
    assert states(grant.approved()["assignment_id"]) == []
    assert "create" not in guest.calls()


def another_account(agent, monkeypatch):  # noqa: F811
    """A guest signed in elsewhere, past the launcher's own look at its sign-in."""
    monkeypatch.setattr(interactive_pi, "_unproven", lambda *_: None)
    agent.machine.configure(report=agent.report(email="another@example.invalid"))


def paused_while_booting(agent, monkeypatch):  # noqa: F811
    launch = agent.module._launch

    def paused(*args, channel, **kwargs):
        def start(name):
            channel.starting(name)
            controls.operator_request("pause")

        held = {name: getattr(channel, name) for name in SUPERVISED}
        return launch(*args, channel=SimpleNamespace(starting=start, **held), **kwargs)

    monkeypatch.setattr(agent.module, "_launch", paused)


@MAC
@SPENDING
@pytest.mark.parametrize(
    ("spoil", "reason"),
    [(another_account, "account-mismatched"), (paused_while_booting, "operator-paused")],
    ids=["guest-account", "paused"],
)
def test_nothing_is_sent_unless_the_channel_accepts_the_guest_at_the_handoff(
    guest,
    operator,  # noqa: F811
    monkeypatch,
    spoil,
    reason,
    agent,  # noqa: F811
):
    grant = approve(operator, agent)
    spoil(agent, monkeypatch)

    reservation, said = run(grant, b"\r\x03")

    assert reservation is None and reason in said, said
    assert guest.received() == b""
    assert admission.status()["slots_held"] == 0


@MAC
@SPENDING
def test_a_guest_the_pool_has_no_start_record_of_reaches_no_provider(
    guest,
    operator,  # noqa: F811
    stand_in,  # noqa: F811
    monkeypatch,  # noqa: F811
    agent,  # noqa: F811
):
    launch = agent.module._launch

    def unrecorded(*args, channel, **kwargs):
        held = {name: getattr(channel, name) for name in SUPERVISED}
        channel = SimpleNamespace(starting=lambda name: None, **held)
        return launch(*args, channel=channel, **kwargs)

    monkeypatch.setattr(agent.module, "_launch", unrecorded)
    grant = approve(operator, agent)

    reservation, said = run(grant, b"\r\x03")

    assert stand_in.asked == [] and stand_in.received == [], said


@MAC
@SPENDING
def test_a_launched_check_whose_guest_is_not_proven_gone_stays_held(guest, operator, agent):  # noqa: F811
    guest.configure(report=agent.report(), vm="survives")
    grant = approve(operator, agent)

    reservation, said = run(grant, b"\r\x03")

    assert reservation is None and "termination-unproven" in said, said
    # Never released as never started: the guest was asked for and nothing shows it exited.
    assert states(grant.approved()["assignment_id"]) == ["reserved"]
    assert admission.status()["slots_held"] == 1


@MAC
@VERIFICATION
@pytest.mark.parametrize(
    ("typed", "status", "reason"),
    [(b"\x03", 0, "follow-up-unsent"), (b"\r\x03", 1, "check-failed")],
    ids=["no-follow-up", "client-failed"],
)
def test_a_check_that_did_not_finish_properly_proves_nothing(
    guest,
    operator,  # noqa: F811
    typed,
    status,
    reason,
    agent,  # noqa: F811
):
    guest.configure(report=agent.report(), status=status)
    grant = approve(operator, agent)

    reservation, said = run(grant, typed)

    assert reservation is None and reason in said, said
    (held,) = admission_ids(grant)
    operator.answers(CLICK)
    with pytest.raises(interactive.Refused, match="check-unproven"):
        interactive.verify_check(held)


@MAC
@pytest.mark.spec("Connected interactive investigation")
def test_nothing_is_answered_once_the_channel_closed(guest, operator, monkeypatch, agent):  # noqa: F811
    reservation, _ = run(approve(operator, agent), b"\r\x03")
    operator.answers(CLICK)
    interactive.verify_check(reservation)
    stopped, asked, answered = threading.Event(), [], []

    class Signalling(interactive_channel.Control):
        def stop(self, reason):
            super().stop(reason)
            stopped.set()

    def serve(request):
        """The operator pauses while this is being read, and the supervisor ends the session."""
        asked.append(request)
        controls.operator_request("pause")
        assert stopped.wait(15)
        return {"evidence": ["read before the end"]}

    def asking_twice(task, *, control, channel, **kwargs):
        channel.require(agent.account)
        answered.extend(control.reads(number) for number in (1, 2))
        raise containment.ContainmentError(control.reason)

    monkeypatch.setattr(interactive_channel, "Control", Signalling)
    monkeypatch.setattr(agent.module, "_launch", asking_twice)
    launch = partial(interactive_launch.investigate, task=PRIVATE.decode(), serve=serve)

    reservation, said = run(private_grant(operator, agent), b"", launch)

    assert reservation is None and "operator-paused" in said, said
    assert (asked, answered) == ([1], [None, None])


@MAC
@VERIFICATION
@pytest.mark.spec("Provider parity")
def test_nothing_is_answered_before_the_guest_was_accepted(
    guest,
    operator,  # noqa: F811
    monkeypatch,
    agent,  # noqa: F811
):
    reservation, _ = run(approve(operator, agent), b"\r\x03")
    operator.answers(CLICK)
    interactive.verify_check(reservation)
    asked = []

    def asking_early(task, *, control, **kwargs):
        assert control.reads({"tool": "triage_read"}) is None
        raise containment.ContainmentError(control.reason)

    monkeypatch.setattr(agent.module, "_launch", asking_early)
    launch = partial(interactive_launch.investigate, task=PRIVATE.decode(), serve=asked.append)

    reservation, said = run(private_grant(operator, agent), b"", launch)

    assert reservation is None and "not-handed-over" in said, said
    assert asked == []


ONE = {"organization": "One", "organization_id": "org-one"}
OTHER = {"organization": "Other", "organization_id": "org-other"}


@MAC
@pytest.mark.spec("Confined native Claude conversation")
@pytest.mark.parametrize("daily", [15, None], ids=["daily-policy", "reserve-only"])
@pytest.mark.parametrize(
    "readings, login, accepted",
    [
        ((OTHER, OTHER), {"orgId": "org-one"}, False),
        ((ONE, OTHER), {"orgId": "org-one"}, False),
        ((ONE, {**ONE, "organizations_disagree": True}), {"orgId": "org-one"}, False),
        (({}, {"organization": "Other"}), {"orgName": "One"}, False),
        ((ONE, ONE), {"orgId": "org-one", "orgName": "One, renamed"}, True),
        ((ONE, ONE), {}, True),
    ],
    ids=["another", "another-since", "conflicting", "another-name", "same", "not-given"],
)
@pytest.mark.parametrize("agent", ["claude-code"], indirect=True)
def test_a_claude_guest_of_another_organization_receives_nothing(
    guest,
    operator,  # noqa: F811
    agent,  # noqa: F811
    readings,
    login,
    accepted,
    daily,
):
    given = {"organization": None, "organization_id": None}
    rules = policy() if daily else policy(daily_limit_percent=None, timezone=None)
    controls.configure_quota({agent.provider: rules})
    for ago, reading in zip((1, 0), readings, strict=True):
        publish(agent.provider, time.time() - ago, account=agent.account, **{**given, **reading})
    guest.configure(report=agent.report(**login))

    reservation, said = run(approve(operator, agent), b"\r\x03")

    assert bool(guest.received()) == accepted, said
    assert bool(reservation) == accepted, said
    if not accepted:
        assert "organization-mismatched" in said and "org-" not in said, said


def admission_ids(grant):
    with controls.control_database() as db:
        query = "SELECT id FROM reservations WHERE assignment_id=?"
        return [row[0] for row in db.execute(query, (grant.approved()["assignment_id"],))]
