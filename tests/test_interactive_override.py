"""The operator's last word on the limits of an interactive assignment."""

import json
import re
import uuid
from dataclasses import replace

import pytest
from agent_runtime import interactive_channel, interactive_launch, ssh_approval
from agent_runtime import interactive_triage as interactive
from agent_runtime import managed_admission as admission
from agent_runtime import managed_controls as controls
from test_interactive_launch import run
from test_interactive_pi import ACCOUNT, MODEL, REPORT, Watching, prepared, sampled  # noqa: F401
from test_interactive_triage import (  # noqa: F401
    ID,
    Clock,
    Guest,
    age_the_reading,
    boot,
    change_the_organization,
    drain,
    ended,
    exhaust_a_window,
    fail_the_read,
    observe,
    open_a_day,
    operator,
    pause,
    provider,
    reach_the_daily_limit,
    reach_the_reserve,
    ready,
    remap_the_account,
    scoped,
    states,
)
from test_pilot_guest import stand_in  # noqa: F401
from test_triage_containment import MAC, machine  # noqa: F401

pytest_plugins = ["test_managed_admission"]
OVERRIDE = pytest.mark.spec("Operator override")
LIFETIME = pytest.mark.spec("Operator override lifetime")
pytestmark = pytest.mark.integration
PEERS = {"claude-code": "api.anthropic.com:443", "pi-openai": "chatgpt.com:443"}
OTHER = {"host": "github.com", "repository": "acme/app", "number": 8}


class Asked(list):
    """What each question said; `start` is what choosing the last one would have to match."""

    start = None


@pytest.fixture
def answer(monkeypatch):
    """The operator answers y in their own terminal; what each question said."""
    asked = Asked()

    def ask(subject, text, announce, **kwargs):
        asked.append(text)
        asked.start = kwargs["start"]
        return True

    monkeypatch.setattr(ssh_approval, "ask", ask)
    return asked


def approve(route="claude-code", assignment=ID):
    scope = replace(scoped(route), assignment_id=assignment)
    return interactive.review(lambda: scope, ssh=print)


def hold(grant, provider, guest=None, during=lambda held: None):  # noqa: F811
    """One whole assignment of `grant` against a stand-in guest and provider."""
    scope = grant.approved()
    guest = guest or Guest()
    with interactive.supervise(grant, stop=guest.stop, dial=provider.dial) as held:
        held.starting("triage-guest")
        held.require(scope["recipient"]["account"])
        held.dial(PEERS[scope["provider"]]).close()
        during(held)
        held.dial(PEERS[scope["provider"]]).close()
        held.ended()


def never_read(route, monkeypatch):
    with controls.control_database(write=True) as db:
        db.execute("UPDATE sampling SET sample=NULL,last_read_reason=NULL WHERE route=?", (route,))


def no_opening(route, monkeypatch):
    clock = Clock(monkeypatch)
    clock.now = (clock.now // 86400 + 1) * 86400 + 3600
    controls.configure_quota({route: {"daily_limit_percent": 15, "timezone": "UTC"}})
    observe(route)


def lose_a_supervisor(number):
    admission.admit_assignment(
        issue={**OTHER, "number": number},
        assignment_id=uuid.uuid4().hex,
        route="pi-openai",
        recipient={**controls.sampling_routes()["pi-openai"], "organization": None},
        fingerprint="sha256:held",
    )


def another_issue_runs(route, monkeypatch):
    lose_a_supervisor(8)


def the_issue_is_being_triaged(route, monkeypatch):
    lose_a_supervisor(7)


LIMITS = {
    "reserve": (reach_the_reserve, "weekly-reserve-reached"),
    "daily": (reach_the_daily_limit, "daily-limit-reached"),
    "exhausted": (exhaust_a_window, "allowance-exhausted"),
    "stale": (age_the_reading, "sample-stale"),
    "missing": (never_read, "no-sample"),
    "no-opening": (no_opening, "daily-baseline-missing"),
    "failed-read": (
        lambda route, _: controls.publish_observation(
            route, None, started_at=controls.time.time(), reason="collector-timeout"
        ),
        "latest-read-failed .collector-timeout.",
    ),
    "paused": (pause, "operator-paused"),
    "draining": (drain, "operator-draining"),
    "another-issue": (another_issue_runs, "issue-slot-held"),
    "same-issue": (the_issue_is_being_triaged, "logical-attempt-held"),
}


@OVERRIDE
@pytest.mark.spec("Provider parity")
@pytest.mark.parametrize("route", PEERS)
@pytest.mark.parametrize("arrange,reason", LIMITS.values(), ids=LIMITS)
def test_the_operator_runs_one_assignment_past_the_limit_it_names(  # noqa: PLR0913
    ready,  # noqa: F811
    operator,  # noqa: F811
    provider,  # noqa: F811
    answer,
    monkeypatch,
    route,
    arrange,
    reason,
):
    arrange(route, monkeypatch)

    hold(approve(route), provider)

    (shown,) = answer
    assert re.search(reason, shown), shown
    assert "for this assignment only" in shown and "run it anyway" in shown
    assert set(answer.start) == {"assignment", "issue", "provider", "limits"}
    assert re.search(reason, " ".join(answer.start["limits"].values())), "each limit is named"
    assert states(ID) == ["stopped"]


@OVERRIDE
def test_an_assignment_nothing_holds_is_offered_no_override(
    ready,  # noqa: F811
    provider,  # noqa: F811
    answer,
):
    hold(approve(), provider)
    assert "LIMITS" not in answer[0] and "anyway" not in answer[0]


@pytest.mark.spec("Start and review in Dispatcher")
@pytest.mark.parametrize("route", PEERS)
def test_only_a_private_run_that_nothing_holds_can_be_approved_by_choosing_it(
    ready,  # noqa: F811
    answer,
    capsys,
    route,
):
    approve(route)
    assert answer.start == {"assignment": ID, "issue": "acme/app#7", "provider": route}, "no limit"
    said = capsys.readouterr().out
    assert "owner@example.invalid" in said or "Account: local" in said
    assert "Approved in Dispatcher" in said and "Answer y" not in said, "what was approved is kept"

    interactive.review_check(route, scoped(route).model, scoped(route).effort, ssh=print)
    assert answer.start is None


@OVERRIDE
@pytest.mark.parametrize("spoil", [reach_the_reserve, age_the_reading, no_opening, never_read])
def test_a_limit_the_review_named_does_not_end_the_assignment(
    ready,  # noqa: F811
    provider,  # noqa: F811
    answer,
    monkeypatch,
    spoil,
):
    spoil("claude-code", monkeypatch)
    moved = []

    def during(held):
        # Readings go on lapsing, failing and rising, and midnight passes.
        clock = Clock(monkeypatch)
        for _ in range(3):
            later = clock.now + 40_000
            held._until = {"scope": later + 100, "eligibility": later + 100}
            clock.now = later
            held._read("eligibility", held._eligibility, 11)
            moved.append(held.lost)
        observe("claude-code", used=99)
        held._read("eligibility", held._eligibility, 11)

    hold(approve(), provider, during=during)
    assert moved == ["", "", ""]


@LIFETIME
@pytest.mark.parametrize("word", ["pause", "stop"])
@pytest.mark.parametrize("held_by", [pause, reach_the_reserve])
def test_the_operators_next_word_ends_an_overridden_assignment(
    ready,  # noqa: F811
    provider,  # noqa: F811
    answer,
    monkeypatch,
    held_by,
    word,
):
    held_by("claude-code", monkeypatch)
    guest = Guest()

    interactive.jobs.register(
        {"assignment_id": ID, "repository": "acme/app", "number": 7, "route": "claude-code"}, "t"
    )
    interactive.jobs.phase(ID, "investigating")

    def during(held):
        interactive.jobs.stop(ID) if word == "stop" else controls.operator_request(word)
        assert guest.stopped.wait(5), "the guest was not told to stop"
        held.require_open()

    with pytest.raises(
        interactive.Refused,
        match="operator-paused" if word == "pause" else "stopped from Dispatcher",
    ):
        hold(approve(), provider, guest, during)
    assert guest.times == 1


@LIFETIME
def test_the_next_assignment_has_every_limit_again(
    ready,  # noqa: F811
    operator,  # noqa: F811
    provider,  # noqa: F811
    answer,
    monkeypatch,
):
    reach_the_reserve("claude-code", monkeypatch)
    grant = approve()
    hold(grant, provider)
    with pytest.raises(controls.ControlError, match="assignment-already-started"):
        hold(grant, provider)
    operator.answers("approve acme/app#7")
    later = replace(scoped(), assignment_id="triage-later")
    with pytest.raises(controls.ControlError, match="weekly-reserve-reached"):
        hold(interactive.review(lambda: later), provider)


@LIFETIME
def test_status_names_the_limits_that_were_passed(
    ready,  # noqa: F811
    provider,  # noqa: F811
    answer,
    monkeypatch,
):
    pause("claude-code", monkeypatch)
    reach_the_reserve("claude-code", monkeypatch)
    for assignment in (ID, "triage-plain"):
        interactive.jobs.register(
            {"assignment_id": assignment, "repository": "acme/app", "number": 7, "route": "x"},
            "child",
        )
    hold(approve(), provider)
    listed = {
        job["assignment_id"]: job["passed_limits"]
        for job in controls.operator_request("status")["interactive_jobs"]
    }
    assert listed == {ID: "weekly-reserve-reached, operator-paused", "triage-plain": None}


def test_status_says_when_each_assignment_was_started(
    ready,  # noqa: F811
    provider,  # noqa: F811
    answer,
):
    for assignment in (ID, "triage-never-started"):
        interactive.jobs.register(
            {"assignment_id": assignment, "repository": "acme/app", "number": 7, "route": "x"},
            "child",
        )
    before = controls.time.time()
    hold(approve(), provider)
    listed = controls.operator_request("status")["interactive_jobs"]
    started = {job["assignment_id"]: job["started_at"] for job in listed}
    assert before <= started[ID] <= controls.time.time()
    assert started["triage-never-started"] is None


@OVERRIDE
def test_a_reading_of_another_account_is_no_limit_to_pass(
    ready,  # noqa: F811
    provider,  # noqa: F811
    answer,
    monkeypatch,
):
    pause("claude-code", monkeypatch)
    fail_the_read("claude-code", monkeypatch)
    with pytest.raises(controls.ControlError, match="identity-mismatch"):
        approve()
    assert answer == [], "an approval was asked for an account nobody confirmed"


@OVERRIDE
def test_a_change_of_who_is_billed_ends_it_whatever_limit_was_passed(
    ready,  # noqa: F811
    provider,  # noqa: F811
    answer,
    monkeypatch,
):
    reach_the_reserve("claude-code", monkeypatch)

    def during(held):
        change_the_organization("claude-code", monkeypatch)
        held._read("eligibility", held._eligibility, 11)
        held.require_open()

    with pytest.raises(interactive.Refused, match="organization-mismatched"):
        hold(approve(), provider, during=during)


@OVERRIDE
@pytest.mark.parametrize(
    "route,readings",
    [
        ("claude-code", [{"organization": "One"}, {"organization": "Another"}]),
        ("pi-openai", [{}, {"organization": "One"}]),  # its account is a personal one
    ],
)
def test_readings_after_a_review_without_any_still_say_who_is_billed(
    ready,  # noqa: F811
    provider,  # noqa: F811
    answer,
    monkeypatch,
    route,
    readings,
):
    never_read(route, monkeypatch)
    grant, seen = approve(route), []

    def during(held):
        for reading in readings:
            observe(route, **reading)
            held._read("eligibility", held._eligibility, 11)
            seen.append(held.lost)
        held.require_open()

    with pytest.raises(interactive.Refused, match="organization-mismatched"):
        hold(grant, provider, during=during)
    assert seen[0] == "" and seen[1], seen


@pytest.mark.spec("Supervised interactive assignment spending")
@pytest.mark.parametrize(
    "spoil,reason",
    [
        (reach_the_reserve, "weekly-reserve-reached"),
        (remap_the_account, "subscription-mismatched|changed|no-sample"),
    ],
)
def test_a_limit_the_review_did_not_name_still_ends_it(
    ready,  # noqa: F811
    provider,  # noqa: F811
    answer,
    monkeypatch,
    spoil,
    reason,
):
    another_issue_runs("claude-code", monkeypatch)

    def during(held):
        spoil("claude-code", monkeypatch)
        held._read("eligibility", held._eligibility, 11)
        held.require_open()

    with pytest.raises(interactive.Refused, match=reason):
        hold(approve(), provider, during=during)


@OVERRIDE
def test_another_accounts_guest_is_handed_nothing_past_any_limit(
    ready,  # noqa: F811
    provider,  # noqa: F811
    answer,
    monkeypatch,
):
    reach_the_reserve("claude-code", monkeypatch)
    grant = approve()
    with pytest.raises(interactive.Refused, match="account-mismatched"):
        with interactive.supervise(grant, stop=lambda: None, dial=provider.dial) as held:
            held.starting("triage-guest")
            held.require("another@example.invalid")


@OVERRIDE
@pytest.mark.usefixtures("pool")
def test_a_dialog_sets_no_limit_aside(operator, provider, monkeypatch):  # noqa: F811
    pause("claude-code", monkeypatch)
    with pytest.raises(controls.ControlError, match="operator-paused"):
        hold(interactive.review(scoped), provider)
    assert "anyway" not in operator.shown()[-1]


@pytest.fixture
def guest(prepared, monkeypatch):  # noqa: F811
    """The prepared Pi guest on a day no reading opened."""
    monkeypatch.setattr(interactive_channel, "Control", Watching)
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": "UTC"}})
    return prepared


def signed_in_as(**changes):
    return json.dumps({**REPORT, **changes})


@MAC
@OVERRIDE
@pytest.mark.spec("Pi handoff parity")
@pytest.mark.parametrize(
    "refused,refusal",
    [
        (signed_in_as(email="another@example.invalid"), "account-mismatched"),
        (signed_in_as(plan="team"), "plan-mismatched"),
        (signed_in_as(expires=1000), "login-expiring"),
    ],
    ids=["another-account", "workspace-plan", "expiring"],
)
def test_pis_sign_in_is_proven_whatever_limit_is_passed(
    guest,
    answer,
    operator,  # noqa: F811
    refused,
    refusal,
):
    guest.configure(report=refused)
    reservation, said = run(check(), b"\r\x03")
    assert reservation is None and refusal in said, said
    assert not any(word in said for word in ("@example.invalid", "team"))
    assert guest.received() == b"" and admission.status()["slots_held"] == 0

    guest.configure(report=signed_in_as(email=ACCOUNT.title(), plan=None))
    reservation, said = run(check(), b"\r\x03")
    assert said == "" and reservation
    assert "daily-baseline-missing" in answer[-1]
    assert guest.received().startswith(interactive_launch.CHECK_PROMPT.encode())


def check():
    return interactive.review_check("pi-openai", MODEL, "high", ssh=print)
