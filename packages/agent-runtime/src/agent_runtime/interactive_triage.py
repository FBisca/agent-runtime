"""One interactive triage assignment: the operator's approval of its scope and its supervised channel.

The operator answers in a macOS dialog this module opens itself. HC clients drive terminals, not
the window server, so nothing typed at a terminal stands for the answer, and no argument,
environment variable, configuration or issue text is read for one. The approval lives only in the
process that asked for it.

The scope is read again from its sources before the assignment starts and before each later
transmission. The first reading that is not exactly the approved one, on the approved build, voids
the approval for good.

supervise() takes the approved assignment through the shared managed pool and holds the only
connections its guest can use. It supervises the assignment, not each encrypted request: the native
client may resend one itself, and it can spend between two readings.

A viewer that detaches changes nothing here: the program keeps its terminal. A closing terminal or
a cancellation ends the assignment, and its reservation is released only on the proof triage keeps
(managed_triage): that no guest was asked for, or that the kernel saw the original VM exit. A lost
supervisor leaves the hold for the operator's reconcile, and nothing resumes the conversation.
"""

import hashlib
import json
import signal
import socket
import subprocess
import threading
from collections.abc import Callable
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from functools import partial

from . import managed_admission as admission
from . import managed_build, managed_triage, pilot_guest
from . import managed_controls as controls

# By its own path, so that no PATH decides who answers for the operator.
OSASCRIPT = "/usr/bin/osascript"
APPROVAL_SECONDS = 300
# How often a running assignment's quota evidence and controls are read again, and its whole scope,
# which asks GitHub.
CHECK_SECONDS = 1.0
SCOPE_SECONDS = 30.0
# How long past its turn a reading may still be awaited before the channel closes.
LAPSE_SECONDS = 10.0
SCOPE_LAPSE_SECONDS = 120.0
# How often a lapsed reading is looked for.
POLL_SECONDS = 0.1
# Cancel is the default button, so that a Return meant for another window approves nothing.
DIALOG = "\n".join(
    (
        "on run argv",
        "activate",
        'set answer to display dialog (item 1 of argv) default answer "" '
        'with title "agent-dispatcher: approve one triage assignment" '
        'buttons {"Cancel", "Approve"} default button "Cancel" cancel button "Cancel" '
        "with icon caution giving up after %d" % APPROVAL_SECONDS,
        'if gave up of answer then return ""',
        "return text returned of answer",
        "end run",
    )
)
# The native client of each managed route and who it sends to.
AGENTS = {"claude-code": ("Claude Code", "Anthropic"), "pi-openai": ("Pi", "OpenAI")}
REVIEW_AGAIN = "review the assignment again to approve it anew"
# What a closing terminal and a cancellation send the program that holds an assignment.
ENDING_SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)


class Refused(controls.ControlError):
    """There is no approval, or it does not cover this; nothing may be sent."""


@dataclass(frozen=True)
class Scope:
    """Everything one approval covers. A difference in any field is another scope."""

    assignment_id: str
    repository: str
    number: int
    # What the issue read as: its state, labels, last update and a digest of its thread.
    issue: dict
    provider: str
    model: str
    effort: str
    # The operator's whole mapping of the subscription and the organization its readings identify.
    recipient: dict
    # (repository, published revision) of every repository the agent may read.
    revisions: tuple[tuple[str, str], ...]


def _sealed(scope: Scope) -> str:
    """The scope as one text, which no later change to the caller's objects can alter."""
    return json.dumps(asdict(scope), sort_keys=True)


def _inert(value) -> str:
    """A value as printable ASCII, so that no name can hide or redraw what is approved."""
    return json.dumps(str(value))[1:-1]


def _phrase(scope: Scope) -> str:
    return "approve %s#%d" % (scope.repository, scope.number)


def disclosure(scope: Scope) -> str:
    """What the operator reads before approving: the whole scope and what exposes it."""
    agent, company = AGENTS[scope.provider]
    organization = scope.recipient.get("organization")
    return "\n".join(
        [
            "Interactive triage of one issue. Nothing has been sent.",
            "",
            f"Assignment: {_inert(scope.assignment_id)}",
            f"Agent: {agent}",
            f"Model: {_inert(scope.model)}, effort {_inert(scope.effort)}",
            f"Account: {_inert(scope.recipient['account'])}, organization "
            f"{_inert(organization or 'unverified')}",
            f"Issue: {_inert(scope.repository)}#{scope.number}",
            *(f"Source: {_inert(name)}@{_inert(revision)}" for name, revision in scope.revisions),
            "",
            "Without asking again until this assignment ends, the agent may read this issue, "
            "related open and closed issues of those repositories and their committed source at "
            f"those revisions. What it reads is sent to {company}.",
            "",
            "- Shared history: what the terminal shows, private source included, stays in Herdr "
            "history, which every client authorized on your HC server can read, also after the "
            "session ends.",
            "- Retries: the native client can resend a request itself. The dispatcher never resends "
            "or relaunches the assignment.",
            "- Spending: quota is checked between observations, not capped. The client can spend "
            "past your limits before the supervisor cuts it off, and that undoes no charge.",
            "",
            f"Type `{_inert(_phrase(scope))}` and click Approve to approve this once.",
        ]
    )


def _answer(text: str) -> str:
    """What the operator typed into the dialog that shows `text`."""
    way_out = "Run this from your logged-in Mac desktop and " + REVIEW_AGAIN + "."
    try:
        result = subprocess.run(
            [OSASCRIPT, "-e", DIALOG, text],
            capture_output=True,
            text=True,
            # Nothing of the caller's environment reaches the program that answers.
            env={},
            timeout=APPROVAL_SECONDS + 10,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Refused(
            "Interactive triage denied: consent-unverified; the approval dialog could not be "
            "shown or was not answered in time. " + way_out
        ) from error
    if result.returncode:
        raise Refused(
            "Interactive triage denied: consent-unverified; the approval dialog was cancelled or "
            "could not be shown, so nothing was approved. " + way_out
        )
    return result.stdout.strip()


class Grant:
    """One approval of one assignment. Only review() makes one."""

    def __init__(self, approved: Scope, build: str, current: Callable[[], Scope]):
        self._approved = _sealed(approved)
        self._build = build
        self._current = current
        self._claim_lock = threading.Lock()
        self._claimed = False
        self._void = ""

    def claim(self, assignment_id: str) -> None:
        """Spend the one start this approval allows, for its own assignment only."""
        # Do not let a second caller race the slow scope check or wait on its own callback.
        if not self._claim_lock.acquire(blocking=False):
            raise Refused("Interactive triage denied: approval-spent; a claim is in progress.")
        try:
            if self._claimed:
                raise Refused(
                    "Interactive triage denied: approval-spent; it already started its one assignment "
                    "and neither restarts it nor starts a replacement. To run another, "
                    + REVIEW_AGAIN
                )
            self._require_unchanged(assignment_id)
            self._claimed = True
        finally:
            self._claim_lock.release()

    def authorize(
        self, assignment_id: str, repository: str | None = None, revision: str | None = None
    ) -> None:
        """Refuse unless the started assignment may transmit this now.

        Without `repository` this is any transmission of it. With it, it is a read of that
        repository's issues, and with `revision` too, of its source at that revision.
        """
        if not self._claimed:
            raise Refused(
                "Interactive triage denied: assignment-not-started; claim this approval for the "
                "assignment before it sends anything."
            )
        self._require_unchanged(assignment_id)
        if repository is None and revision is None:
            return
        allowed = {name.casefold(): at for name, at in json.loads(self._approved)["revisions"]}
        name = (repository or "").casefold()
        if name not in allowed or revision not in (None, allowed[name]):
            raise Refused(
                "Interactive triage denied: outside-scope; only the repositories and revisions on "
                "the approved review may be read. Report it as a missing check instead."
            )

    def approved(self) -> dict:
        """A copy of what was approved, for a reader to choose its sources from."""
        return json.loads(self._approved)

    def end(self) -> None:
        """The assignment is over; the approval covers nothing more."""
        self._void = "the assignment ended"

    def _require_unchanged(self, assignment_id: str) -> None:
        if self._void:
            raise self._voided()
        if assignment_id != json.loads(self._approved)["assignment_id"]:
            raise Refused(
                "Interactive triage denied: assignment-mismatched; this approval is for another "
                "assignment and no replacement inherits it. " + REVIEW_AGAIN
            )
        try:
            current = _sealed(self._current())
        except Exception as error:
            self._void = "its scope could not be confirmed: %s" % error
            raise self._voided() from error
        if current != self._approved:
            then, now = json.loads(self._approved), json.loads(current)
            changed = ", ".join(key for key in then if then[key] != now[key])
            self._void = "its %s changed" % changed
        elif managed_build.unchanged() != self._build:
            self._void = "the installed build changed"
        if self._void:
            raise self._voided()

    def _voided(self) -> Refused:
        return Refused(
            "Interactive triage denied: approval-void; %s. Nothing more may be sent on it. To "
            "continue, %s." % (self._void, REVIEW_AGAIN)
        )


def review(prepare: Callable[[], Scope]) -> Grant:
    """Show the operator the scope `prepare` reads and take one approval for it, or refuse.

    `prepare` is called again before every later use of the approval, so it must read each part
    of the scope from its source and select nothing anew.
    """
    try:
        controls.require_operator()
    except controls.ControlError as error:
        raise Refused(
            "Interactive triage denied: consent-unverified; only you can approve an assignment. %s"
            % error
        ) from error
    build = managed_build.unchanged()
    if build is None:
        raise Refused(
            "Interactive triage denied: build-changed; the installed sources are not the ones this "
            "process loaded. Run the command again."
        )
    scope = prepare()
    if _answer(disclosure(scope)) != _phrase(scope):
        raise Refused(
            "Interactive triage denied: consent-unverified; the assignment was not approved, so "
            "nothing was sent and no approval is kept. To approve it, " + REVIEW_AGAIN
        )
    return Grant(scope, build, prepare)


class Supervised:
    """The one channel of a running assignment, open only while it stays eligible.

    Every connection of the guest is dialled through `dial`. Threads of this process read the
    evidence and the scope again by themselves, so a silent, reused or unwatched connection is cut
    like any other, and a reading that does not come back ends the channel too. Cutting it sends
    nothing again and settles nothing: the reservation stays held until the guest's end is proven.

    The guest is run with `starting` and `ended`, which keep that proof in the pool. No connection
    is dialled before `starting`, so a reservation with no record of a guest has transmitted nothing.
    """

    def __init__(self, grant, reservation_id, since, *, stop, dial):
        scope = grant.approved()
        self.lost = ""  # why eligibility was lost, once it was
        self.unsettled = ""  # why the reservation is still held once the assignment is over
        self._recorded = False  # whether the pool has a record of the guest
        self.shutdown_error: Exception | None = None
        self._grant, self._reservation, self._since = grant, reservation_id, since
        self._assignment, self._route = scope["assignment_id"], scope["provider"]
        self._recipient, self._dial = scope["recipient"], dial
        self._lock, self._over, self._connections = threading.Lock(), threading.Event(), []
        self._stopper = threading.Thread(target=self._shut_down, args=(stop,))
        # Until when the last reading of each kind stands; the claim has just read the scope.
        self._until = {"scope": controls.time.time() + SCOPE_SECONDS + SCOPE_LAPSE_SECONDS}
        self._until["eligibility"] = 0.0
        self._read("eligibility", self._eligibility, CHECK_SECONDS + LAPSE_SECONDS)
        readers = (
            ("eligibility", self._eligibility, CHECK_SECONDS, LAPSE_SECONDS),
            ("scope", self._scope, SCOPE_SECONDS, SCOPE_LAPSE_SECONDS),
        )
        self._threads = [threading.Thread(target=self._expire, daemon=True)]
        self._threads += [
            threading.Thread(target=self._monitor, args=reader, daemon=True) for reader in readers
        ]
        for thread in self._threads:
            thread.start()

    def starting(self, container):
        """Record the one VM of this assignment before it is asked for, or refuse."""
        if self._over.is_set():
            raise Refused(self._refusal())
        managed_triage._starting(self._reservation, container)
        self._recorded = True

    def ended(self):
        """Keep the kernel's report that the VM exited; only its watcher receives it."""
        managed_triage._ended(self._reservation)

    def dial(self, destination):
        """A connection for the guest while the assignment is eligible; one attempt, never a retry.

        A refusal is an OSError, which the guest's relay answers as a connection that did not open.
        """
        if not self._recorded:
            raise ConnectionRefusedError(
                "Interactive triage denied: guest-unrecorded; the pool has no guest of this "
                "assignment on record. Run it with this channel's starting and ended."
            )
        self._read("eligibility", self._eligibility, CHECK_SECONDS + LAPSE_SECONDS)
        if self._over.is_set():
            raise ConnectionRefusedError(self._refusal())
        connection = self._dial(destination)
        with self._lock:
            if self._over.is_set():
                connection.close()
                raise ConnectionRefusedError(self._refusal())
            self._connections = [open_ for open_ in self._connections if open_.fileno() != -1]
            self._connections.append(connection)
        return connection

    def require(self):
        """Read everything again now, before anything is handed to the guest, or refuse."""
        self._read("eligibility", self._eligibility, CHECK_SECONDS + LAPSE_SECONDS)
        self._read("scope", self._scope, SCOPE_SECONDS + SCOPE_LAPSE_SECONDS)
        if self._over.is_set():
            raise Refused(self._refusal())

    def cancel(self, cause):
        """End the assignment now: cut the channel and stop the guest."""
        self._cut("cancelled; %s closed the terminal or cancelled the assignment" % cause)

    def settle(self):
        """Release the reservation on proof that nothing of its guest is left, or say why not."""
        try:
            admission.settle_proven(
                self._reservation,
                step="triage",
                owner="interactive",
                proof=partial(managed_triage._proof, self._reservation),
            )
        except controls.ControlError as error:
            self.unsettled = str(error)

    def close(self):
        """The assignment is over: cut the channel, stop the guest and end the approval."""
        self._cut()
        self._grant.end()
        self._stopper.join()
        for thread in self._threads:
            thread.join(POLL_SECONDS * 10)  # one stuck in a reading changes nothing any more

    def _refusal(self):
        return (
            "Interactive triage denied: channel-closed; %s. Nothing more is sent for this "
            "assignment and it is not relaunched; " + REVIEW_AGAIN + " for another."
        ) % (self.lost or "the assignment ended")

    def _eligibility(self) -> float:
        with controls.control_database() as db:
            if db is None:
                raise Refused("monitoring-lost; the managed controls are gone")
            if not admission.holds(db, self._reservation):
                raise Refused("reservation-settled; the assignment no longer holds its capacity")
            # A drain leaves the admitted issue's work running; a pause does not leave this one.
            intent = admission.operator_intent(db)
            if intent not in ("running", "draining"):
                raise Refused("operator-%s" % intent)
            provider = admission.require_evidence(
                db, self._route, self._recipient, since=self._since
            )
            return admission.evidence_until(db, self._route, provider)

    def _scope(self) -> float:
        self._grant.authorize(self._assignment)
        return float("inf")

    def _read(self, name, check, lapse):
        if self._over.is_set():
            return
        try:
            until = check()
        except Exception as error:  # a check that cannot be made is as bad as one that fails
            self._cut(str(error))
        else:
            self._until[name] = min(until, controls.time.time() + lapse)

    def _monitor(self, name, check, every, lapse):
        while not self._over.wait(max(0, min(every, self._until[name] - controls.time.time()))):
            self._read(name, check, every + lapse)

    def _expire(self):
        """Cut at the deadline even while a reading is stuck or its thread is gone."""
        while not self._over.wait(POLL_SECONDS):
            if controls.time.time() >= min(self._until.values()):
                self._cut(
                    "eligibility-lapsed; the last reading no longer stands and no newer one came"
                )

    def _cut(self, lost=""):
        with self._lock:
            if self._over.is_set():
                return
            self.lost = lost
            self._over.set()
            for connection in self._connections:
                with suppress(OSError):
                    connection.shutdown(socket.SHUT_RDWR)
            self._stopper.start()

    def _shut_down(self, stop):
        try:
            stop()
        except Exception as error:
            self.shutdown_error = error


@contextmanager
def _ending(cancel):
    """Have `cancel(name)` answer a closing terminal or a cancellation until the block is over.

    By default either kills this process and leaves the guest running. A second signal does not
    interrupt the shutdown the first began. Only a program's main thread can use this.
    """

    def received(number, _):
        # On a thread: the code this interrupted may hold a lock that cancelling takes.
        threading.Thread(target=cancel, args=(signal.Signals(number).name,)).start()

    previous = {number: signal.signal(number, received) for number in ENDING_SIGNALS}
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


@contextmanager
def supervise(grant: Grant, *, stop: Callable[[], object], dial=pilot_guest.dial):
    """Launch the approved assignment once and yield its supervised channel.

    Reserves shared capacity, claims the approval and checks everything once more before the
    caller's block, which runs the guest: it dials through `dial`, calls `require` before it hands
    the guest anything and gives it `starting` and `ended`. `stop` initiates the guest's verified
    shutdown and is called once, when eligibility is lost, a signal ends the assignment or the
    block ends. It can come before the guest is up, so a guest `require` refuses is shut down by
    whoever started it. Its failure is left in `shutdown_error`.

    The reservation is then released if its guest is proven never started or gone. Otherwise it
    stays held, `unsettled` says why and the operator reconciles it. Call this from the program's
    main thread, which alone receives the signals of a closing terminal.
    """
    scope = grant.approved()
    route, recipient = scope["provider"], scope["recipient"]
    assignment = scope["assignment_id"]
    ended_by, running = [], []  # the signals received, and the channel once there is one

    def cancel(cause):
        ended_by.append(cause)
        for held in running:
            held.cancel(cause)

    with _ending(cancel):
        permit = admission.admit_assignment(
            issue={
                "host": "github.com",
                "repository": scope["repository"],
                "number": scope["number"],
            },
            assignment_id=assignment,
            route=route,
            recipient=recipient,
            fingerprint="sha256:" + hashlib.sha256(json.dumps(scope).encode()).hexdigest(),
        )
        readings = []

        def check(db, *_):  # the last one before the launch, inside the transaction that records it
            provider = admission.require_launch(db, route, recipient)
            readings.append(provider["observation"]["observed_at"])
            # Recorded with the launch, so that a supervisor lost from here on leaves what proves it.
            db.execute(
                "INSERT INTO containment (reservation_id,state) VALUES (?,'unstarted')",
                (permit["reservation_id"],),
            )

        claimed = False
        try:
            grant.claim(assignment)
            claimed = True
            admission.start_once(permit, owner="interactive", check=check)
        except BaseException:
            if claimed:  # nothing started, and nothing may be read on a claim that did not launch
                grant.end()
            admission.release(assignment, permit["worker_id"], evidence="never-started")
            raise
        held = Supervised(grant, permit["reservation_id"], readings[0], stop=stop, dial=dial)
        running.append(held)
        try:
            if ended_by:  # received before there was a channel to cut
                held.cancel(ended_by[0])
            yield held
        finally:
            held.close()
            held.settle()
