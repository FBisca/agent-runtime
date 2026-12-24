"""One approval of one interactive assignment, at a stand-in for the Mac's approval dialog."""

import io
import json
import os
import pty
import re
import select
import signal
import socket
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import replace
from fcntl import ioctl
from functools import partial
from termios import TIOCSWINSZ
from threading import Event

import pytest
from agent_dispatcher import triage_terminal
from agent_runtime import agent_runtime as runtime
from agent_runtime import (
    guest_terminal,
    interactive_channel,
    interactive_guest,
    managed_build,
    pilot_guest,
)
from agent_runtime import interactive_triage as interactive
from agent_runtime import managed_admission as admission
from agent_runtime import managed_controls as controls
from agent_runtime import managed_triage as triage
from agent_runtime import triage_containment as containment
from test_interactive_guest import LOGIN, prepared, reported  # noqa: F401
from test_managed_admission import request
from test_pilot_guest import StandIn, relay_command, stand_in, through  # noqa: F401
from test_triage_containment import MAC, alive, machine  # noqa: F401

pytest_plugins = ["test_managed_admission"]
pytestmark = pytest.mark.integration

CONSENT = pytest.mark.spec("Assignment scope consent")
SPENDING = pytest.mark.spec("Supervised interactive assignment spending")
ELIGIBILITY = pytest.mark.spec("Interactive assignment eligibility")
SETTLEMENT = pytest.mark.spec("Interactive assignment settlement")
VERIFICATION = pytest.mark.spec("Separate interactive verification")
CHECKED = "synthetic-example/readiness-check"
PROVIDERS = {"claude-code": "claude", "pi-openai": "codex"}

ID = "triage-synthetic"
PHRASE = "approve acme/app#7"
CLICK = "Approve"  # what the dialog of a readiness check answers with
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
def no_pool(tmp_path, monkeypatch):
    """A state directory with no managed pool, so that a review never reads this user's own."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


@pytest.fixture
def operator(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "/bin/sh"))
    dialog = Operator(tmp_path)
    monkeypatch.setattr(interactive, "OSASCRIPT", str(dialog.path))
    return dialog


@CONSENT
@pytest.mark.usefixtures("no_pool")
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
@pytest.mark.usefixtures("no_pool")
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
@pytest.mark.usefixtures("no_pool")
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
@pytest.mark.usefixtures("no_pool")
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
@pytest.mark.usefixtures("no_pool")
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
def boot(monkeypatch):
    """This boot of the Mac, wherever the suite runs."""
    monkeypatch.setattr(containment, "boot_session", lambda: "this-boot")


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


@pytest.fixture
def proven(pool, boot, operator):
    """A verified readiness check of the claude-code route, which a private assignment needs."""
    far = Provider()
    prove(operator, far)
    for end in far.ends:
        end.close()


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
    proven, operator, provider, monkeypatch, cause, reason
):
    now, release = [scoped()], None
    grant, guest = interactive.review(lambda: now[0]), Guest()
    with interactive.supervise(grant, stop=guest.stop, dial=provider.dial) as held:
        held.starting("triage-guest")
        held.require("local")
        connection = held.dial("api.anthropic.com:443")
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
            held.require("local")
        if release:
            release.set()
        connection.close()
    assert re.search(reason, held.lost), held.lost
    assert (guest.times, provider.asked) == (1, ["api.anthropic.com:443"])


@pytest.mark.spec("Transient collection failure")
@pytest.mark.parametrize("reason", ["collector-failed", "collector-timeout"])
def test_a_missed_refresh_never_extends_the_running_window(
    proven, operator, provider, monkeypatch, reason
):
    clock = Clock(monkeypatch)
    with interactive.supervise(
        interactive.review(scoped), stop=lambda: None, dial=provider.dial
    ) as held:
        held.starting("triage-guest")
        held.require("local")
        clock.now += 1
        controls.publish_observation("claude-code", None, started_at=clock.now, reason=reason)
        held.dial("api.anthropic.com:443").close()
        clock.now += 120
        with pytest.raises(OSError, match="sample-stale|lapsed"):
            held.dial("api.anthropic.com:443")
        held.ended()


@SPENDING
def test_a_drain_leaves_the_admitted_assignment_running_and_a_loss_keeps_what_it_completed(
    proven, operator, provider
):
    grant, guest = interactive.review(scoped), Guest()
    with interactive.supervise(grant, stop=guest.stop, dial=provider.dial) as held:
        held.starting("triage-guest")
        controls.operator_request("drain")
        held.require("local")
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
    proven, operator, provider, monkeypatch, cause
):
    far_end, guest = StandIn(), Guest()
    grant = interactive.review(scoped)
    with interactive.supervise(grant, stop=guest.stop, dial=far_end.dial) as held:
        held.starting("triage-guest")
        held.require("local")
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
    far_end.listener.close()
    assert far_end.asked == ["api.anthropic.com:443"], "a retry reached the provider"


@SPENDING
def test_a_failed_or_uncertain_transmission_is_never_resent_or_relaunched(proven, operator):
    dialled, guest = [], Guest(failure=OSError("synthetic: the shutdown did not answer"))

    def dial(destination):
        dialled.append(destination)
        raise ConnectionResetError("synthetic: whether it arrived is unknown")

    grant = interactive.review(scoped)
    with pytest.raises(RuntimeError, match="uncertain"):
        with interactive.supervise(grant, stop=guest.stop, dial=dial) as held:
            held.starting("triage-guest")
            with pytest.raises(OSError, match="not-handed-over"):
                held.dial("api.anthropic.com:443")
            held.require("local")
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
@SETTLEMENT
def test_a_proven_non_start_is_released_and_may_be_approved_and_run_again(
    proven, operator, provider
):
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
        held.require("local")
        # No connection for a guest the pool has no record of, so no record proves no transmission.
        with pytest.raises(OSError, match="no guest"):
            held.dial("api.anthropic.com:443")
    assert (held.lost, held.unsettled, guest.times) == ("", "", 1)
    assert provider.asked == []


ISSUE = {"host": "github.com", "repository": SCOPE.repository, "number": SCOPE.number}


def states(assignment):
    """The state of each reservation `assignment` was given, oldest first."""
    with controls.control_database() as db:
        query = "SELECT state FROM reservations WHERE assignment_id=? ORDER BY created_at,rowid"
        return [row[0] for row in db.execute(query, (assignment,))]


def held_id():
    """The reservation id the operator is shown for the assignment's hold."""
    holds = admission.status()["unresolved_operations"]
    return next(hold["reservation_id"] for hold in holds if hold["assignment_id"] == ID)


def reconciled(reservation):
    """What the operator's Release answers: the settled state, or why the hold stays."""
    try:
        result = triage.reconcile(reservation)
    except controls.ControlError as error:
        return str(error)
    return result["state"], result["released"]


def assignment():
    """The assignment's own program: supervised, attended at its terminal and run in its guest."""
    control, said = interactive_channel.Control(), ""
    stop = partial(control.stop, "its supervisor stopped it")
    with interactive.supervise(interactive.review(scoped), stop=stop) as held:

        def launch(terminal):
            return interactive_guest._launch(
                "a synthetic task",
                model=SCOPE.model,
                effort=SCOPE.effort,
                control=control,
                channel=held,
                terminal=guest_terminal.Ends(*terminal),
            )

        try:
            triage_terminal.attend(launch)
        except (containment.ContainmentError, controls.ControlError) as error:
            said = str(error)
    return {"said": said, "lost": held.lost, "unsettled": held.unsettled}


class Terminal:
    """A terminal of its own running `program`, as `hc` holds one; this test is its viewer."""

    def __init__(self, program):
        self.report_from, report_to = os.pipe()
        self.pid, self.screen = pty.fork()
        if not self.pid:
            os.close(self.report_from)
            try:
                said = program()
            except BaseException as error:
                said = repr(error)
            finally:
                with suppress(BaseException):
                    os.write(report_to, json.dumps(said).encode())
                os._exit(0)
        os.close(report_to)
        self.shown, self.open, self.ended = b"", True, False

    def until(self, text, seconds=8):
        deadline = time.monotonic() + seconds
        while text not in self.shown:
            left = max(0, deadline - time.monotonic())
            found = b""
            if select.select([self.screen], [], [], left)[0]:
                with suppress(OSError):
                    found = os.read(self.screen, 4096)
            assert found, "never showed %r: %r" % (text, self.shown)
            self.shown += found

    def type(self, data):
        os.write(self.screen, data)

    def close(self):
        """The owning terminal closes: the kernel hangs up on its program."""
        if self.open:
            self.open = False
            os.close(self.screen)

    def report(self, seconds=8):
        """What the program returned, the signal that killed it, or that it is still running."""
        said, deadline = b"", time.monotonic() + seconds
        while True:
            left = max(0, deadline - time.monotonic())
            watched = [self.report_from, *([self.screen] if self.open else [])]
            ready = select.select(watched, [], [], left)[0]
            if not ready:
                return "still waiting after %s seconds" % seconds
            if self.open and self.screen in ready:  # a viewer keeps reading, or closing blocks
                try:
                    self.shown += os.read(self.screen, 4096)
                except OSError:
                    self.close()
            if self.report_from in ready:
                if not (found := os.read(self.report_from, 65536)):
                    break
                said += found
        self.ended = True
        status = os.waitpid(self.pid, 0)[1]
        if said:
            return json.loads(said)
        return "killed by " + signal.Signals(os.waitstatus_to_exitcode(status) * -1).name

    def discard(self):
        self.close()
        os.close(self.report_from)
        if not self.ended:
            with suppress(ProcessLookupError, ChildProcessError):
                os.kill(self.pid, signal.SIGKILL)
                os.waitpid(self.pid, 0)


@pytest.fixture
def attended(pool, operator, prepared):  # noqa: F811
    """The assignment at its own terminal, ready to be launched against a stand-in machine."""
    opened = []
    prove(operator, Provider())

    def launch(**machine_changes):
        signed_in = reported(login={**LOGIN, "email": "local"})  # the pool's mapped account
        prepared.configure(**{"report": signed_in, **machine_changes})
        opened.append(Terminal(assignment))
        return opened[-1]

    launch.stood_in = prepared
    yield launch
    for each in opened:
        each.discard()


@MAC
@SETTLEMENT
def test_a_returning_viewer_finds_the_same_session_and_a_closed_terminal_ends_it(attended):
    owning = attended(reply="echo", vm="outlives-client")
    stood_in = attended.stood_in
    owning.until(b"ready")
    owning.type(b"first\r")
    owning.until(b"heard first")
    guest = stood_in.vm()

    # The viewer detaches, so nothing is read or typed, and returns in a window of another size.
    ioctl(owning.screen, TIOCSWINSZ, struct.pack("HHHH", 30, 90, 0, 0))
    owning.type(b"follow-up\r")
    owning.until(b"heard follow-up")

    assert (stood_in.vm(), alive(guest), stood_in.calls().count("start")) == (guest, True, 1)
    assert states(ID) == ["reserved"]

    owning.close()

    said = owning.report()
    assert states(ID) == ["stopped"], said
    assert (alive(guest), "SIGHUP" in said["lost"], said["unsettled"]) == (False, True, ""), said


def cancel(owning, number=signal.SIGTERM):
    owning.until(b"ready")
    os.kill(owning.pid, number)


@MAC
@SETTLEMENT
@pytest.mark.parametrize(
    ("changes", "end", "settled", "said"),
    [
        pytest.param({"reply": "finishes"}, None, "stopped", "", id="completes"),
        pytest.param(
            {"report": reported(login={**LOGIN, "email": "local", "loggedIn": False})},
            None,
            "stopped",
            "login-unverified",
            id="fails",
        ),
        pytest.param(
            {"drift": {"ssh": True}}, None, "never-started", "guarantee-missing", id="never-starts"
        ),
        pytest.param(
            {"reply": "echo", "vm": "outlives-client"},
            cancel,
            "stopped",
            "stopped",
            id="cancelled",
        ),
        pytest.param(
            {"reply": "echo", "vm": "outlives-client"},
            partial(cancel, number=signal.SIGINT),
            "stopped",
            "stopped",
            id="interrupted",
        ),
    ],
)
def test_the_exact_reservation_is_released_once_when_an_assignment_ends(
    attended, monkeypatch, changes, end, settled, said
):
    # Other work of the same issue, which this assignment's end is not to release.
    monkeypatch.setattr(controls, "dispatch_available", lambda: True)
    admission.reserve(**request("bystander", issue=ISSUE))
    owning = attended(**changes)
    if end:
        end(owning)

    report = owning.report()

    assert (states(ID), states("bystander")) == ([settled], ["reserved"]), report
    assert said in report["said"] and report["unsettled"] == "", report
    if "vm" in os.listdir(attended.stood_in.root):
        assert not alive(attended.stood_in.vm())


@MAC
@SETTLEMENT
def test_a_stop_that_fails_is_not_waited_for_and_keeps_the_hold_until_reconciled(
    attended, monkeypatch
):
    # The kill does nothing and the attach client never returns.
    owning = attended(reply="echo", vm="survives")
    cancel(owning)

    report = owning.report(seconds=6)

    stood_in = attended.stood_in
    assert isinstance(report, dict) and "termination-unproven" in report["unsettled"], report
    assert "cancelled" in report["lost"] and alive(stood_in.vm()), report
    assert states(ID) == ["reserved"]
    reservation = held_id()
    assert "termination-unproven" in reconciled(reservation)
    assert states(ID) == ["reserved"]
    # A restart of this Mac ends every VM.
    monkeypatch.setattr(containment, "boot_session", lambda: "a-later-boot")
    assert reconciled(reservation) == ("stopped", True)
    assert reconciled(reservation) == ("stopped", False)
    assert stood_in.calls().count("start") == 1


def lose_the_supervisor(step):
    """A supervisor gone at `step`, as a crash leaves it: nothing of it runs afterwards."""
    if step == "unlaunched":
        admission.admit_assignment(
            issue=ISSUE,
            assignment_id=ID,
            route="claude-code",
            recipient=scoped().recipient,
            fingerprint="synthetic",
        )
        return
    pid = os.fork()
    if not pid:
        try:
            with interactive.supervise(interactive.review(scoped), stop=lambda: None) as held:
                if step != "before-the-guest":
                    held.starting("triage-guest")
                if step == "guest-ended":
                    held.ended()
                os._exit(0)
        finally:
            os._exit(1)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0


@SETTLEMENT
@pytest.mark.parametrize(
    ("step", "settled"),
    [
        ("unlaunched", "never-started"),
        ("before-the-guest", "never-started"),
        ("guest-running", "stopped"),
        ("guest-ended", "stopped"),
    ],
)
def test_a_restarted_supervisor_keeps_the_hold_until_it_is_reconciled_and_replays_nothing(
    proven, operator, monkeypatch, step, settled
):
    lose_the_supervisor(step)
    reservation = held_id()

    def relaunch():
        try:
            with interactive.supervise(interactive.review(scoped), stop=lambda: None):
                return "relaunched"
        except controls.ControlError as error:
            return str(error)

    assert "assignment-already-started" in relaunch()
    assert states(ID) == ["reserved"]
    if step == "guest-running":
        # Neither elapsed time nor asking proves anything about a VM of this boot.
        assert "termination-unproven" in reconciled(reservation)
        assert states(ID) == ["reserved"]
        monkeypatch.setattr(containment, "boot_session", lambda: "a-later-boot")

    assert reconciled(reservation) == (settled, True)
    assert reconciled(reservation) == (settled, False)
    assert states(ID) == [settled], "reconciling started something"
    if settled == "stopped":
        assert "assignment-already-started" in relaunch()


def run_check(operator, provider, route="claude-code", *, spoil=()):
    """One readiness check as its program runs it, against stand-ins; returns its reservation.

    `spoil` names what did not happen: the hand-over to the guest, a connection to the provider
    or the guest's proven end.
    """
    operator.answers(CLICK)
    grant = interactive.review_check(route, SCOPE.model, SCOPE.effort)
    with interactive.supervise(grant, stop=lambda: None, dial=provider.dial) as held:
        held.starting("triage-guest")
        if "dialled" not in spoil:
            held.dial("api.anthropic.com:443").close()
        if "handed" not in spoil:
            held.require("local")
        if "ended" not in spoil:
            held.ended()
    operator.answers(PHRASE)
    return held.reservation_id


def verify(operator, reservation, route="claude-code"):
    operator.answers(CLICK)
    try:
        interactive.verify_check(reservation)
    finally:
        operator.answers(PHRASE)


def prove(operator, provider, route="claude-code"):
    """A verified readiness check of `route` for this installation, model and account."""
    verify(operator, run_check(operator, provider, route), route)


def legacy_claims():
    """All the pool keeps for the one-shot pilot's readiness, logins and claims."""
    with controls.control_database() as db:
        tables = ("pilot", "attested", "attended_exception")
        return [db.execute("SELECT * FROM %s" % name).fetchall() for name in tables]


@VERIFICATION
def test_a_readiness_check_sends_only_synthetic_inputs_and_leaves_the_pilot_alone(
    pool, boot, operator, provider, monkeypatch
):
    with controls.control_database(write=True) as db:  # a verified one-shot check stands
        db.execute("INSERT INTO pilot VALUES (1,'legacy',0,'proof','verified')")
    monkeypatch.setattr(triage, "_approved", ["a one-shot approval"])
    before = legacy_claims()
    operator.answers(CLICK)

    grant = interactive.review_check("claude-code", SCOPE.model, SCOPE.effort)

    assert grant is not None, "no readiness check can be authorized"
    approved = grant.approved()
    assert approved["repository"] == CHECKED
    assert [name for name, _ in approved["revisions"]] == [CHECKED]
    assert approved["recipient"]["account"] == "local"
    (shown,) = operator.shown()
    assert "readiness check" in shown and "synthetic" in shown
    with interactive.supervise(grant, stop=lambda: None, dial=provider.dial) as held:
        held.starting("triage-guest")
        grant.authorize(approved["assignment_id"], CHECKED)
        for private in ("acme/app", "acme/lib"):
            with pytest.raises(interactive.Refused, match="outside-scope"):
                grant.authorize(approved["assignment_id"], private)
        held.dial("api.anthropic.com:443").close()
        held.require("local")
        held.ended()
    verify(operator, held.reservation_id)
    assert (legacy_claims(), triage._approved) == (before, ["a one-shot approval"])
    assert admission.status()["slots_held"] == 0
    with pytest.raises(interactive.Refused, match="route-unknown"):
        interactive.review_check("another-route", SCOPE.model, SCOPE.effort)
    controls.configure_sampling({})
    with pytest.raises(interactive.Refused, match="subscription-unmapped"):
        interactive.review_check("claude-code", SCOPE.model, SCOPE.effort)


def mapped(account="local", **changes):
    """The claude-code scope for `account` as the pool maps it."""
    scope = scoped()
    return replace(scope, recipient={**scope.recipient, "account": account}, **changes)


def nothing_checked(operator, provider, monkeypatch):
    return scoped()


def a_check_nobody_verified(operator, provider, monkeypatch):
    run_check(operator, provider)
    return scoped()


def only_the_other_route_checked(operator, provider, monkeypatch):
    prove(operator, provider, "pi-openai")
    return scoped()


def another_model(operator, provider, monkeypatch):
    prove(operator, provider)
    return mapped(model="claude-haiku-4-5")


def another_effort(operator, provider, monkeypatch):
    prove(operator, provider)
    return mapped(effort="max")


def another_account(operator, provider, monkeypatch):
    prove(operator, provider)
    remap_the_account("claude-code", monkeypatch)
    return mapped("other")


def a_newly_named_organization(operator, provider, monkeypatch):
    prove(operator, provider)
    observe(organization="Acme")  # a name with no id, which identifies no organization
    return scoped()


def another_installation(operator, provider, monkeypatch):
    prove(operator, provider)
    monkeypatch.setattr(managed_build, "unchanged", lambda: "another build")
    return scoped()


def a_newer_unverified_check(operator, provider, monkeypatch):
    prove(operator, provider)
    run_check(operator, provider)
    return scoped()


@VERIFICATION
@pytest.mark.parametrize(
    "arrange",
    [
        nothing_checked,
        a_check_nobody_verified,
        only_the_other_route_checked,
        another_model,
        another_effort,
        another_account,
        a_newly_named_organization,
        another_installation,
        a_newer_unverified_check,
    ],
)
def test_a_private_launch_without_a_matching_verified_conversation_sends_nothing(
    pool, boot, operator, provider, monkeypatch, arrange
):
    scope = arrange(operator, provider, monkeypatch)
    sent, grant = list(provider.asked), interactive.review(lambda: scope)

    with pytest.raises(controls.ControlError, match="readiness-unverified"):
        with interactive.supervise(grant, stop=lambda: None, dial=provider.dial) as held:
            held.starting("triage-guest")
            held.dial("api.anthropic.com:443").close()

    assert (provider.asked, admission.status()["slots_held"]) == (sent, 0)
    with pytest.raises(interactive.Refused, match="ended"):  # no evidence may be read on it either
        grant.authorize(ID, "acme/app", APP)


@VERIFICATION
@pytest.mark.parametrize("spoil", ["handed", "dialled", "ended", "cancelled", "failed", "newer"])
def test_a_check_that_did_not_show_its_conversation_cannot_be_verified(
    pool, boot, operator, provider, spoil
):
    if spoil in ("handed", "dialled", "ended"):
        reservation = run_check(operator, provider, spoil=(spoil,))
    elif spoil == "newer":
        reservation = run_check(operator, provider)
        run_check(operator, provider, spoil=("handed",))
    else:
        operator.answers(CLICK)
        grant = interactive.review_check("claude-code", SCOPE.model, SCOPE.effort)
        with suppress(interactive.Refused):
            with interactive.supervise(grant, stop=lambda: None, dial=provider.dial) as held:
                held.starting("triage-guest")
                held.dial("api.anthropic.com:443").close()
                held.require("local")
                held.ended()
                if spoil == "failed":
                    raise interactive.Refused("synthetic: the session broke")
                held.cancel("SIGHUP")
        reservation = held.reservation_id

    with pytest.raises(interactive.Refused, match="check-unproven"):
        verify(operator, reservation)


@VERIFICATION
def test_only_the_operators_answer_verifies_a_check(pool, boot, operator, provider):
    reservation = run_check(operator, provider)
    operator.answers("")

    with pytest.raises(interactive.Refused, match="consent-unverified"):
        interactive.verify_check(reservation)

    operator.answers(PHRASE)
    with pytest.raises(controls.ControlError, match="readiness-unverified"):
        with interactive.supervise(
            interactive.review(scoped), stop=lambda: None, dial=provider.dial
        ):
            pytest.fail("an unverified check let the private trial start")


@VERIFICATION
def test_a_guest_signed_in_to_another_account_is_handed_nothing(proven, operator, provider):
    with interactive.supervise(
        interactive.review(scoped), stop=lambda: None, dial=provider.dial
    ) as held:
        held.starting("triage-guest")
        with pytest.raises(interactive.Refused, match="account-mismatched"):
            held.require("someone@else.invalid")
        assert not held.handed


@VERIFICATION
@CONSENT
def test_another_organization_name_between_approval_and_launch_starts_nothing(
    pool, boot, operator, provider
):
    observe(organization="Acme")  # a name with no id, so the approved scope carries none
    prove(operator, provider)
    sent, grant = list(provider.asked), interactive.review(scoped)

    observe(organization="Other")

    with pytest.raises(controls.ControlError, match="organization-mismatched"):
        with interactive.supervise(grant, stop=lambda: None, dial=provider.dial) as held:
            held.starting("triage-guest")
            held.dial("api.anthropic.com:443").close()
    assert (provider.asked, admission.status()["slots_held"]) == (sent, 0)


def attempt(route, assignment="first"):
    """One caller's whole private attempt at its own assignment: "started", or why not."""
    scope = replace(scoped(route), assignment_id=f"triage-{route}-{assignment}")
    try:
        grant = interactive.review(lambda: scope)
        with interactive.supervise(grant, stop=lambda: None, dial=Provider().dial) as held:
            held.starting("triage-guest")
            held.require("local")
            held.ended()
        return "started"
    except controls.ControlError as error:
        return str(error)


def concurrently(*callers):
    """Each caller in a process of its own, all let go at once; what each came back with."""
    go, gate = os.pipe()
    heard = []
    for caller in callers:
        read, write = os.pipe()
        if not (pid := os.fork()):
            try:
                os.read(go, 1)
                os.write(write, caller().encode())
            finally:
                os._exit(0)
        os.close(write)
        heard.append((pid, read))
    os.write(gate, b"g" * len(callers))
    said = []
    for pid, read in heard:
        with os.fdopen(read, "rb") as answer:
            said.append(answer.read().decode())
        os.waitpid(pid, 0)
    os.close(go)
    os.close(gate)
    return said


@VERIFICATION
def test_each_private_assignment_needs_only_its_own_approval(proven, operator, provider):
    prove(operator, provider, "pi-openai")
    # Two callers of the same issue at once, each approved and proven for its own route.
    said = concurrently(*(partial(attempt, route) for route in PROVIDERS))
    assert all(one == "started" or "logical-attempt-held" in one for one in said), said
    assert "started" in said

    for route in PROVIDERS:
        assert attempt(route, "later") == "started"
        assert "assignment-already-started" in attempt(route, "later")
    assert admission.status()["slots_held"] == 0


@VERIFICATION
def test_concurrent_callers_of_one_approval_hand_over_once(proven, operator):
    grant = interactive.review(scoped)

    def launch():
        try:
            with interactive.supervise(grant, stop=lambda: None, dial=Provider().dial) as held:
                held.starting("triage-guest")
                held.require("local")
                held.ended()
            return "started"
        except controls.ControlError as error:
            return str(error)

    said = concurrently(launch, launch, launch)
    assert said.count("started") == 1, said


@VERIFICATION
def test_an_attempt_that_never_got_its_guest_can_be_approved_again(proven, operator):
    grant = interactive.review(scoped)
    with pytest.raises(RuntimeError, match="no guest came up"):
        with interactive.supervise(grant, stop=lambda: None):
            raise RuntimeError("no guest came up")
    assert states(ID) == ["never-started"]

    assert attempt("claude-code", "later") == "started"
