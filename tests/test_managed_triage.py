"""Scoped triage admission and supervision in the shared pool, under synthetic test authority only."""

import multiprocessing
import os
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, suppress
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from agent_runtime import agent_runtime as runtime
from agent_runtime import managed_admission as admission
from agent_runtime import managed_controls as controls
from agent_runtime import managed_triage as triage
from test_managed_admission import ISSUE, race, request

pytest_plugins = ["test_managed_admission"]
pytestmark = pytest.mark.integration

EVIDENCE = "sha256:" + "e" * 64
ROUTES = {"claude-code": "claude", "pi-openai": "codex"}
# Captured before any fixture stands in for the operator's terminal.
REQUIRE_OPERATOR = controls.require_operator


def publish(route, observed_at):
    controls.publish_observation(
        route,
        {
            "provider": ROUTES[route],
            "account": "local",
            "observed_at": observed_at,
            "short": {"used_percent": 10, "window_minutes": 300, "resets_at": observed_at + 300},
            "weekly": {"used_percent": 10, "window_minutes": 10080, "resets_at": WEEK_ENDS},
        },
        started_at=observed_at,
    )


WEEK_ENDS = time.time() + 3 * 86400
# A fixed offset that puts local time near noon, so no run can straddle local midnight.
ZONE = "Etc/GMT%+d" % (time.gmtime().tm_hour - 12)


def policy(**changes):
    rules = {"reserve_percent": 20, "daily_limit_percent": 15, "timezone": ZONE, **changes}
    return {key: value for key, value in rules.items() if value is not None}


def configure(**claude):
    controls.configure_quota({"claude-code": policy(**claude), "pi-openai": policy()})


@pytest.fixture
def daily(pool):
    """Both subscriptions fresh, above reserve, with a proven local-midnight baseline."""
    # Rebinding with a new freshness limit drops the pool fixture's readings.
    controls.configure_sampling(
        {
            route: {"provider": provider, "account": "local", "max_age_seconds": 121}
            for route, provider in ROUTES.items()
        }
    )
    configure()
    now = time.time()
    midnight = datetime.fromtimestamp(now, ZoneInfo(ZONE)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    for route in ROUTES:
        publish(route, midnight.timestamp())
        publish(route, now)


@pytest.fixture
def authority(daily, monkeypatch):
    monkeypatch.setattr(controls, "triage_available", lambda: True)


def admit(**changes):
    return triage.admit(**{"issue": ISSUE, "evidence": EVIDENCE, "account": "local", **changes})


def occupy(name, **changes):
    """A general managed worker already holding capacity."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(controls, "dispatch_available", lambda: True)
        admission.reserve(**request(name, **changes))


def held():
    return admission.status()["unresolved_operations"]


def stopped(monkeypatch):
    with controls.control_database(write=True) as db:
        db.execute("DELETE FROM pool")


def draining_with_the_same_issue_active(monkeypatch):
    occupy("build")
    controls.operator_request("drain")


def agent_caller(monkeypatch):
    monkeypatch.setattr(controls, "require_operator", REQUIRE_OPERATOR)
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "node /opt/bin/claude"))


def newer_store(monkeypatch):
    with closing(sqlite3.connect(controls.state_path())) as db, db:
        db.execute("PRAGMA user_version=99")


@pytest.mark.spec("Scoped triage admission")
@pytest.mark.parametrize(
    "arrange,changes,refusal",
    [
        (agent_caller, {}, "plain terminal"),
        (stopped, {}, "operator-stopped"),
        (lambda _: controls.operator_request("pause"), {}, "operator-paused"),
        (draining_with_the_same_issue_active, {}, "operator-draining"),
        (None, {"version": 2}, "incompatible; upgrade"),
        (newer_store, {}, "incompatible; upgrade"),
        (None, {"profile": {"env": {"ANTHROPIC_BASE_URL": "http://elsewhere"}}}, "unverified"),
        (None, {"cli": "pi", "model": "openai-codex/gpt-test"}, "route-unverified"),
    ],
    ids=[
        "agent-caller",
        "stopped",
        "paused",
        "draining",
        "request-version",
        "store-version",
        "provider-override",
        "other-subscription",
    ],
)
def test_an_ineligible_request_is_refused_without_reserving(
    authority, monkeypatch, arrange, changes, refusal
):
    if arrange:
        arrange(monkeypatch)
    path = controls.state_path()
    before = path.read_bytes()
    with pytest.raises(controls.ControlError, match=refusal):
        admit(**changes)
    assert path.read_bytes() == before, "a refused request must leave the pool as it found it"


@pytest.mark.spec("Scoped triage admission")
def test_triage_authority_and_general_dispatch_never_enable_each_other(daily, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(controls, "dispatch_available", lambda: True)
        with pytest.raises(controls.ControlError, match="pool-disabled"):
            admit()
    assert held() == [], "the general switch is not triage authority, and neither is installed"
    monkeypatch.setattr(controls, "triage_available", lambda: True)
    admit()
    with pytest.raises(controls.ControlError, match="pool-disabled"):
        admission.reserve(**request("general"))
    assert controls.operator_request("status")["dispatch_enabled"] is False
    assert len(held()) == 1


def another_account_selected(monkeypatch):
    return {"account": "someone-else"}


def another_account_logged_in(monkeypatch):
    controls.publish_observation(
        "claude-code", None, started_at=time.time(), reason="identity-mismatch"
    )


def stale_reading(monkeypatch):
    later = time.time() + 122
    monkeypatch.setattr(controls.time, "time", lambda: later)
    publish("pi-openai", later)


@pytest.mark.spec("Scoped triage admission")
@pytest.mark.parametrize(
    "arrange,refusal",
    [
        (another_account_selected, "subscription-mismatched"),
        (another_account_logged_in, "subscription-mismatched"),
        (stale_reading, "sample-stale"),
        (lambda _: configure(reserve_percent=95), "weekly-reserve-reached"),
        (lambda _: configure(daily_limit_percent=14), "daily-baseline-missing"),
        (lambda _: configure(daily_limit_percent=None, timezone=None), "daily-allowance-unproven"),
    ],
    ids=[
        "selected-account",
        "logged-in-account",
        "stale",
        "below-reserve",
        "no-daily-baseline",
        "no-daily-rule",
    ],
)
def test_an_unproven_subscription_is_refused_without_trying_another(
    authority, monkeypatch, arrange, refusal
):
    changes = arrange(monkeypatch) or {}
    providers = controls.operator_request("status")["providers"]
    assert providers["pi-openai"]["quota"]["available"], "an alternate provider was on offer"
    with pytest.raises(admission.AdmissionError, match=refusal):
        admit(**changes)
    assert held() == []


def failed_read(reason):
    """A collector run that brought nothing back; the earlier reading stays."""
    controls.publish_observation("claude-code", None, started_at=time.time(), reason=reason)


@pytest.mark.spec("Scoped triage admission")
def test_a_failed_read_holds_triage_until_a_fresh_matching_one(authority):
    failed_read("identity-mismatch")
    with pytest.raises(admission.AdmissionError, match="subscription-mismatched"):
        admit()
    # The newer failure hides the mismatch, and says nothing about which account is signed in.
    failed_read("collector-timeout")
    claude = controls.operator_request("status")["providers"]["claude-code"]
    assert claude["quota"]["available"], "the earlier reading is still fresh and within allowance"
    with pytest.raises(
        admission.AdmissionError,
        match=r"latest-read-failed.*collector-timeout.*quota refresh --provider claude-code",
    ):
        admit()
    assert held() == []
    publish("claude-code", time.time())
    admit()
    assert len(held()) == 1


def attempt(**changes):
    return {"triage": True, "issue": ISSUE, "evidence": EVIDENCE, "account": "local", **changes}


@pytest.mark.spec("Scoped triage admission")
def test_two_requests_for_one_issue_race_for_one_attempt(authority, pool):
    recased = {"host": "GitHub.com", "repository": "Owner/Project", "number": 17}
    outcomes = race(pool, [attempt(), attempt(issue=recased, evidence="sha256:other")])
    assert outcomes.count("reserved") == 1, "one issue admits one triage attempt"
    assert sum("logical-attempt-held" in outcome for outcome in outcomes) == 1
    assert len(held()) == 1


@pytest.mark.spec("Scoped triage admission")
def test_triage_and_general_work_race_for_the_last_worker_slot(authority, pool):
    occupy("existing")
    outcomes = race(pool, [attempt(), request("reviewer")])
    assert outcomes.count("reserved") == 1, "exactly one obtains the remaining shared slot"
    assert sum("worker-slots-held" in outcome for outcome in outcomes) == 1
    assert admission.status()["slots_held"] == 2


@pytest.mark.spec("Scoped triage admission")
@pytest.mark.parametrize(
    "occupants,refusal",
    [
        ([{"issue": {**ISSUE, "number": 18}}], "issue-slot-held"),
        ([{}, {}], "worker-slots-held"),
    ],
    ids=["another-issue", "both-workers"],
)
def test_occupied_capacity_refuses_a_triage_attempt(authority, occupants, refusal):
    for index, changes in enumerate(occupants):
        occupy(f"build-{index}", **changes)
    before = held()
    with pytest.raises(admission.AdmissionError, match=refusal):
        admit()
    assert held() == before


@pytest.mark.spec("Scoped triage admission")
def test_the_reservation_binds_the_exact_issue_evidence_and_account(authority):
    permit = admit()
    with closing(sqlite3.connect(controls.state_path())) as db:
        rows = db.execute(
            "SELECT id,assignment_id,worker_id,host,repository,number,step,fingerprint,route,"
            "subscription FROM reservations WHERE state='reserved'"
        ).fetchall()
    assert rows == [
        (
            permit["reservation_id"],
            permit["assignment_id"],
            permit["worker_id"],
            "github.com",
            "owner/project",
            17,
            "triage",
            EVIDENCE,
            "claude-code",
            '{"account": "local", "provider": "claude"}',
        )
    ]
    # A later invocation may select the same issue again, once this attempt is proven over.
    admission.release(permit["assignment_id"], permit["worker_id"], evidence="never-started")
    assert admit()["reservation_id"] != permit["reservation_id"]


# An inert stand-in for a worker: it records its launch, then ends the way `mode` says.
INERT = """
import os, signal, sys, time
mode, log = sys.argv[1], sys.argv[2]
signal.alarm(10)  # a hard cap, so no run can leave a child behind
with open(log, "a") as out:
    out.write("%d\\n" % os.getpid())
if mode.startswith("exit-"):
    sys.exit(int(mode[5:]))
if mode.startswith("leave-"):
    ready, done = os.pipe()
    survivor = os.fork()
    if not survivor:
        signal.alarm(10)
        if mode == "leave-new-session":
            os.setsid()  # out of the group, still holding what it inherited
            os.write(done, b".")
        else:
            os.closerange(3, 1024)  # in the group, holding nothing
        time.sleep(10)
        os._exit(0)
    with open(log + ".survivor", "w") as out:
        out.write("%d\\n" % survivor)
    if mode == "leave-new-session":
        os.read(ready, 1)
    sys.exit(0)
if mode == "signalled":
    os.kill(os.getpid(), signal.SIGKILL)
if mode == "interrupt":
    os.kill(os.getppid(), signal.SIGUSR1)
if mode == "orphan":
    os.kill(os.getppid(), signal.SIGKILL)
    sys.exit(0)
time.sleep(10)
"""


@pytest.fixture
def launches(tmp_path):
    path = tmp_path / "launches"
    yield path
    for pid in launched(path.with_name("launches.survivor")):
        with suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def inert(mode, launches):
    return [sys.executable, "-I", "-S", "-c", INERT, mode, str(launches)]


def launched(path):
    """The pids of the children that ran."""
    return [int(line) for line in path.read_text().split()] if path.exists() else []


def states():
    with closing(sqlite3.connect(controls.state_path())) as db:
        return dict(db.execute("SELECT assignment_id,state FROM reservations").fetchall())


def supervise(permit, argv, **changes):
    return triage.supervise(permit, argv=argv, **{"evidence": EVIDENCE, "timeout": 10, **changes})


@pytest.mark.spec("Supervised proposal lifetime")
@pytest.mark.parametrize("status", [0, 3], ids=["success", "failure-status"])
def test_a_worker_that_exits_settles_only_its_own_reservation_once(authority, launches, status):
    occupy("build")
    permit = admit()
    assert supervise(permit, inert(f"exit-{status}", launches)) == status
    assert states() == {"build": "reserved", permit["assignment_id"]: "stopped"}
    with pytest.raises(admission.AdmissionError, match="not an unstarted attempt"):
        supervise(permit, inert("exit-0", launches))
    assert len(launched(launches)) == 1, "a settled permit launches nothing"
    assert states() == {"build": "reserved", permit["assignment_id"]: "stopped"}


@pytest.mark.spec("Supervised proposal lifetime")
def test_a_worker_that_cannot_start_settles_only_its_own_reservation(authority, tmp_path):
    occupy("build")
    permit = admit()
    with pytest.raises(admission.AdmissionError, match="did not start"):
        supervise(permit, [str(tmp_path / "no-such-worker")])
    assert states() == {"build": "reserved", permit["assignment_id"]: "never-started"}


def paused(monkeypatch):
    controls.operator_request("pause")


def changed_evidence(monkeypatch):
    return {"evidence": "sha256:" + "f" * 64}


def reserve_raised(monkeypatch):
    configure(reserve_percent=95)


@pytest.mark.spec("Supervised proposal lifetime")
@pytest.mark.parametrize(
    "arrange,refusal",
    [
        (paused, "operator-paused"),
        (changed_evidence, "evidence-changed"),
        (another_account_logged_in, "subscription-mismatched"),
        (reserve_raised, "weekly-reserve-reached"),
    ],
    ids=["paused", "evidence", "account", "quota"],
)
def test_an_attempt_no_longer_permitted_is_cancelled_before_launch(
    authority, launches, monkeypatch, arrange, refusal
):
    occupy("build")
    permit = admit()
    changes = arrange(monkeypatch) or {}
    with pytest.raises(admission.AdmissionError, match=refusal):
        supervise(permit, inert("exit-0", launches), **changes)
    assert launched(launches) == []
    assert states() == {"build": "reserved", permit["assignment_id"]: "never-started"}


def no_authority(monkeypatch):
    monkeypatch.setattr(controls, "triage_available", lambda: False)


@pytest.mark.spec("Supervised proposal lifetime")
@pytest.mark.parametrize(
    "arrange,refusal",
    [(no_authority, "pool-disabled"), (agent_caller, "plain terminal")],
    ids=["no-live-route", "agent-caller"],
)
def test_supervision_without_operator_triage_authority_starts_nothing(
    authority, launches, monkeypatch, arrange, refusal
):
    permit = admit()
    arrange(monkeypatch)
    with pytest.raises(controls.ControlError, match=refusal):
        supervise(permit, inert("exit-0", launches))
    assert launched(launches) == []
    assert states() == {permit["assignment_id"]: "reserved"}


def assert_held_without_relaunch(permit, launches):
    """A later process holding the same permit can neither launch, cancel nor spend again."""
    held_state = {permit["assignment_id"]: "reserved"}
    assert states() == held_state
    for changes in ({}, {"evidence": "sha256:changed"}):
        with pytest.raises(admission.AdmissionError, match="not an unstarted attempt"):
            supervise(permit, inert("exit-0", launches), **changes)
    with pytest.raises(admission.AdmissionError, match="logical-attempt-held"):
        admit()
    assert states() == held_state
    assert len(launched(launches)) == 1


@pytest.mark.spec("Supervised proposal lifetime")
def test_a_timeout_stops_only_the_launched_child_and_keeps_the_reservation(
    authority, launches, tmp_path
):
    bystander = subprocess.Popen(inert("hang", tmp_path / "bystander"))
    try:
        permit = admit()
        with pytest.raises(admission.AdmissionError, match="unresolved: timeout"):
            supervise(permit, inert("hang", launches), timeout=1)
        with pytest.raises(ProcessLookupError):
            os.kill(launched(launches)[0], 0)
        assert bystander.poll() is None, "a process that only looks alike is left alone"
        assert_held_without_relaunch(permit, launches)
    finally:
        bystander.kill()
        bystander.wait()


@pytest.mark.spec("Supervised proposal lifetime")
@pytest.mark.parametrize(
    "mode,reason",
    [
        ("signalled", "interrupted"),
        ("leave-same-group", "possible-survivor"),
        ("leave-new-session", "possible-survivor"),
    ],
)
def test_an_unproven_ending_keeps_the_reservation(authority, launches, monkeypatch, mode, reason):
    monkeypatch.setattr(triage, "QUIESCENCE_SECONDS", 0.2)
    permit = admit()
    with pytest.raises(admission.AdmissionError, match="unresolved: " + reason):
        supervise(permit, inert(mode, launches))
    assert_held_without_relaunch(permit, launches)


@pytest.fixture
def interruptible():
    def interrupt(*_):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGUSR1, interrupt)
    yield
    signal.signal(signal.SIGUSR1, previous)


@pytest.mark.spec("Supervised proposal lifetime")
def test_an_interrupted_supervisor_keeps_the_reservation(authority, launches, interruptible):
    permit = admit()
    with pytest.raises(KeyboardInterrupt):
        supervise(permit, inert("interrupt", launches))
    assert_held_without_relaunch(permit, launches)


def supervise_elsewhere(state, permit, argv):
    os.environ["XDG_STATE_HOME"] = str(state)
    with (
        mock.patch.object(controls, "triage_available", return_value=True),
        mock.patch.object(controls, "require_operator"),
    ):
        supervise(permit, argv)


@pytest.mark.spec("Supervised proposal lifetime")
def test_a_lost_supervisor_leaves_the_reservation_held(authority, pool, launches):
    permit = admit()
    supervisor = multiprocessing.get_context("spawn").Process(
        target=supervise_elsewhere, args=(pool, permit, inert("orphan", launches))
    )
    supervisor.start()
    supervisor.join(timeout=10)
    assert supervisor.exitcode == -signal.SIGKILL, "the child took its supervisor away"
    assert_held_without_relaunch(permit, launches)
