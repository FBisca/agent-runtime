"""One interactive triage assignment: the operator's approval of its scope and its supervised channel.

The CLI asks in the operator's foreground terminal by default (ssh_approval), with the
macOS dialog still available by request. No argument, environment variable, configuration,
guest input or issue text supplies an answer. The approval lives only in the asking process.

The scope is read again from its sources before the assignment starts and before each later
transmission. The first reading that is not exactly the approved one, on the approved build, voids
the approval for good.

review_check() approves a readiness check, whose whole scope is synthetic and built here. Any
other assignment is private and needs its own approval, on a route whose newest readiness check the
operator verified on this installation, model, effort and account. The one-shot pilot's proof and
claim are its own, and neither counts for the other.

Quotas, pauses, capacity and that check are limits on automatic work, and the operator has the last
word on them. A review in their terminal names each one that holds the assignment, and approving it
sets those aside for that assignment to its end, on record. A limit that was not named still holds,
a later pause or stop still ends it, and nothing sets aside who is billed or what isolates a guest.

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
import re
import signal
import socket
import subprocess
import threading
import uuid
from collections.abc import Callable
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, replace
from functools import partial
from typing import NamedTuple

from . import guest_releases, managed_build, managed_triage, pilot_guest, ssh_approval
from . import interactive_jobs as jobs
from . import managed_admission as admission
from . import managed_controls as controls
from .managed_samples import (
    billed_organization_at,
    organizations_since,
    provider_status_at,
    same_account,
)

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


def _dialog(field: str, answer: str) -> str:
    """The dialog program. Cancel is the default button, so that a Return meant for another window
    approves nothing."""
    return "\n".join(
        (
            "on run argv",
            "activate",
            f"set answer to display dialog (item 1 of argv) {field}"
            'with title "agent-dispatcher: approve one triage assignment" '
            'buttons {"Cancel", "Approve"} default button "Cancel" cancel button "Cancel" '
            f"with icon caution giving up after {APPROVAL_SECONDS}",
            'if gave up of answer then return ""',
            f"return {answer} returned of answer",
            "end run",
        )
    )


# What the operator types, and for a readiness check and its verification, which send nothing
# private, the button alone.
DIALOG = _dialog('default answer "" ', "text")
CLICK_DIALOG = _dialog("", "button")
CLICKED = "Approve"
# The last line of either review when it is read at the terminal, where y is the whole answer.
SSH_ANSWER = "Answer y to approve this once; any other answer refuses it."
# Told what the operator has to run to answer at the terminal, before that is waited for.
Announce = Callable[[str], None]
# The native client of each managed route and who it sends to.
AGENTS = {"claude-code": ("Claude Code", "Anthropic"), "pi-openai": ("Pi", "OpenAI")}
PI = "pi-openai"
# The limit only a private assignment has, besides managed_admission's three.
READINESS = "readiness"
SET_ASIDE = {
    admission.SPENDING: "Spending (%s). Your quota rules and readings neither hold it nor end it, "
    "so it can spend without a bound, also outside the subscription.",
    admission.PAUSE: "Pause (%s). Stopping it, or pausing again, ends it.",
    admission.CAPACITY: "Capacity (%s). It runs beside the work that is already there.",
    READINESS: "Readiness (%s). No verified check covers this installation, model and account.",
}
SSH_ANYWAY = "Answer y to run it anyway, this once; any other answer refuses it."
REVIEW_AGAIN = "review the assignment again to approve it anew"
# All a readiness check may read: no repository, issue or source of the operator's.
CHECK_REPOSITORY = "synthetic-example/readiness-check"
CHECK_REVISION = "0" * 40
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


def _set_aside(passed: dict[str, str]) -> tuple[str, ...]:
    """What the operator reads of the limits their approval would set aside."""
    if not passed:
        return ()
    return (
        "YOUR LIMITS HOLD THIS. Approving it runs it anyway and sets these aside for this "
        "assignment only, until it ends:",
        *("- " + SET_ASIDE[kind] % _inert(reason) for kind, reason in passed.items()),
        "Any other limit still holds, and the next assignment has all of them again.",
        "",
    )


def disclosure(scope: Scope, answer: str = "", passed: dict[str, str] | None = None) -> str:
    """What the operator reads before approving: the whole scope and what exposes it.

    `answer` says how to approve it, when that is not the dialog's phrase, and `passed` names the
    limits that approving it sets aside.
    """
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
            *(_personal_confirmation() if scope.provider == PI else ()),
            *(f"Source: {_inert(name)}@{_inert(revision)}" for name, revision in scope.revisions),
            *(
                f"Not read in full: the issue's discussion ({_inert(reason)})"
                for reason in scope.issue.get("gaps", ())
            ),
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
            *_set_aside(passed or {}),
            answer or f"Type `{_inert(_phrase(scope))}` and click Approve to approve this once.",
        ]
    )


def _check_disclosure(
    scope: Scope,
    answer: str = "Click Approve to start this once.",
    passed: dict[str, str] | None = None,
) -> str:
    """What the operator reads before approving a readiness check."""
    agent, company = AGENTS[scope.provider]
    organization = scope.recipient.get("organization")
    return "\n".join(
        [
            f"Interactive readiness check of {agent}. Nothing has been sent.",
            "",
            f"Model: {_inert(scope.model)}, effort {_inert(scope.effort)}",
            f"Account: {_inert(scope.recipient['account'])}, organization "
            f"{_inert(organization or 'unverified')}",
            "",
            f"Only synthetic inputs reach {company}: no repository, issue or source of yours is "
            "read. It spends quota like any assignment, is not capped, and what its terminal shows "
            "stays in Herdr history.",
            "It is given one fixed synthetic prompt. Once it answers, press Enter to send the one "
            "fixed follow-up, then Ctrl+C twice to end. Nothing else you or another client types "
            "reaches it.",
            "",
            *_set_aside(passed or {}),
            *(_personal_confirmation() if scope.provider == PI else ()),
            answer,
        ]
    )


def _personal_confirmation() -> tuple[str, ...]:
    return (
        "By approving you confirm that the guest is signed in to this account's personal ChatGPT "
        "subscription, not a workspace's.",
        "",
    )


def _answer(text: str, dialog: str = DIALOG) -> str:
    """What the operator answered in the dialog that shows `text`."""
    way_out = "Run this from your logged-in Mac desktop and " + REVIEW_AGAIN + "."
    try:
        result = subprocess.run(
            [OSASCRIPT, "-e", dialog, text],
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
    """One approval of one assignment. Only review() and review_check() make one."""

    def __init__(
        self,
        approved: Scope,
        build: str,
        current: Callable[[], Scope],
        *,
        synthetic,
        named,
        passed,
        intent,
    ):
        # A readiness check, which only review_check() takes: no caller's scope claims to be one.
        self.synthetic = synthetic
        # The limits set aside in the review that named them, by kind, and the pause among them.
        self.passed, self._intent = dict(passed), intent
        # Who the reading on the review named, which every later one is held to.
        self._named = named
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

    def passing(self, db) -> set[str]:
        """The kinds of limit set aside for this assignment now.

        A pause is only the one the review named: the operator's next word ends the assignment.
        """
        spoken = _intent(db) != self._intent
        return {kind for kind in self.passed if kind != admission.PAUSE or not spoken}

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
            current = self._current()
            if admission.SPENDING in self.passed:
                # The readings that would tell the organization may come or lapse at any time;
                # _require_same_name still holds every one of them to the name at the review.
                known = json.loads(self._approved)["recipient"]["organization"]
                recipient = {**current.recipient, "organization": known}
                current = replace(current, recipient=recipient)
            current = _sealed(current)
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


def review(prepare: Callable[[], Scope], *, ssh: Announce | None = None) -> Grant:
    """Show the operator the scope `prepare` reads and take one approval for it, or refuse.

    `prepare` is called again before every later use of the approval, so it must read each part
    of the scope from its source and select nothing anew. With `ssh` the question is answered over
    SSH and not in the dialog; `ssh` is told how before anything waits.
    """
    return _review(prepare, synthetic=False, ssh=ssh)


def check_id() -> str:
    """A new readiness check's assignment id, minted before anything of it is named or shown."""
    return "check-" + uuid.uuid4().hex


def review_check(
    provider: str,
    model: str,
    effort: str,
    assignment_id: str | None = None,
    *,
    ssh: Announce | None = None,
) -> Grant:
    """Take one approval for a readiness check of this route, on synthetic inputs alone.

    Its whole scope is built here: the caller names the route, never an issue, a repository or a
    recipient. `assignment_id` is a check_id() the caller already named a terminal after.
    Supervised to its end and then confirmed with verify_check(), it is what lets
    private assignments use this route. `ssh` is as in review().
    """
    if provider not in AGENTS:
        raise Refused(
            "Interactive triage denied: route-unknown; check one of %s." % ", ".join(AGENTS)
        )
    assignment = assignment_id or check_id()
    if not re.fullmatch("check-[0-9a-f]{32}", assignment):
        raise Refused(
            "Interactive triage denied: assignment-mismatched; a readiness check takes only an id "
            "check_id() made. Start the check again."
        )
    scope = partial(_check_scope, assignment, provider, model, effort)
    return _review(scope, synthetic=True, ssh=ssh)


def _check_scope(assignment_id, provider, model, effort) -> Scope:
    """The fixed synthetic scope, sent to whoever the pool's mapping of the route is now."""
    with controls.control_database() as db:
        recipient = admission.subscription_of(db, provider) if db else {}
        organization = billed_organization_at(db, provider)
    if not recipient.get("account"):
        raise Refused(
            "Interactive triage denied: subscription-unmapped; no account is mapped for %s. Map it "
            "with agent-dispatcher quota configure --file and check again." % provider
        )
    return Scope(
        assignment_id=assignment_id,
        repository=CHECK_REPOSITORY,
        number=1,
        issue={"synthetic": True},
        provider=provider,
        model=model,
        effort=effort,
        recipient={**recipient, "organization": organization},
        revisions=((CHECK_REPOSITORY, CHECK_REVISION),),
    )


class Named(NamedTuple):
    """Who the readings said is billed at a review, and since when later ones are held to it.

    A name with no id identifies no organization, so the scope carries none, but a later reading
    that names another is still a change of who is billed.
    """

    since: float
    read: bool  # whether there was a reading at all
    organization: dict | None  # its name and id; None if the reading contradicts itself


def _named(db, route) -> Named:
    now = controls.time.time()
    reading = provider_status_at(db, now).get(route, {}).get("observation")
    if not reading:
        return Named(now, False, None)
    since = reading["observed_at"]
    return Named(since, True, organizations_since(db, route, since))


def _intent(db):
    """What the operator last told the pool, and when."""
    return db.execute("SELECT intent,updated_at FROM pool WHERE singleton=1").fetchone()


def _require_same_name(db, route, grant, passed):
    """No reading since the reviewed one gave another organization name or id."""
    named, found = grant._named, organizations_since(db, route, grant._named.since)
    if named.read or admission.SPENDING not in passed:
        same = named.read and found is not None and found == named.organization
    else:
        # The operator approved it with no reading at all: later ones may tell who is billed, but
        # not two, and none at all for Pi, whose account is confirmed to be a personal one.
        same = found is not None and not (route == PI and any(found.values()))
    if not same:
        raise Refused(
            "Interactive triage denied: organization-mismatched; the quota readings no longer give "
            "the organization name that was there at the review. " + REVIEW_AGAIN.capitalize() + "."
        )


def _approves(scope: Scope, passed, *, synthetic, ssh: Announce | None) -> bool:
    """Whether the operator approves this scope, in the dialog or at the terminal."""
    if ssh:
        text = (_check_disclosure if synthetic else disclosure)(
            scope, SSH_ANYWAY if passed else SSH_ANSWER, passed
        )
        subject = "the approval of this assignment"
        return ssh_approval.ask(
            subject, text, ssh, seconds=APPROVAL_SECONDS, assignment=scope.assignment_id
        )
    if synthetic:
        return _answer(_check_disclosure(scope), CLICK_DIALOG) == CLICKED
    return _answer(disclosure(scope)) == _phrase(scope)


def _review(prepare, *, synthetic, ssh) -> Grant:
    """Show the operator one scope through a trusted channel and take one approval, or refuse."""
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
    # Read before the scope, so that a change while it is prepared or reviewed shows up later.
    with controls.control_database() as db:
        named = {route: _named(db, route) for route in AGENTS}
    scope = prepare()
    # Only the operator's own terminal is asked to set a limit aside; the dialog's approval leaves
    # every one in place, to refuse the launch by name.
    with controls.control_database() as db:
        passed = _held_by(db, scope, build, named[scope.provider], synthetic) if db and ssh else {}
        intent = _intent(db) if db else None
    if not _approves(scope, passed, synthetic=synthetic, ssh=ssh):
        raise Refused(
            "Interactive triage denied: consent-unverified; the assignment was not approved, so "
            "nothing was sent and no approval is kept. To approve it, " + REVIEW_AGAIN
        )
    return Grant(
        scope,
        build,
        prepare,
        synthetic=synthetic,
        named=named[scope.provider],
        passed=passed,
        intent=intent,
    )


def _held_by(db, scope: Scope, build, named, synthetic) -> dict[str, str]:
    """Every limit that holds this assignment now, by kind."""
    issue = {"host": "github.com", "repository": scope.repository, "number": scope.number}
    held = admission.held_by(db, scope.provider, issue)
    if not synthetic and not _ready(db, scope.provider, _proof(asdict(scope), build, named)):
        held[READINESS] = "readiness-unverified"
    return held


def verify_check(reservation_id: str, *, ssh: Announce | None = None) -> None:
    """Record that the operator saw this readiness check's conversation and found it right.

    Only the newest check of a route can be vouched for, and only once its guest was shown the
    approved account, reached the provider and is proven ended. The answer is taken as an approval
    is: in the dialog, or with `ssh` in the operator's foreground terminal.
    """
    try:
        controls.require_operator()
    except controls.ControlError as error:
        raise Refused(
            "Interactive triage denied: consent-unverified; only you can verify a readiness check. "
            "%s" % error
        ) from error
    with controls.control_database(write=True) as db:
        route = _verifiable(db, reservation_id)
        assignment = db.execute(
            "SELECT assignment_id FROM reservations WHERE id=?", (reservation_id,)
        ).fetchone()[0]
    by, otherwise = ("answering y", "answer n") if ssh else ("clicking Approve", "click Cancel")
    text = "\n".join(
        (
            f"Verify the readiness check of the interactive {AGENTS[route][0]} route.",
            "",
            f"By {by} you attest that you saw the real conversation answer the "
            "follow-up correctly from memory, on the expected account, and that nothing prohibited "
            f"happened. Otherwise {otherwise}.",
        )
    )
    if ssh:
        subject = "the verification of this readiness check"
        attested = ssh_approval.ask(
            subject, text, ssh, seconds=APPROVAL_SECONDS, assignment=assignment
        )
    else:
        attested = _answer(text, CLICK_DIALOG) == CLICKED
    if not attested:
        raise Refused(
            "Interactive triage denied: consent-unverified; the check was not verified, so it "
            "proves nothing. Verify it again only if it was right."
        )
    with controls.control_database(write=True) as db:
        _verifiable(db, reservation_id)  # a check begun meanwhile voids this one
        db.execute(
            "UPDATE interactive_check SET state='verified' WHERE reservation_id=?",
            (reservation_id,),
        )


def _verifiable(db, reservation_id) -> str:
    """The route of this check, while it is that route's newest, succeeded and proven ended."""
    row = db.execute(
        "SELECT checked.route FROM interactive_check AS checked "
        "JOIN reservations ON reservations.id=checked.reservation_id "
        "WHERE checked.reservation_id=? AND checked.state IN ('succeeded','verified') "
        "AND reservations.state='stopped' AND checked.seq="
        "(SELECT MAX(seq) FROM interactive_check WHERE route=checked.route)",
        (reservation_id,),
    ).fetchone()
    if row is None:
        raise Refused(
            "Interactive triage denied: check-unproven; only a route's newest readiness check can "
            "be verified, once its guest showed the approved account, reached the provider and is "
            "proven ended. Run a new readiness check."
        )
    return row[0]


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
        self.reservation_id = reservation_id
        self.lost = ""  # why eligibility was lost, once it was
        # What a readiness check has to show: the hand-over to its guest and a connection from it.
        self.handed = self.dialled = False
        self.unsettled = ""  # why the reservation is still held once the assignment is over
        self._recorded = False  # whether the pool has a record of the guest
        self.shutdown_error: Exception | None = None
        self._grant, self._reservation, self._since = grant, reservation_id, since
        self._assignment, self._route = scope["assignment_id"], scope["provider"]
        self._recipient, self._dial = scope["recipient"], dial
        # Whether the operator confirmed a personal subscription, as both Pi reviews ask.
        self.personal = self._route == PI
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
        if not self.handed and not self._grant.synthetic:
            raise ConnectionRefusedError(
                "Interactive triage denied: not-handed-over; no connection before the "
                "authorized handoff. Call this channel's require first."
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
            self.dialled = True
        return connection

    def require_open(self):
        """Refuse once the channel closed, so that nothing more is read into the guest."""
        if self._over.is_set():
            raise Refused(self._refusal())

    def require(self, account: str):
        """Read everything again now, before anything is handed to the guest, or refuse.

        `account` is the one the guest's own client says it is signed in to.
        """
        self._read("eligibility", self._eligibility, CHECK_SECONDS + LAPSE_SECONDS)
        self._read("scope", self._scope, SCOPE_SECONDS + SCOPE_LAPSE_SECONDS)
        if self._over.is_set():
            raise Refused(self._refusal())
        if not same_account(account, self._recipient["account"], any_case=self.personal):
            raise Refused(
                "Interactive triage denied: account-mismatched; the guest is signed in to another "
                "account than the approved one, so nothing is handed to it. Sign the guest in to "
                "the approved account and " + REVIEW_AGAIN + "."
            )
        if not self.handed and not self._grant.synthetic:
            # One transaction, so that the last look reads one moment.
            with controls.control_database(write=True) as db:
                self._eligible_until(db)
                self.require_open()
                _require_ready(db, self._grant)
        self.handed = True

    def organization(self):
        """The organization name and id the readings gave since the review, None if they conflict."""
        with controls.control_database() as db:
            return organizations_since(db, self._route, self._grant._named.since)

    def passed_organization(self):
        """That organization where the readings need not stand: the spending limits are set aside."""
        return self.organization() if admission.SPENDING in self._grant.passed else None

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
            return self._eligible_until(db)

    def _eligible_until(self, db) -> float:
        """When what the pool shows now stops standing, or a refusal."""
        jobs.require_active(db, self._assignment)
        if not admission.holds(db, self._reservation):
            raise Refused("reservation-settled; the assignment no longer holds its capacity")
        # A drain leaves the admitted issue's work running; a pause does not leave this one.
        intent, passed = admission.operator_intent(db), self._grant.passing(db)
        if intent not in ("running", "draining") and admission.PAUSE not in passed:
            raise Refused("operator-%s" % intent)
        provider = admission.require_evidence(
            db,
            self._route,
            self._recipient,
            since=self._since,
            running=self.handed,
            passed=passed,
        )
        _require_same_name(db, self._route, self._grant, passed)
        if admission.SPENDING in passed:
            return float("inf")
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
    caller's block, which runs the guest: it dials through `dial`, calls `require` with the
    account the guest is signed in to before it hands it anything and gives it `starting` and
    `ended`. A private assignment also needs the route's verified readiness check. A check succeeds only if the block returns without raising, so let a
    failed session raise. `stop` initiates the guest's verified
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
            passing=grant.passing,
        )
        readings = []

        def check(db, *_):  # the last one before the launch, inside the transaction that records it
            jobs.require_active(db, assignment)
            passed = grant.passing(db)
            provider = admission.require_launch(db, route, recipient, passed)
            _require_same_name(db, route, grant, passed)
            readings.append((provider.get("observation") or {}).get("observed_at"))
            if grant.synthetic:
                db.execute(
                    "INSERT INTO interactive_check (reservation_id,route,binding,state) "
                    "VALUES (?,?,?,'claimed')",
                    (permit["reservation_id"], route, _binding(grant)),
                )
            else:
                _require_ready(db, grant)
            jobs.passed(db, assignment, grant.passed)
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
        completed = False
        try:
            if ended_by:  # received before there was a channel to cut
                held.cancel(ended_by[0])
            yield held
            completed = True
        finally:
            held.close()
            held.settle()
            shown = held.handed and held.dialled and not (held.lost or held.unsettled)
            if grant.synthetic and completed and shown:
                with controls.control_database(write=True) as db:
                    db.execute(
                        "UPDATE interactive_check SET state='succeeded' WHERE reservation_id=?",
                        (held.reservation_id,),
                    )


def _require_ready(db, grant: Grant) -> None:
    """Refuse a private assignment whose route no verified readiness check covers.

    Checked at launch and again at the handoff.
    """
    route = grant.approved()["provider"]
    if READINESS not in grant.passed and not _ready(db, route, _binding(grant)):
        raise Refused(
            "Interactive triage denied: readiness-unverified; the newest readiness check of this "
            "route is not a verified one of this installation, model, effort and account. Run a "
            "readiness check of the route and verify it first."
        )


def _ready(db, route, binding) -> bool:
    """Whether the route's newest readiness check is verified and proves `binding`."""
    query = "SELECT binding,state FROM interactive_check WHERE route=? ORDER BY seq DESC"
    return db.execute(query, (route,)).fetchone() == (binding, "verified")


def _binding(grant: Grant) -> str:
    """What this assignment's readiness check has to have proven."""
    return _proof(grant.approved(), grant._build, grant._named)


def _proof(scope: dict, build, named) -> str:
    """What a readiness check proves, so that a change to any part of it voids the proof."""
    recipient = scope["recipient"]
    proven = [build, scope["provider"], scope["model"], scope["effort"]]
    proven += [recipient.get("account"), recipient.get("organization")]
    proven += [named.read, named.organization]
    proven.append(guest_releases.installed(scope["provider"]).digest)
    return "sha256:" + hashlib.sha256(json.dumps(proven).encode()).hexdigest()
