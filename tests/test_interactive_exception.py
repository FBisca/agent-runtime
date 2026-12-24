"""The one attended Pi readiness check over a missing daily baseline, on a frozen synthetic day."""

import json
import os
import sys
import time
from datetime import datetime
from functools import partial
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from agent_runtime import agent_runtime as runtime
from agent_runtime import interactive_launch, interactive_pi
from agent_runtime import interactive_triage as interactive
from agent_runtime import managed_admission as admission
from agent_runtime import managed_controls as controls
from test_interactive_launch import private_grant, run
from test_interactive_pi import ACCOUNT, MODEL, REPORT, Watching, prepared  # noqa: F401
from test_interactive_triage import (  # noqa: F401
    Provider,
    boot,
    concurrently,
    ended,
    legacy_claims,
    operator,
    provider,
)
from test_managed_triage import restart, upgrade
from test_pilot_guest import stand_in  # noqa: F401
from test_triage_containment import MAC, machine  # noqa: F401

pytest_plugins = ["test_managed_admission"]
pytestmark = [pytest.mark.integration, pytest.mark.spec("Attended missing-baseline exception")]

DAY = "2026-12-24"
MIDNIGHT = datetime(2026, 12, 24, tzinfo=ZoneInfo("Europe/Madrid")).timestamp()
NOON = MIDNIGHT + 12 * 3600
NEXT_DAY = MIDNIGHT + 86400
WEEK_ENDS = NOON + 3 * 86400
LIMITS = {"daily_limit_percent": 15, "reserve_percent": 30, "timezone": "Europe/Madrid"}
PHRASE = "exceed the daily allowance on 2026-12-24"
REQUIRE_OPERATOR = controls.require_operator


def limits(**changes):
    controls.configure_quota({"pi-openai": {**LIMITS, **changes}})


def read(at, weekly=40, short=10, account=ACCOUNT, organization=None, organization_id=None):
    """A reading whose short window, as a real one does, outlives the freshness limit."""
    sample = {
        "provider": "codex",
        "account": account,
        "organization": organization,
        "organization_id": organization_id,
        "observed_at": at,
        "short": {"used_percent": short, "window_minutes": 300, "resets_at": at + 3600},
        "weekly": {"used_percent": weekly, "window_minutes": 10080, "resets_at": WEEK_ENDS},
    }
    controls.publish_observation("pi-openai", sample, started_at=at)


def open_late(max_age=300):
    """A day whose first reading is the one taken now, so that nothing shows how it opened."""
    controls.configure_sampling({})  # nothing read before this survives
    controls.configure_sampling(
        {"pi-openai": {"provider": "codex", "account": ACCOUNT, "max_age_seconds": max_age}}
    )
    limits()
    read(time.time())


@pytest.fixture
def clock(monkeypatch):
    """Noon in Madrid on the exception's day."""
    clock = SimpleNamespace(now=NOON)
    monkeypatch.setattr(time, "time", lambda: clock.now)
    return clock


@pytest.fixture
def sampled(clock, pool):
    """What `prepared` and every case here start from: a missing baseline and nothing else wrong."""
    open_late()
    assert quota()["reason"] == "daily-baseline-missing"


@pytest.fixture
def day(sampled, boot, operator):  # noqa: F811
    answering(operator)


@pytest.fixture
def guest(prepared, operator, monkeypatch):  # noqa: F811
    """The prepared Pi guest, whose client connects to the provider as soon as it can."""
    monkeypatch.setattr(interactive_pi, "Control", Watching)
    answering(operator)
    return prepared


def answering(operator):  # noqa: F811
    """The operator gives each dialog the phrase it asks for."""
    operator.path.write_text(
        f"#!{sys.executable}\n"
        "import json, os, re, sys\n"
        f"with open({str(operator.seen)!r}, 'a') as log:\n"
        "    log.write(json.dumps([sys.argv[-1], sorted(os.environ)]) + '\\n')\n"
        "print(re.findall('`(.+?)`', sys.argv[-1])[-1])\n",
        encoding="utf-8",
    )


def quota():
    return controls.operator_request("status")["providers"]["pi-openai"]["quota"]


def approve(route="pi-openai", model=MODEL):
    return interactive.review_check(route, model, "high")


def rows(table):
    with controls.control_database() as db:
        assert db is not None
        return db.execute("SELECT * FROM %s" % table).fetchall()


def used():
    return bool(rows("interactive_exception"))


def reservations():
    with controls.control_database() as db:
        assert db is not None
        return [row[0] for row in db.execute("SELECT state FROM reservations")]


def hold(grant, provider, during=lambda held: None):  # noqa: F811
    """One launch of `grant` against a stand-in guest and provider; returns its channel."""
    with interactive.supervise(grant, stop=lambda: None, dial=provider.dial) as held:
        held.starting("triage-guest")
        during(held)
        held.require(ACCOUNT)
        held.dial("chatgpt.com:443").close()
        held.ended()
    return held


@MAC
def test_its_own_phrase_launches_the_fixed_check_once_and_proves_readiness_for_later(
    guest,
    operator,  # noqa: F811
    boot,  # noqa: F811
    clock,
    provider,  # noqa: F811
):
    decided, legacy = quota(), legacy_claims()
    grant = approve()
    (shown,) = operator.shown()

    reservation, said = run(grant, b"PRIVATE\r\x03")

    assert said == ""
    assert "can exceed the 15 point daily allowance" in shown
    assert "consumed even if the check fails" in shown
    assert f"`{PHRASE}`" in shown and "`check pi-openai`" not in shown
    prompt, follow_up = interactive_launch.CHECK_PROMPT, interactive_launch.CHECK_FOLLOW_UP
    assert guest.received() == f"{prompt}\0{follow_up}\r\x03".encode()
    assert rows("interactive_exception") == [(1, DAY, reservation)]
    assert reservations() == ["stopped"]
    assert quota() == decided, "the quota decision, limits and history stay as they were"
    assert legacy_claims() == legacy and rows("interactive_trial") == []

    interactive.verify_check(reservation)
    with pytest.raises(controls.ControlError, match="daily-baseline-missing"):
        hold(private_grant(operator), provider)
    assert rows("interactive_trial") == []
    clock.now = NEXT_DAY + 3600
    for at in (NEXT_DAY, clock.now):
        read(at, weekly=41)
    hold(private_grant(operator), provider)
    assert len(rows("interactive_trial")) == 1


@pytest.mark.parametrize("answer", ["check pi-openai", "", "an-agent"])
def test_any_other_answer_starts_nothing_and_uses_nothing(
    day,
    operator,  # noqa: F811
    monkeypatch,
    answer,
):
    operator.answers(answer)
    if answer == "an-agent":
        operator.answers(PHRASE)
        monkeypatch.setattr(controls, "require_operator", REQUIRE_OPERATOR)
        monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "node /opt/bin/claude"))

    with pytest.raises(interactive.Refused, match="consent-unverified"):
        approve()

    assert reservations() == [] and not used()


def another_day(offset):
    def arrange(clock):
        clock.now += offset
        open_late()

    return arrange


def aged(clock):
    open_late(max_age=900)
    clock.now += 301


def yesterdays_reading(clock):
    """Just after midnight, the newest reading is still the one of the day before."""
    clock.now = MIDNIGHT - 5
    open_late()
    clock.now = MIDNIGHT + 5


def stale(clock):
    clock.now += 301


def later(**reading):
    def arrange(clock):
        clock.now += 1
        read(clock.now, **reading)

    return arrange


def failed(reason):
    def arrange(clock):
        clock.now += 1
        controls.publish_observation("pi-openai", None, started_at=clock.now, reason=reason)

    return arrange


def named_earlier(clock):
    """The current reading names nobody, but an earlier one of the day did."""
    read(clock.now - 3600, organization="Acme")


def paused(_):
    controls.operator_request("pause")


def drained(_):
    controls.operator_request("drain")


OTHERWISE = {
    "the-day-before": (another_day(-86400), "daily-baseline-missing"),
    "the-day-after": (another_day(86400), "daily-baseline-missing"),
    "another-daily-limit": (lambda _: limits(daily_limit_percent=16), "15 point"),
    "another-reserve": (lambda _: limits(reserve_percent=29), "30 percent"),
    "another-timezone": (lambda _: limits(timezone="Europe/Paris"), "Madrid"),
    "older-than-300s": (aged, "300 seconds"),
    "yesterdays-reading": (yesterdays_reading, "no reading of today"),
    "stale": (stale, "sample-stale"),
    "weekly-reserve": (later(weekly=70), "weekly-reserve-reached"),
    "short-reserve": (later(short=70), "short-reserve-reached"),
    "discontinuity": (later(weekly=30), "daily-discontinuity"),
    "failed-read": (failed("collector-timeout"), "latest read failed"),
    "another-login": (failed("identity-mismatch"), "latest read failed"),
    "named-now": (later(organization="Acme"), "organization-unverified"),
    "named-earlier": (named_earlier, "organization-unverified"),
    "identified": (later(organization="Acme", organization_id="1"), "organization-unverified"),
    "paused": (paused, "operator-paused"),
    "draining": (drained, "operator-draining"),
}


@pytest.mark.parametrize("arrange,refusal", OTHERWISE.values(), ids=OTHERWISE)
def test_any_other_blocker_starts_nothing_and_uses_nothing(
    day,
    clock,
    provider,  # noqa: F811
    arrange,
    refusal,
):
    arrange(clock)

    with pytest.raises(controls.ControlError, match=refusal):
        hold(approve(), provider)

    assert provider.asked == [] and not used()
    assert reservations() == []


def test_the_claude_route_and_a_proven_day_take_nothing_from_it(
    day,
    operator,  # noqa: F811
    provider,  # noqa: F811
):
    with controls.control_database(write=True) as db:  # Claude's day lacks its baseline too
        for table in ("sampling", "quota"):
            db.execute(f"DELETE FROM {table} WHERE route='claude-code'")
            columns = "config,sample,last_started_at,last_read_reason,conflict_at"
            columns = columns if table == "sampling" else "config,history"
            db.execute(
                f"INSERT INTO {table} (route,{columns}) "
                f"SELECT 'claude-code',{columns} FROM {table} WHERE route='pi-openai'"
            )
    with pytest.raises(controls.ControlError, match="daily-baseline-missing"):
        hold(approve("claude-code", "claude-sonnet-5-6"), provider)
    assert reservations() == []

    open_late()
    controls.configure_quota({"pi-openai": {"reserve_percent": 30}})
    hold(approve(), provider)

    assert not any(PHRASE in shown for shown in operator.shown())
    assert reservations() == ["stopped"] and not used()


@pytest.mark.parametrize("tags", [["excepted"], ["excepted", "synthetic"]], ids="+".join)
def test_a_private_grant_mistakenly_tagged_for_it_is_refused_as_without_it(
    day,
    operator,  # noqa: F811
    provider,  # noqa: F811
    tags,
):
    grant = private_grant(operator)
    for tag in tags:
        setattr(grant, tag, True)

    with pytest.raises(controls.ControlError, match="daily-baseline-missing"):
        hold(grant, provider)

    assert provider.asked == [] and reservations() == []
    assert not used() and rows("interactive_trial") == []


CHANGES = {
    "paused": (paused, "operator-paused"),
    "reserve": (later(weekly=70), "weekly-reserve-reached"),
    "failed-read": (failed("collector-timeout"), "latest read failed"),
    "discontinuity": (later(weekly=30), "daily-discontinuity"),
    "named": (later(organization="Acme"), "organization-unverified"),
    "aged": (stale, "sample-stale"),
    "midnight": (lambda clock: setattr(clock, "now", NEXT_DAY + 5), "daily-baseline-missing"),
}


def just_before_midnight(clock):
    clock.now = NEXT_DAY - 30
    open_late()


@pytest.mark.parametrize("change,refusal", CHANGES.values(), ids=CHANGES)
def test_a_change_before_the_launch_claim_starts_nothing_and_uses_nothing(
    day,
    clock,
    provider,  # noqa: F811
    monkeypatch,
    change,
    refusal,
):
    just_before_midnight(clock)
    grant = approve()
    claim = grant.claim
    monkeypatch.setattr(grant, "claim", lambda given: (claim(given), change(clock)))

    with pytest.raises(controls.ControlError, match=refusal):
        hold(grant, provider)

    assert provider.asked == [] and not used()
    assert reservations() == ["never-started"]


@pytest.mark.parametrize("change,refusal", CHANGES.values(), ids=CHANGES)
def test_a_change_while_it_runs_cuts_the_channel_and_consumes_it(
    day,
    clock,
    provider,  # noqa: F811
    change,
    refusal,
):
    just_before_midnight(clock)

    def during(held):
        connection = held.dial("chatgpt.com:443")
        connection.settimeout(10)
        change(clock)
        assert ended(connection)

    with pytest.raises(interactive.Refused, match=refusal + "|eligibility-lapsed"):
        hold(approve(), provider, during)

    assert used() and rows("interactive_check")[0][-1] == "claimed"


def signed_in_as(**changes):
    return lambda guest, clock: guest.configure(report=json.dumps({**REPORT, **changes}))


@MAC
@pytest.mark.parametrize(
    "spoil,refusal",
    [
        (signed_in_as(email="another@example.invalid"), "login-mismatched"),
        (signed_in_as(plan="team"), "login-mismatched"),
        (signed_in_as(expires=1000), "login-expiring"),
    ],
    ids=["another-account", "workspace-plan", "expiring"],
)
def test_the_guests_own_sign_in_is_proven_without_the_missing_opening(guest, clock, spoil, refusal):
    spoil(guest, clock)

    reservation, said = run(approve(), b"\r\x03")

    assert reservation is None and refusal in said, said
    assert guest.received() == b"" and used()
    assert admission.status()["slots_held"] == 0


def never_started(grant, provider):  # noqa: F811
    with interactive.supervise(grant, stop=lambda: None, dial=provider.dial):
        pass


def failing(grant, provider):  # noqa: F811
    def fail(held):
        held.ended()
        raise interactive.Refused("the session failed")

    with pytest.raises(interactive.Refused, match="session failed"):
        hold(grant, provider, fail)


def killed(grant, provider):  # noqa: F811
    if not (pid := os.fork()):
        try:
            with interactive.supervise(grant, stop=lambda: None, dial=provider.dial):
                os._exit(0)
        finally:
            os._exit(1)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0


@pytest.mark.parametrize("first", [hold, never_started, failing, killed])
def test_once_claimed_it_is_never_repeated(
    day,
    operator,  # noqa: F811
    provider,  # noqa: F811
    monkeypatch,
    first,
):
    answered = approve()
    first(approve(), provider)
    before = len(provider.asked)
    for held in admission.status()["unresolved_operations"]:
        interactive.managed_triage.reconcile(held["reservation_id"])

    with pytest.raises(controls.ControlError, match="exception-spent"):
        hold(answered, provider)
    upgrade(monkeypatch)
    restart(monkeypatch)
    dialogs = len(operator.shown())
    with pytest.raises(controls.ControlError, match="exception-spent"):
        approve()

    assert len(operator.shown()) == dialogs, "a spent exception was offered again"
    assert len(provider.asked) == before and len(rows("interactive_exception")) == 1


def test_two_processes_that_both_hold_an_approval_launch_it_once(day):
    grants = [approve(), approve()]

    def attempt(grant):
        while True:
            try:
                hold(grant, Provider())
            except controls.ControlError as error:
                if "logical-attempt-held" in str(error):  # the other one is still running
                    continue
                return str(error)
            return "launched"

    said = concurrently(*(partial(attempt, grant) for grant in grants))
    outcomes = sorted(said, key=lambda outcome: outcome != "launched")

    assert outcomes[0] == "launched" and "exception-spent" in outcomes[1], outcomes
    assert len(rows("interactive_exception")) == 1
