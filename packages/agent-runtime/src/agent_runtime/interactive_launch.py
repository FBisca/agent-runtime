"""Run an approved interactive readiness check in its guest, over its supervised channel.

The launcher, not its caller, decides what the guest is given: its connections, its record and the
identity check at the handoff are the channel's own, and a check's prompt and follow-up are fixed
here. No caller's text reaches the client, and of what is typed only Enter and Ctrl+C do, so
nothing of an issue can stand in for the synthetic inputs.

Only Pi's readiness check is launched. No private assignment has a launcher: nothing yet carries
its evidence into a guest or its proposal back.
"""

from functools import partial

from . import guest_terminal, interactive_guest, interactive_pi, pilot_guest
from . import interactive_triage as interactive
from . import managed_controls as controls
from . import triage_containment as containment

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
    """Why no readiness check of this provider's route can be launched now, or None."""
    if provider == interactive_pi.ROUTE:
        return interactive_pi.unavailable()
    if provider != "claude-code":
        return "Interactive triage denied: route-unknown; only the Pi route can be checked."
    return interactive_guest.unavailable() or (
        "Interactive Claude unavailable: no-launcher; this build launches only the Pi route."
    )


def check(grant, *, terminal=(0, 1), timeout=interactive_guest.SESSION_SECONDS) -> str:
    """Hold one approved readiness check of Pi's route at `terminal`; return its reservation.

    Only a grant of interactive_triage.review_check() is launched. The reservation it returns is
    what verify_check() takes, and it is returned only for a session that was handed the fixed
    follow-up, ended by itself, kept its eligibility and was proven shut down. Raises the
    runtime's ControlError otherwise. Call it from the program's main thread.
    """
    scope = grant.approved()
    if not grant.synthetic:
        raise interactive.Refused(
            "Interactive triage denied: not-a-readiness-check; only a readiness check is launched, "
            "with its own fixed prompt, and no private assignment has a launcher. Nothing was "
            "claimed or sent."
        )
    reason = unavailable(scope["provider"])
    if reason:  # before anything is claimed or held
        raise interactive.Refused(reason)
    control, keys = interactive_pi.Control(), _FixedKeys()
    stop = partial(control.stop, "its supervisor stopped it")
    with interactive.supervise(grant, stop=stop, dial=pilot_guest.dial) as held:
        try:
            result = interactive_pi._launch(
                CHECK_PROMPT,
                model=scope["model"],
                effort=scope["effort"],
                control=control,
                channel=held,
                terminal=guest_terminal.Ends(*terminal, keys),
                timeout=timeout,
            )
        except containment.ContainmentError as error:
            raise interactive.Refused(" ".join(filter(None, (held.lost, str(error))))) from error
        if result.status:
            raise interactive.Refused(
                "Interactive triage denied: check-failed; the client exited %d, so the check proves "
                "nothing. Run the check again." % result.status
            )
        if not keys.sent:
            raise interactive.Refused(
                "Interactive triage denied: follow-up-unsent; the session ended before Enter sent "
                "the fixed follow-up, so it proves nothing. Run the check again."
            )
    if held.lost or held.unsettled:
        raise controls.ControlError(held.lost or held.unsettled)
    return held.reservation_id
