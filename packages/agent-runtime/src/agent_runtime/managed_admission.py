"""Atomic managed reservations in the local operator pool."""

import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import dispatch_store
from . import managed_controls as controls
from .managed_controls import ControlError
from .managed_identity import issue_identity
from .managed_samples import (
    billed_organization_at,
    decode_state,
    organizations_since,
    provider_status_at,
)

# The kinds of limit an operator can set aside for one interactive assignment, see held_by.
SPENDING, PAUSE, CAPACITY = "spending", "pause", "capacity"
HELD_ATTEMPT = "logical-attempt-held; reconcile the original reservation, never launch a duplicate."


class AdmissionError(ControlError):
    """The current managed request cannot obtain permission to spend."""


def require_identity(*values):
    if any(
        not isinstance(value, str) or not value.strip() or len(value) > 2048 for value in values
    ):
        raise AdmissionError(
            "Managed work identity is incomplete; supply a stable step, logical assignment and attempt before retrying."
        )


def operator_intent(db):
    intent = db.execute("SELECT intent FROM pool WHERE singleton=1").fetchone()
    return intent[0] if intent else "stopped"


def eligible_provider(db, route):
    """The route's current evidence, or a refusal; another route never stands in for it."""
    provider = provider_status_at(db, controls.time.time()).get(route, {})
    quota = provider.get("quota", {})
    if not quota.get("available"):
        raise AdmissionError(
            "Managed launch denied: %s; %s"
            % (
                quota.get("reason", "route-disabled"),
                quota.get(
                    "remedy",
                    "Configure a supported subscription and refresh its quota before retrying.",
                ),
            )
        )
    return provider


def subscription_of(db, route):
    """The account a route currently spends, as a reservation records it."""
    mapping = db.execute("SELECT config FROM sampling WHERE route=?", (route,)).fetchone()
    config = decode_state(mapping[0]) if mapping else {}
    return {key: config.get(key) for key in ("provider", "account")}


def held_by(db, route, issue):
    """The limits that hold a new interactive assignment now: what each kind reads as, or {}.

    These are the operator's own rules for automatic work, so the operator can set each kind aside
    for one assignment, named in the review they answer. `passed` below holds the kinds they did.
    Whose account is spent, and by whom it is billed, is not among them: that is refused here.
    """
    provider = _spendable(db, route)
    quota = provider.get("quota", {})
    spending = [] if quota.get("available") else [quota.get("reason", "route-disabled")]
    if provider.get("last_read_reason") not in ("ok", None):
        spending.append("latest-read-failed (%s)" % provider["last_read_reason"])
    if _exhausted(provider):
        spending.append("allowance-exhausted")
    mode = operator_intent(db)
    slots = _slots_held(db, issue_identity(issue), "triage", "proposal:new", "")
    found = {
        SPENDING: ", ".join(dict.fromkeys(spending)),
        PAUSE: "" if mode == "running" else "operator-" + mode,
        CAPACITY: slots.partition(";")[0],
    }
    return {kind: reason for kind, reason in found.items() if reason}


def require_evidence(db, route, recipient, *, since=None, running=False, passed=()):
    """The route's evidence while it is fresh, eligible and the approved recipient's, or a refusal.

    One interactive assignment is held to this before its launch and for as long as it runs.
    `since` is when the reading it launched on was taken: every identity read from then on has to
    agree. Where the operator passed the spending limits, only the identity is left to hold.
    """
    provider = _spendable(db, route) if SPENDING in passed else eligible_provider(db, route)
    # A failed latest read can hide a changed account, however fresh the earlier reading is.
    if SPENDING not in passed and not read_stands(provider, running):
        raise _unread(provider)
    approved = {key: recipient.get(key) for key in ("provider", "account")}
    if subscription_of(db, route) != approved:
        raise AdmissionError(
            "Managed launch denied: subscription-mismatched; %s no longer spends the approved "
            "account. Restore its mapping or review the assignment again." % route
        )
    if SPENDING in passed:
        return provider
    if _exhausted(provider):
        raise AdmissionError(
            "Managed launch denied: allowance-exhausted; wait for the window to reset, then refresh "
            "the route's quota."
        )
    if (
        billed_organization_at(db, route) != recipient.get("organization")
        or organizations_since(db, route, since or provider["observation"]["observed_at"]) is None
    ):
        raise AdmissionError(
            "Managed launch denied: organization-mismatched; the quota readings no longer name the "
            "approved billing organization. Review the assignment again."
        )
    return provider


def _spendable(db, route):
    """The route's evidence, however little there is, unless it read another account."""
    provider = provider_status_at(db, controls.time.time()).get(route, {})
    if provider.get("last_read_reason") == "identity-mismatch":
        raise _unread(provider)
    return provider


def _unread(provider):
    return AdmissionError(
        "Managed launch denied: latest-read-failed (%s); refresh the route's quota and review "
        "the assignment again once it succeeds." % provider["last_read_reason"]
    )


def read_stands(provider, running):
    """Only transport failures after handoff can use an otherwise eligible, unexpired sample."""
    reason = provider.get("last_read_reason")
    return reason == "ok" or (running and reason in ("collector-failed", "collector-timeout"))


def _exhausted(provider):
    """Whether a window is spent: with no reserve, more is billed outside the subscription."""
    observation = provider.get("observation") or {}
    windows = [observation.get(name, {}) for name in ("short", "weekly")]
    return any(window.get("used_percent", 0) >= 100 for window in windows)


def require_launch(db, route, recipient, passed=()):
    """What a new interactive assignment needs now; returns the evidence it would launch on."""
    if PAUSE not in passed:
        require_running(db)
    return require_evidence(db, route, recipient, passed=passed)


def require_running(db):
    """Refuse a new interactive assignment unless the operator has the pool running."""
    mode = operator_intent(db)
    if mode != "running":  # a new attempt is never a continuation, so draining refuses it too
        raise AdmissionError(
            "Managed launch denied: operator-%s; inspect local operator status before retrying."
            % mode
        )


def evidence_until(db, route, provider):
    """When this eligible evidence stops standing on its own, without any further reading."""
    observation = provider["observation"]
    ends = [observation["observed_at"] + provider["max_age_seconds"]]
    ends += [observation[name]["resets_at"] for name in ("short", "weekly") if name in observation]
    query = "SELECT config FROM quota WHERE route=?"
    policy = decode_state(db.execute(query, (route,)).fetchone()[0])
    if "daily_limit_percent" in policy:  # the next local day has no proven usage yet
        zone = ZoneInfo(policy["timezone"])
        tomorrow = datetime.fromtimestamp(controls.time.time(), zone).date() + timedelta(days=1)
        ends.append(datetime.combine(tomorrow, datetime.min.time(), zone).timestamp())
    return min(ends)


def holds(db, reservation_id):
    """Whether this exact reservation still occupies the pool."""
    query = "SELECT 1 FROM reservations WHERE id=? AND state='reserved'"
    return db.execute(query, (reservation_id,)).fetchone() is not None


def admit_assignment(*, issue, assignment_id, route, recipient, fingerprint, passing=None):
    """Reserve shared capacity for one approved interactive assignment, or refuse.

    It takes the triage step's slot, so that no two triage attempts of an issue run at once,
    whichever provider or interface asked. The caller's last check before the launch is its own.
    `passing(db)` gives the kinds of held_by() the operator set aside for this assignment.
    """
    issue = issue_identity(issue)
    require_identity(assignment_id, fingerprint)
    permit = {"assignment_id": assignment_id, "worker_id": uuid.uuid4().hex}
    with controls.control_database(write=True) as db:
        passed = passing(db) if passing else ()
        require_launch(db, route, recipient, passed)
        # One launch per assignment, across processes and restarts: only proof that nothing
        # started lets the same one be asked for again.
        query = "SELECT 1 FROM reservations WHERE assignment_id=? AND state<>'never-started'"
        if db.execute(query, (assignment_id,)).fetchone():
            raise AdmissionError(
                "Managed launch denied: assignment-already-started; it may have transmitted, so it "
                "is never resent or relaunched. Review a new assignment once no reservation is held."
            )
        reservation = claim_slots(
            db,
            issue=issue,
            step="triage",
            attempt="proposal:" + uuid.uuid4().hex,
            owner="interactive",
            route=route,
            fingerprint=fingerprint,
            subscription=json.dumps(subscription_of(db, route), sort_keys=True),
            beyond=CAPACITY in passed,
            **permit,
        )
    return {"reservation_id": reservation, **permit}


def _slots_held(db, issue, step, attempt, worker_id):
    """Which shared slot is taken and what to do about it, or ""."""
    active = db.execute(
        "SELECT host,repository,number FROM reservations WHERE state='reserved' LIMIT 1"
    ).fetchone()
    if active and tuple(issue.values()) != tuple(active):
        return "issue-slot-held; wait for authoritative completion of the active issue."
    # The final component is the attempt generation, not a second authority to
    # run the same assignment. Keep full identities for replay and history.
    logical = attempt.rpartition(":")[0] or attempt
    concurrent = db.execute(
        "SELECT attempt FROM reservations WHERE host=? AND repository=? AND number=? "
        "AND step=? AND state='reserved'",
        (*issue.values(), step),
    ).fetchall()
    if any((row[0].rpartition(":")[0] or row[0]) == logical for row in concurrent):
        return HELD_ATTEMPT
    workers = db.execute(
        "SELECT COUNT(DISTINCT worker_id) FROM reservations WHERE state='reserved' AND worker_id<>?",
        (worker_id,),
    ).fetchone()[0]
    if workers >= 2:
        return "worker-slots-held; wait for authoritative worker completion."
    return ""


def claim_slots(  # noqa: PLR0913
    db,
    *,
    issue,
    step,
    attempt,
    owner,
    route,
    fingerprint,
    assignment_id,
    worker_id,
    subscription,
    beyond=False,
):
    """Take the shared issue and worker slots inside the caller's write transaction.

    This grants no permission to spend: the caller has already decided that. `beyond` takes them
    however many are held, which only the operator's own answer allows.
    """
    replayed = db.execute(
        "SELECT 1 FROM reservations WHERE host=? AND repository=? AND number=? AND step=? AND attempt=?",
        (*issue.values(), step, attempt),
    ).fetchone()
    held = "" if beyond else _slots_held(db, issue, step, attempt, worker_id)
    if held or replayed:
        raise AdmissionError("Managed launch denied: " + (held or HELD_ATTEMPT))
    reservation = uuid.uuid4().hex
    db.execute(
        "INSERT INTO reservations VALUES (?,?,?,?,?,?,?,?,?,?,?,'reserved',?,?)",
        (
            reservation,
            *issue.values(),
            step,
            attempt,
            owner,
            route,
            fingerprint,
            assignment_id,
            worker_id,
            controls.time.time(),
            subscription,
        ),
    )
    return reservation


def reserve(  # noqa: PLR0913
    *, issue, step, attempt, owner, route, fingerprint, assignment_id, worker_id, continuation=None
):
    """Reserve capacity for verified work against its final resolved subscription."""
    issue = issue_identity(issue)
    require_identity(step, attempt, owner, fingerprint, assignment_id, worker_id)
    with controls.control_database(write=True) as db:
        if not controls.dispatch_available():
            raise AdmissionError("Managed launch denied: pool-disabled; use read-only preview.")
        mode = operator_intent(db)
        active = db.execute(
            "SELECT host,repository,number FROM reservations WHERE state='reserved' LIMIT 1"
        ).fetchone()
        # Drain continues only an issue with live work: once quiet, it has finished or parked.
        draining_active = mode == "draining" and active and tuple(issue.values()) == tuple(active)
        if mode != "running" and not draining_active:
            raise AdmissionError(
                "Managed launch denied: operator-%s; inspect local operator status before retrying."
                % mode
            )
        eligible_provider(db, route)
        subscription = json.dumps(subscription_of(db, route), sort_keys=True)
        if continuation is not None:
            previous = db.execute(
                "SELECT owner,route,subscription FROM reservations WHERE worker_id=? AND assignment_id=? AND state='reserved'",
                (worker_id, continuation),
            ).fetchall()
            if len(previous) != 1 or previous[0][0] != owner:
                raise AdmissionError(
                    "Managed worker server incarnation is changed or unverified; %s."
                    % (
                        "assignment %s stays held and this caller cannot confirm it stopped: ask "
                        "the operator to inspect it" % continuation
                        if previous
                        else "no held reservation proves assignment %s, so ask the operator to "
                        "inspect it" % continuation
                    )
                )
            if previous[0][1:] != (route, subscription):
                raise AdmissionError(
                    "Managed subscription is changed or unverified; stop and reconcile the original worker before launching on the current account."
                )
        elif held := db.execute(
            "SELECT assignment_id FROM reservations WHERE worker_id=? AND state='reserved' LIMIT 1",
            (worker_id,),
        ).fetchone():
            raise AdmissionError(
                "Managed worker-incarnation-held: assignment %s still holds this worker. Do not start "
                "replacement work; resume or stop it only as its original owner with its verified "
                "terminal, otherwise ask the operator to inspect it." % held[0]
            )
        reservation = claim_slots(
            db,
            issue=issue,
            step=step,
            attempt=attempt,
            owner=owner,
            route=route,
            fingerprint=fingerprint,
            assignment_id=assignment_id,
            worker_id=worker_id,
            subscription=subscription,
        )
    return {"reservation_id": reservation, "assignment_id": assignment_id}


def start_once(permit, *, owner, check):
    """The last boundary before a launch: claim the exact reservation for one start, or cancel it.

    `check(db, fingerprint, subscription)` refuses by raising. The reservation has launched
    nothing yet, so a refusal settles it as never started.
    """
    refusal = None
    with controls.control_database(write=True) as db:
        row = db.execute(
            "SELECT fingerprint,subscription FROM reservations WHERE id=? AND assignment_id=? "
            "AND worker_id=? AND owner=? AND state='reserved'",
            (permit["reservation_id"], permit["assignment_id"], permit["worker_id"], owner),
        ).fetchone()
        if row is None:
            raise AdmissionError(
                "Managed launch denied: not an unstarted attempt; it already launched or settled. "
                "Admit a new attempt once no reservation is held."
            )
        try:
            check(db, *row)
        except ControlError as error:
            # Raising in here would roll the cancellation back.
            refusal = error
            db.execute(
                "UPDATE reservations SET state='never-started' WHERE id=?",
                (permit["reservation_id"],),
            )
        else:
            # The changed owner records that a launch may exist, so no restart repeats it.
            db.execute(
                "UPDATE reservations SET owner=? WHERE id=?",
                (owner + ":launched", permit["reservation_id"]),
            )
    if refusal:
        raise refusal


def settle_proven(reservation_id, *, step, owner, proof):
    """Settle exactly this generation on what `proof(db, launched)` finds, atomically with it.

    `proof` returns the release evidence, or refuses by raising, which leaves the row held. Returns
    the settled state and whether this call released it.
    """
    unknown = (
        "Managed reconciliation refused: no %s attempt has this reservation id; copy it from "
        "agent-dispatcher status. Nothing was released." % step
    )
    with controls.control_database() as db:
        # Opening for write creates the pool, which a request that names nothing must not.
        if db is None:
            raise AdmissionError(unknown)
    with controls.control_database(write=True) as db:
        row = db.execute(
            "SELECT owner,state FROM reservations WHERE id=? AND step=? AND owner IN (?,?)",
            (reservation_id, step, owner, owner + ":launched"),
        ).fetchone()
        if row is None:
            raise AdmissionError(unknown)
        if row[1] != "reserved":
            return row[1], False
        evidence = proof(db, row[0] != owner)
        db.execute("UPDATE reservations SET state=? WHERE id=?", (evidence, reservation_id))
    return evidence, True


def release(assignment_id, worker_id, *, evidence, require_authority=False):
    """Settle exactly one generation on positive evidence, retaining its replay identity.

    With required authority, False proves the exact row was already settled; a missing
    row is unknown authority, not successful reconciliation.
    """
    if evidence not in ("never-started", "stopped"):
        raise AdmissionError(
            "Managed release needs confirmed no-effect or terminal-stop evidence; reconcile uncertain work before retrying."
        )
    with controls.control_database() as db:
        if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 5:
            if require_authority:
                raise ControlError(
                    "Managed reservation authority is unavailable; restore local controls before retrying settlement."
                )
            return False
        found = db.execute(
            "SELECT 1 FROM reservations WHERE assignment_id=? AND worker_id=? AND state='reserved'",
            (assignment_id, worker_id),
        ).fetchone()
    if not found and not require_authority:
        return False
    with controls.control_database(write=True) as db:
        changed = db.execute(
            "UPDATE reservations SET state=? WHERE assignment_id=? AND worker_id=? AND state='reserved'",
            (evidence, assignment_id, worker_id),
        ).rowcount
        if not changed and require_authority:
            prior = db.execute(
                "SELECT state FROM reservations WHERE assignment_id=? AND worker_id=?",
                (assignment_id, worker_id),
            ).fetchone()
            if prior is None or prior[0] not in ("never-started", "stopped"):
                raise ControlError(
                    "Managed reservation authority is absent or unverified for this exact assignment; "
                    "restore the original control store and retry settlement."
                )
        return bool(changed)


def worker_route(worker_id, *, assignment_id=None):
    """Resume only a subscription whose runtime reservation proves the original launch."""
    with controls.control_database() as db:
        routes = (
            []
            if db is None
            else db.execute(
                "SELECT route FROM reservations WHERE worker_id=? AND (? IS NULL OR assignment_id=?) "
                "ORDER BY rowid DESC LIMIT 1",
                (worker_id, assignment_id, assignment_id),
            ).fetchall()
        )
    if len(routes) != 1:
        raise AdmissionError(
            "Managed worker route is unverified; reconcile its original launch before sending another assignment."
        )
    return routes[0][0]


def resolved_route(cli, profile, model):
    """Only supported, explicitly resolved subscription routes may spend."""
    if profile.get("env"):
        raise AdmissionError(
            "Managed route is unverified; use a subscription profile without provider environment overrides."
        )
    if cli == "claude":
        return "claude-code"
    if cli == "pi" and isinstance(model, str) and model.startswith("openai-codex/"):
        return "pi-openai"
    raise AdmissionError(
        "Managed route is disabled; select Claude Code or an explicit Pi openai-codex/model subscription."
    )


def held_assignments():
    """The assignments whose reservations still occupy the pool."""
    return {row[4] for row in _held_rows()}


def _held_rows():
    with controls.control_database() as db:
        if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 5:
            return []
        return db.execute(
            "SELECT id,host,repository,number,assignment_id,route,worker_id,step,created_at "
            "FROM reservations WHERE state='reserved' ORDER BY created_at,id"
        ).fetchall()


def _terminals(assignments):
    """Each assignment's recorded terminal, and what to add to every entry when none can be read.

    The pool stays readable without them: an operator needs the holds most when something broke.
    """
    if not assignments:
        return {}, {}
    try:
        return dispatch_store.recorded_addresses(os.environ, assignments), {}
    except (OSError, sqlite3.Error):
        return {}, {
            "address_error": "Terminal addresses are unreadable; check the private dispatch store "
            "%s and retry." % dispatch_store.store_path(os.environ)
        }


def status():
    """Read reservations without creating the pool or inferring that uncertain work stopped."""
    rows = _held_rows()
    addresses, unread = _terminals([row[4] for row in rows])
    return {
        "active_issue": dict(zip(("host", "repository", "number"), rows[0][1:4])) if rows else None,
        "slots_held": len({row[6] for row in rows}),
        "unresolved_operations": [
            {
                "reservation_id": row[0],
                "assignment_id": row[4],
                "repository": row[2],
                "number": row[3],
                "step": row[7],
                "route": row[5],
                "started_at": row[8],
                "address": addresses.get(row[4]),
                **unread,
            }
            for row in rows
        ],
    }
