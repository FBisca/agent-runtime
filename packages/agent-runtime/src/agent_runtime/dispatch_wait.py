"""One bounded wait: durable membership/messages, IPC hints, internal reconciliation.

Lost hints recover on a 0.5s recheck interval. Each hc call in an observation
(`hc ls`, plus `hc get` per silent live member) has a 1s budget: a probe that misses its budget hides the failure it was sent to see, and the wait answers with the wrong reason. SQLite retains its finite 5s busy timeout. No host/model polling is needed.
A wait with unfinished work or a live sub-Lead observes before it answers, including at zero timeout:
zero skips waiting for events, not the bounded status probe.
"""

import time

from .agent_runtime import ERROR_NEXT, UNREPORTED_NEXT
from .dispatch_events import Listener, listening
from .dispatch_store import NOT_STARTED_NEXT, STALL_NEXT, undelivered_count

RECONCILE_INTERVAL = 0.5
OBSERVE_TIMEOUT = 1.0


def turn_ended(assignment, observations):
    """Working assignment whose terminal is done/idle after at least one turn finished since dispatch.

    The turn counter counts finished turns, so a just-started CLI is idle at its recorded turn (usually 0)
    and is not ended. Recorded turn defaults to 0; a resume of a mid-turn worker (mode working) must also
    outlast the turn that was already running. No observed turn fails safe to no attention.
    """
    if assignment["state"] != "working" or observations.get(assignment["assignment_id"]) not in (
        "done",
        "idle",
    ):
        return False
    seen = observations.get((assignment["assignment_id"], "turn"))
    recorded = assignment.get("turn") or 0
    return seen is not None and seen > recorded + (assignment.get("mode") == "working")


NEEDS_PERSON_STATES = ("unreported", "error")
FAILURE_STATES = ("exited", "finished", "interrupted", "replaced")


def persist_failures(store, observations):
    """D2: commit observed failures before the read, so the result carries the one persisted message.

    Also records hc turns for the stall clock (D14); no extra hc call is made.
    """
    store.track_progress(observations)
    failures = {k: v for k, v in observations.items() if isinstance(k, str) and v in FAILURE_STATES}
    if failures:
        store.fail_observed(failures)


def reason(batch, observations):  # noqa: PLR0912
    for assignment in batch["assignments"]:
        runtime = observations.get(assignment["assignment_id"])
        if runtime and assignment["state"] != "complete":
            assignment["runtime_state"] = runtime
            if runtime in FAILURE_STATES:
                assignment["state"] = "failed"
            elif runtime == "blocked":
                assignment["state"] = "blocked"
            elif runtime in NEEDS_PERSON_STATES:
                assignment["next"] = UNREPORTED_NEXT if runtime == "unreported" else ERROR_NEXT
    ended = {a["assignment_id"] for a in batch["assignments"] if turn_ended(a, observations)}
    not_started = set()
    for a in batch["assignments"]:
        baseline = a.pop("_resume_turn", None)
        seen = observations.get((a["assignment_id"], "turn"))
        if (
            a["state"] == "working"
            and a.get("runtime_state") in ("idle", "done")
            and baseline is not None
            and seen is not None
            and seen <= baseline
        ):
            not_started.add(a["assignment_id"])
            a["attention"], a["next"] = "not_started", NOT_STARTED_NEXT
        # Idle is reported only after this call saw the runtime state (failure wins), and never over an
        # attention that already carries its own next step (unreported/error/ended turn).
        if (
            a["assignment_id"] not in observations
            or a.get("runtime_state") in NEEDS_PERSON_STATES
            or a["assignment_id"] in ended
            or a["assignment_id"] in not_started
            or a["state"] != "working"
        ):
            a["_stalled"] = False
        elif a.get("_stalled"):
            a["attention"], a["next"] = "stalled", STALL_NEXT
    batch["unfinished"] = [
        a["assignment_id"] for a in batch["assignments"] if a["state"] != "complete"
    ]
    states = {a["state"] for a in batch["assignments"]}
    # D24: the turn ended (done/idle) with no accepted complete/blocked/decision report. A report that
    # committed before this snapshot already made the state complete/blocked/decision, so it wins (`ended` above).
    # Internal metadata consumed by Store.read in the final receipt transaction.
    batch["_attention"] = sum(
        a["state"] in ("blocked", "decision")
        or (
            a["state"] not in ("complete", "failed")
            and (
                a.get("runtime_state") in NEEDS_PERSON_STATES
                or a["assignment_id"] in ended
                or a["assignment_id"] in not_started
                or a.get("_stalled")
            )
        )
        for a in batch["assignments"]
    )
    for a in batch["assignments"]:
        a.pop("turn", None)
        a.pop("mode", None)  # internal dispatch marker, not part of the result
    if "failed" in states:
        return "failed"
    stuck = any(
        a.get("runtime_state") in NEEDS_PERSON_STATES and a["state"] != "complete"
        for a in batch["assignments"]
    )
    if (
        ended
        or not_started
        or stuck
        or any(a.get("_stalled") for a in batch["assignments"])
        or states.intersection(("blocked", "decision"))
    ):
        return "attention"
    # A message already named by a receipt is delivered: it stays readable, but it does not end the wait.
    if batch.get("_undelivered"):
        return "completed" if batch["assignments"] and not batch["unfinished"] else "messages"
    live_lead = any(
        observations.get(("lead", address)) != "exited" for address in batch.get("_leads", ())
    )
    return None if batch["unfinished"] or live_lead else "empty"


def pending(store, team, recipient):
    """Whether `recipient` of `team` has a runtime wait pending: every wait listens under its own name."""
    return listening(store.directory, (team, recipient))


def _read_above(store, box, final, ack, members):
    """A worker's own inbox as a wait result; `unfinished` still names the work below it."""
    page = store.read(box[0], box[1], assignment_ids=[], ready=final, inbox=True, ack=ack)
    page["unfinished"] = [m["assignment_id"] for m in members]
    return page


def _mail(store, box, team, recipient, members, ack, deadline):  # noqa: PLR0913
    """The inbox above when it ends the wait (undelivered mail, or the deadline of a worker that leads
    nobody), else None. `more` says the team below has reports too: one receipt names one box."""

    def final(page):
        if page["_undelivered"]:
            return "messages"
        return "timeout" if team is None and time.monotonic() >= deadline else None

    page = _read_above(store, box, final, ack, members)
    if page["reason"] is None:
        return None
    if team:
        with store.transaction() as db:
            page["more"] = page["more"] or bool(undelivered_count(db, team, recipient))
    return page


def _with_replay(store, box, batch, members, ack):
    """A result with nothing from below carries what the inbox above still holds unacknowledged."""
    if not batch["messages"]:
        page = _read_above(
            store, box, lambda p: batch["reason"] if p["messages"] else None, ack, members
        )
        if page["reason"] is not None:
            batch.update({key: page[key] for key in ("messages", "receipt", "more")})
    return batch


def wait(store, team, recipient, timeout, receipt, ctx, observe, above=None):  # noqa: PLR0912, PLR0913
    """Return every undelivered event at once, else stay pending until one lands or the deadline.

    `team`/`recipient` is the Lead's own box and its team's work; `team` is None for a worker that leads
    nobody. `above` is a worker's own inbox, (team, worker id): what its Lead and teammates send it.
    A worker is never `empty`: a message from above can always arrive.
    """
    deadline = time.monotonic() + timeout
    ack = getattr(ctx, "ack", None)
    members = store.snapshot(team, recipient, receipt, ack=ack) if team else []
    assignment_ids = [m["assignment_id"] for m in members]
    observations, reconcile_at = {}, 0
    observed, needs_observation = False, False

    def ready(batch):
        nonlocal needs_observation
        members[:] = batch.pop("_members")
        candidate = reason(batch, observations)
        watched = bool(batch["unfinished"]) or bool(batch.pop("_leads"))
        needs_observation = watched and (
            not observed or (candidate == "messages" and time.monotonic() >= reconcile_at)
        )
        if needs_observation:
            return None  # Reconcile overdue resumes and runtime state, including at zero timeout.
        if candidate == "empty" and above:
            candidate = None
        return candidate or ("timeout" if time.monotonic() >= deadline else None)

    # Register before re-reading: a publication during registration cannot be lost.
    with Listener(store.directory, owner=(team, recipient) if team else above) as listener:
        ctx.wake = listener.wake
        try:
            while True:
                if ctx.cancelled.is_set():
                    raise InterruptedError("cancelled")
                if above:
                    page = _mail(store, above, team, recipient, members, ack, deadline)
                    if page:
                        return page
                if team:
                    batch = store.read(team, recipient, assignment_ids=assignment_ids, ready=ready)
                    if batch["reason"] is not None:
                        if above:
                            return _with_replay(store, above, batch, members, ack)
                        return batch
                now = time.monotonic()
                remaining = deadline - now
                if team and (needs_observation or (remaining > 0 and now >= reconcile_at)):
                    budget = min(OBSERVE_TIMEOUT, remaining) if remaining > 0 else OBSERVE_TIMEOUT
                    observations = observe(members, budget)
                    persist_failures(store, observations)
                    observed = True
                    reconcile_at = time.monotonic() + RECONCILE_INTERVAL
                    continue  # Recheck commits that raced the hc observation.
                if remaining > 0:
                    pause = reconcile_at - now if team else RECONCILE_INTERVAL
                    listener.wait(min(remaining, pause))
        finally:
            ctx.wake = None
