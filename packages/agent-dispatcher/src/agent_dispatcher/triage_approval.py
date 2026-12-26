"""What the operator reads before one triage starts: in a few words, what they say yes to."""

from . import controls, triage_consent

# A limit's first words name it; the kinds are the runtime's own.
SPENDING = {
    "daily-baseline-missing": "{agent}'s use of today is unknown",
    "daily-discontinuity": "{agent}'s use of today is unknown",
    "daily-limit-reached": "{agent}'s limit for today is reached",
    "weekly-reserve-reached": "{agent} is at the week's reserve",
    "short-reserve-reached": "{agent} is at the reserve of its short window",
    "route-disabled": "{agent} has no quota rules",
    "sample-stale": "{agent}'s last quota reading is old",
    "no-sample": "{agent}'s quota was never read",
    "latest-read-failed": "{agent}'s last quota reading failed",
    "allowance-exhausted": "{agent}'s allowance is used up for now",
}
PAUSES = {"operator-paused": "Dispatcher is paused", "operator-draining": "Dispatcher is draining"}
UNBOUND = "Nothing caps what it spends, also outside your plan."


def limits(start: dict, agent: str, left: float | None, others: list[str]) -> list[tuple[str, str]]:
    """Every limit that approving `start` sets aside, as (what it is, what that means).

    `left` is the share of the week's quota that is left, where it is known, and `others` names the
    triages that run. A reason this build has no words for is shown as it is: none is left out.
    """
    found = []
    for kind, reason in (start.get("limits") or {}).items():
        if kind == "spending":
            # Two readings can say the same of a day; it is told once.
            names = list(dict.fromkeys(_spending(said, agent) for said in reason.split(", ")))
            known = "" if left is None else f"{left:.0f}% of the week is left. "
            found += [(name, "") for name in names[:-1]] + [(names[-1], known + UNBOUND)]
        elif kind == "pause":
            name = PAUSES.get(reason, triage_consent.inert(reason))
            found.append((name, "Stop, or pausing again, ends it."))
        elif reason == "logical-attempt-held":
            found.append(("This issue already has a triage", "If it still runs, both do."))
        elif kind == "capacity":
            held = "One that ended may still hold its place."
            found.append(("Another triage holds the place", ", ".join(others) or held))
        else:
            found.append((triage_consent.inert(f"{kind}: {reason}"), ""))
    return found


def _spending(said: str, agent: str) -> str:
    words = SPENDING.get(said.partition(" ")[0])
    return words.format(agent=agent) if words else triage_consent.inert(said)


def read(request: str) -> dict:
    """What this request asks; reading it answers nothing."""
    return controls.ssh_boundary().question(request)


def answer(request: str, start: dict, yes: bool) -> str:
    """Send the operator's word on the very run and limits they read."""
    if not controls.ssh_boundary().answer(request, start, yes):
        raise ValueError("it asks something else by now, so nothing was answered; open it again")
    return "approved; it starts by itself" if yes else "not started; nothing was sent"
