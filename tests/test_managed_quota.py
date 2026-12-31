"""Subscription-wide rules through the public durable control boundary."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from agent_runtime import agent_runtime as runtime
from agent_runtime import managed_controls as controls

pytestmark = pytest.mark.integration


@pytest.fixture
def quota_pool(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "/bin/sh"))
    clock = [instant("2026-03-08T00:00:00")]
    monkeypatch.setattr(controls.time, "time", lambda: clock[0])
    controls.configure_sampling(
        {
            "pi-openai": {
                "provider": "codex",
                "account": "operator@example.invalid",
                "max_age_seconds": 120,
            }
        }
    )
    return clock


def instant(value, zone="UTC"):
    return datetime.fromisoformat(value).replace(tzinfo=ZoneInfo(zone)).timestamp()


PROVIDERS = {"claude-code": "claude", "pi-openai": "codex"}


def publish(clock, at, used, *, reset=None, short_used=20, received_at=None, identity=None):
    """Publish on pi-openai, unless `identity` names the other route's provider."""
    clock[0] = at if received_at is None else received_at
    provider = (identity or {}).get("provider", "codex")
    return controls.publish_observation(
        next(route for route, name in PROVIDERS.items() if name == provider),
        {
            "provider": "codex",
            "account": "operator@example.invalid",
            "observed_at": at,
            "short": {"used_percent": short_used, "window_minutes": 300, "resets_at": at + 300},
            "weekly": {
                "used_percent": used,
                "window_minutes": 10080,
                "resets_at": reset or instant("2026-03-10T00:00:00"),
            },
            **(identity or {}),
        },
        started_at=at,
    )


def decision(route="pi-openai"):
    return controls.operator_request("status")["providers"][route]["quota"]


@pytest.mark.spec("Explicit quota sources and windows")
@pytest.mark.parametrize("window", ["short", "weekly"])
def test_selected_reserve_never_invents_daily_evidence(quota_pool, window):
    routes = controls.sampling_routes()
    routes["pi-openai"]["windows"] = [window]
    controls.configure_sampling(routes)
    controls.configure_quota({"pi-openai": {"reserve_percent": 30}})
    publish(
        quota_pool,
        quota_pool[0],
        10 if window == "weekly" else 90,
        short_used=10 if window == "short" else 90,
    )
    assert decision()["available"] is True
    publish(quota_pool, quota_pool[0] + 1, 70, short_used=70)
    assert decision()["reason"] == f"{window}-reserve-reached"
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": "UTC"}})
    publish(quota_pool, quota_pool[0] + 1, 71)
    assert decision()["available"] is False
    if window == "short":
        assert decision()["reason"] == "weekly-window-required"


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize(
    "opening_offset,reply_order,evidence_offset,contradictory_used",
    [
        (0, "before-latest", 0, 10),
        (0, "after-latest", 0, 10),
        (-60, "before-latest", 0, 10),
        (-60, "after-latest", 0, 10),
        (0, "after-latest", 2, 10),
        (0, "after-latest", 2, 30),
    ],
    ids=[
        "midnight-before-latest",
        "midnight-after-latest",
        "pre-midnight-before-latest",
        "pre-midnight-after-latest",
        "intermediate-below-opening",
        "intermediate-above-latest",
    ],
)
def test_a_contradictory_retained_opening_withholds_daily_permission(
    quota_pool, opening_offset, reply_order, evidence_offset, contradictory_used
):
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": "UTC"}})
    midnight = instant("2026-03-08T00:00:00")
    opening = midnight + opening_offset
    evidence_at = opening + evidence_offset
    publish(quota_pool, opening, 20)
    if reply_order == "before-latest":
        publish(quota_pool, evidence_at, contradictory_used, received_at=opening + 1)
    latest = publish(quota_pool, midnight + 5, 25)["observation"]
    if reply_order == "after-latest":
        publish(quota_pool, evidence_at, 20, received_at=midnight + 6)
        assert decision()["state"] == "eligible", "identical late weekly evidence is not a conflict"
        assert decision()["daily_used_percent"] == 5
        publish(quota_pool, evidence_at, contradictory_used, received_at=midnight + 7)
    quota = decision()
    assert quota["state"] == "unknown", (
        "arrival order cannot make a contradictory opening trustworthy"
    )
    assert quota["daily_used_percent"] is None
    provider = controls.operator_request("status")["providers"]["pi-openai"]
    assert provider["observation"] == latest, (
        "late opening evidence must not replace the newer sample"
    )
    assert provider["available"] is True
    publish(quota_pool, midnight + 10, 26)
    assert decision()["state"] == "unknown", "later growth cannot reconstruct the opening"


@pytest.mark.spec("Fresh quota evidence")
@pytest.mark.spec("Uncertain consumption")
def test_a_clock_rollback_after_a_failed_poll_cannot_restore_quota(quota_pool):
    controls.configure_quota(
        {
            "pi-openai": {
                "daily_limit_percent": 15,
                "timezone": "UTC",
                "reserve_percent": 20,
            }
        }
    )
    midnight = instant("2026-03-08T00:00:00")
    publish(quota_pool, midnight, 20)
    observed = midnight + 60
    publish(quota_pool, observed, 25)
    assert decision()["state"] == "eligible"
    quota_pool[0] = observed + 130
    controls.publish_observation("pi-openai", None, started_at=quota_pool[0])
    assert decision()["reason"] == "sample-stale"
    quota_pool[0] = observed + 60
    quota = decision()
    assert quota["state"] == "unknown", (
        "a recorded future poll makes the rolled-back clock ambiguous"
    )
    assert quota["reason"] == "clock-ambiguity"
    controls.publish_observation("pi-openai", None, started_at=quota_pool[0])
    assert decision()["available"] is False, (
        "an older poll cannot clear the known clock contradiction"
    )
    publish(quota_pool, observed + 131, 26)
    assert decision()["state"] == "eligible", "fresh evidence on a consistent clock can recover"


@pytest.mark.spec("Fresh quota evidence")
@pytest.mark.spec("Independent provider limits")
@pytest.mark.parametrize("window", ["short", "weekly"])
def test_conflicting_observations_at_the_same_time_withhold_permission(quota_pool, window):
    policy = {"reserve_percent": 20}
    if window == "weekly":
        policy.update(daily_limit_percent=15, timezone="UTC")
    controls.configure_quota({"pi-openai": policy})
    midnight = instant("2026-03-08T00:00:00")
    publish(quota_pool, midnight, 20)
    observed = midnight + 60
    publish(quota_pool, observed, 25)
    assert decision()["state"] == "eligible"
    conflict = publish(
        quota_pool,
        observed,
        90 if window == "weekly" else 25,
        short_used=90 if window == "short" else 20,
    )
    assert decision()["available"] is False, (
        "same-time conflicting balances must revoke quota permission"
    )
    assert conflict["attempt_reason"] == "conflicting-observation"
    assert decision()["reason"] == "conflicting-observation"
    publish(quota_pool, observed, 25)
    quota_pool[0] += 1
    controls.publish_observation("pi-openai", None, started_at=quota_pool[0])
    controls.configure_quota({"pi-openai": policy})
    assert decision()["reason"] == "conflicting-observation", (
        "retries, failures and reloads cannot clear ambiguity"
    )
    publish(quota_pool, observed + 2, 26)
    if window == "weekly":
        assert decision()["state"] == "unknown", (
            "a conflicting weekly reading invalidates the daily bound"
        )
        publish(quota_pool, instant("2026-03-09T00:00:00"), 30)
    assert decision()["state"] == "eligible", (
        "new trustworthy evidence can restore the appropriate permission"
    )


@pytest.mark.spec("All-use daily allowance")
def test_manual_subscription_use_holds_the_route_at_the_daily_limit(quota_pool):
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": "UTC"}})
    publish(quota_pool, instant("2026-03-08T00:00:00"), 20)
    publish(quota_pool, instant("2026-03-08T12:00:00"), 35)
    quota = decision()
    assert quota.get("state") == "held", "manual use must consume the entire 15 point daily limit"
    assert quota["reason"] == "daily-limit-reached"
    assert quota["daily_used_percent"] == 15
    assert quota["available"] is False


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.parametrize(
    "opening,boundary,reading,day_hours",
    [
        ("2026-03-08T00:00:00", "2026-03-09T00:00:00", "2026-03-09T03:00:00", 23),
        ("2026-11-01T00:00:00", "2026-11-02T00:00:00", "2026-11-02T03:00:00", 25),
    ],
    ids=["spring-forward", "fall-back"],
)
def test_local_midnight_not_elapsed_hours_resets_the_daily_baseline(
    quota_pool, opening, boundary, reading, day_hours
):
    zone = "America/New_York"
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": zone}})
    start, midnight, current = [instant(value, zone) for value in (opening, boundary, reading)]
    assert midnight - start == day_hours * 3600
    reset = midnight + 3 * 86400
    publish(quota_pool, start, 20, reset=reset)
    publish(quota_pool, midnight, 60, reset=reset)
    publish(quota_pool, current, 65, reset=reset)
    quota = decision()
    assert quota.get("daily_used_percent") == 5, "the new local day must use its proven opening"
    assert quota["state"] == "eligible"


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.parametrize(
    "opening_reset,seen,after",
    [("2026-03-08T12:00:00", 25, 26), ("2026-03-10T00:00:00", 35, 1)],
    ids=["weekly-reset", "unexplained-decrease"],
)
def test_a_midday_discontinuity_cannot_restore_daily_allowance(
    quota_pool, opening_reset, seen, after
):
    controls.configure_quota(DAILY)
    on_time = after == 26
    publish(quota_pool, today("00:00:00"), 20, reset=instant(opening_reset))
    publish(quota_pool, today("01:00:00"), seen, reset=instant(opening_reset))
    reset = instant("2026-03-15T12:00:00") if on_time else None
    publish(quota_pool, today("12:01:00"), after, reset=reset)
    assert decision()["daily_used_percent"] == seen - 20 + after
    assert decision()["reason"] == "daily-limit-reached"
    publish(quota_pool, today("13:00:00"), 27, reset=reset)
    # In the same week, 27 is nearer to a correction of 35 than to 26 points in an hour.
    assert decision()["daily_used_percent"] == (seen - 20 + 27 if on_time else 15 + 1 + 8)


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize(
    "reserve_before,reserve_after",
    [
        (None, None),
        (None, 10),
        (10, 20),
        (10, None),
    ],
    ids=["unchanged", "added", "changed", "removed"],
)
def test_a_fresh_pre_midnight_reading_charges_the_entire_crossing_interval(
    quota_pool, reserve_before, reserve_after
):
    policy = {"daily_limit_percent": 15, "timezone": "UTC"}
    if reserve_before is not None:
        policy["reserve_percent"] = reserve_before
    controls.configure_quota({"pi-openai": policy})
    publish(quota_pool, instant("2026-03-07T23:59:00"), 20)
    quota_pool[0] += 30
    policy.pop("reserve_percent", None)
    if reserve_after is not None:
        policy["reserve_percent"] = reserve_after
    controls.configure_quota({"pi-openai": policy})
    publish(quota_pool, instant("2026-03-08T00:01:00"), 35)
    quota = decision()
    assert quota.get("daily_used_percent") == 15, "charge every point since the pre-midnight bound"
    assert quota["state"] == "held"
    publish(quota_pool, instant("2026-03-08T00:01:00"), 35)
    assert decision() == quota, "the same observation must not be charged twice"
    publish(quota_pool, instant("2026-03-08T00:02:00"), 36)
    assert decision()["daily_used_percent"] == 16


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize(
    "binding_change",
    ["new-account", "remove-and-readd", "disputed", "limit-after-rebind", "policy-removed"],
)
def test_rebinding_sampling_cannot_reuse_an_old_daily_baseline(quota_pool, binding_change):
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": "UTC"}})
    publish(quota_pool, instant("2026-03-08T00:00:00"), 20)
    config = controls.sampling_routes()
    if binding_change == "disputed":
        publish(quota_pool, instant("2026-03-08T00:00:00"), 25)
    if binding_change == "policy-removed":
        controls.configure_quota({})
    if binding_change == "new-account":
        config["pi-openai"]["account"] = "replacement@example.invalid"
    elif binding_change in ("limit-after-rebind", "policy-removed"):
        config["pi-openai"]["max_age_seconds"] = 300
    else:
        controls.configure_sampling({})
    controls.configure_sampling(config)
    if binding_change in ("limit-after-rebind", "policy-removed"):
        limit = 10 if binding_change == "limit-after-rebind" else 15
        controls.configure_quota({"pi-openai": {"daily_limit_percent": limit, "timezone": "UTC"}})
    at = instant("2026-03-08T12:00:00")
    quota_pool[0] = at
    controls.publish_observation(
        "pi-openai",
        {
            "provider": "codex",
            "account": config["pi-openai"]["account"],
            "observed_at": at,
            "short": {"used_percent": 20, "window_minutes": 300, "resets_at": at + 300},
            "weekly": {
                "used_percent": 25,
                "window_minutes": 10080,
                "resets_at": instant("2026-03-10T00:00:00"),
            },
        },
        started_at=at,
    )
    assert decision()["state"] == "unknown", (
        "a rebound subscription must not inherit daily permission"
    )


@pytest.mark.spec("Independent provider limits")
@pytest.mark.parametrize(
    "window,reserve,window_used",
    [
        ("weekly", 20, 80),
        ("short", 20, 80),
        ("weekly", 19.9, 80.1),
        ("short", 19.9, 80.1),
        ("weekly", 20, 85),
        ("short", 20, 85),
    ],
    ids=[
        "weekly",
        "short",
        "weekly-fractional",
        "short-fractional",
        "weekly-below-reserve",
        "short-below-reserve",
    ],
)
def test_either_reserve_holds_even_with_daily_capacity_left(
    quota_pool, window, reserve, window_used
):
    controls.configure_quota(
        {
            "pi-openai": {
                "daily_limit_percent": 15,
                "timezone": "UTC",
                "reserve_percent": reserve,
            }
        }
    )
    opening = window_used - 5 if window == "weekly" else 20
    publish(quota_pool, instant("2026-03-08T00:00:00"), opening)
    publish(
        quota_pool,
        instant("2026-03-08T01:00:00"),
        opening + 5,
        short_used=window_used if window == "short" else 20,
    )
    quota = decision()
    assert quota.get("state") == "held", "reaching either remaining reserve must hold the route"
    assert quota["reason"] == f"{window}-reserve-reached"
    assert quota["daily_used_percent"] == 5
    assert quota["available"] is False


@pytest.mark.spec("Independent provider limits")
def test_reserve_only_rules_need_no_midnight_history(quota_pool):
    controls.configure_quota({"pi-openai": {"reserve_percent": 20}})
    publish(quota_pool, instant("2026-03-08T12:00:00"), 30)
    quota = decision()
    assert quota.get("state") == "eligible", "reserve-only routes must not require daily history"
    assert quota["available"] is True
    assert quota["daily_used_percent"] is None
    quota_pool[0] += 120
    expired = decision()
    assert expired["available"] is False, "reserve permission must expire with its observation"
    assert expired["reason"] == "sample-stale"


@pytest.mark.spec("Independent provider limits")
@pytest.mark.parametrize(
    "route,policy",
    [
        ("pi-openai", {}),
        ("pi-other", {"reserve_percent": 20}),
        ("pi-openai", {"reserve_percent": -1}),
        ("pi-openai", {"enabled": False, "reserve_percent": 20}),
        ("pi-openai", {"daily_limit_percent": True, "timezone": "UTC"}),
        ("pi-openai", {"reserve_percent": float("inf")}),
        ("pi-openai", {"daily_limit_percent": 15, "timezone": "not/a/timezone"}),
        ("pi-openai", {"reserve_percent": 20, "daily_limit_percent": -1, "timezone": "UTC"}),
    ],
    ids=[
        "no-rules",
        "unsupported-route",
        "invalid-reserve",
        "opted-out",
        "boolean-limit",
        "nonfinite-limit",
        "invalid-timezone",
        "one-invalid-rule",
    ],
)
def test_routes_without_valid_opted_in_rules_are_disabled(quota_pool, route, policy):
    publish(quota_pool, instant("2026-03-08T12:00:00"), 30)
    status = controls.configure_quota({route: policy})
    quota = status["providers"].get(route, {}).get("quota", {})
    assert quota.get("state") == "disabled", (
        "unsupported or unconfigured routes cannot grant permission"
    )
    assert quota["available"] is False


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize("route", PROVIDERS)
def test_the_first_reading_can_open_the_day_at_nine_pm(quota_pool, route):
    zone = "Europe/Madrid"
    at = instant("2026-03-08T21:00:00", zone)
    identity = {"provider": PROVIDERS[route]}
    controls.configure_sampling(
        {route: {**identity, "account": "operator@example.invalid", "max_age_seconds": 120}}
    )
    policy = {route: {"daily_limit_percent": 15, "timezone": zone, "reserve_percent": 30}}
    controls.configure_quota(policy)
    assert decision(route)["state"] == "unknown"
    publish(quota_pool, at - 5, 10, identity={**identity, "account": "someone-else"})
    assert decision(route)["daily_used_percent"] is None
    publish(quota_pool, at, 40, identity=identity)
    assert decision(route)["state"] == "eligible"
    assert decision(route)["daily_used_percent"] == 0
    controls.configure_quota(policy)
    publish(quota_pool, at + 60, 55, identity=identity)
    assert decision(route)["daily_used_percent"] == 15
    assert decision(route)["reason"] == "daily-limit-reached"


WEEK = 7 * 86400
ORGANIZATION = {"organization": "Alpha", "organization_id": "alpha"}


def today(clock_time, zone="UTC"):
    return instant(f"2026-03-08T{clock_time}", zone)


def roll_over(clock, *, opening=90.0, zone="UTC", identity=None):
    """A day opened at midnight, with readings 60 seconds before and 30 after the noon reset."""
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": zone}})
    reset = today("12:00:00", zone)
    for at, used, window in (
        (today("00:00:00", zone), opening, reset),
        (reset - 60, 96, reset),
        (reset + 30, 2, reset + WEEK),
    ):
        publish(clock, at, used, reset=window, identity=identity)
    return reset


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize("offset, used", [(10, 1), (30, 2), (90, 3)])
def test_a_conflicting_identity_withdraws_rollover_even_after_acceptance(quota_pool, offset, used):
    # At 100 the adjusted baseline is zero, just like a fresh day with no use.
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": "UTC"}})
    reset = today("12:00:00")
    publish(quota_pool, today("00:00:00"), 100, reset=reset, identity=ORGANIZATION)
    publish(quota_pool, reset - 60, 100, reset=reset)
    publish(quota_pool, reset + 30, 2, reset=reset + WEEK)
    assert decision()["available"]
    publish(
        quota_pool,
        reset + offset,
        used,
        reset=reset + WEEK,
        received_at=reset + 90,
        identity={"organization_id": "beta"},
    )
    assert decision()["state"] == "unknown", "a later conflict must withdraw rollover permission"
    publish(quota_pool, reset + 110, 4, reset=reset + WEEK, identity=ORGANIZATION)
    assert not decision()["available"], "another good reading cannot repair a disputed day"


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.spec("Uncertain consumption")
def test_an_upgrade_counts_from_the_retained_reading_and_keeps_the_reserve(quota_pool):
    controls.configure_quota(
        {"pi-openai": {"daily_limit_percent": 15, "reserve_percent": 30, "timezone": "UTC"}}
    )
    publish(quota_pool, today("09:00:00"), 60)
    # A pre-upgrade publisher kept only the latest reading after missing midnight.
    old = stored_history()
    old.update(baseline=None, baseline_at=None)
    with controls.control_database(write=True) as db:
        db.execute("UPDATE quota SET history=? WHERE route='pi-openai'", (json.dumps(old),))
    assert decision()["available"] is False
    publish(quota_pool, today("09:03:00"), 63)
    assert decision()["daily_used_percent"] == 3
    assert decision()["available"] is True
    publish(quota_pool, today("09:06:00"), 70)
    assert decision()["daily_used_percent"] == 10
    assert decision()["reason"] == "weekly-reserve-reached"


def stored_history():
    with controls.control_database() as db:
        assert db is not None
        row = db.execute("SELECT history FROM quota WHERE route='pi-openai'").fetchone()
    return json.loads(row[0])


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.parametrize(
    "zone,opening,charged,state",
    [
        ("UTC", 90.1, 7.9, "eligible"),
        ("America/New_York", 90.1, 7.9, "eligible"),
        ("UTC", 20, 78, "held"),
    ],
    ids=["utc", "daylight-saving-day", "early-opening"],
)
def test_a_weekly_reset_adds_the_new_week_to_what_the_old_one_showed(
    quota_pool, zone, opening, charged, state
):
    reset = roll_over(quota_pool, opening=opening, zone=zone, identity=ORGANIZATION)
    quota = decision()
    assert quota["daily_used_percent"] == pytest.approx(charged)
    assert quota["state"] == state
    publish(quota_pool, reset + 30, 2, reset=reset + WEEK, identity=ORGANIZATION)
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": zone}})
    assert decision() == quota, "a replay or a policy reload must not charge or restore anything"
    assert controls.billed_organization("pi-openai") == "Alpha (id alpha)"
    history = stored_history()
    assert history["baseline_at"] == today("00:00:00", zone), "identity checks keep the opening"
    # An older runtime sharing this store knows no rollover and subtracts these two numbers.
    assert history["latest"]["weekly"]["used_percent"] - history["baseline"] == pytest.approx(
        charged
    )
    publish(quota_pool, reset + 90, 5.5, reset=reset + WEEK, identity=ORGANIZATION)
    assert decision()["daily_used_percent"] == pytest.approx(charged + 3.5)
    tomorrow = instant("2026-03-09T00:00:00", zone)
    publish(quota_pool, tomorrow, 30, reset=reset + WEEK)
    publish(quota_pool, tomorrow + 60, 32, reset=reset + WEEK)
    assert decision()["daily_used_percent"] == 2, "the next local day opens in the new window"


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize(
    "problem",
    [
        "organization-changed",
        "no-opening",
        "conflict-before-the-reset",
    ],
)
def test_a_weekly_reset_opens_no_day_that_was_lost(quota_pool, problem):
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": "UTC"}})
    reset = today("12:00:00")
    # A policy change after sampling still invalidates the opening. A late start alone does not.
    if problem == "no-opening":
        publish(quota_pool, today("00:30:00"), 89, reset=reset)
        controls.configure_quota({"pi-openai": {"daily_limit_percent": 14, "timezone": "UTC"}})
    opened = today("01:00:00" if problem == "no-opening" else "00:00:00")
    publish(quota_pool, opened, 90, reset=reset, identity=ORGANIZATION)
    before = reset - 60
    publish(quota_pool, before, 96, reset=reset)
    if problem == "conflict-before-the-reset":
        publish(quota_pool, before, 97, reset=reset)
    after, next_reset = reset + 30, reset + WEEK
    other = {"organization": "Beta", "organization_id": "beta"}
    publish(
        quota_pool,
        after,
        2,
        reset=next_reset,
        identity=other if problem == "organization-changed" else None,
    )
    quota = decision()
    assert quota["state"] == "unknown", "nothing shows what this day used before"
    assert quota["daily_used_percent"] is None
    publish(quota_pool, after + 60, 3, reset=next_reset)
    publish(quota_pool, after + 120, 4, reset=next_reset)
    assert decision()["state"] == "unknown", "later readings cannot recover a lost history"


DAILY = {"pi-openai": {"daily_limit_percent": 15, "timezone": "UTC"}}


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.parametrize(
    "starts", [-60, 60], ids=["while-the-old-one-still-showed", "just-after-it"]
)
def test_a_week_that_starts_early_counts_the_use_before_and_after_it(quota_pool, starts):
    controls.configure_quota(DAILY)
    noon = today("12:00:00")
    publish(quota_pool, today("00:00:00"), 61, identity=ORGANIZATION)
    publish(quota_pool, noon, 65)
    early = noon + starts + WEEK
    publish(quota_pool, noon + 90, 2, reset=early)
    assert decision()["daily_used_percent"] == 6, "4 of the old week and 2 of the new one"
    assert decision()["state"] == "eligible"
    publish(quota_pool, noon + 180, 11, reset=early)
    assert decision()["reason"] == "daily-limit-reached"
    publish(quota_pool, noon + 270, 5, reset=early)
    assert decision()["daily_used_percent"] == 20, "a decrease gives nothing back"


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.parametrize(
    "seen,starts,used",
    [("23:50:00", "2026-03-07T23:49:00", 9), ("18:00:00", "2026-03-07T23:49:00", 9)],
    ids=["seen-late", "asleep"],
)
def test_a_week_that_started_early_before_midnight_bounds_the_day_by_itself(
    quota_pool, seen, starts, used
):
    controls.configure_quota(DAILY)
    publish(quota_pool, instant(f"2026-03-07T{seen}"), 61)
    publish(quota_pool, today("00:01:00"), used, reset=instant(starts) + WEEK)
    assert decision()["daily_used_percent"] == used, "no use of today is outside the new week"


@pytest.mark.spec("Uncertain consumption")
def test_an_early_week_with_conflicting_organizations_loses_the_day(quota_pool):
    controls.configure_quota(DAILY)
    publish(quota_pool, today("00:00:00"), 61, identity=ORGANIZATION)
    publish(quota_pool, today("12:00:00"), 65)
    publish(
        quota_pool,
        today("12:01:00"),
        2,
        reset=today("12:00:00") + WEEK,
        identity={"organization_id": "beta"},
    )
    assert decision()["state"] == "unknown"


@pytest.mark.spec("All-use daily allowance")
def test_a_reading_one_point_lower_keeps_the_higher_count(quota_pool):
    controls.configure_quota(DAILY)
    for at, used, counted in (
        ("00:00:00", 20, 0),
        ("00:03:00", 34, 14),
        ("00:06:00", 33, 14),
        ("00:09:00", 34, 14),
        ("00:12:00", 33, 14),
        ("00:15:00", 35, 15),
    ):
        publish(quota_pool, today(at), used)
        assert decision()["daily_used_percent"] == counted
    assert decision()["reason"] == "daily-limit-reached"


@pytest.mark.spec("Uncertain consumption")
def test_slips_do_not_add_up_to_an_allowance(quota_pool):
    controls.configure_quota(DAILY)
    for at, used in (("00:00:00", 20), ("00:03:00", 34), ("00:06:00", 33), ("00:09:00", 32)):
        publish(quota_pool, today(at), used)
    assert decision()["daily_used_percent"] == 16, "compared with the highest, not with the last"
    assert decision()["state"] == "held"


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.parametrize(
    "readings",
    [
        [("2026-03-07T23:59:00", 21), ("2026-03-08T00:00:30", 20)],
        [("2026-03-08T00:00:00", 21), ("2026-03-08T00:03:00", 20)],
        [
            ("2026-03-07T23:59:00", 21),
            ("2026-03-08T00:00:30", 21),
            ("2026-03-08T00:03:00", 20),
        ],
        [
            ("2026-03-07T23:50:00", 21),
            ("2026-03-07T23:55:00", 20),
            ("2026-03-08T00:01:00", 21),
        ],
    ],
    ids=["first", "at-the-opening", "after-the-opening", "before-midnight"],
)
def test_a_slip_near_the_opening_hides_no_point_of_the_day(quota_pool, readings):
    controls.configure_quota(DAILY)
    for at, used in readings:
        publish(quota_pool, instant(at), used)
    publish(quota_pool, today("09:00:00"), 35)
    assert decision()["daily_used_percent"] == 15 and decision()["state"] == "held"


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize("lost", [False, True], ids=["counted-day", "lost-day"])
def test_a_slip_lifts_no_reserve(quota_pool, lost):
    controls.configure_quota({"pi-openai": {**DAILY["pi-openai"], "reserve_percent": 30}})
    if lost:  # a changed setting loses a day that has a reading
        publish(quota_pool, instant("2026-03-07T23:00:00"), 60)
        controls.configure_quota({"pi-openai": {**DAILY["pi-openai"], "daily_limit_percent": 14}})
        controls.configure_quota({"pi-openai": {**DAILY["pi-openai"], "reserve_percent": 30}})
    for at, used in (("00:01:00", 60), ("00:03:00", 70), ("00:06:00", 69)):
        publish(quota_pool, today(at), used)
    assert decision()["reason"] == "weekly-reserve-reached"
    assert (decision()["daily_used_percent"] is None) is lost


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize("last", ["2026-03-07T23:59:00", "2026-03-08T12:00:00"])
@pytest.mark.parametrize("when", ["with-it", "later"])
def test_an_organization_conflict_withdraws_an_early_week(quota_pool, last, when):
    controls.configure_quota(DAILY)
    other = {"organization": "Beta", "organization_id": "beta"}
    midday = last.endswith("12:00:00")
    if midday:
        publish(quota_pool, today("00:00:00"), 61, identity=ORGANIZATION)
    seen = instant(last)
    publish(quota_pool, seen, 61, identity=ORGANIZATION)
    new = {"reset": seen + 30 + WEEK}
    publish(quota_pool, seen + 90, 2, identity=other if when == "with-it" else None, **new)
    assert decision()["available"] is (when == "later")
    publish(quota_pool, seen + 150, 3, identity=other, **new)
    assert decision()["state"] == "unknown"


@pytest.mark.spec("All-use daily allowance")
def test_a_slip_across_midnight_opens_the_day_at_the_lower_reading(quota_pool):
    controls.configure_quota(DAILY)
    publish(quota_pool, instant("2026-03-07T23:59:00"), 21)
    publish(quota_pool, today("00:01:00"), 20)
    assert decision()["daily_used_percent"] == 1, "the higher count stands"
    publish(quota_pool, today("00:04:00"), 23)
    assert decision()["daily_used_percent"] == 3


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize(
    "late_at,late_used,old_window,state",
    [
        ("00:00:00", 90, True, "eligible"),
        ("11:59:00", 96, True, "eligible"),
        ("11:59:30", 97, True, "unknown"),
        ("12:00:10", 1, False, "eligible"),
        ("12:00:10", 3, False, "unknown"),
    ],
    ids=[
        "duplicate-opening",
        "duplicate-before-reset",
        "old-window",
        "within-new-window",
        "above-latest",
    ],
)
def test_late_evidence_after_a_reset_must_agree_with_what_its_week_showed(
    quota_pool, late_at, late_used, old_window, state
):
    reset = roll_over(quota_pool)
    publish(
        quota_pool,
        today(late_at),
        late_used,
        reset=reset if old_window else reset + WEEK,
        received_at=reset + 40,
    )
    assert decision()["state"] == state
    publish(quota_pool, reset + 90, 3, reset=reset + WEEK)
    assert decision()["state"] == state


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize("route", PROVIDERS)
@pytest.mark.parametrize(
    "prior", ["2026-03-07T18:00:00", "2026-03-05T09:00:00"], ids=["last-evening", "days-ago"]
)
def test_an_earlier_days_newest_reading_charges_the_whole_gap(quota_pool, route, prior):
    controls.configure_sampling(
        {
            name: {
                "provider": provider,
                "account": "operator@example.invalid",
                "max_age_seconds": 120,
            }
            for name, provider in PROVIDERS.items()
        }
    )
    controls.configure_quota({route: {"daily_limit_percent": 15, "timezone": "UTC"}})
    identity = {"provider": PROVIDERS[route]}
    publish(quota_pool, instant(prior) - 3600, 12, identity=identity)
    publish(quota_pool, instant(prior), 20, identity=identity)
    publish(quota_pool, today("08:00:00"), 30, identity=identity)
    quota = decision(route)
    assert quota["daily_used_percent"] == 10, "all use since the newest earlier reading is today's"
    assert quota["state"] == "eligible"
    quota_pool[0] += 120
    stale = decision(route)
    assert stale["reason"] == "sample-stale", "only the earlier reading may be old"
    assert stale["available"] is False
    publish(quota_pool, today("09:00:00"), 35, identity=identity)
    assert decision(route)["state"] == "held"
    assert decision(route)["daily_used_percent"] == 15


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize("gap", [60, 6 * 3600], ids=["fresh", "slept"])
@pytest.mark.parametrize(
    "problem",
    [
        "organization-changed",
        "organizations-disagree",
        "disputed-reading",
    ],
)
def test_an_untrustworthy_earlier_reading_cannot_open_the_day(quota_pool, gap, problem):
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": "UTC"}})
    midnight = today("00:00:00")
    publish(quota_pool, midnight - gap, 20, identity=ORGANIZATION)
    if problem == "disputed-reading":
        publish(quota_pool, midnight - gap, 21, identity=ORGANIZATION)
    identity = {
        "organization-changed": {"organization": "Beta", "organization_id": "beta"},
        "organizations-disagree": {"organizations_disagree": True},
    }.get(problem)
    publish(
        quota_pool,
        midnight + 60,
        25,
        identity=identity,
    )
    assert decision()["state"] == "unknown", "no trustworthy bound covers this day"
    assert decision()["daily_used_percent"] is None
    publish(quota_pool, midnight + 120, 26, reset=instant("2026-03-11T00:00:00"))
    assert decision()["state"] == "unknown", "a later reading cannot reconstruct the opening"


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize(
    "observed",
    ["2026-03-07T22:00:00", "2026-03-08T08:00:30"],
    ids=["late-inside-the-gap", "after-the-opening"],
)
def test_a_later_organization_conflict_withdraws_a_carried_opening(quota_pool, observed):
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": "UTC"}})
    publish(quota_pool, instant("2026-03-07T18:00:00"), 20, identity=ORGANIZATION)
    publish(quota_pool, today("08:00:00"), 30)
    assert decision()["available"]
    publish(
        quota_pool,
        instant(observed),
        30,
        received_at=today("08:01:00"),
        identity={"organization_id": "beta"},
    )
    assert decision()["state"] == "unknown", "the two readings may belong to different allowances"
    publish(quota_pool, today("08:02:00"), 31, identity=ORGANIZATION)
    assert not decision()["available"], "another good reading cannot repair a disputed day"


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize(
    "late_used,other_window,state",
    [
        (25, False, "eligible"),
        (15, False, "unknown"),
        (35, False, "unknown"),
        (25, True, "unknown"),
    ],
    ids=["within-bounds", "below-opening", "above-latest", "another-window"],
)
def test_late_evidence_inside_the_gap_is_checked_against_its_bounds(
    quota_pool, late_used, other_window, state
):
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 15, "timezone": "UTC"}})
    publish(quota_pool, instant("2026-03-07T18:00:00"), 20)
    publish(quota_pool, today("08:00:00"), 30)
    publish(
        quota_pool,
        instant("2026-03-07T22:00:00"),
        late_used,
        reset=instant("2026-03-09T00:00:00") if other_window else None,
        received_at=today("08:01:00"),
    )
    assert decision()["state"] == state


def readings(clock, *given):
    """Publish (time, used, days until the week ends); a time without a date is of today."""
    for at, used, ends in given:
        moment = instant(at) if "T" in at else today(at)
        publish(clock, moment, used, reset=today("12:00:00") + ends * 86400)


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.parametrize(
    "odd,counted,then",
    [
        (("12:03:00", 3, 5), 8, 12),
        (("12:03:00", 3, 2), 8, 12),
        (("18:00:00", 3, 5), 8, 12),
        (("12:03:00", 20, 3), 9, 9),
        (("12:03:00", 1, 3), 6, 10),
        (("12:03:00", 0, 3), 5, 9),
    ],
    ids=["later-week", "earlier-week", "after-a-sleep", "correction", "restart", "to-nothing"],
)
def test_an_odd_reading_adds_to_the_day_and_never_loses_it(quota_pool, odd, counted, then):
    controls.configure_quota(DAILY)
    readings(quota_pool, ("00:00:00", 19, 3), ("12:00:00", 24, 3), odd)
    assert decision()["daily_used_percent"] == counted, "what was counted, and what it shows"
    assert decision()["state"] == "eligible"
    at, used, ends = odd
    readings(quota_pool, (at[:3] + "09:00", used + 4, ends))
    assert decision()["daily_used_percent"] == then, "and the day goes on from there"


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.parametrize(
    "odd,counted",
    [(("00:01:00", 3, 5), 3), (("09:00:00", 3, 5), 3), (("00:01:00", 57, 3), 3)],
    ids=["another-week", "after-a-sleep", "correction"],
)
def test_an_odd_first_reading_of_the_day_opens_it(quota_pool, odd, counted):
    controls.configure_quota(DAILY)
    readings(quota_pool, ("2026-03-07T23:58:00", 60, 3), odd)
    assert decision()["daily_used_percent"] == counted


@pytest.mark.spec("All-use daily allowance")
def test_a_week_that_ended_overnight_leaves_all_of_the_new_one_to_the_day(quota_pool):
    controls.configure_quota(DAILY)
    publish(quota_pool, instant("2026-03-07T20:00:00"), 60, reset=today("03:00:00"))
    publish(quota_pool, today("09:00:00"), 4, reset=today("03:00:00") + WEEK)
    assert decision()["daily_used_percent"] == 4


TURNS = {
    "one wrong nothing": (((60, 3), (0, 3), (60, 3)), 0),
    "a wrong nothing read twice": (((60, 3), (0, 3), (0, 3), (60, 3)), 0),
    "two servers a few points apart": (((60, 3), (57, 3), (57, 3), (60, 3)) * 5, 3),
    "a correction after a wrong nothing": (((60, 3), (0, 3), (60, 3), (57, 3)), 3),
    "one wrong week": (((60, 3), (4, 5), (60, 3)), 4),
    "two weeks in turn": (((60, 3), (4, 5)) * 6, 4),
    "two weeks, each read twice": (((60, 3), (60, 3), (4, 5), (4, 5)) * 4, 4),
    "back to a little less": (((60, 3), (0, 5), (58, 3)), 2),
    "three weeks": (((60, 3), (1, 5), (1, 6), (60, 3)), 2),
    "an old week between readings of the new": (((60, 3), (1, 5), (9, 5), (60, 3), (9, 5)), 9),
}


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.parametrize("start", ["2026-03-08T12:00:00", "2026-03-07T23:58:30"])
@pytest.mark.parametrize("turns,counted", TURNS.values(), ids=[*TURNS])
def test_readings_that_go_back_and_forth_neither_add_up_nor_give_back(
    quota_pool, turns, counted, start
):
    controls.configure_quota(DAILY)
    begun, week = instant(start), today("12:00:00")
    publish(quota_pool, begun - 86400, 60, reset=week + 3 * 86400)
    if begun > today("00:00:00"):
        publish(quota_pool, today("00:00:00"), 60, reset=week + 3 * 86400)
    most = 0
    for at, (used, ends) in enumerate(turns):
        publish(quota_pool, begun + at * 40, used, reset=week + ends * 86400)
        spent = decision()["daily_used_percent"]
        assert spent is not None and (spent >= most or begun + at * 40 < today("00:01:00"))
        most = spent
    if begun > today("00:00:00"):
        assert most == counted
    assert most <= counted, "what yesterday showed is not of today"


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize("low", [(0, 3), (0, 5)], ids=["the-same-week", "another-week"])
def test_one_low_reading_does_not_lift_the_reserve(quota_pool, low):
    controls.configure_quota({"pi-openai": {**DAILY["pi-openai"], "reserve_percent": 30}})
    used, ends = low
    readings(quota_pool, ("00:01:00", 70, 3), ("12:00:00", 75, 3), ("12:03:00", used, ends))
    assert decision()["reason"] == "weekly-reserve-reached", "one reading may be wrong"
    readings(quota_pool, ("12:06:00", 75, 3))
    assert decision()["reason"] == "weekly-reserve-reached"
    readings(quota_pool, ("12:09:00", used, ends), ("12:12:00", used, ends))
    assert decision()["state"] == "eligible", "a second one in a row says the same"
    assert decision()["headroom"] == pytest.approx(10 / 15), "5 of the 15 points are used"


@pytest.mark.spec("Uncertain consumption")
def test_the_operator_can_see_what_jumped_and_when(quota_pool):
    controls.configure_quota(DAILY)
    week = today("12:00:00") + 3 * 86400
    readings(quota_pool, ("00:00:00", 19, 3), ("12:00:00", 24, 3), ("12:03:00", 3, 5))
    jump = {
        "at": today("12:03:00"),
        "from": {"used_percent": 24, "resets_at": week},
        "to": {"used_percent": 3, "resets_at": week + 2 * 86400},
        "counted": 3,
    }
    assert decision()["jumps"] == [jump]
    readings(quota_pool, ("12:06:00", 24, 3), ("12:09:00", 3, 5))
    assert decision()["jumps"] == [jump], "a week seen before is no news"
    controls.configure_quota({"pi-openai": {"daily_limit_percent": 14, "timezone": "UTC"}})
    assert decision()["state"] == "unknown"
    assert decision()["jumps"] == [jump], "it stays when the day is lost"
    publish(quota_pool, instant("2026-03-09T00:01:00"), 25, reset=week)
    assert decision()["jumps"] == [jump], "and the next day"
    for minute in range(2, 60, 2):
        at = instant(f"2026-03-09T00:{minute:02}:00")
        publish(quota_pool, at, 1, reset=week + minute * 3600)
    assert len(decision()["jumps"]) == 20, "the last twenty are kept"


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize("odd", [(3, 5), (3, 3)], ids=["another-week", "the-same-week"])
def test_an_odd_reading_of_another_organization_still_loses_the_day(quota_pool, odd):
    controls.configure_quota(DAILY)
    used, ends = odd
    week = today("12:00:00")
    publish(quota_pool, today("00:00:00"), 19, reset=week + 3 * 86400, identity=ORGANIZATION)
    publish(
        quota_pool,
        today("12:03:00"),
        used,
        reset=week + ends * 86400,
        identity={"organization": "Beta", "organization_id": "beta"},
    )
    assert decision()["reason"] == "daily-discontinuity"
    assert decision()["jumps"][-1]["counted"] is None
    assert len(stored_history()["seen"]["weeks"]) == 1, "another allowance explains no reading"


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.parametrize("step", [0.1, 1, 500])
def test_a_week_whose_end_drifts_is_one_week(quota_pool, step):
    controls.configure_quota(DAILY)
    for minute in range(0, 30, 3):
        reset = today("12:00:00") + 3 * 86400 + minute / 3 * step
        publish(quota_pool, today(f"00:{minute:02}:00"), 60, reset=reset)
    assert decision()["daily_used_percent"] == 0
    assert decision()["jumps"] == []


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize("off,state", [(500, "eligible"), (700, "unknown")])
def test_a_late_reading_may_give_the_same_week_a_slightly_different_end(quota_pool, off, state):
    controls.configure_quota(DAILY)
    readings(quota_pool, ("00:00:00", 58, 3), ("00:06:00", 62, 3))
    reset = today("12:00:00") + 3 * 86400 + off
    publish(quota_pool, today("00:03:00"), 60, reset=reset, received_at=today("00:07:00"))
    assert decision()["state"] == state


@pytest.mark.spec("Uncertain consumption")
def test_a_late_contradiction_loses_the_day_but_not_what_jumped(quota_pool):
    controls.configure_quota(DAILY)
    readings(quota_pool, ("00:00:00", 19, 3), ("12:00:00", 24, 3), ("12:06:00", 3, 5))
    late = {"reset": today("12:00:00") + 3 * 86400, "received_at": today("12:07:00")}
    publish(quota_pool, today("12:03:00"), 24, **late)
    assert decision()["daily_used_percent"] == 8, "it repeats what its week showed"
    publish(quota_pool, today("12:04:00"), 40, **late)
    assert decision()["state"] == "unknown"
    assert len(decision()["jumps"]) == 1


@pytest.mark.spec("All-use daily allowance")
def test_a_reading_that_an_older_runtime_stored_is_counted_from(quota_pool):
    controls.configure_quota(DAILY)
    readings(quota_pool, ("00:00:00", 60, 3), ("12:00:00", 62, 3), ("12:03:00", 1, 5))
    old = stored_history()  # it moves the newest reading and leaves what it does not know
    old["latest"]["observed_at"] = today("12:06:00")
    old["latest"]["weekly"]["used_percent"] = 6
    old["baseline"] = -5  # it saw 11 points of today, 5 of them in the week before
    with controls.control_database(write=True) as db:
        db.execute("UPDATE quota SET history=? WHERE route='pi-openai'", (json.dumps(old),))
        db.execute("UPDATE sampling SET sample=?", (json.dumps(old["latest"]),))
    readings(quota_pool, ("12:09:00", 7, 5))
    assert decision()["daily_used_percent"] == 12, "what it counted, and one more"


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.parametrize(
    "yesterday,morning,counted",
    [
        ((("09:00", 45), ("09:03", 1), ("09:06", 1), ("15:00", 12), ("22:00", 20)), (43,), 23),
        ((("09:00", 45), ("09:03", 1), ("09:06", 1), ("15:00", 12), ("22:00", 20)), (46,), 26),
        ((("09:00", 30), ("09:03", 1), ("15:00", 12), ("23:57", 12)), (12, 14, 28), 16),
        ((("09:00", 50), ("09:03", 70), ("09:06", 50), ("22:00", 52)), (69,), 17),
        ((("09:00", 45), ("22:00", 60), ("22:03", 0)), (60,), 0),
    ],
    ids=["restart", "restart-past-it", "restart-then-hours", "wrong-high", "wrong-nothing"],
)
def test_use_in_a_gap_counts_from_the_count_that_was_read_last(
    quota_pool, yesterday, morning, counted
):
    controls.configure_quota(DAILY)
    readings(quota_pool, *((f"2026-03-07T{at}:00", used, 3) for at, used in yesterday))
    readings(quota_pool, *((f"{8 + 3 * n:02}:00:00", used, 3) for n, used in enumerate(morning)))
    assert decision()["daily_used_percent"] == counted


@pytest.mark.spec("All-use daily allowance")
@pytest.mark.parametrize("high", [64.9, 16.6, 1.1, 32.2])
def test_a_slip_of_exactly_one_point_is_a_slip(quota_pool, high):
    controls.configure_quota(DAILY)
    readings(quota_pool, ("00:00:00", high, 3), ("00:03:00", round(high - 1, 1), 3))
    assert decision()["daily_used_percent"] == 1
    assert decision()["jumps"] == []


@pytest.mark.spec("Uncertain consumption")
@pytest.mark.parametrize("lows", [((0, 5), (0, 6)), ((40, 3), (20, 3))], ids=["weeks", "counts"])
def test_two_low_readings_that_disagree_do_not_lift_the_reserve(quota_pool, lows):
    policy = {"daily_limit_percent": 100, "reserve_percent": 30, "timezone": "UTC"}
    controls.configure_quota({"pi-openai": policy})
    readings(quota_pool, ("00:01:00", 75, 3))
    readings(quota_pool, *((f"00:0{4 + 3 * n}:00", *low) for n, low in enumerate(lows)))
    assert decision()["reason"] == "weekly-reserve-reached"
    readings(quota_pool, ("00:10:00", *lows[-1]))
    assert decision()["state"] == "eligible"


@pytest.mark.spec("All-use daily allowance")
def test_a_reading_at_midnight_opens_the_day_at_itself(quota_pool):
    controls.configure_quota(DAILY)
    readings(quota_pool, ("2026-03-07T23:57:00", 61, 3), ("00:00:00", 62, 3))
    assert decision()["daily_used_percent"] == 0


@pytest.mark.spec("Uncertain consumption")
def test_an_idle_week_that_moves_with_the_clock_leaves_no_trail(quota_pool):
    controls.configure_quota(DAILY)
    for hour in range(40):
        at = today("00:00:00") + hour * 3600
        publish(quota_pool, at, 0, reset=at + WEEK)
    assert decision()["daily_used_percent"] == 0 and decision()["jumps"] == []
    publish(quota_pool, today("00:00:00") + 9 * 86400, 1, reset=today("00:00:00") + 10 * 86400)
    assert len(stored_history()["seen"]["weeks"]) == 1, "weeks that ended are dropped"
