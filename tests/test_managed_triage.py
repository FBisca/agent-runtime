"""Scoped triage admission and supervision in the shared pool, under synthetic test authority only."""

import hashlib
import importlib.util
import json
import multiprocessing
import os
import signal
import sqlite3
import subprocess
import sys
import termios
import time
from contextlib import closing, contextmanager, suppress
from datetime import datetime
from functools import partial
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from agent_runtime import agent_runtime as runtime
from agent_runtime import interactive_triage as interactive
from agent_runtime import managed_admission as admission
from agent_runtime import managed_build, pilot_guest
from agent_runtime import managed_controls as controls
from agent_runtime import managed_triage as triage
from agent_runtime import triage_containment as containment
from test_managed_admission import ISSUE, race, request

pytest_plugins = ["test_managed_admission"]
pytestmark = pytest.mark.integration

PACKET = b"private evidence packet"
EVIDENCE = "sha256:" + hashlib.sha256(PACKET).hexdigest()
ROUTES = {"claude-code": "claude", "pi-openai": "codex"}
# The billing organization the synthetic Claude readings and login name, and its unique id.
ORG = "Synthetic Organization"
ORG_ID = "synthetic-org-id"
IDENTITY = f"{ORG} (id {ORG_ID})"
# Captured before any fixture stands in for the operator's terminal or for this Mac's installation.
REQUIRE_OPERATOR = controls.require_operator
READY = getattr(pilot_guest, "ready", None)
HANDOFF = pytest.mark.spec("Attended Claude runner handoff")
SEPARATION = pytest.mark.spec("Legacy triage separation")


def publish(
    route,
    observed_at,
    *,
    short=10,
    weekly=10,
    organization=ORG,
    organization_id=ORG_ID,
    account="local",
    **extra,
):
    controls.publish_observation(
        route,
        {
            "provider": ROUTES[route],
            "account": account,
            "organization": organization,
            "organization_id": organization_id,
            "observed_at": observed_at,
            "short": {"used_percent": short, "window_minutes": 300, "resets_at": observed_at + 300},
            "weekly": {"used_percent": weekly, "window_minutes": 10080, "resets_at": WEEK_ENDS},
            **extra,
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


@pytest.fixture(autouse=True)
def unapproved():
    """An approval lives in one process, which a real command has to itself and tests share."""
    triage._approved.clear()
    triage._excepted.clear()


@pytest.fixture
def daily(pool, monkeypatch):
    """Both subscriptions fresh, above reserve, with a proven local-midnight baseline.

    No guest is prepared, whatever this Mac holds, so no live route is installed.
    """
    monkeypatch.setattr(pilot_guest, "ready", lambda: False, raising=False)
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


@pytest.fixture
def rehearsal(authority, monkeypatch):
    """The uncontained rehearsal's own authority, which the pilot's never grants."""
    monkeypatch.setattr(controls, "rehearsal_available", lambda: True)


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
        (None, {"organization": "Another Organization"}, "organization-mismatched"),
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
        "other-organization",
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


def an_interactive_limit_overridden():
    """An overridden limit stands in this pool."""
    with controls.control_database(write=True) as db:
        db.execute("INSERT INTO interactive_override VALUES ('trial','operator-paused')")


@SEPARATION
@pytest.mark.spec("Scoped triage admission")
@pytest.mark.parametrize("interactive_use", [False, True], ids=["unused", "interactive-used"])
def test_triage_authority_and_general_dispatch_never_enable_each_other(
    daily, monkeypatch, interactive_use
):
    if interactive_use:
        an_interactive_limit_overridden()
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
    with pytest.raises(controls.ControlError, match="rehearsal-disabled"):
        triage.require_rehearsal()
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
            '{"account": "local", "organization": "%s", "provider": "claude"}' % IDENTITY,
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
def test_a_worker_that_exits_settles_only_its_own_reservation_once(rehearsal, launches, status):
    occupy("build")
    permit = admit()
    assert supervise(permit, inert(f"exit-{status}", launches)) == status
    assert states() == {"build": "reserved", permit["assignment_id"]: "stopped"}
    with pytest.raises(admission.AdmissionError, match="not an unstarted attempt"):
        supervise(permit, inert("exit-0", launches))
    assert len(launched(launches)) == 1, "a settled permit launches nothing"
    assert states() == {"build": "reserved", permit["assignment_id"]: "stopped"}


@pytest.mark.spec("Supervised proposal lifetime")
def test_a_worker_that_cannot_start_settles_only_its_own_reservation(rehearsal, tmp_path):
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
    rehearsal, launches, monkeypatch, arrange, refusal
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
    rehearsal, launches, monkeypatch, arrange, refusal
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
    rehearsal, launches, tmp_path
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
def test_an_unproven_ending_keeps_the_reservation(rehearsal, launches, monkeypatch, mode, reason):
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
def test_an_interrupted_supervisor_keeps_the_reservation(rehearsal, launches, interruptible):
    permit = admit()
    with pytest.raises(KeyboardInterrupt):
        supervise(permit, inert("interrupt", launches))
    assert_held_without_relaunch(permit, launches)


def supervise_elsewhere(state, permit, argv):
    os.environ["XDG_STATE_HOME"] = str(state)
    with (
        mock.patch.object(controls, "triage_available", return_value=True),
        mock.patch.object(controls, "rehearsal_available", return_value=True),
        mock.patch.object(controls, "require_operator"),
    ):
        supervise(permit, argv)


@pytest.mark.spec("Supervised proposal lifetime")
def test_a_lost_supervisor_leaves_the_reservation_held(rehearsal, pool, launches):
    permit = admit()
    supervisor = multiprocessing.get_context("spawn").Process(
        target=supervise_elsewhere, args=(pool, permit, inert("orphan", launches))
    )
    supervisor.start()
    supervisor.join(timeout=10)
    assert supervisor.exitcode == -signal.SIGKILL, "the child took its supervisor away"
    assert_held_without_relaunch(permit, launches)


BOOT = "boot-at-launch"


def vm(script, asked=None, meanwhile=lambda: None, reply=b"reply", status=0):
    """A stand-in for the contained run: `script` is how far the attempt gets, and then what.

    "claimed" is before the VM is asked to start, "started" after, "ended" after the kernel reported
    the original VM's exit. `dies-` loses the supervisor there, `fails-` refuses the attempt.
    `meanwhile` happens while the guest boots, before the packet is handed over.
    """
    how, _, point = script.rpartition("-")

    def stop():
        if how == "dies":
            os.kill(os.getpid(), signal.SIGKILL)
        raise containment.ContainmentError("Triage attempt ended: stand-in-failure.")

    def run(argv, payload, *, timeout, starting, handoff, ended):
        if point == "claimed":
            stop()
        starting("triage-stand-in")
        meanwhile()
        try:
            handoff(dict(GUEST_REPORT))
        except controls.ControlError:
            ended()  # as the real run does: a withheld guest is shut down and its exit reported
            raise
        if asked is not None:
            asked.append(payload)
        if point == "started":
            stop()
        ended()
        if how in ("dies", "fails"):
            stop()
        return containment.Result(status, reply, 4242)

    return run


# The login report of a runner signed in to the admitted account's own subscription.
LOGIN = {
    "loggedIn": True,
    "authMethod": "claude.ai",
    "apiProvider": "firstParty",
    "email": "local",
    "orgName": ORG,
    "orgId": ORG_ID,
    "subscriptionType": "max",
}


# What the client in the prepared guest reports of itself before anything is sent to it: its login,
# and the session the very command to be run would give it.
SESSION = {"tools": [], "mcp_servers": [], "plugins": [], "apiKeySource": "none"}
GUEST_REPORT = {"login": LOGIN, "session": SESSION}


def signed_in_as(monkeypatch, report):
    """The guest's client reports another login: `report()` in place of LOGIN."""
    monkeypatch.setattr(triage, "effective_login", lambda _: report())


@pytest.fixture
def signed_in(monkeypatch):
    signed_in_as(monkeypatch, lambda: dict(LOGIN))


@pytest.fixture
def boot(monkeypatch):
    monkeypatch.setattr(containment, "boot_session", lambda: BOOT)


def rebooted(monkeypatch):
    monkeypatch.setattr(containment, "boot_session", lambda: "a-later-boot")


def approve(permit, argv=None, payload=PACKET, typed=None, terminal=True):
    """The operator, at a synthetic terminal, answers for what `permit` was admitted to send.

    `typed` stands for any answer but the phrase asked for.
    """
    with closing(sqlite3.connect(controls.state_path())) as db:
        query = "SELECT host,repository,number,subscription FROM reservations WHERE id=?"
        host, repository, number, recipient = db.execute(
            query, (permit["reservation_id"],)
        ).fetchone()
    answer = f"send {repository}#{number}" if typed is None else typed
    with (
        mock.patch.object(os, "isatty", return_value=terminal),
        mock.patch.object(termios, "tcflush"),
        mock.patch("builtins.input", return_value=answer),
    ):
        return triage.consent(
            issue={"host": host, "repository": repository, "number": number},
            argv=list(triage.READINESS_COMMAND if argv is None else argv),
            payload=payload,
            recipient=json.loads(recipient),
        )


def contain(permit, approved=True, **changes):
    """One attempt, with the operator's consent first where it sends more than the fixed example."""
    command = list(triage.READINESS_COMMAND)
    args = {"argv": command, "payload": PACKET, "timeout": 10, **changes}
    private = (args["payload"], tuple(args["argv"])) != (
        triage.READINESS_PAYLOAD,
        triage.READINESS_COMMAND,
    )
    if approved and private:
        # What refuses the consent refuses the attempt too, which is what a test reads.
        with suppress(controls.ControlError, sqlite3.Error, TypeError):
            approve(permit, args["argv"], args["payload"])
    return triage.supervise_contained(permit, **args)


@contextmanager
def elsewhere(state, script, asked=None):
    """The stand-ins a supervisor in another process runs under."""
    os.environ["XDG_STATE_HOME"] = str(state)
    with (
        mock.patch.object(controls, "triage_available", return_value=True),
        mock.patch.object(controls, "require_operator"),
        mock.patch.object(triage, "effective_login", return_value=LOGIN),
        mock.patch.object(containment, "boot_session", return_value=BOOT),
        mock.patch.object(pilot_guest, "_launch", vm(script, asked)),
    ):
        yield


def contain_elsewhere(state, permit, script):
    with elsewhere(state, script):
        contain(permit)


# The one issue a readiness check names: its input is a fixed synthetic example.
SYNTHETIC = {"host": "github.com", "repository": "synthetic-example/readiness-check", "number": 1}


def check(script="returns-ended", *, status=0, admitted=None, **changes):
    """A readiness check through the stand-in VM, and its permit; nothing is verified."""
    fixed = triage.READINESS_PAYLOAD
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(containment, "boot_session", lambda: BOOT)
        patch.setattr(pilot_guest, "_launch", vm(script, status=status))
        digest = triage.evidence_digest(fixed)
        permit = admit(issue=SYNTHETIC, evidence=digest, **(admitted or {}))
        with suppress(admission.AdmissionError):
            contain(permit, payload=fixed, **changes)
    return permit


def prove(**admitted):
    """A verified readiness check, leaving no reservation behind in this pool."""
    permit = check(admitted=admitted)
    triage.verify_readiness(permit["reservation_id"])
    with controls.control_database(write=True) as db:
        db.execute("DELETE FROM reservations WHERE id=?", (permit["reservation_id"],))


@pytest.fixture
def proven(authority):
    prove()


def lose_supervisor(state, permit, point):
    """A supervisor in its own process, killed at `point` with no chance to clean up."""
    supervisor = multiprocessing.get_context("spawn").Process(
        target=contain_elsewhere, args=(state, permit, "dies-" + point)
    )
    supervisor.start()
    supervisor.join(timeout=10)
    assert supervisor.exitcode == -signal.SIGKILL, "the supervisor was not lost at " + point


def hold(permit):
    return {
        "reservation_id": permit["reservation_id"],
        "assignment_id": permit["assignment_id"],
        "repository": ISSUE["repository"],
        "number": ISSUE["number"],
        "step": "triage",
        "route": "claude-code",
        "started_at": mock.ANY,
        "address": None,
    }


@pytest.mark.spec("Pilot reservation reconciliation")
@pytest.mark.spec("Held slot detail")
@pytest.mark.parametrize("point", ["admitted", "claimed", "started"])
def test_an_interrupted_attempt_stays_identifiable_without_its_packet_or_a_replacement(
    authority, pool, boot, proven, monkeypatch, point
):
    permit = admit()
    if point != "admitted":
        lose_supervisor(pool, permit, point)

    status = controls.operator_request("status")

    assert status["unresolved_operations"] == [hold(permit)]
    assert status["active_issue"] == ISSUE
    assert EVIDENCE not in str(status) and PACKET.decode() not in str(status)
    assert PACKET not in controls.state_path().read_bytes(), "the packet is never stored"
    with pytest.raises(admission.AdmissionError, match="logical-attempt-held"):
        admit()
    if point != "admitted":
        asked = []
        monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))
        with pytest.raises(admission.AdmissionError, match="not an unstarted attempt"):
            contain(permit)
        assert asked == []
    assert held() == [hold(permit)]


@pytest.mark.spec("Pilot reservation reconciliation")
@pytest.mark.parametrize(
    "point,reboot,state",
    [
        ("admitted", False, "never-started"),
        ("claimed", False, "never-started"),
        ("started", True, "stopped"),
        ("ended", False, "stopped"),
    ],
    ids=["never-launched", "never-asked-to-start", "rebooted-since-start", "exit-reported"],
)
def test_reconciling_twice_releases_only_the_matching_attempt_once(
    pool, boot, proven, monkeypatch, point, reboot, state
):
    occupy("build")
    permit = admit()
    if point != "admitted":
        lose_supervisor(pool, permit, point)
    if reboot:
        rebooted(monkeypatch)
    name = None if point in ("admitted", "claimed") else "triage-stand-in"
    released = {
        "reservation_id": permit["reservation_id"],
        "state": state,
        "released": True,
        "container": name,
    }

    assert triage.reconcile(permit["reservation_id"]) == released
    assert states() == {"build": "reserved", permit["assignment_id"]: state}
    later = admit()
    assert triage.reconcile(permit["reservation_id"]) == {**released, "released": False}
    assert states() == {
        "build": "reserved",
        permit["assignment_id"]: state,
        later["assignment_id"]: "reserved",
    }


def aged(permit, monkeypatch):
    later = time.time() + 30 * 86400
    monkeypatch.setattr(controls.time, "time", lambda: later)
    return permit["reservation_id"]


def from_an_agent(permit, monkeypatch):
    agent_caller(monkeypatch)
    return permit["reservation_id"]


def boot_unreadable(permit, monkeypatch):
    def unreadable():
        raise containment.ContainmentError("boot-unreadable")

    monkeypatch.setattr(containment, "boot_session", unreadable)
    return permit["reservation_id"]


@pytest.mark.spec("Pilot reservation reconciliation")
@pytest.mark.parametrize(
    "offer,explanation",
    [
        (from_an_agent, "plain terminal"),
        (aged, "restart this Mac"),
        (boot_unreadable, "restart this Mac"),
        (lambda permit, _: permit["assignment_id"], "no triage attempt.*status"),
        (lambda permit, _: permit["worker_id"], "no triage attempt.*status"),
    ],
    ids=["agent", "elapsed-time", "boot-unreadable", "assignment-id", "worker-id"],
)
def test_an_unproven_termination_leaves_the_hold_with_an_explanation(
    authority, pool, boot, proven, monkeypatch, offer, explanation
):
    permit = admit()
    lose_supervisor(pool, permit, "started")
    offered = offer(permit, monkeypatch)
    before = states()

    with pytest.raises(controls.ControlError, match=explanation):
        triage.reconcile(offered)

    assert states() == before == {permit["assignment_id"]: "reserved"}


@pytest.mark.spec("Pilot reservation reconciliation")
def test_nothing_reconciles_a_worker_that_ran_without_a_boundary_or_general_work(
    rehearsal, launches, boot, monkeypatch
):
    monkeypatch.setattr(triage, "QUIESCENCE_SECONDS", 0.2)
    occupy("build")
    permit = admit()
    with pytest.raises(admission.AdmissionError, match="unresolved: interrupted"):
        supervise(permit, inert("signalled", launches))
    general = next(row for row in held() if row["assignment_id"] == "build")
    rebooted(monkeypatch)
    before = states()

    with pytest.raises(admission.AdmissionError, match="no containment boundary"):
        triage.reconcile(permit["reservation_id"])
    with pytest.raises(admission.AdmissionError, match="no triage attempt"):
        triage.reconcile(general["reservation_id"])

    assert states() == before


@pytest.mark.spec("Pilot reservation reconciliation")
@pytest.mark.parametrize(
    "script,state",
    [
        ("returns-ended", "stopped"),
        ("fails-claimed", "never-started"),
        ("fails-ended", "stopped"),
        ("fails-started", "reserved"),
    ],
    ids=["completed", "refused-before-start", "failed-after-exit", "exit-unproven"],
)
def test_a_contained_attempt_settles_only_on_what_is_proven(
    authority, signed_in, boot, proven, monkeypatch, script, state
):
    monkeypatch.setattr(pilot_guest, "_launch", vm(script))
    permit = admit()

    if script == "returns-ended":
        assert contain(permit).reply == b"reply"
    else:
        with pytest.raises(admission.AdmissionError, match="stand-in-failure") as refused:
            contain(permit)
        # A hold that stays says how to end it; a settled one offers nothing to run.
        way_out = "agent-dispatcher reconcile " + permit["reservation_id"]
        assert (way_out in str(refused.value)) is (state == "reserved"), refused.value

    assert states() == {permit["assignment_id"]: state}


@pytest.mark.spec("Pilot reservation reconciliation")
def test_an_attempt_reconciled_before_its_vm_is_asked_for_never_starts(
    authority, boot, proven, monkeypatch
):
    asked, permit = [], admit()
    stand_in = vm("returns-ended", asked)

    def reconciled_first(*args, **kwargs):
        assert triage.reconcile(permit["reservation_id"])["released"]
        return stand_in(*args, **kwargs)

    monkeypatch.setattr(pilot_guest, "_launch", reconciled_first)

    with pytest.raises(admission.AdmissionError, match="attempt-settled"):
        contain(permit)

    assert asked == []
    assert states() == {permit["assignment_id"]: "never-started"}


@pytest.mark.spec("Supervised proposal lifetime")
@pytest.mark.spec("Bounded pilot exchange")
def test_a_packet_other_than_the_admitted_one_is_cancelled_before_any_vm(
    authority, signed_in, boot, monkeypatch
):
    asked, permit = [], admit()
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))

    with pytest.raises(admission.AdmissionError, match="evidence-changed"):
        contain(permit, payload=b"a packet nobody admitted")

    assert asked == []
    assert states() == {permit["assignment_id"]: "never-started"}


@pytest.mark.spec("Pilot reservation reconciliation")
def test_reconciling_where_no_pool_exists_creates_none(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(controls, "require_operator", lambda: None)

    with pytest.raises(admission.AdmissionError, match="no triage attempt.*status"):
        triage.reconcile("0" * 32)

    assert not controls.state_path().exists(), "a refusal must leave the machine as it found it"
    assert controls.operator_request("status")["operator_intent"] == "stopped"


def login(**changes):
    return lambda: {**LOGIN, **changes}


@pytest.mark.spec("Pilot subscription verification")
@pytest.mark.parametrize(
    "report",
    [
        lambda: None,  # the client reports no login
        lambda: "local",
        login(loggedIn=False),
        login(email="someone-else"),
        login(subscriptionType=None),
        login(apiKeySource="ANTHROPIC_API_KEY"),  # a key is billed beside a signed-in account
        login(authMethod="oauth_token"),
        login(apiProvider="bedrock"),
        login(orgName="Another Organization"),  # one email signs in to both
        login(orgName=None),
        login(orgName=[ORG, "Another Organization"]),
        login(orgId="another-org-id"),  # two organizations can share a name
        login(orgId=None),
    ],
    ids=[
        "no-login",
        "unreadable",
        "signed-out",
        "another-account",
        "no-subscription",
        "api-key",
        "token",
        "cloud-provider",
        "same-email-another-organization",
        "no-organization",
        "several-organizations",
        "same-name-another-organization",
        "name-without-id",
    ],
)
def test_a_login_that_is_not_the_observed_subscription_receives_nothing(
    authority, boot, proven, monkeypatch, report
):
    signed_in_as(monkeypatch, report)
    asked, started = [], []
    monkeypatch.setattr(
        pilot_guest, "_launch", vm("returns-ended", asked, meanwhile=lambda: started.append(True))
    )
    occupy("build")
    permit = admit()

    with pytest.raises(admission.AdmissionError, match="login-unverified"):
        contain(permit)

    assert asked == [], "the evidence never reaches a guest on another login or billing route"
    assert started == [True], "no second guest, route or provider is tried"
    assert states() == {"build": "reserved", permit["assignment_id"]: "stopped"}


def booting(change):
    """What changes between the launch and the handoff."""

    def arrange(monkeypatch, permit):
        return lambda: change(monkeypatch, permit)

    return arrange


def clock_moved(seconds):
    def change(monkeypatch, permit):
        later = time.time() + seconds
        monkeypatch.setattr(controls.time, "time", lambda: later)

    return booting(change)


def used(window, percent):
    """A newer reading of the same windows with one of them further spent."""

    def change(monkeypatch, permit):
        publish("claude-code", time.time(), **{window: percent})

    return booting(change)


def exhausted_with_no_reserve(monkeypatch, permit):
    configure(reserve_percent=None)
    return used("short", 100)(monkeypatch, permit)


def week_exhausted_with_no_reserve(monkeypatch, permit):
    # A daily allowance wide enough that only the spent week can refuse.
    reopen_day(reserve_percent=None, daily_limit_percent=100)
    return used("weekly", 100)(monkeypatch, permit)


@pytest.fixture
def reset_imminent(monkeypatch):
    """The weekly window resets in ten minutes; request before the readings are published."""
    monkeypatch.setattr(sys.modules[__name__], "WEEK_ENDS", time.time() + 600)


@HANDOFF
@pytest.mark.spec("Pilot subscription verification")
@pytest.mark.parametrize(
    "arrange,refusal",
    [
        (booting(lambda *_: failed_read("collector-timeout")), "latest-read-failed"),
        (clock_moved(122), "sample-stale"),
        (booting(lambda *_: configure(reserve_percent=95)), "weekly-reserve-reached"),
        (booting(lambda *_: configure(daily_limit_percent=14)), "daily-baseline-missing"),
        (used("weekly", 25), "daily-limit-reached"),
        (exhausted_with_no_reserve, "allowance-exhausted"),
        (week_exhausted_with_no_reserve, "allowance-exhausted"),
    ],
    ids=[
        "failed-read",
        "stale",
        "reserve",
        "daily-baseline",
        "daily-allowance",
        "short-exhausted",
        "weekly-exhausted",
    ],
)
def test_insufficient_quota_at_the_handoff_starts_no_inference_before_an_imminent_reset(
    reset_imminent, signed_in, boot, proven, monkeypatch, arrange, refusal
):
    permit = admit()
    asked = []
    meanwhile = arrange(monkeypatch, permit)
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked, meanwhile=meanwhile))

    with pytest.raises(admission.AdmissionError, match=refusal):
        contain(permit)

    assert asked == []
    assert states() == {permit["assignment_id"]: "stopped"}


@HANDOFF
@pytest.mark.spec("Pilot subscription verification")
@pytest.mark.parametrize(
    "arrange,refusal",
    [
        (booting(lambda *_: controls.operator_request("pause")), "operator-paused"),
        (
            booting(
                lambda _, permit: admission.release(
                    permit["assignment_id"], permit["worker_id"], evidence="stopped"
                )
            ),
            "attempt-settled",
        ),
        (
            booting(lambda patch, _: signed_in_as(patch, login(email="someone-else"))),
            "login-unverified",
        ),
        (booting(lambda patch, _: another_account_logged_in(patch)), "subscription-mismatched"),
        (booting(lambda patch, _: no_authority(patch)), "pool-disabled"),
        (
            booting(
                lambda *_: publish("claude-code", time.time(), organization="Another Organization")
            ),
            "organization-unverified",
        ),
        (
            booting(lambda *_: publish("claude-code", time.time(), organization_id=None)),
            "organization-unverified",
        ),
    ],
    ids=[
        "paused",
        "capacity",
        "login",
        "observed-login",
        "authority",
        "billed-organization",
        "billed-organization-incomplete",
    ],
)
def test_a_change_while_the_guest_boots_withholds_the_evidence(
    authority, signed_in, boot, proven, monkeypatch, arrange, refusal
):
    occupy("build")
    permit = admit()
    asked = []
    meanwhile = arrange(monkeypatch, permit)
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked, meanwhile=meanwhile))

    with pytest.raises(admission.AdmissionError, match=refusal):
        contain(permit)

    assert asked == []
    assert states() == {"build": "reserved", permit["assignment_id"]: "stopped"}


def reopen_day(opening=ORG, current=ORG, account="local", unique=ORG_ID, **rules):
    """The day's history anew: a midnight reading naming `opening`, a current one `current`."""
    configure(**{"daily_limit_percent": 16, **rules})  # a changed daily rule discards the history
    now = time.time()
    midnight = datetime.fromtimestamp(now, ZoneInfo(ZONE)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    controls.configure_sampling({})
    controls.configure_sampling(
        {"claude-code": {"provider": "claude", "account": account, "max_age_seconds": 121}}
    )
    for at, name in ((midnight.timestamp(), opening), (now, current)):
        publish("claude-code", at, organization=name, organization_id=unique, account=account)


def read(*organizations, organization_id=ORG_ID):
    """Later readings, naming each of `organizations` in turn."""

    def arrange():
        for organization in organizations:
            publish(
                "claude-code",
                time.time(),
                organization=organization,
                organization_id=organization_id,
            )

    return arrange


def contradicted():
    """A late reading, older than the newest one, that names another organization."""
    at = time.time()
    publish("claude-code", at)
    publish("claude-code", at - 0.001, organization="Another Organization")


@pytest.mark.spec("Pilot subscription verification")
@pytest.mark.parametrize(
    "arrange",
    [
        read(None),
        read("Another Organization"),
        read("Another Organization", ORG),
        read(""),
        contradicted,
        partial(reopen_day, "Another Organization"),
        partial(reopen_day, None),
        read(ORG, organization_id="another-org-id"),
        read(ORG, organization_id=None),
    ],
    ids=[
        "current-names-none",
        "current-names-another",
        "switched-and-back",
        "current-names-blank",
        "late-contradiction",
        "baseline-names-another",
        "baseline-names-none",
        "current-shares-the-name-only",
        "current-names-no-id",
    ],
)
def test_a_reading_or_baseline_of_no_single_organization_denies_only_the_pilot(
    authority, signed_in, boot, monkeypatch, arrange
):
    arrange()
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))
    monitored = controls.operator_request("status")["providers"]["claude-code"]
    permit = admit()

    with pytest.raises(admission.AdmissionError, match="organization-unverified"):
        contain(permit)

    assert asked == []
    assert states() == {permit["assignment_id"]: "never-started"}
    assert monitored["quota"]["state"] == "eligible", "ordinary monitoring is unaffected"
    assert "Organization" not in str(monitored), "status prints no organization name"


SINGLE = pytest.mark.spec("Single-subscription pilot matching")
STRICT = pytest.mark.spec("Strict matching of identified organizations")
PERSONAL = "Another Organization"
NOTHING_NAMED = {"opening": None, "current": None, "unique": None}
NO_LOGIN_ORGANIZATION = {"orgName": None, "orgId": None}


def confirmed():
    """What approving the review that states the single-subscription assumption hands to admit."""
    return {
        "organization": controls.billed_organization("claude-code"),
        "single_subscription": controls.organization_evidence("claude-code"),
    }


def naming(name, unique):
    """The day's readings, each naming this much of one organization."""
    reopen_day(name, name, unique=unique)


@SINGLE
@pytest.mark.parametrize(
    "name,unique,changes",
    [
        (None, None, {}),
        (ORG, None, {}),
        (None, None, NO_LOGIN_ORGANIZATION),
        (ORG, None, NO_LOGIN_ORGANIZATION),
        (ORG, None, {"orgId": None}),
        (None, None, {"subscriptionType": "pro"}),
    ],
    ids=[
        "readings-name-none",
        "readings-name-no-id",
        "neither-names-any",
        "login-names-none",
        "login-names-no-id",
        "pro-plan",
    ],
)
def test_a_confirmed_single_subscription_is_not_blocked_by_missing_organization_fields(
    authority, boot, monkeypatch, name, unique, changes
):
    naming(name, unique)
    signed_in_as(monkeypatch, login(**changes))
    prove(**confirmed())
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))

    # What is asked before the approval agrees with what the claim decides.
    triage.require_pilot({"account": "local", **confirmed()}, list(triage.READINESS_COMMAND))
    contain(admit(**confirmed()))

    assert asked == [PACKET]


@SINGLE
@pytest.mark.parametrize(
    "name,unique,report",
    [
        (None, None, lambda: None),
        (None, None, login(apiKeySource="ANTHROPIC_API_KEY")),
        (None, None, login(authMethod="oauth_token")),
        (None, None, login(apiProvider="bedrock")),
        (None, None, login(email="someone-else")),
        (None, None, login(subscriptionType="team")),
        (None, None, login(subscriptionType="enterprise")),
        (ORG, None, login(orgName=PERSONAL)),
        (ORG, None, login(orgName=PERSONAL, orgId=None)),
        (None, ORG_ID, login(orgName=None, orgId="another-org-id")),
        (None, None, login(orgName=[ORG, PERSONAL])),
        (None, None, login(orgId="")),
    ],
    ids=[
        "no-login",
        "api-key",
        "token",
        "cloud-provider",
        "another-email",
        "team-plan",
        "enterprise-plan",
        "another-name",
        "another-name-and-no-id",
        "another-id-and-no-name",
        "several-names",
        "blank-id",
    ],
)
def test_the_confirmation_excuses_no_other_route_account_or_organization(
    authority, boot, monkeypatch, name, unique, report
):
    naming(name, unique)
    prove(**confirmed())
    signed_in_as(monkeypatch, report)
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))
    permit = admit(**confirmed())

    with pytest.raises(admission.AdmissionError, match="login-unverified"):
        contain(permit)

    assert asked == []
    assert states() == {permit["assignment_id"]: "stopped"}


@SINGLE
@pytest.mark.parametrize(
    "arrange",
    [
        read("Another Organization", ORG),
        contradicted,
        partial(reopen_day, "Another Organization"),
        read(ORG, organization_id="another-org-id"),
        lambda: publish("claude-code", time.time(), organization=None, organizations_disagree=True),
        read([ORG, "Another Organization"]),
    ],
    ids=[
        "switched-and-back",
        "late-contradiction",
        "opening-names-another",
        "another-id",
        "one-reading-names-two",
        "unreadable-name",
    ],
)
def test_readings_that_conflict_offer_no_single_subscription_exception(
    authority, signed_in, boot, monkeypatch, arrange
):
    arrange()
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))
    offered = confirmed()
    permit = admit(**offered)

    with pytest.raises(admission.AdmissionError, match="organization-unverified"):
        contain(permit)

    assert offered["single_subscription"] is None
    assert asked == []


@SINGLE
def test_without_the_confirmation_a_missing_organization_still_denies(
    authority, signed_in, boot, monkeypatch
):
    naming(None, None)
    prove(**confirmed())

    assert_no_private_attempt_starts(monkeypatch, "organization-unverified")


@SINGLE
@pytest.mark.parametrize(
    "change",
    [
        read(ORG),
        read(PERSONAL, organization_id=None),
        lambda: publish("claude-code", time.time(), organization=None, organizations_disagree=True),
    ],
    ids=["now-identified", "now-named", "now-conflicting"],
)
def test_a_reviewed_identity_that_changes_voids_the_confirmation(
    authority, signed_in, boot, monkeypatch, change
):
    naming(None, None)
    reviewed = confirmed()
    prove(**reviewed)
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked, meanwhile=change))
    permit = admit(**reviewed)

    with pytest.raises(admission.AdmissionError, match="organization-mismatched"):
        contain(permit)

    assert asked == [], "a change while the guest boots withholds the evidence"
    assert states() == {permit["assignment_id"]: "stopped"}
    with pytest.raises(admission.AdmissionError, match="organization-mismatched"):
        admit(**reviewed)
    assert held() == [], "nor does it admit another attempt"


PILOT = pytest.mark.spec("Inactive live triage boundary")


@STRICT
def test_identified_readings_are_matched_strictly_whatever_was_confirmed(authority):
    recipient = {"account": "local", **confirmed()}

    with pytest.raises(admission.AdmissionError, match="organization-mismatched.*strictly"):
        admit(**confirmed())
    with pytest.raises(admission.AdmissionError, match="organization-mismatched.*strictly"):
        triage.require_pilot(recipient, list(triage.READINESS_COMMAND))

    assert held() == []


def approved_nothing(permit):
    return None


def declined(permit):
    assert approve(permit, typed="no") is False


def approved_other_bytes(permit):
    approve(permit, payload=b"another packet")


def approved_another_command(permit):
    approve(permit, argv=["claude", "--print"])


def approved_then_declined(permit):
    approve(permit)
    approve(permit, typed="")


def approved_only_an_interactive_scope(permit):
    """The operator approved an interactive assignment of the same issue, account and model."""
    scope = interactive.Scope(
        assignment_id="triage-synthetic",
        repository=ISSUE["repository"],
        number=ISSUE["number"],
        issue={},
        provider="claude-code",
        model="claude-sonnet-5-6",
        effort="high",
        recipient={"account": "local", "organization": IDENTITY},
        revisions=((ISSUE["repository"], "1" * 40),),
    )
    phrase = "approve %s#%d" % (scope.repository, scope.number)
    with mock.patch.object(interactive, "_answer", return_value=phrase):
        interactive.review(lambda: scope).claim(scope.assignment_id)


def approved_without_a_terminal(permit):
    with pytest.raises(admission.AdmissionError, match="consent-unverified.*plain terminal"):
        approve(permit, terminal=False)


@HANDOFF
@SEPARATION
@pytest.mark.parametrize(
    "arrange",
    [
        approved_only_an_interactive_scope,
        approved_nothing,
        declined,
        approved_other_bytes,
        approved_another_command,
        approved_then_declined,
        approved_without_a_terminal,
    ],
)
def test_private_bytes_no_one_approved_start_no_guest(proven, boot, monkeypatch, arrange):
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked), raising=False)
    permit = admit()
    arrange(permit)

    with pytest.raises(admission.AdmissionError, match="consent-unverified.*--pilot"):
        contain(permit, approved=False)

    assert asked == []
    assert states() == {permit["assignment_id"]: "never-started"}
    contain(admit())
    assert asked == [PACKET], "the refusal spent nothing but its own reservation"


def guest_requests(monkeypatch, meanwhile=lambda *_: None):
    """Every guest asked of the runtime's lowest launcher, on a Mac whose guest is prepared."""
    requests = []

    def run(argv, payload, *, timeout, guest, starting=None, handoff=None, ended=None):
        requests.append(payload)
        if len(requests) == 1:
            meanwhile(argv, payload, starting)
        return containment.Result(0, b"reply", 4242)

    monkeypatch.setattr(pilot_guest, "_require_prepared", lambda: None)
    monkeypatch.setattr(containment, "run", run)
    return requests


@PILOT
def test_a_direct_launch_takes_no_handoff_of_its_callers(authority, monkeypatch):
    requests = guest_requests(monkeypatch)

    with pytest.raises(TypeError):
        pilot_guest.run(list(triage.READINESS_COMMAND), PACKET, timeout=10, handoff=lambda *_: None)

    assert requests == []


def never_admitted(permit):
    return {**permit, "reservation_id": "0" * 32}


def admitted_only(permit):
    return permit


def claimed_by_a_check_of_the_callers(permit):
    admission.start_once(permit, owner="triage", check=lambda *_: None)
    return permit


@PILOT
@pytest.mark.parametrize(
    "forge", [never_admitted, admitted_only, claimed_by_a_check_of_the_callers]
)
def test_a_direct_launch_with_forged_authority_reaches_no_guest(authority, monkeypatch, forge):
    requests = guest_requests(monkeypatch)
    permit = forge(admit())

    with pytest.raises(admission.AdmissionError, match="attempt-unauthorized"):
        pilot_guest.run(
            permit["reservation_id"], list(triage.READINESS_COMMAND), PACKET, timeout=10
        )

    assert requests == []


@PILOT
def test_a_claimed_attempt_launches_only_what_it_was_claimed_for_and_once(
    proven, boot, monkeypatch
):
    permit = admit()
    command = list(triage.READINESS_COMMAND)

    def refused(argv, payload):
        with pytest.raises(admission.AdmissionError, match="attempt-unauthorized"):
            pilot_guest.run(permit["reservation_id"], argv, payload, timeout=10)

    def meanwhile(argv, payload, starting):
        refused(command, b"other bytes")
        refused(["claude", "--print"], PACKET)
        starting("triage-stand-in")
        refused(command, PACKET)  # its one guest was already asked for

    requests = guest_requests(monkeypatch, meanwhile)

    contain(permit)

    assert requests == [PACKET]


def private_attempt(monkeypatch, script="returns-ended", **changes):
    """One private attempt through the stand-in VM: its permit, and what reached the guest."""
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm(script, asked))
    permit = admit()
    contain(permit, **changes)
    return permit, asked


def assert_no_private_attempt_starts(monkeypatch, refusal, **admitted):
    before = states()
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))
    permit = admit(**admitted)
    with pytest.raises(admission.AdmissionError, match=refusal):
        contain(permit)
    assert asked == [], "no VM is asked for and nothing is sent"
    assert states() == {**before, permit["assignment_id"]: "never-started"}


def unverified(monkeypatch):
    check()


def upgrade(monkeypatch, package="agent_runtime"):
    """A source of `package` changes on disk, under whatever this process already loaded."""
    source = Path(importlib.util.find_spec(package).origin)
    read = Path.read_bytes
    monkeypatch.setattr(
        Path, "read_bytes", lambda path: read(path) + (b"#" if path == source else b"")
    )


def restart(monkeypatch):
    """A new process, which loads what is on disk now."""
    monkeypatch.setattr(managed_build, "LOADED", managed_build.digest())


def another_build_of(package):
    """The check ran on this installation; a later process runs a changed `package`."""

    def arrange(monkeypatch):
        prove()
        upgrade(monkeypatch, package)
        restart(monkeypatch)

    return arrange


def another_organization_billed(monkeypatch):
    prove()
    reopen_day("Another Organization", "Another Organization")
    signed_in_as(monkeypatch, login(orgName="Another Organization"))


def confirmation_the_check_never_saw(monkeypatch):
    naming(None, None)
    prove(**confirmed())
    naming(ORG, None)
    return confirmed()


def another_account_of_the_organization(monkeypatch):
    prove()
    reopen_day(account="another")
    signed_in_as(monkeypatch, login(email="another"))
    return {"account": "another"}


@PILOT
@pytest.mark.parametrize(
    "arrange",
    [
        lambda monkeypatch: None,
        unverified,
        another_build_of("agent_runtime"),
        another_build_of("agent_dispatcher"),
        another_organization_billed,
        another_account_of_the_organization,
        confirmation_the_check_never_saw,
    ],
    ids=[
        "no-check",
        "not-verified",
        "another-runtime-build",
        "another-dispatcher-build",
        "another-organization",
        "another-account",
        "unchecked-confirmation",
    ],
)
def test_a_private_attempt_needs_a_verified_check_of_exactly_what_it_would_run(
    authority, signed_in, boot, monkeypatch, arrange
):
    admitted = arrange(monkeypatch) or {}

    assert_no_private_attempt_starts(monkeypatch, "readiness-unverified.*--check-pilot", **admitted)


@PILOT
@pytest.mark.parametrize(
    "script,status",
    [("returns-ended", 1), ("fails-ended", 0), ("fails-started", 0), ("fails-claimed", 0)],
    ids=["worker-failed", "refused-after-exit", "exit-unproven", "never-started"],
)
def test_only_a_check_that_succeeded_and_was_released_can_be_verified(authority, script, status):
    permit = check(script, status=status)

    with pytest.raises(admission.AdmissionError, match="readiness-unproven"):
        triage.verify_readiness(permit["reservation_id"])


@PILOT
def test_a_check_whose_release_was_not_recorded_cannot_be_verified(authority, monkeypatch):
    def unrecorded(*_, **__):
        raise admission.AdmissionError("the pool could not settle it")

    with monkeypatch.context() as patch:
        patch.setattr(admission, "settle_proven", unrecorded)
        permit = check()
    assert states() == {permit["assignment_id"]: "reserved"}, "it succeeded and stays held"

    with pytest.raises(admission.AdmissionError, match="readiness-unproven"):
        triage.verify_readiness(permit["reservation_id"])


@PILOT
def test_a_private_attempt_is_no_proof_of_readiness(
    authority, signed_in, boot, proven, monkeypatch
):
    permit, _ = private_attempt(monkeypatch)

    with pytest.raises(admission.AdmissionError, match="readiness-unproven"):
        triage.verify_readiness(permit["reservation_id"])


@PILOT
@pytest.mark.parametrize(
    "first",
    ["returns-ended", "fails-ended", "dies-claimed", "dies-started"],
    ids=["completed", "failed", "supervisor-lost-before-start", "supervisor-lost-after-start"],
)
def test_the_one_private_attempt_is_never_repeated(
    authority, pool, signed_in, boot, proven, monkeypatch, first
):
    if first.startswith("dies-"):
        permit = admit()
        lose_supervisor(pool, permit, first.removeprefix("dies-"))
        rebooted(monkeypatch)
        triage.reconcile(permit["reservation_id"])
    else:
        with suppress(admission.AdmissionError):
            private_attempt(monkeypatch, first)
    assert held() == [], "capacity is free again, so only the spent pilot can refuse"
    mapping = {"account": "local", "organization": IDENTITY, "provider": "claude"}

    assert_no_private_attempt_starts(monkeypatch, "pilot-spent.*by hand")
    with pytest.raises(admission.AdmissionError, match="pilot-spent"):
        triage.require_pilot(mapping, list(triage.READINESS_COMMAND))
    check()  # the synthetic check spends nothing private, so it stays available
    assert_no_private_attempt_starts(monkeypatch, "pilot-spent")


def compete_for_the_pilot(state, barrier, results):
    """One operator's whole private attempt, waiting for the slot while the other holds it."""
    asked = []
    with elsewhere(state, "returns-ended", asked):
        barrier.wait(timeout=10)
        while True:
            try:
                contain(admit())
            except admission.AdmissionError as error:
                if "logical-attempt-held" in str(error):
                    time.sleep(0.01)
                    continue
                results.put((len(asked), str(error)))
            else:
                results.put((len(asked), "sent"))
            return


@PILOT
def test_concurrent_private_attempts_start_only_once(authority, pool, boot, proven, monkeypatch):
    ctx = multiprocessing.get_context("spawn")
    barrier, results = ctx.Barrier(2), ctx.Queue()
    rivals = [
        ctx.Process(target=compete_for_the_pilot, args=(pool, barrier, results)) for _ in range(2)
    ]
    try:
        for rival in rivals:
            rival.start()
        outcomes = sorted(results.get(timeout=15) for _ in rivals)
        for rival in rivals:
            rival.join(timeout=10)
    finally:
        for rival in rivals:
            if rival.is_alive():
                rival.kill()
                rival.join()
        results.close()

    assert [sent for sent, _ in outcomes] == [0, 1], outcomes
    assert "pilot-spent" in outcomes[0][1], outcomes
    rebooted(monkeypatch)  # the grant is spent for good, not for this boot
    assert_no_private_attempt_starts(monkeypatch, "pilot-spent")


@PILOT
def test_a_rehearsal_neither_needs_nor_spends_the_private_pilot(
    rehearsal, signed_in, boot, monkeypatch, launches
):
    assert supervise(admit(), inert("exit-0", launches)) == 0, "no readiness check is needed"
    prove()
    private_attempt(monkeypatch)

    assert supervise(admit(), inert("exit-0", launches)) == 0, "a spent pilot stops no rehearsal"


PRIVATE_ARGUMENT = [*"claude --print".split(), PACKET.decode()]


@PILOT
@pytest.mark.parametrize(
    "sent",
    [{"payload": PACKET}, {"argv": PRIVATE_ARGUMENT}],
    ids=["private-input", "private-argument"],
)
def test_the_readiness_label_excuses_no_bytes_but_the_fixed_ones(
    authority, signed_in, boot, monkeypatch, sent
):
    sent = {"payload": triage.READINESS_PAYLOAD, **sent}
    labelled = {"issue": SYNTHETIC, "evidence": triage.evidence_digest(sent["payload"])}
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))

    with pytest.raises(admission.AdmissionError, match="readiness-unverified"):
        contain(admit(**labelled), **sent)

    assert asked == [], "nothing is sent on the strength of a label"


@PILOT
def test_a_check_covers_no_other_command_for_a_private_attempt(
    authority, signed_in, boot, proven, monkeypatch
):
    another = [*triage.READINESS_COMMAND[:-1], "another-model"]
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))

    with pytest.raises(admission.AdmissionError, match="readiness-unverified"):
        contain(admit(), argv=another)

    assert asked == []


@PILOT
def test_private_bytes_under_the_readiness_label_spend_the_one_pilot(
    authority, signed_in, boot, proven, monkeypatch
):
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))
    contain(admit(issue=SYNTHETIC))
    with controls.control_database(write=True) as db:
        db.execute("DELETE FROM reservations")

    with pytest.raises(admission.AdmissionError, match="pilot-spent"):
        contain(admit(issue=SYNTHETIC))

    assert asked == [PACKET]


@PILOT
def test_no_pilot_authority_opens_an_uncontained_rehearsal(authority, launches):
    permit = admit()

    with pytest.raises(admission.AdmissionError, match="rehearsal-disabled.*--pilot"):
        supervise(permit, inert("exit-0", launches))

    assert launched(launches) == []
    assert states() == {permit["assignment_id"]: "reserved"}


BUILD = pytest.mark.spec("Pilot readiness check")


@BUILD
@pytest.mark.parametrize("package", ["agent_runtime", "agent_dispatcher"])
def test_a_build_that_changed_under_a_loaded_process_checks_and_sends_nothing(
    authority, signed_in, boot, proven, monkeypatch, package
):
    mapping = {"account": "local", "organization": IDENTITY, "provider": "claude"}
    upgrade(monkeypatch, package)

    assert_no_private_attempt_starts(monkeypatch, "build-changed")
    with pytest.raises(admission.AdmissionError, match="build-changed"):
        triage.require_pilot(mapping, list(triage.READINESS_COMMAND))
    stale = check()
    assert states()[stale["assignment_id"]] == "never-started", "old code records no proof"


@BUILD
def test_a_check_is_not_verified_once_the_build_changed(authority, monkeypatch):
    permit = check()
    upgrade(monkeypatch)

    with pytest.raises(admission.AdmissionError, match="build-changed"):
        triage.verify_readiness(permit["reservation_id"])

    restart(monkeypatch)  # the new code vouches for nothing the old code did
    with pytest.raises(admission.AdmissionError, match="readiness-unproven"):
        triage.verify_readiness(permit["reservation_id"])


@HANDOFF
@BUILD
def test_a_build_that_changes_while_the_guest_boots_gets_no_input(
    authority, signed_in, boot, proven, monkeypatch
):
    asked = []
    changed = vm("returns-ended", asked, meanwhile=partial(upgrade, monkeypatch))
    monkeypatch.setattr(pilot_guest, "_launch", changed)

    with pytest.raises(admission.AdmissionError, match="build-changed"):
        contain(admit())

    assert asked == []


def assert_the_older_proof_is_void(monkeypatch):
    mapping = {"account": "local", "organization": IDENTITY, "provider": "claude"}
    with pytest.raises(admission.AdmissionError, match="readiness-unverified"):
        triage.require_pilot(mapping, list(triage.READINESS_COMMAND))
    assert_no_private_attempt_starts(monkeypatch, "readiness-unverified")


@PILOT
@pytest.mark.parametrize(
    "script,status",
    [
        ("returns-ended", 0),
        ("returns-ended", 1),
        ("fails-claimed", 0),
        ("fails-started", 0),
        (None, 0),
    ],
    ids=["not-vouched-for", "worker-failed", "never-started", "exit-unproven", "never-attempted"],
)
def test_a_newer_check_that_proves_nothing_voids_the_older_proof(
    authority, signed_in, boot, proven, monkeypatch, script, status
):
    if script:
        newer = check(script, status=status)
        with controls.control_database(write=True) as db:
            db.execute("DELETE FROM reservations WHERE id=?", (newer["reservation_id"],))
    else:  # declined at the review, or refused before any attempt
        triage.begin_check()

    assert_the_older_proof_is_void(monkeypatch)

    prove()  # the latest check decides both ways
    private_attempt(monkeypatch)


@PILOT
def test_only_the_newest_check_can_be_verified(authority):
    older = check()
    triage.begin_check()

    with pytest.raises(admission.AdmissionError, match="readiness-unproven.*newest"):
        triage.verify_readiness(older["reservation_id"])


@PILOT
def test_overlapping_checks_rank_by_when_they_began(authority, signed_in, boot):
    first = triage.begin_check()
    triage.begin_check()  # asked for later, and still at its review
    permit = check(check=first)

    with pytest.raises(admission.AdmissionError, match="readiness-unproven.*newest"):
        triage.verify_readiness(permit["reservation_id"])


@PILOT
def test_one_begun_check_covers_one_attempt(authority):
    token = triage.begin_check()
    first = check(check=token)

    again = check(check=token)

    assert states()[again["assignment_id"]] == "never-started"
    triage.verify_readiness(first["reservation_id"])


def begin_elsewhere(state):
    with elsewhere(state, "returns-ended"):
        triage.begin_check()


@PILOT
def test_a_check_begun_while_the_private_guest_boots_withholds_the_evidence(
    authority, pool, signed_in, boot, proven, monkeypatch
):
    def another_terminal():
        other = multiprocessing.get_context("spawn").Process(target=begin_elsewhere, args=(pool,))
        other.start()
        other.join(timeout=10)
        assert other.exitcode == 0

    asked = []
    monkeypatch.setattr(
        pilot_guest, "_launch", vm("returns-ended", asked, meanwhile=another_terminal)
    )

    with pytest.raises(admission.AdmissionError, match="readiness-unverified"):
        contain(admit())

    assert asked == []
    assert held() == []


def reporting(monkeypatch, **changes):
    """A prepared guest whose client reports `changes` in place of the approved report."""
    for key, value in changes.items():
        monkeypatch.setitem(GUEST_REPORT, key, value)


def session(**changes):
    return {"session": {**SESSION, **changes}}


@HANDOFF
@pytest.mark.parametrize(
    "report",
    [
        {"session": None},
        {"session": {}},
        session(tools=["Bash"]),
        session(mcp_servers=[{"name": "anything", "status": "connected"}]),
        session(plugins=[{"name": "added", "path": "/tmp/claude/plugins/added"}]),
        session(plugins=None),
        session(apiKeySource="ANTHROPIC_API_KEY"),
    ],
    ids=[
        "no-session",
        "empty-session",
        "tool",
        "mcp-server",
        "added-plugin",
        "plugins-unreported",
        "key-billed-session",
    ],
)
def test_a_session_that_is_not_shown_to_be_restricted_receives_nothing(
    authority, signed_in, boot, proven, monkeypatch, report
):
    reporting(monkeypatch, **report)
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))
    permit = admit()

    with pytest.raises(admission.AdmissionError, match="tools-unverified"):
        contain(permit)

    assert asked == []
    assert states() == {permit["assignment_id"]: "stopped"}


@HANDOFF
@pytest.mark.parametrize(
    "plugins",
    [[], [{"name": "cc-plugin-privacy", "path": "builtin", "source": "cc-plugin-privacy@builtin"}]],
    ids=["none", "the-clients-own"],
)
def test_the_clients_own_plugins_add_no_tool_and_stop_nothing(
    authority, signed_in, boot, proven, monkeypatch, plugins
):
    reporting(monkeypatch, **session(plugins=plugins))
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))

    contain(admit())

    assert asked == [PACKET]


@HANDOFF
@SINGLE
@pytest.mark.parametrize(
    "changed",
    [
        {"orgId": "another-org-id"},
        {"orgName": PERSONAL},
        {"orgId": None},
        {"orgName": None, "orgId": None},
    ],
    ids=["another-id", "another-name", "id-gone", "organization-gone"],
)
def test_a_guest_identity_other_than_the_checked_one_receives_nothing(
    authority, signed_in, boot, monkeypatch, changed
):
    # The readings name no organization, so only the check saw which one the guest is signed in to.
    naming(None, None)
    prove(**confirmed())
    signed_in_as(monkeypatch, login(**changed))
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))
    permit = admit(**confirmed())

    with pytest.raises(admission.AdmissionError, match="readiness-unverified.*by hand"):
        contain(permit)

    assert asked == []
    assert states() == {permit["assignment_id"]: "stopped"}
    assert b"another-org-id" not in controls.state_path().read_bytes()


@HANDOFF
@STRICT
@pytest.mark.parametrize(
    "report",
    [login(orgName=None, orgId=None), login(orgId=None), login(orgId="another-org-id")],
    ids=["names-none", "names-no-id", "another-id"],
)
def test_a_strict_review_is_never_excused_by_what_the_guest_leaves_out(
    authority, boot, proven, monkeypatch, report
):
    signed_in_as(monkeypatch, report)
    asked = []
    monkeypatch.setattr(pilot_guest, "_launch", vm("returns-ended", asked))
    permit = admit()

    with pytest.raises(admission.AdmissionError, match="login-unverified"):
        contain(permit)

    assert asked == []


@HANDOFF
def test_the_prepared_guest_alone_installs_the_live_route(monkeypatch):
    monkeypatch.setattr(pilot_guest, "ready", lambda: True, raising=False)
    assert controls.triage_available()
    monkeypatch.setattr(pilot_guest, "ready", lambda: False, raising=False)
    assert not controls.triage_available()
    assert not controls.rehearsal_available() and not controls.dispatch_available()
