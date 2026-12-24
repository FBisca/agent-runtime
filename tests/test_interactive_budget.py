"""Pi's two-session test budget over a missing daily baseline, on a frozen synthetic day."""

import json
import os
import sys
import time
import uuid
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
from test_pilot_guest import stand_in, status  # noqa: F401
from test_triage_containment import MAC, machine  # noqa: F401

pytest_plugins = ["test_managed_admission"]
pytestmark = [pytest.mark.integration, pytest.mark.spec("Synthetic test budget")]

MIDNIGHT = datetime(2026, 12, 24, tzinfo=ZoneInfo("Europe/Madrid")).timestamp()
NOON = MIDNIGHT + 12 * 3600
NEXT_DAY = MIDNIGHT + 86400
WEEK_ENDS = NOON + 3 * 86400
LIMITS = {"daily_limit_percent": 15, "reserve_percent": 30, "timezone": "Europe/Madrid"}
# The one row the exception of #619 left in a pool.
HISTORY = (1, "2026-12-24", "spent-before-anything-was-sent")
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
    """A missing opening after a policy change, not a clean first-ever observation."""
    controls.configure_sampling({})  # nothing read before this survives
    controls.configure_sampling(
        {"pi-openai": {"provider": "codex", "account": ACCOUNT, "max_age_seconds": max_age}}
    )
    controls.configure_quota({"pi-openai": {"reserve_percent": 30}})
    read(time.time() - 1)
    limits()
    read(time.time())


@pytest.fixture
def clock(monkeypatch):
    """Noon in Madrid."""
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
    """The prepared Pi guest, whose relay is tried once it is open and again once the client has
    started; `prepared.connected` keeps what both were answered."""
    converse, prepared.connected = interactive_pi._converse, []

    def started(*given, control, **kwargs):
        prepared.connected += [control.answers["chatgpt.com:443"]]
        prepared.connected += [status(control.relay.port, "chatgpt.com:443").split()[1]]
        return converse(*given, control=control, **kwargs)

    monkeypatch.setattr(interactive_pi, "Control", Watching)
    monkeypatch.setattr(interactive_pi, "_converse", started)
    answering(operator)
    return prepared


def answering(operator):  # noqa: F811
    """The operator types the phrase a dialog asks for, and otherwise clicks Approve."""
    operator.path.write_text(
        f"#!{sys.executable}\n"
        "import json, os, re, sys\n"
        f"with open({str(operator.seen)!r}, 'a') as log:\n"
        "    log.write(json.dumps([sys.argv[-1], sorted(os.environ)]) + '\\n')\n"
        "print((re.findall('`(.+?)`', sys.argv[-1]) or ['Approve'])[-1])\n",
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


def counted():
    """How many sessions the pool has counted."""
    with controls.control_database() as db:
        assert db is not None
        tables = db.execute("SELECT 1 FROM sqlite_master WHERE name='interactive_budget'")
        return len(rows("interactive_budget")) if tables.fetchone() else 0


def reservations():
    with controls.control_database() as db:
        assert db is not None
        return [row[0] for row in db.execute("SELECT state FROM reservations")]


def nothing(held):
    pass


def hold(grant, provider, before=nothing, after=nothing):  # noqa: F811
    """One launch of `grant` against a stand-in guest and provider, with what happens before and
    after the hand-over to the guest; returns its channel."""
    with interactive.supervise(grant, stop=lambda: None, dial=provider.dial) as held:
        held.starting("triage-guest")
        before(held)
        held.require(ACCOUNT)
        after(held)
        held.dial("chatgpt.com:443").close()
        held.ended()
    return held


@MAC
def test_one_click_starts_the_fixed_check_and_a_verified_one_closes_the_budget(
    guest,
    operator,  # noqa: F811
    boot,  # noqa: F811
    clock,
    provider,  # noqa: F811
):
    with controls.control_database(write=True) as db:  # as #619 left it
        db.execute(
            "CREATE TABLE IF NOT EXISTS interactive_exception (singleton INTEGER PRIMARY KEY "
            "CHECK(singleton=1), day TEXT NOT NULL, reservation_id TEXT NOT NULL)"
        )
        db.execute("INSERT INTO interactive_exception VALUES (?,?,?)", HISTORY)
    decided, legacy = quota(), legacy_claims()
    grant = approve()
    (shown,) = operator.shown()

    reservation, said = run(grant, b"PRIVATE\r\x03")

    assert said == ""
    assert ACCOUNT in shown and "personal ChatGPT subscription" in shown
    assert "can exceed your daily allowance" in shown
    assert "2 of 2 sessions" in shown and "never renewed" in shown
    assert "`" not in shown, "the dialog asks for a phrase"
    prompt, follow_up = interactive_launch.CHECK_PROMPT, interactive_launch.CHECK_FOLLOW_UP
    assert guest.received() == f"{prompt}\0{follow_up}\r\x03".encode()
    before, started = guest.connected
    assert before != "200" and started == "200", "no connection before the session is counted"
    assert counted() == 1 and reservations() == ["stopped"]
    assert quota() == decided, "the quota decision, limits and history stay as they were"
    assert legacy_claims() == legacy and rows("interactive_trial") == []

    interactive.verify_check(reservation)
    attested = operator.shown()[-1]
    assert "attest" in attested and "follow-up correctly" in attested
    assert "`" not in attested, "verifying a synthetic check asks for a phrase"
    with pytest.raises(controls.ControlError, match="budget-closed"):
        approve()
    with pytest.raises(controls.ControlError, match="daily-baseline-missing"):
        hold(private_grant(operator), provider)
    assert rows("interactive_trial") == []
    clock.now = NEXT_DAY + 3600
    for at in (NEXT_DAY, clock.now):
        read(at, weekly=41)
    hold(private_grant(operator), provider)
    assert len(rows("interactive_trial")) == 1
    assert counted() == 1 and rows("interactive_exception") == [HISTORY]


@pytest.mark.parametrize("answer", ["cancelled", "unanswered", "an-agent"])
def test_without_the_operators_click_nothing_starts_or_counts(
    day,
    operator,  # noqa: F811
    monkeypatch,
    answer,
):
    if answer == "cancelled":
        operator.answers("", status=1)
    elif answer == "unanswered":
        operator.answers("")
    else:
        monkeypatch.setattr(controls, "require_operator", REQUIRE_OPERATOR)
        monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "node /opt/bin/claude"))

    with pytest.raises(interactive.Refused, match="consent-unverified"):
        approve()

    assert reservations() == [] and counted() == 0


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
    "another-daily-limit": (lambda _: limits(daily_limit_percent=16), "at most 15 points"),
    "another-reserve": (lambda _: limits(reserve_percent=29), "at least 30 percent"),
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
def test_any_other_blocker_starts_nothing_and_counts_nothing(
    day,
    clock,
    provider,  # noqa: F811
    arrange,
    refusal,
):
    arrange(clock)

    with pytest.raises(controls.ControlError, match=refusal):
        hold(approve(), provider)

    assert provider.asked == [] and counted() == 0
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

    assert not any("test budget" in shown for shown in operator.shown())
    assert reservations() == ["stopped"] and counted() == 0


@pytest.mark.parametrize("tags", [["budgeted"], ["budgeted", "synthetic"]], ids="+".join)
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
    assert counted() == 0 and rows("interactive_trial") == []


CHANGES = {
    "paused": (paused, "operator-paused"),
    "reserve": (later(weekly=70), "weekly-reserve-reached"),
    "failed-read": (failed("collector-timeout"), "latest read failed"),
    "discontinuity": (later(weekly=30), "daily-discontinuity"),
    "named": (later(organization="Acme"), "organization-unverified"),
    "aged": (stale, "sample-stale"),
    "midnight": (lambda clock: setattr(clock, "now", NEXT_DAY + 5), "no reading of today"),
}


def just_before_midnight(clock):
    clock.now = NEXT_DAY - 30
    open_late()


@pytest.mark.parametrize("change,refusal", CHANGES.values(), ids=CHANGES)
def test_a_change_before_the_launch_starts_nothing_and_counts_nothing(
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

    assert provider.asked == [] and counted() == 0
    assert reservations() == ["never-started"]


@pytest.mark.parametrize("change,refusal", CHANGES.values(), ids=CHANGES)
def test_a_change_before_the_hand_over_counts_nothing_and_opens_no_connection(
    day,
    clock,
    provider,  # noqa: F811
    change,
    refusal,
):
    just_before_midnight(clock)

    def before(held):
        with pytest.raises(OSError, match="not-handed-over"):  # a connection could spend uncounted
            held.dial("chatgpt.com:443")
        change(clock)

    with pytest.raises(interactive.Refused, match=refusal + "|eligibility-lapsed"):
        hold(approve(), provider, before)

    assert provider.asked == [] and counted() == 0


@pytest.mark.spec("Transient collection failure")
def test_a_budgeted_session_survives_a_missed_read_and_recovers(day, clock, provider):  # noqa: F811
    def after(held):
        failed("collector-failed")(clock)
        held.dial("chatgpt.com:443").close()
        later(weekly=55)(clock)

    hold(approve(), provider, after=after)
    assert counted() == 1


@pytest.mark.parametrize(
    "change,refusal",
    {**CHANGES, "failed-read": (failed("identity-mismatch"), "latest read failed")}.values(),
    ids=CHANGES,
)
def test_a_change_while_it_runs_cuts_the_channel_and_stays_counted(
    day,
    clock,
    provider,  # noqa: F811
    change,
    refusal,
):
    just_before_midnight(clock)

    def after(held):
        connection = held.dial("chatgpt.com:443")
        connection.settimeout(10)
        change(clock)
        assert ended(connection)
        held.require_open()

    with pytest.raises(interactive.Refused, match=refusal + "|eligibility-lapsed"):
        hold(approve(), provider, after=after)

    assert counted() == 1 and rows("interactive_check")[0][-1] == "claimed"


def signed_in_as(**changes):
    return json.dumps({**REPORT, **changes})


@MAC
@pytest.mark.spec("Separate interactive verification")
@pytest.mark.parametrize(
    "refused,refusal",
    [
        (signed_in_as(email="another@example.invalid"), "account-mismatched"),
        (signed_in_as(plan="team"), "plan-mismatched"),
        (signed_in_as(expires=1000), "login-expiring"),
    ],
    ids=["another-account", "workspace-plan", "expiring"],
)
def test_a_refused_sign_in_says_which_part_and_costs_no_session(guest, refused, refusal):
    guest.configure(report=refused)

    reservation, said = run(approve(), b"\r\x03")

    assert reservation is None and refusal in said, said
    assert not any(word in said for word in ("@example.invalid", "team"))
    assert guest.received() == b"" and counted() == 0
    assert admission.status()["slots_held"] == 0

    guest.configure(report=signed_in_as(email=ACCOUNT.title(), plan=None))
    reservation, said = run(approve(), b"\r\x03")
    assert said == "" and counted() == 1


def fails(held):
    held.ended()
    raise interactive.Refused("the session failed")


def failing(moment):
    def attempt(grant, provider):  # noqa: F811
        with pytest.raises(interactive.Refused, match="session failed"):
            hold(grant, provider, **{moment: fails})

    return attempt


def killed(moment):
    def attempt(grant, provider):  # noqa: F811
        if not (pid := os.fork()):
            try:
                hold(grant, provider, **{moment: lambda held: os._exit(0)})
            finally:
                os._exit(1)
        assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0

    return attempt


def free_the_slot(monkeypatch):
    """What the operator does about a lost supervisor, once the Mac was restarted."""
    later_boot = uuid.uuid4().hex
    monkeypatch.setattr(interactive.managed_triage.containment, "boot_session", lambda: later_boot)
    for held in admission.status()["unresolved_operations"]:
        interactive.managed_triage.reconcile(held["reservation_id"])


@pytest.mark.parametrize("attempt", [failing("before"), killed("before")], ids=["failed", "killed"])
def test_an_attempt_that_ends_before_the_hand_over_costs_nothing(
    day,
    provider,  # noqa: F811
    monkeypatch,
    attempt,
):
    for _ in range(3):
        attempt(approve(), provider)
        free_the_slot(monkeypatch)

    assert provider.asked == [] and counted() == 0


@pytest.mark.parametrize(
    "first", [hold, failing("after"), killed("after")], ids=["held", "failed", "killed"]
)
def test_two_sessions_are_counted_however_they_end_and_never_a_third(
    day,
    clock,
    operator,  # noqa: F811
    provider,  # noqa: F811
    monkeypatch,
    first,
):
    answered = approve()
    first(approve(), provider)
    free_the_slot(monkeypatch)
    assert counted() == 1
    hold(approve(), provider)  # the one retry, which only the operator starts
    assert "1 of 2 sessions" in operator.shown()[-1]
    asked, dialogs = len(provider.asked), len(operator.shown())

    with pytest.raises(controls.ControlError, match="budget-closed"):
        hold(answered, provider)
    upgrade(monkeypatch)
    restart(monkeypatch)
    for _ in range(2):
        with pytest.raises(controls.ControlError, match="budget-closed"):
            approve()
        clock.now += 86400  # another day renews nothing
        open_late()

    assert len(operator.shown()) == dialogs, "a closed budget was offered again"
    assert len(provider.asked) == asked and counted() == 2


def test_two_processes_that_both_hold_an_approval_share_the_last_session(
    day,
    provider,  # noqa: F811
):
    limits(daily_limit_percent=10, reserve_percent=40)  # stricter rules keep the budget open
    read(time.time())
    grants = [approve(), approve()]
    hold(approve(), provider)

    def attempt(grant):
        while True:
            try:
                hold(grant, Provider())
            except controls.ControlError as error:
                if "logical-attempt-held" in str(error):  # the other one is still running
                    time.sleep(0.05)  # and needs the pool's write lock to finish
                    continue
                return str(error)
            return "launched"

    said = concurrently(*(partial(attempt, grant) for grant in grants))
    outcomes = sorted(said, key=lambda outcome: outcome != "launched")

    assert outcomes[0] == "launched" and "budget-closed" in outcomes[1], outcomes
    assert counted() == 2
