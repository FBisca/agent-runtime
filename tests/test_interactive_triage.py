"""One approval of one interactive assignment, at a stand-in for the Mac's approval dialog."""

import io
import json
import re
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest
from agent_runtime import agent_runtime as runtime
from agent_runtime import interactive_triage as interactive
from agent_runtime import managed_admission as admission
from agent_runtime import managed_build, pilot_guest
from agent_runtime import managed_controls as controls
from test_pilot_guest import StandIn, relay_command, through

pytest_plugins = ["test_managed_admission"]
pytestmark = pytest.mark.integration

CONSENT = pytest.mark.spec("Assignment scope consent")
SPENDING = pytest.mark.spec("Supervised interactive assignment spending")
ELIGIBILITY = pytest.mark.spec("Interactive assignment eligibility")
PROVIDERS = {"claude-code": "claude", "pi-openai": "codex"}

ID = "triage-synthetic"
PHRASE = "approve acme/app#7"
APP, LIB = "1" * 40, "2" * 40
SCOPE = interactive.Scope(
    assignment_id=ID,
    repository="acme/app",
    number=7,
    issue={"state": "open", "labels": [], "updated_at": "2026-01-05T00:00:00Z"},
    provider="claude-code",
    model="claude-sonnet-5-6",
    effort="high",
    recipient={"account": "owner@example.invalid", "organization": None},
    revisions=(("acme/app", APP), ("acme/lib", LIB)),
)


class Operator:
    """The dialog program: it draws nothing, records what it was given and answers as told."""

    def __init__(self, folder):
        self.path = folder / "osascript"
        self.seen = folder / "dialogs.jsonl"
        self.answers(PHRASE)

    def answers(self, line: str, status: int = 0):
        self.path.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            f"with open({str(self.seen)!r}, 'a') as log:\n"
            "    log.write(json.dumps([sys.argv[-1], sorted(os.environ)]) + '\\n')\n"
            f"print({line!r})\n"
            f"sys.exit({status})\n",
            encoding="utf-8",
        )
        self.path.chmod(0o755)

    def dialogs(self) -> list[list]:
        if not self.seen.exists():
            return []
        return [json.loads(line) for line in self.seen.read_text().splitlines()]

    def shown(self) -> list[str]:
        return [text for text, _ in self.dialogs()]


@pytest.fixture
def operator(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "/bin/sh"))
    dialog = Operator(tmp_path)
    monkeypatch.setattr(interactive, "OSASCRIPT", str(dialog.path))
    return dialog


@CONSENT
def test_only_the_approved_assignment_reads_inside_its_scope_until_it_ends(operator):
    grant = interactive.review(lambda: SCOPE)
    with pytest.raises(interactive.Refused, match="assignment-not-started"):
        grant.authorize(ID)
    grant.claim(ID)
    for read in ((), ("Acme/App", APP), ("acme/lib", LIB), ("acme/lib",)):
        grant.authorize(ID, *read)
    for assignment, *read in (
        ("triage-other",),
        (ID, "acme/other"),
        (ID, "acme/app", LIB),
        (ID, None, APP),
    ):
        with pytest.raises(interactive.Refused):
            grant.authorize(assignment, *read)
    grant.authorize(ID, "acme/app", APP)  # asking outside the scope costs the approval nothing
    grant.end()
    with pytest.raises(interactive.Refused, match="ended"):
        grant.authorize(ID)
    assert len(operator.shown()) == 1, "no read asked the operator again"


@CONSENT
@pytest.mark.parametrize(
    "bypass", ["cancelled", "another-phrase", "no-dialog", "agent-session", "typed-at-terminal"]
)
def test_nothing_but_the_operators_dialog_approves(operator, monkeypatch, bypass):
    # What another HC client or a caller can reach: the shared terminal and the environment.
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{PHRASE}\n" * 3))
    monkeypatch.setenv("AGENT_DISPATCHER_APPROVE", PHRASE)
    if bypass == "cancelled":
        operator.answers(PHRASE, status=1)
    elif bypass == "another-phrase":
        operator.answers("approve acme/app#8")
    elif bypass == "no-dialog":
        operator.path.unlink()
    elif bypass == "agent-session":
        monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "claude"))
    else:
        operator.answers("")
    with pytest.raises(interactive.Refused):
        interactive.review(lambda: SCOPE)
    assert bool(operator.shown()) == (bypass not in ("no-dialog", "agent-session"))
    for _, environment in operator.dialogs():
        assert not {"PATH", "HOME", "AGENT_DISPATCHER_APPROVE"} & set(environment)


@CONSENT
@pytest.mark.parametrize(
    "change",
    [
        {"issue": {**SCOPE.issue, "state": "closed"}},
        {"revisions": (("acme/app", APP),)},
        {"effort": "max"},
        {"recipient": {**SCOPE.recipient, "account": "other@example.invalid"}},
        "build",
        "unreadable",
    ],
    ids=["issue", "scope", "effort", "recipient", "build", "unreadable"],
)
@pytest.mark.parametrize("running", [False, True], ids=["before-launch", "while-running"])
def test_any_change_after_approval_voids_the_grant_for_good(operator, monkeypatch, change, running):
    changed = []

    def current():
        if not changed:
            return SCOPE
        if change == "unreadable":
            raise OSError("synthetic source unreadable")
        return SCOPE if change == "build" else replace(SCOPE, **change)

    grant = interactive.review(current)
    if running:
        grant.claim(ID)
        grant.authorize(ID)
    built = managed_build.unchanged
    changed.append(True)
    if change == "build":
        monkeypatch.setattr(managed_build, "unchanged", lambda: "another build")
    with pytest.raises(interactive.Refused):
        grant.authorize(ID) if running else grant.claim(ID)
    changed.clear()
    monkeypatch.setattr(managed_build, "unchanged", built)
    with pytest.raises(interactive.Refused, match="void"):
        grant.authorize(ID) if running else grant.claim(ID)


@CONSENT
def test_one_approval_cannot_be_claimed_twice_during_the_scope_reread(operator):
    entered, finish = Event(), Event()

    def current():
        if not entered.is_set():
            entered.set()
            assert finish.wait(10), "the first claim was not released"
        return SCOPE

    # Only the first claim pauses, not the initial approval or a competing caller.
    entered.set()
    grant = interactive.review(current)
    entered.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(grant.claim, ID)
        try:
            assert entered.wait(10), "the first claim never reached the scope check"
            with pytest.raises(interactive.Refused, match="approval-spent"):
                grant.claim(ID)
            with pytest.raises(interactive.Refused, match="assignment-not-started"):
                grant.authorize(ID)
        finally:
            finish.set()
        first.result()
    grant.authorize(ID)


@CONSENT
def test_one_approval_starts_its_own_assignment_once(operator):
    grant = interactive.review(lambda: SCOPE)
    with pytest.raises(interactive.Refused):
        grant.claim("triage-replacement")
    grant.claim(ID)
    for again in (ID, "triage-replacement"):
        with pytest.raises(interactive.Refused):
            grant.claim(again)


def scoped(route="claude-code", organization=None):
    """The approved scope of an assignment on the pool's own mapping of `route`."""
    recipient = {"provider": PROVIDERS[route], "account": "local", "max_age_seconds": 120}
    return replace(SCOPE, provider=route, recipient={**recipient, "organization": organization})


def observe(route="claude-code", used=10, **changes):
    """Publish one more reading of `route`."""
    now = controls.time.time()
    sample = {
        "provider": PROVIDERS[route],
        "account": "local",
        "observed_at": now,
        "short": {"used_percent": 10, "window_minutes": 300, "resets_at": now + 300},
        # One window all day, or the next reading would read as a discontinuity.
        "weekly": {
            "used_percent": used,
            "window_minutes": 10080,
            "resets_at": (now // 86400 + 5) * 86400,
        },
        **changes,
    }
    controls.publish_observation(route, sample, started_at=now)


class Clock:
    """The pool's wall clock, moved by hand."""

    def __init__(self, monkeypatch):
        self.now = controls.time.time()
        monkeypatch.setattr(controls.time, "time", self.time)

    def time(self):
        return self.now


def reach_the_reserve(route, monkeypatch):
    observe(route, used=85)


def open_a_day(route, monkeypatch, used=20, **identity):
    """A daily limit of 15 points, with a proven opening reading at midnight."""
    clock = Clock(monkeypatch)
    clock.now = (clock.now // 86400 + 1) * 86400
    controls.configure_quota(
        {name: {"daily_limit_percent": 15, "timezone": "UTC"} for name in PROVIDERS}
    )
    observe(route, used=used, **identity)
    return clock


def reach_the_daily_limit(route, monkeypatch):
    open_a_day(route, monkeypatch).now += 1
    observe(route, used=40)


def age_the_reading(route, monkeypatch):
    Clock(monkeypatch).now += 121


def fail_the_read(route, monkeypatch):
    controls.publish_observation(
        route, None, started_at=controls.time.time(), reason="identity-mismatch"
    )


def remap_the_account(route, monkeypatch):
    mapping = {
        name: {"provider": provider, "account": "local", "max_age_seconds": 120}
        for name, provider in PROVIDERS.items()
    }
    mapping[route]["account"] = "other"
    controls.configure_sampling(mapping)
    observe(route, account="other")


def exhaust_a_window(route, monkeypatch):
    # No reserve holds the spent window, and none of it was spent today.
    open_a_day(route, monkeypatch, used=100)


def bill_another_organization(route, monkeypatch):
    controls.time.time.__self__.now += 1
    observe(route, used=20, organization="Other", organization_id="2")


def change_the_organization(route, monkeypatch):
    observe(route, organization="One")
    observe(route, organization="Another")


def pause(route, monkeypatch):
    controls.operator_request("pause")


def drain(route, monkeypatch):
    controls.operator_request("drain")


class Provider:
    """The far end of every connection dialled for the guest."""

    def __init__(self):
        self.asked, self.ends = [], []

    def dial(self, destination):
        near, far = socket.socketpair()
        far.settimeout(10)
        self.asked.append(destination)
        self.ends.append(far)
        return near


@pytest.fixture
def provider(monkeypatch):
    for name in ("CHECK_SECONDS", "SCOPE_SECONDS", "POLL_SECONDS"):
        monkeypatch.setattr(interactive, name, 0.02, raising=False)
    found = Provider()
    yield found
    for end in found.ends:
        end.close()


def ended(connection):
    """Whether the other side closed the connection, waiting as long as its timeout allows."""
    try:
        return connection.recv(1) == b""
    except TimeoutError:
        return False


class Guest:
    """Stands in for the running guest: all the supervisor may ask of it is to shut down."""

    def __init__(self, failure=None):
        self.stopped, self.times, self.failure = Event(), 0, failure

    def stop(self):
        self.times += 1
        self.stopped.set()
        if self.failure:
            raise self.failure


@ELIGIBILITY
@pytest.mark.usefixtures("pool")
@pytest.mark.parametrize("late", [False, True], ids=["at-the-request", "during-the-last-reread"])
@pytest.mark.parametrize(
    "route,spoil,reason",
    [
        ("claude-code", reach_the_reserve, "weekly-reserve-reached"),
        ("pi-openai", reach_the_daily_limit, "daily-limit-reached"),
        ("claude-code", age_the_reading, "sample-stale"),
        ("pi-openai", fail_the_read, "latest-read-failed"),
        ("claude-code", remap_the_account, "subscription-mismatched"),
        ("pi-openai", exhaust_a_window, "allowance-exhausted"),
        ("claude-code", bill_another_organization, "organization-mismatched"),
        ("pi-openai", pause, "operator-paused"),
        ("claude-code", drain, "operator-draining"),
    ],
)
def test_ineligible_evidence_at_the_last_check_starts_no_assignment(
    operator, provider, monkeypatch, route, spoil, reason, late
):
    # The route is the operator's explicit choice; the other one stays eligible and unused.
    rereads, organization = [], None
    if spoil is bill_another_organization:  # the operator approves an identified organization
        open_a_day(route, monkeypatch, organization="Acme", organization_id="1")
        organization = "Acme (id 1)"

    def current():
        rereads.append(None)
        if late and len(rereads) == 2:
            spoil(route, monkeypatch)
        return scoped(route, organization)

    grant, guest, started = interactive.review(current), Guest(), []
    if not late:
        spoil(route, monkeypatch)
    with pytest.raises(controls.ControlError, match=reason):
        with interactive.supervise(grant, stop=guest.stop, dial=provider.dial):
            started.append(True)
    assert (started, provider.asked, guest.times) == ([], [], 0)
    assert admission.status()["slots_held"] == 0
    if late:  # the approval was claimed, so it covers no evidence either
        with pytest.raises(interactive.Refused, match="ended"):
            grant.authorize(ID)


def lose_the_store(route, monkeypatch):
    controls.state_path().chmod(0o640)


def hang_the_reading(route, monkeypatch):
    release = Event()
    monkeypatch.setattr(admission, "operator_intent", lambda db: release.wait(30) and "running")
    Clock(monkeypatch).now += 60
    return release


def release_the_hold(route, monkeypatch):
    held = admission.status()["unresolved_operations"][0]
    controls.operator_request("drain")
    with controls.control_database(write=True) as db:
        db.execute("UPDATE reservations SET state='stopped' WHERE id=?", (held["reservation_id"],))


@SPENDING
@pytest.mark.parametrize(
    "cause,reason",
    [
        (pause, "operator-paused"),
        (release_the_hold, "reservation-settled"),
        (reach_the_reserve, "weekly-reserve-reached"),
        (age_the_reading, "sample-stale|lapsed"),
        (fail_the_read, "latest-read-failed"),
        (remap_the_account, "subscription-mismatched|no-sample|changed"),
        (change_the_organization, "organization-mismatched"),
        (lose_the_store, "storage"),
        (hang_the_reading, "lapsed"),
        ("issue", "issue changed"),
        ("build", "build changed"),
    ],
)
def test_losing_eligibility_cuts_the_detached_channel_and_stops_the_guest_once(
    pool, operator, provider, monkeypatch, cause, reason
):
    now, release = [scoped()], None
    grant, guest = interactive.review(lambda: now[0]), Guest()
    with interactive.supervise(grant, stop=guest.stop, dial=provider.dial) as held:
        connection = held.dial("api.anthropic.com:443")
        held.require()
        # Nothing below comes from the client or a viewer: the supervisor finds it by itself.
        if cause == "issue":
            now[0] = replace(now[0], issue={**SCOPE.issue, "state": "closed"})
        elif cause == "build":
            monkeypatch.setattr(managed_build, "unchanged", lambda: "another build")
        else:
            release = cause("claude-code", monkeypatch)
        assert guest.stopped.wait(5), "the guest was not told to stop"
        assert ended(provider.ends[0]), "the established connection stayed open"
        with pytest.raises(OSError):
            held.dial("api.anthropic.com:443")
        with pytest.raises(interactive.Refused):
            held.require()
        if release:
            release.set()
        connection.close()
    assert re.search(reason, held.lost), held.lost
    assert (guest.times, provider.asked) == (1, ["api.anthropic.com:443"])


@SPENDING
def test_a_drain_leaves_the_admitted_assignment_running_and_a_loss_keeps_what_it_completed(
    pool, operator, provider
):
    grant, guest = interactive.review(scoped), Guest()
    with interactive.supervise(grant, stop=guest.stop, dial=provider.dial) as held:
        controls.operator_request("drain")
        held.require()
        held.dial("api.anthropic.com:443").close()
        assert not guest.stopped.is_set()
        completed = {"outcome": "proposal"}
        controls.operator_request("pause")
        assert guest.stopped.wait(5), "the guest was not told to stop"
        # Its scope still answers, so the reply it already had can be checked and kept.
        grant.authorize(ID)
    assert completed == {"outcome": "proposal"} and "operator-paused" in held.lost
    with pytest.raises(interactive.Refused, match="ended"):
        grant.authorize(ID)
    assert admission.status()["slots_held"] == 1, "no proof of shutdown has released the hold"


@ELIGIBILITY
@pytest.mark.parametrize("cause", [reach_the_reserve, age_the_reading], ids=["reading", "deadline"])
def test_a_reused_connection_is_blocked_without_any_further_client_event(
    pool, operator, provider, monkeypatch, cause
):
    stand_in, guest = StandIn(), Guest()
    grant = interactive.review(scoped)
    with interactive.supervise(grant, stop=guest.stop, dial=stand_in.dial) as held:
        with pilot_guest.Relay(relay_command(), held.dial) as relay:
            line, tunnel = through(relay.port, "api.anthropic.com:443")
            assert line == "HTTP/1.1 200 Connection established"
            tunnel.sendall(b"ping")
            assert tunnel.recv(4) == b"pong"
            cause("claude-code", monkeypatch)
            tunnel.settimeout(5)
            assert ended(tunnel), "the reused connection stayed open"
            tunnel.close()
            line, _ = through(relay.port, "api.anthropic.com:443")
            assert line == "HTTP/1.1 403 Forbidden"
    stand_in.listener.close()
    assert stand_in.asked == ["api.anthropic.com:443"], "a retry reached the provider"


@SPENDING
def test_a_failed_or_uncertain_transmission_is_never_resent_or_relaunched(pool, operator):
    dialled, guest = [], Guest(failure=OSError("synthetic: the shutdown did not answer"))

    def dial(destination):
        dialled.append(destination)
        raise ConnectionResetError("synthetic: whether it arrived is unknown")

    grant = interactive.review(scoped)
    with pytest.raises(RuntimeError, match="uncertain"):
        with interactive.supervise(grant, stop=guest.stop, dial=dial) as held:
            with pytest.raises(ConnectionResetError):
                held.dial("api.anthropic.com:443")
            assert len(dialled) == 1, "the supervisor sent it again"
            # The native client's own retry is its own: it passes while the assignment is eligible.
            with pytest.raises(ConnectionResetError):
                held.dial("api.anthropic.com:443")
            raise RuntimeError("delivery uncertain")
    assert (len(dialled), guest.times) == (2, 1)
    assert held.shutdown_error is guest.failure, "a shutdown that failed went unreported"
    assert admission.status()["slots_held"] == 1, "an uncertain start was taken for none"
    for again in (grant, interactive.review(scoped)):
        with pytest.raises(controls.ControlError, match="assignment-already-started"):
            with interactive.supervise(again, stop=guest.stop, dial=dial):
                pytest.fail("the assignment was relaunched")
    # Nor after its hold is gone: only a proven non-start may run again.
    release_the_hold("claude-code", None)
    controls.operator_request("resume")
    with pytest.raises(controls.ControlError, match="assignment-already-started"):
        with interactive.supervise(interactive.review(scoped), stop=guest.stop, dial=dial):
            pytest.fail("the assignment was relaunched")


@SPENDING
def test_a_proven_non_start_may_be_approved_and_run_again(pool, operator, provider):
    guest = Guest()

    def current():
        rereads.append(None)
        if len(rereads) == 2:
            controls.operator_request("pause")
        return scoped()

    rereads = []
    with pytest.raises(controls.ControlError, match="operator-paused"):
        with interactive.supervise(
            interactive.review(current), stop=guest.stop, dial=provider.dial
        ):
            pass
    controls.operator_request("resume")
    with interactive.supervise(
        interactive.review(scoped), stop=guest.stop, dial=provider.dial
    ) as held:
        held.require()
    assert (held.lost, guest.times) == ("", 1), "a completed assignment stops its guest once"
