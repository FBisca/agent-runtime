"""One bounded wait: durable membership/messages, IPC hints, internal reconciliation.

Lost hints recover on a 0.5s recheck interval. Each hc call in an observation
(`hc ls`, plus `hc get` per silent live member) has a 1s budget: a probe that misses its budget hides the failure it was sent to see, and the wait answers with the wrong reason. SQLite retains its finite 5s busy timeout. No host/model polling is needed.
A wait with unfinished work or a live sub-Lead observes before it answers, including at zero timeout:
zero skips waiting for events, not the bounded status probe.
"""

import time

from .agent_runtime import ERROR_NEXT, SUB_LEAD_NEXT, UNREPORTED_NEXT
from .dispatch_events import Listener, listening
from .dispatch_store import NOT_STARTED_NEXT, STALL_NEXT, undelivered_count

RECONCILE_INTERVAL = 0.5
OBSERVE_TIMEOUT = 1.0


def turn_ended(assignment, observations):
    """Working assignment whose terminal is done/idle after at least one turn finished since dispatch.

    hc raises `turn` each time the status leaves `working`, so a just-started CLI is idle at its recorded
    turn (usually 0) and is not ended. Recorded turn defaults to 0; a resume of a mid-turn worker (mode working) must also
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


def episode(assignment, reported, observations, ended, not_started):
    """The level-triggered state each source holds: the worker's report (`reported`, the stored state)
    and the observed runtime. "" is none; None is a runtime this read did not see. A higher `turn` makes
    the same runtime state a new episode: hc raises it each time the status leaves `working`, so a second
    prompt counts even when no wait saw the worker work between the two.
    """
    key = assignment["assignment_id"]
    seen, turn = observations.get(key), observations.get((key, "turn"))
    if assignment["state"] in ("complete", "failed"):
        runtime = ""
    elif seen in (None, "unknown"):
        runtime = None
    elif seen in ("blocked", "error"):
        runtime = "%s:%s" % (seen, turn)
    elif seen == "unreported":
        runtime = seen
    elif key in ended:
        runtime = "ended:%s" % turn
    else:
        runtime = "not_started" if key in not_started else ""
    return {"report": reported if reported in ("blocked", "decision") else "", "runtime": runtime}


def lead_events(batch, observations):
    """Add `leads`, the sub-Lead states no earlier result returned, and say whether any sub-Lead still
    runs. A sub-Lead is nobody's assignment: its states are events, never unfinished work.

    A taken edge has exited whatever hc shows now. Any other edge this read has no observation of (hc
    did not answer, or it started since) counts as running.
    """
    events, running = [], False
    for lead in batch.get("_leads", ()):
        state, turn = observations.get(("lead", lead["edge"]), (None, None))
        if lead["taken"]:
            state = "exited"
        running = running or state != "exited"
        if state in ("blocked", "error"):
            held = "%s:%s" % (state, turn)
        else:
            held = state if state in (None, "exited") else ""
        lead["_episode"] = {"runtime": held}
        if held and held != lead["_marked"].get("runtime"):
            step = SUB_LEAD_NEXT["taken" if lead["taken"] else state]
            events.append({"name": lead["name"], "role": "lead", "state": state, "next": step})
    if events:
        batch["leads"] = events
    return running


def reason(batch, observations):  # noqa: PLR0912
    reported = {a["assignment_id"]: a["state"] for a in batch["assignments"]}
    for assignment in batch["assignments"]:
        runtime = observations.get(assignment["assignment_id"])
        if runtime and assignment["state"] != "complete":
            assignment["runtime_state"] = runtime
            if runtime in FAILURE_STATES:
                assignment["state"] = "failed"
            elif runtime == "blocked":
                assignment["state"] = "blocked"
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
    # What no earlier result returned: only that ends a wait or carries a next step.
    fresh = set()
    for a in batch["assignments"]:
        key = a["assignment_id"]
        a["_episode"] = episode(a, reported[key], observations, ended, not_started)
        marked = a.get("_marked", {})
        if all(not state or state == marked.get(src) for src, state in a["_episode"].items()):
            continue
        fresh.add(key)
        runtime = a.get("runtime_state")
        if key in not_started:
            a["attention"], a["next"] = "not_started", NOT_STARTED_NEXT
        elif runtime in NEEDS_PERSON_STATES:
            a["next"] = UNREPORTED_NEXT if runtime == "unreported" else ERROR_NEXT
    running_lead = lead_events(batch, observations)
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
    if fresh or "leads" in batch or any(a.get("_stalled") for a in batch["assignments"]):
        return "attention"
    # A message already named by a receipt is delivered: it stays readable, but it does not end the wait.
    if batch.get("_undelivered"):
        return "completed" if batch["assignments"] and not batch["unfinished"] else "messages"
    return None if batch["unfinished"] or running_lead else "empty"


def pending(store, team, recipient):
    """Whether `recipient` of `team` has a runtime wait pending: every wait listens under its own name."""
    return listening(store.directory, (team, recipient))


def _read_above(store, box, final, ack):
    """A worker's own inbox as a wait result."""
    return store.read(box[0], box[1], assignment_ids=[], ready=final, inbox=True, ack=ack)


def _mail(store, box, team, recipient, ack, deadline):  # noqa: PLR0913
    """The inbox above when it ends the wait (undelivered mail, or the deadline of a worker that leads
    nobody), else None. `unfinished` still names the work below, and `more` says the team below has
    reports too: one receipt names one box."""

    def final(page):
        if page["_undelivered"]:
            return "messages"
        return "timeout" if team is None and time.monotonic() >= deadline else None

    page = _read_above(store, box, final, ack)
    if page["reason"] is None:
        return None
    if team:
        page["unfinished"] = store.unfinished_ids(team)
        with store.transaction() as db:
            page["more"] = page["more"] or bool(undelivered_count(db, team, recipient))
    return page


def _with_replay(store, box, batch, ack):
    """A result with nothing from below carries what the inbox above still holds unacknowledged."""
    if not batch["messages"]:
        page = _read_above(store, box, lambda p: batch["reason"] if p["messages"] else None, ack)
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
        leads = batch.pop("_leads")  # popped whatever else holds: it is not part of the result
        needs_observation = bool(batch["unfinished"] or leads) and (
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
                    page = _mail(store, above, team, recipient, ack, deadline)
                    if page:
                        return page
                if team:
                    batch = store.read(team, recipient, assignment_ids=assignment_ids, ready=ready)
                    if batch["reason"] is not None:
                        if above:
                            return _with_replay(store, above, batch, ack)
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
