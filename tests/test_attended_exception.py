"""The one attended readiness attempt over a daily discontinuity, on a frozen synthetic day."""

import json
import multiprocessing
import os
import signal
import sqlite3
import termios
import time
from contextlib import closing, suppress
from datetime import datetime
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
import test_managed_triage as base
from agent_runtime import managed_admission as admission
from agent_runtime import managed_controls as controls
from agent_runtime import managed_triage as triage
from agent_runtime import pilot_guest
from test_managed_triage import LOGIN, PACKET, SYNTHETIC, contain, states, vm

pytest_plugins = ["test_managed_triage"]
pytestmark = [pytest.mark.integration, pytest.mark.spec("Attended discontinuity exception")]

MADRID = ZoneInfo("Europe/Madrid")
MIDNIGHT = datetime(2026, 12, 23, tzinfo=MADRID).timestamp()
NOON = MIDNIGHT + 12 * 3600
LIMITS = {"daily_limit_percent": 15, "reserve_percent": 30, "timezone": "Europe/Madrid"}
EXAMPLE = triage.READINESS_PAYLOAD


def limits(**changes):
    controls.configure_quota({"claude-code": {**LIMITS, **changes}})


def sampled(max_age=300, account="local"):
    controls.configure_sampling(
        {"claude-code": {"provider": "claude", "account": account, "max_age_seconds": max_age}}
    )


def read(at, weekly=40, short=10, account="local", organization=None, organization_id=None):
    """A reading whose short window, as a real one does, outlives the freshness limit."""
    sample = {
        "provider": "claude",
        "account": account,
        "organization": organization,
        "organization_id": organization_id,
        "observed_at": at,
        "short": {"used_percent": short, "window_minutes": 300, "resets_at": at + 3600},
        "weekly": {"used_percent": weekly, "window_minutes": 10080, "resets_at": base.WEEK_ENDS},
    }
    controls.publish_observation("claude-code", sample, started_at=at)


def break_day(midnight=MIDNIGHT, max_age=300, account="local"):
    """A day lost to a discontinuity, as earlier versions stored it, and a fresh reading after."""
    now, reading = controls.time.time(), {"account": account}
    controls.configure_sampling({})  # nothing read before this survives
    sampled(max_age, account)
    read(midnight, **reading)
    read(now - 1, **{**reading, "weekly": 30})
    with controls.control_database(write=True) as db:
        row = db.execute("SELECT history FROM quota WHERE route='claude-code'").fetchone()
        lost = {"baseline": None, "baseline_at": None, "reason": "daily-discontinuity"}
        history = json.dumps({**json.loads(row[0]), **lost})
        db.execute("UPDATE quota SET history=? WHERE route='claude-code'", (history,))
    read(now, **{**reading, "weekly": 30})


@pytest.fixture
def attended_day(pool, monkeypatch):
    """Noon in Madrid on the exception's day, with a discontinuity and nothing else wrong."""
    clock = SimpleNamespace(now=NOON)
    monkeypatch.setattr(time, "time", lambda: clock.now)
    monkeypatch.setattr(base, "WEEK_ENDS", NOON + 3 * 86400)
    monkeypatch.setattr(pilot_guest, "ready", lambda: False, raising=False)
    monkeypatch.setattr(controls, "triage_available", lambda: True)
    limits()
    break_day()
    assert claude()["quota"]["reason"] == "daily-discontinuity"
    return clock


@pytest.fixture
def attended_guest(attended_day, monkeypatch):
    """A signed-in stand-in guest; holds what reached it."""
    asked: list[bytes] = []
    monkeypatch.setattr(triage, "effective_login", lambda _: dict(LOGIN))
    monkeypatch.setattr(base.containment, "boot_session", lambda: base.BOOT)
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))
    return asked


def claude():
    return controls.operator_request("status")["providers"]["claude-code"]


def recipient():
    """What the review shows: the account and, while the exception is offered, the day's evidence."""
    offered = triage.attended_exception()
    named = {"account": "local", "organization": None}
    return named if offered is None else {**named, "single_subscription": offered}


def attend(reviewed, typed=None, terminal=True):
    """The operator, at a synthetic terminal, answers the exception's own question."""
    prompts: list[str] = []

    def answer(prompt):
        prompts.append(prompt)
        return prompt.split("`")[1] if typed is None else typed

    with (
        mock.patch.object(os, "isatty", return_value=terminal),
        mock.patch.object(termios, "tcflush"),
        mock.patch("builtins.input", answer),
    ):
        return triage.consent_exception(reviewed), prompts


def admit(reviewed, payload=EXAMPLE):
    return triage.admit(
        issue=SYNTHETIC,
        evidence=triage.evidence_digest(payload),
        account=reviewed["account"],
        single_subscription=reviewed.get("single_subscription"),
    )


def run(permit, **changes):
    return contain(permit, approved=False, **{"payload": EXAMPLE, **changes})


def attempt():
    reviewed = recipient()
    assert attend(reviewed)[0]
    permit = admit(reviewed)
    run(permit)
    return permit


def used():
    with closing(sqlite3.connect(controls.state_path())) as db:
        return db.execute("SELECT count(*) FROM attended_exception").fetchone()[0] == 1


def next_day(clock):
    """A later day whose midnight reading proves the allowance again."""
    clock.now = NOON + 86400
    for at in (MIDNIGHT + 86400, clock.now):
        read(at, weekly=31)
    assert claude()["quota"]["state"] == "eligible"


def test_its_own_phrase_sends_the_fixed_example_once_and_proves_readiness_for_later(
    attended_day, attended_guest, monkeypatch, capsys
):
    stored = claude()["quota"]
    reviewed = recipient()
    approved, prompts = attend(reviewed)
    warning = capsys.readouterr().out
    permit = admit(reviewed)
    run(permit)

    assert approved and attended_guest == [EXAMPLE]
    assert "can exceed the 15 point daily allowance" in warning
    assert "consumed even if the attempt fails" in warning
    assert "send synthetic-example" not in prompts[0], "not the normal approval phrase"
    assert "only personal Claude subscription" in prompts[0]
    assert states() == {permit["assignment_id"]: "stopped"} and used()
    assert claude()["quota"] == stored, "the quota decision, limits and history stay as they were"

    triage.verify_readiness(permit["reservation_id"])
    with pytest.raises(admission.AdmissionError, match="daily-discontinuity"):
        triage.admit(issue=base.ISSUE, evidence=base.EVIDENCE, account="local")
    next_day(attended_day)
    later = {
        "account": "local",
        "organization": None,
        "single_subscription": controls.organization_evidence("claude-code"),
    }
    triage.require_pilot(later, list(triage.READINESS_COMMAND))
    contain(
        triage.admit(
            issue=base.ISSUE,
            evidence=base.EVIDENCE,
            account="local",
            single_subscription=later["single_subscription"],
        )
    )
    assert attended_guest == [EXAMPLE, PACKET]


@pytest.mark.parametrize(
    "typed",
    ["send synthetic-example/readiness-check#1", "verified", ""],
    ids=["send", "other", "none"],
)
def test_any_other_answer_starts_nothing_and_uses_nothing(attended_day, attended_guest, typed):
    reviewed = recipient()

    assert attend(reviewed, typed=typed)[0] is False
    with pytest.raises(admission.AdmissionError, match="daily-discontinuity"):
        admit(reviewed)

    assert attended_guest == [] and states() == {} and not used()


def test_only_a_plain_terminal_can_answer(attended_day, attended_guest, monkeypatch):
    reviewed = recipient()
    with pytest.raises(admission.AdmissionError, match="consent-unverified.*plain terminal"):
        attend(reviewed, terminal=False)
    monkeypatch.setattr(controls, "require_operator", base.REQUIRE_OPERATOR)
    monkeypatch.setattr(base.runtime, "ps_entry", lambda _pid: (1, "node /opt/bin/claude"))
    with pytest.raises(controls.ControlError, match="plain terminal"):
        attend(reviewed)


def another_day(clock):
    clock.now = NOON + 86400
    break_day(MIDNIGHT + 86400)


def aged(clock):
    break_day(max_age=900)
    clock.now = NOON + 301


def yesterdays_break(clock):
    """Just after midnight, the newest reading is still the broken one of the day before."""
    clock.now = MIDNIGHT - 5
    break_day(MIDNIGHT - 86400)
    clock.now = MIDNIGHT + 5


def failed_read(clock):
    clock.now += 1
    controls.publish_observation(
        "claude-code", None, started_at=clock.now, reason="collector-timeout"
    )


def signed_elsewhere(clock):
    clock.now += 1
    controls.publish_observation(
        "claude-code", None, started_at=clock.now, reason="identity-mismatch"
    )


def renamed_today(clock):
    for offset, name in ((-30, "One"), (-20, "Another")):
        read(clock.now + offset, organization=name)


def identified(clock):
    clock.now += 1
    read(clock.now, organization=base.ORG, organization_id=base.ORG_ID, weekly=30)


def used_up(window):
    def arrange(clock):
        clock.now += 1
        read(clock.now, **{"weekly": 30, window: 70})

    return arrange


def paused(clock):
    controls.operator_request("pause")


OTHERWISE = {
    "another-day": (another_day, "daily-discontinuity|organization-unverified"),
    "another-daily-limit": (lambda _: (limits(daily_limit_percent=16), break_day()), "15 point"),
    "another-reserve": (lambda _: limits(reserve_percent=29), "30 percent"),
    "another-timezone": (lambda _: (limits(timezone="UTC"), break_day(NOON - 3600)), "Madrid"),
    "older-than-300s": (aged, "300 seconds"),
    "yesterdays-reading": (yesterdays_break, "no reading of today"),
    "stale": (lambda clock: setattr(clock, "now", NOON + 301), "sample-stale"),
    "weekly-reserve": (used_up("weekly"), "weekly-reserve-reached"),
    "short-reserve": (used_up("short"), "short-reserve-reached"),
    "failed-read": (failed_read, "latest-read-failed"),
    "another-login": (signed_elsewhere, "subscription-mismatched"),
    "another-account": (
        lambda _: break_day(account="someone"),
        "subscription-mismatched",
    ),
    "paused": (paused, "operator-paused"),
    "names-conflict": (renamed_today, "organization-unverified"),
    "identified-organization": (identified, "organization-unverified"),
    "no-discontinuity": (lambda _: (limits(daily_limit_percent=14), limits()), "daily-baseline"),
}


@pytest.mark.parametrize("arrange,refusal", OTHERWISE.values(), ids=OTHERWISE)
def test_any_other_blocker_sends_nothing_and_leaves_the_exception_unused(
    attended_day, attended_guest, arrange, refusal
):
    arrange(attended_day)

    with pytest.raises(admission.AdmissionError, match=refusal):
        reviewed = recipient()
        if "single_subscription" in reviewed:
            attend(reviewed)
        permit = admit(reviewed)
        run(permit)

    assert attended_guest == [] and not used()
    assert "reserved" not in states().values()


def test_capacity_held_elsewhere_leaves_the_exception_unused(attended_day, attended_guest):
    reviewed = recipient()
    attend(reviewed)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(controls, "dispatch_available", lambda: True)
        # A general worker on Pi, whose own quota is untouched by Claude's broken day.
        controls.configure_sampling(
            {
                "claude-code": {"provider": "claude", "account": "local", "max_age_seconds": 300},
                "pi-openai": {"provider": "codex", "account": "local", "max_age_seconds": 300},
            }
        )
        controls.configure_quota({"claude-code": LIMITS, "pi-openai": {"reserve_percent": 20}})
        base.publish("pi-openai", attended_day.now)
        admission.reserve(**base.request("build", route="pi-openai"))

    with pytest.raises(admission.AdmissionError, match="issue-slot-held"):
        admit(reviewed)

    assert attended_guest == [] and not used()


CHANGES = {
    "paused": (paused, "operator-paused"),
    "reserve": (used_up("weekly"), "weekly-reserve-reached"),
    "failed-read": (failed_read, "latest-read-failed"),
    "names-conflict": (renamed_today, "organization-unverified"),
}


@pytest.mark.parametrize("change,refusal", CHANGES.values(), ids=CHANGES)
def test_a_change_before_the_claim_launches_nothing_and_uses_nothing(
    attended_day, attended_guest, change, refusal
):
    reviewed = recipient()
    attend(reviewed)
    permit = admit(reviewed)
    change(attended_day)

    with pytest.raises(admission.AdmissionError, match=refusal):
        run(permit)

    assert attended_guest == [] and not used()
    assert states() == {permit["assignment_id"]: "never-started"}


@pytest.mark.parametrize("change,refusal", CHANGES.values(), ids=CHANGES)
def test_a_change_while_the_guest_boots_withholds_the_example_and_consumes_it(
    attended_day, attended_guest, monkeypatch, change, refusal
):
    reviewed = recipient()
    attend(reviewed)
    permit = admit(reviewed)
    monkeypatch.setattr(
        pilot_guest,
        "_launch",
        vm("returns-ended", attended_guest, meanwhile=lambda: change(attended_day)),
    )

    with pytest.raises(admission.AdmissionError, match=refusal):
        run(permit)

    assert attended_guest == [] and used()
    assert states() == {permit["assignment_id"]: "stopped"}


@pytest.mark.parametrize("booting", [False, True], ids=["before-the-claim", "while-booting"])
def test_midnight_ends_it_while_the_reading_is_still_fresh(
    attended_day, attended_guest, monkeypatch, booting
):
    attended_day.now = MIDNIGHT + 86400 - 30
    break_day()
    reviewed = recipient()
    attend(reviewed)
    permit = admit(reviewed)

    def midnight():
        attended_day.now = MIDNIGHT + 86400 + 30

    if booting:
        launch = vm("returns-ended", attended_guest, meanwhile=midnight)
        monkeypatch.setattr(pilot_guest, "_launch", launch)
    else:
        midnight()
    with pytest.raises(admission.AdmissionError, match="daily-discontinuity"):
        run(permit)

    assert attended_guest == [] and used() is booting


@pytest.mark.parametrize(
    "login",
    [{"subscriptionType": "team"}, {"orgName": "Another"}, {"email": "someone"}],
    ids=["team-plan", "conflicting-organization", "another-account"],
)
def test_the_guests_login_is_held_to_the_days_evidence(
    attended_day, attended_guest, monkeypatch, login
):
    attended_day.now += 1
    read(attended_day.now, organization=base.ORG, weekly=30)
    monkeypatch.setattr(triage, "effective_login", lambda _: {**LOGIN, **login})

    with pytest.raises(admission.AdmissionError, match="login-unverified"):
        attempt()

    assert attended_guest == [] and used()


def test_it_opens_no_private_bytes_other_command_or_uncontained_worker(
    attended_day, attended_guest, monkeypatch, tmp_path
):
    reviewed = recipient()
    attend(reviewed)

    with pytest.raises(admission.AdmissionError, match="daily-discontinuity"):
        admit(reviewed, payload=PACKET)
    permit = admit(reviewed)
    with pytest.raises(admission.AdmissionError, match="exception-inapplicable.*fixed example"):
        run(permit, argv=["claude", "--print"])
    monkeypatch.setattr(controls, "rehearsal_available", lambda: True)
    attend(reviewed)
    permit = admit(reviewed)
    with pytest.raises(admission.AdmissionError, match="daily-discontinuity"):
        triage.supervise(
            permit, evidence=triage.evidence_digest(EXAMPLE), argv=["/bin/false"], timeout=5
        )

    assert attended_guest == [] and not used()


def lose_excepted(state, point):
    """A supervisor in its own process that answers, claims and is killed at `point`."""
    with (
        mock.patch.object(time, "time", return_value=NOON),
        base.elsewhere(state, "dies-" + point),
    ):
        attempt()


def upgraded(monkeypatch):
    base.upgrade(monkeypatch)
    base.restart(monkeypatch)


@pytest.mark.parametrize(
    "first",
    ["returns-ended", "fails-ended", "fails-claimed", "dies-claimed", "dies-started"],
)
def test_once_claimed_it_is_never_repeated(attended_day, attended_guest, pool, monkeypatch, first):
    reviewed = recipient()
    if first.startswith("dies-"):
        child = multiprocessing.get_context("spawn").Process(
            target=lose_excepted, args=(pool, first.removeprefix("dies-"))
        )
        child.start()
        child.join(timeout=10)
        assert child.exitcode == -signal.SIGKILL
        monkeypatch.setattr(base.containment, "boot_session", lambda: "a-later-boot")
        with closing(sqlite3.connect(controls.state_path())) as db:
            (held,) = db.execute("SELECT id FROM reservations WHERE state='reserved'").fetchone()
        triage.reconcile(held)
    else:
        monkeypatch.setattr(pilot_guest, "_launch", vm(first, attended_guest))
        with suppress(admission.AdmissionError):
            attempt()
    upgraded(monkeypatch)
    before = len(attended_guest)

    assert used()
    with pytest.raises(admission.AdmissionError, match="exception-spent"):
        recipient()
    with pytest.raises(admission.AdmissionError, match="exception-spent"):
        attend(reviewed)
    assert len(attended_guest) == before and "reserved" not in states().values()


def compete(state, barrier, results):
    asked: list[bytes] = []
    with (
        mock.patch.object(time, "time", return_value=NOON),
        base.elsewhere(state, "returns-ended", asked),
    ):
        reviewed = recipient()
        attend(reviewed)
        barrier.wait(timeout=10)
        while True:
            try:
                run(admit(reviewed))
            except admission.AdmissionError as error:
                if "logical-attempt-held" in str(error):
                    time.sleep(0.01)
                    continue
                results.put((len(asked), str(error)))
            else:
                results.put((len(asked), "sent"))
            return


def test_two_processes_that_both_answered_send_it_once(attended_day, pool):
    context = multiprocessing.get_context("spawn")
    barrier, results = context.Barrier(2), context.Queue()
    rivals = [context.Process(target=compete, args=(pool, barrier, results)) for _ in range(2)]
    try:
        for rival in rivals:
            rival.start()
        outcomes = sorted(results.get(timeout=15) for _ in rivals)
    finally:
        for rival in rivals:
            rival.join(timeout=10)
            if rival.is_alive():
                rival.kill()
                rival.join()
        results.close()

    assert [sent for sent, _ in outcomes] == [0, 1], outcomes
    assert "exception-spent" in outcomes[0][1], outcomes
