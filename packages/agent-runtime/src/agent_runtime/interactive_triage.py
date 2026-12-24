"""One interactive triage assignment: the operator's approval of its scope and its supervised channel.

The CLI asks in the operator's foreground terminal by default (ssh_approval), with the
macOS dialog still available by request. No argument, environment variable, configuration,
guest input or issue text supplies an answer. The approval lives only in the asking process.

The scope is read again from its sources before the assignment starts and before each later
transmission. The first reading that is not exactly the approved one, on the approved build, voids
the approval for good.

review_check() approves a readiness check, whose whole scope is synthetic and built here. Any
other assignment is private: the pool allows one, claimed at handoff, and only on a route whose
newest readiness check the operator verified on this installation, model, effort and account. The
one-shot pilot's proof and claim are its own, and neither counts for the other.

Two checks of Pi's route, ever, may be approved past a missing daily baseline, in a review that says
so: interactive_budget holds their rules. No private assignment is ever offered one.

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
from dataclasses import asdict, dataclass
from functools import partial

from . import interactive_budget as budget
from . import interactive_jobs as jobs
from . import managed_admission as admission
from . import managed_build, managed_triage, pilot_guest, ssh_approval
from . import managed_controls as controls
from .interactive_budget import offered as budget_offered  # noqa: F401 - the dispatcher's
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


def disclosure(scope: Scope, answer: str = "") -> str:
    """What the operator reads before approving: the whole scope and what exposes it.

    `answer` says how to approve it, when that is not the dialog's phrase.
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
            *(_personal_confirmation() if scope.provider == budget.ROUTE else ()),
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
            answer or f"Type `{_inert(_phrase(scope))}` and click Approve to approve this once.",
        ]
    )


def _check_disclosure(
    scope: Scope, left: int | None, answer: str = "Click Approve to start this once."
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
            *(_budget_warning(company, left) if left else ()),
            *(_personal_confirmation() if scope.provider == budget.ROUTE else ()),
            answer,
        ]
    )


def _budget_warning(company: str, left: int) -> tuple[str, ...]:
    return (
        f"WARNING: no reading shows how today's {company} usage began (daily-baseline-missing). "
        "What this check spends is unknown and can exceed your daily allowance.",
        f"It uses the Pi test budget: {left} of {budget.SESSIONS} sessions are left, never "
        "renewed. One is used as soon as the guest could send, even if the check then fails.",
        "",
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
        budgeted,
    ):
        # A readiness check, which only review_check() takes: no caller's scope claims to be one.
        self.synthetic = synthetic
        # Approved past a missing daily baseline, in the dialog that says so.
        self.budgeted = budgeted
        # What the reading on the review named, see _named.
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
    Supervised to its end and then confirmed with verify_check(), it is what lets the
    one private trial use this route. `ssh` is as in review().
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


def _named(db, route):
    """When the route's current reading was taken and the organization name and id it gave.

    A name with no id identifies no organization, so the scope carries none, but a later reading
    that names another is still a change of who is billed.
    """
    reading = provider_status_at(db, controls.time.time()).get(route, {}).get("observation")
    if not reading:
        return None
    return reading["observed_at"], organizations_since(db, route, reading["observed_at"])


def _require_same_name(db, route, named):
    """No reading since the reviewed one gave another organization name or id."""
    if not named or named[1] is None or organizations_since(db, route, named[0]) != named[1]:
        raise Refused(
            "Interactive triage denied: organization-mismatched; the quota readings no longer give "
            "the organization name that was there at the review. " + REVIEW_AGAIN.capitalize() + "."
        )


def _approves(scope: Scope, left: int | None, *, synthetic, ssh: Announce | None) -> bool:
    """Whether the operator approves this scope, in the dialog or at the terminal."""
    if ssh:
        text = (
            _check_disclosure(scope, left, SSH_ANSWER)
            if synthetic
            else disclosure(scope, SSH_ANSWER)
        )
        subject = "the approval of this assignment"
        return ssh_approval.ask(
            subject, text, ssh, seconds=APPROVAL_SECONDS, assignment=scope.assignment_id
        )
    if synthetic:
        return _answer(_check_disclosure(scope, left), CLICK_DIALOG) == CLICKED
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
    left = budget.offered(scope.provider) if synthetic else None
    if not _approves(scope, left, synthetic=synthetic, ssh=ssh):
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
        budgeted=left is not None,
    )


def _is_pi_check(grant: Grant) -> bool:
    """Whether this is an approved check of Pi's route.

    Its whole scope is compared, so that no tag alone gives a private assignment what a check has.
    """
    scope = grant.approved()
    fixed = [scope[key] for key in ("provider", "repository", "number", "issue", "revisions")]
    check = [CHECK_REPOSITORY, 1, {"synthetic": True}, [[CHECK_REPOSITORY, CHECK_REVISION]]]
    return bool(grant.synthetic) and fixed == [budget.ROUTE, *check]


def _on_budget(grant: Grant) -> bool:
    return bool(grant.budgeted) and _is_pi_check(grant)


def _rules(grant: Grant):
    """Whose rules admit and hold this assignment: the pool's, or those of Pi's test budget."""
    return budget if _on_budget(grant) else admission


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
        self._named = grant._named
        # Whether the operator confirmed a personal subscription, as both Pi reviews ask.
        self.personal = self._route == budget.ROUTE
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
        if not self.handed and (not self._grant.synthetic or _on_budget(self._grant)):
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

        `account` is the one the guest's own client says it is signed in to. A check on the test
        budget has its session counted here, as the last step.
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
        if not self.handed and (not self._grant.synthetic or _on_budget(self._grant)):
            # One transaction, so that nothing changes between the last look and the count.
            with controls.control_database(write=True) as db:
                self._eligible_until(db)
                self.require_open()
                if self._grant.synthetic:
                    budget.count(db, self._reservation)
                else:
                    _require_trial(db, self._route, _binding(self._grant))
                    db.execute("INSERT INTO interactive_trial VALUES (1,?)", (self._reservation,))
        self.handed = True

    def budgeted_organization(self):
        """The organization evidence that stands in for a missing opening, or None.

        Only a check on the test budget has any.
        """
        if not _on_budget(self._grant):
            return None
        return budget.organization_evidence(self._reservation)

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
        intent = admission.operator_intent(db)
        if intent not in ("running", "draining"):
            raise Refused("operator-%s" % intent)
        provider = _rules(self._grant).require_evidence(
            db, self._route, self._recipient, since=self._since, running=self.handed
        )
        _require_same_name(db, self._route, self._named)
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
    `ended`. A private assignment also takes the pool's one trial here, which needs the route's
    verified readiness check. A check succeeds only if the block returns without raising, so let a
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
        permit = _rules(grant).admit_assignment(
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
            jobs.require_active(db, assignment)
            provider = _rules(grant).require_launch(db, route, recipient)
            _require_same_name(db, route, grant._named)
            readings.append(provider["observation"]["observed_at"])
            if grant.synthetic:
                db.execute(
                    "INSERT INTO interactive_check (reservation_id,route,binding,state) "
                    "VALUES (?,?,?,'claimed')",
                    (permit["reservation_id"], route, _binding(grant)),
                )
            else:
                _require_trial(db, route, _binding(grant))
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


def _require_trial(db, route, binding):
    """Check at launch and again inside the transaction that spends the trial at handoff."""
    if db.execute("SELECT 1 FROM interactive_trial").fetchone():
        raise Refused(
            "Interactive triage denied: trial-spent; the one private trial was already claimed and "
            "is not repeated, however it ended. Triage the issue by hand on GitHub."
        )
    # The route's newest readiness check is verified and covers this assignment.
    query = "SELECT binding,state FROM interactive_check WHERE route=? ORDER BY seq DESC"
    if db.execute(query, (route,)).fetchone() != (binding, "verified"):
        raise Refused(
            "Interactive triage denied: readiness-unverified; the newest readiness check of this "
            "route is not a verified one of this installation, model, effort and account. Run a "
            "readiness check of the route and verify it first."
        )


def _binding(grant: Grant) -> str:
    """What a readiness check proves, so that a change to any part of it voids the proof."""
    scope = grant.approved()
    recipient = scope["recipient"]
    proven = [grant._build, scope["provider"], scope["model"], scope["effort"]]
    proven += [recipient.get("account"), recipient.get("organization")]
    proven.append(grant._named and grant._named[1])
    return "sha256:" + hashlib.sha256(json.dumps(proven).encode()).hexdigest()
