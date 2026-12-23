"""One operator's approval of one interactive triage assignment: its scope, taken once.

The operator answers in a macOS dialog this module opens itself. HC clients drive terminals, not
the window server, so nothing typed at a terminal stands for the answer, and no argument,
environment variable, configuration or issue text is read for one. The approval lives only in the
process that asked for it. Nothing here launches a guest or sends anything.

The scope is read again from its sources before the assignment starts and before each later
transmission. The first reading that is not exactly the approved one, on the approved build, voids
the approval for good.
"""

import json
import subprocess
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass

from . import managed_build
from . import managed_controls as controls

# By its own path, so that no PATH decides who answers for the operator.
OSASCRIPT = "/usr/bin/osascript"
APPROVAL_SECONDS = 300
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
