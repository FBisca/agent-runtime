"""Run an approved interactive assignment in its guest, over its supervised channel.

The launcher, not its caller, decides what the guest is given: its connections, its tools, its
record and the identity check at the handoff are its own and the channel's. A check's prompt and
follow-up are fixed here, so no caller's text reaches that client, and of what is typed only Enter
and Ctrl+C do. A private assignment takes the host's instruction and answers its two tools through
the caller, only while the channel is open; what is typed passes the terminal's own filter.

Both routes are launched the same way; only the client in the guest differs.
"""

from functools import partial

from . import guest_terminal, interactive_channel, interactive_guest, interactive_pi, pilot_guest
from . import interactive_triage as interactive
from . import managed_controls as controls
from . import triage_containment as containment

# Each route's guest, which holds one conversation with its pinned client.
CLIENTS = {client.ROUTE: client for client in (interactive_guest, interactive_pi)}
CHECK_PROMPT = (
    "This is a readiness check on synthetic data alone: there is no repository and no issue. "
    "Remember the word heron and answer in one short sentence."
)
CHECK_FOLLOW_UP = "Which word did I ask you to remember?"


class _FixedKeys:
    """A check's keyboard: the first Enter sends the fixed follow-up and Ctrl+C passes."""

    def __init__(self):
        self.sent = False

    def feed(self, data: bytes) -> bytes:
        kept = bytearray()
        for key in data:
            if key == 0x03:
                kept.append(key)
            elif key == ord("\r") and not self.sent:
                kept += CHECK_FOLLOW_UP.encode() + b"\r"
                self.sent = True
        return bytes(kept)


def unavailable(provider: str) -> str | None:
    """Why no conversation on this provider's route can be launched now, or None."""
    client = CLIENTS.get(provider)
    if client is None:
        return "Interactive triage denied: route-unknown; launch one of %s." % ", ".join(CLIENTS)
    return client.unavailable()


def check(grant, *, terminal=(0, 1), timeout=interactive_guest.SESSION_SECONDS) -> str:
    """Hold one approved readiness check at `terminal`; return its reservation.

    Only a grant of interactive_triage.review_check() is launched. It returns only for a session
    that was handed the fixed follow-up, ended by itself, kept its eligibility and was proven shut
    down. Raises the
    runtime's ControlError otherwise. Call it from the program's main thread.
    """
    if not grant.synthetic:
        raise interactive.Refused(
            "Interactive triage denied: not-a-readiness-check; a check is launched only with its "
            "own synthetic approval, never a private one. Nothing was claimed or sent."
        )
    scope = _launchable(grant)
    control, keys = interactive_channel.Control(), _FixedKeys()
    with _supervised(grant, control) as held:
        status = _converse(
            held,
            control,
            scope,
            CHECK_PROMPT,
            terminal=guest_terminal.Ends(*terminal, keys=keys),
            timeout=timeout,
        )
        if status:
            raise interactive.Refused(
                "Interactive triage denied: check-failed; the client exited %d, so the check proves "
                "nothing. Run the check again." % status
            )
        if not keys.sent:
            raise interactive.Refused(
                "Interactive triage denied: follow-up-unsent; the session ended before Enter sent "
                "the fixed follow-up, so it proves nothing. Run the check again."
            )
        if not held.dialled:
            raise interactive.Refused(
                "Interactive triage denied: provider-not-reached; the client never connected, so "
                "the check proves nothing. Check the network and run it again."
            )
    return _settled(held)


def investigate(
    grant, *, task, serve, terminal=(0, 1), timeout=interactive_guest.SESSION_SECONDS
) -> str:
    """Hold one approved private assignment at `terminal`; return its reservation.

    Only a grant of interactive_triage.review() is launched, and only where supervise() admits
    it. `task` is the client's first prompt. `serve(request)` answers each
    request of the guest's two tools while the channel is open; what it raises, such as a voided
    approval, ends the assignment. Raises the runtime's ControlError unless the client ended by
    itself, kept its eligibility and was proven shut down. Call it from the program's main thread.
    """
    if grant.synthetic:
        raise interactive.Refused(
            "Interactive triage denied: not-an-assignment; a readiness check reads nothing. Review "
            "the private assignment to approve it."
        )
    scope = _launchable(grant)
    control = interactive_channel.Control()
    with _supervised(grant, control) as held:

        def answer(request):
            try:
                if not held.handed:
                    raise interactive.Refused(
                        "Interactive triage denied: not-handed-over; the guest asked for the "
                        "issue before its sign-in was accepted, so nothing was read. "
                        + interactive.REVIEW_AGAIN.capitalize()
                        + "."
                    )
                held.require_open()
                answered = serve(request)
                held.require_open()
            except Exception as error:  # whatever it is, nothing more is served on a doubt
                control.stop(str(error))
                return None
            return answered

        control.reads = answer
        status = _converse(
            held,
            control,
            scope,
            task,
            terminal=guest_terminal.Ends(*terminal),
            timeout=timeout,
        )
        if status:
            raise interactive.Refused(
                "Interactive triage denied: client-failed; the client exited %d. Nothing is resent "
                "or relaunched; another attempt needs a new approval." % status
            )
    return _settled(held)


def _launchable(grant) -> dict:
    """The approved scope, refused before anything is claimed or held if it cannot be launched."""
    scope = grant.approved()
    reason = unavailable(scope["provider"])
    if reason:
        raise interactive.Refused(reason)
    return scope


def _supervised(grant, control):
    stop = partial(control.stop, "its supervisor stopped it")
    return interactive.supervise(grant, stop=stop, dial=pilot_guest.dial)


def _converse(held, control, scope, task, *, terminal, timeout) -> int:
    """The client's exit status, once its guest is proven gone."""
    try:
        result = CLIENTS[scope["provider"]]._launch(
            task,
            model=scope["model"],
            effort=scope["effort"],
            control=control,
            channel=held,
            terminal=terminal,
            timeout=timeout,
        )
    except containment.ContainmentError as error:
        raise interactive.Refused(" ".join(filter(None, (held.lost, str(error))))) from error
    return result.status


def _settled(held) -> str:
    if held.lost or held.unsettled:
        raise controls.ControlError(held.lost or held.unsettled)
    return held.reservation_id
