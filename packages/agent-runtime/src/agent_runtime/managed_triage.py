"""One operator-authorized triage attempt inside the shared managed pool.

No installed build has a triage route: the one thing an installed command does here is release an
attempt's reservation on proof.

A contained attempt for any issue but the readiness check's synthetic one is the private pilot. A
pool allows one, and only after the operator verified a readiness check of the same installed code,
guest command, account and billing organization.
"""

import hashlib
import importlib.util
import json
import os
import select
import signal
import subprocess
import tempfile
import time
import uuid
from contextlib import ExitStack, suppress
from functools import partial
from pathlib import Path

from . import managed_admission as admission
from . import managed_controls as controls
from . import triage_containment as containment
from .managed_identity import issue_identity
from .managed_samples import billed_organization_at, organization_identity, subscription_login

API_VERSION = 1
# Declares that a worker inherits no variable, directory or stream of its caller; the dispatcher
# refuses a runtime without it.
WORKER_VERSION = 1
# The one subscription a triage attempt may spend; no other route stands in for it.
ROUTE = "claude-code"
# How long the descendants of an exited child get to disappear before one counts as surviving.
QUIESCENCE_SECONDS = 1.0
# The one issue a readiness check names: its input is a fixed example, not anything of GitHub.
READINESS_ISSUE = ("github.com", "synthetic-example/readiness-check", 1)
# The code a readiness check vouches for; any change to it is another build.
PACKAGES = ("agent_runtime", "agent_dispatcher")


def admit(  # noqa: PLR0913
    *,
    issue,
    evidence,
    account,
    cli="claude",
    profile=None,
    model=None,
    organization=None,
    version=API_VERSION,
):
    """Reserve shared capacity for this exact issue, evidence and account, or refuse.

    `organization` is the billing organization the operator approved, when one was shown.
    The caller settles the returned reservation with managed_admission.release.
    """
    if type(version) is not int or version != API_VERSION:
        raise admission.AdmissionError(
            "Managed triage API is incompatible; upgrade agent-runtime and agent-dispatcher."
        )
    _require_authority()
    if admission.resolved_route(cli, profile or {}, model) != ROUTE:
        raise admission.AdmissionError(
            "Managed triage denied: route-unverified; select the Claude Code subscription."
        )
    issue = issue_identity(issue)
    admission.require_identity(evidence, account)
    permit = {"assignment_id": "triage-" + uuid.uuid4().hex, "worker_id": uuid.uuid4().hex}
    with controls.control_database(write=True) as db:
        subscription = _eligible_subscription(db, account)
        # Recorded for the handoff of a contained attempt, which needs one.
        subscription["organization"] = billed_organization_at(db, ROUTE)
        if organization is not None and organization != subscription["organization"]:
            raise admission.AdmissionError(
                "Managed triage denied: organization-mismatched; the approved billing organization "
                "is not the one the quota readings name now. Review the transmission again."
            )
        reservation = admission.claim_slots(
            db,
            issue=issue,
            step="triage",
            # One logical attempt per issue while held; a later invocation gets its own generation.
            attempt="proposal:" + uuid.uuid4().hex,
            owner="triage",
            route=ROUTE,
            fingerprint=evidence,
            subscription=json.dumps(subscription, sort_keys=True),
            **permit,
        )
    return {"reservation_id": reservation, **permit}


def evidence_digest(payload: bytes) -> str:
    """The identity a contained attempt is admitted for: that of the bytes its guest receives."""
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def require_route(recipient):
    """Refuse, before an operator is asked to approve anything, what no attempt could send.

    It starts, reserves and spends nothing, and passing it proves nothing about an attempt.
    """
    _require_authority()
    if not recipient.get("organization"):
        _refuse_organization()


def require_pilot(recipient, argv):
    """Refuse, before an operator is asked to approve private evidence, what no attempt could send.

    `argv` is the guest command the attempt would run. It starts, reserves and spends nothing, and
    the claim of an attempt decides again.
    """
    require_route(recipient)
    binding = _binding(argv, recipient)
    with controls.control_database() as db:
        _require_unspent(db, binding)


def verify_readiness(reservation_id):
    """Record that the operator checked what a readiness attempt did and found it right.

    Only an attempt that succeeded and whose worker is confirmed ended can be vouched for.
    """
    _require_authority()
    with controls.control_database(write=True) as db:
        verified = db.execute(
            "UPDATE pilot SET state='verified' WHERE reservation_id=? AND NOT private AND "
            "state='succeeded' AND EXISTS (SELECT 1 FROM reservations WHERE id=? AND "
            "state='stopped')",
            (reservation_id, reservation_id),
        ).rowcount
    if not verified:
        raise admission.AdmissionError(
            "Managed triage denied: readiness-unproven; only a readiness check that succeeded and "
            "whose worker is confirmed ended can be verified. Run agent-dispatcher triage-one "
            "--check-pilot again."
        )


def build_identity():
    """A digest of every Python source of PACKAGES as installed here."""
    digest = hashlib.sha256()
    for package in PACKAGES:
        spec = importlib.util.find_spec(package)
        folders = spec.submodule_search_locations if spec else None
        for folder in folders or ():  # a runtime installed without the dispatcher has one package
            for path in sorted(Path(folder).rglob("*.py")):
                name = "%s/%s" % (package, path.relative_to(folder))
                digest.update(name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _binding(argv, subscription):
    """What a readiness check proves, so that a change to any part of it voids the proof."""
    proven = [build_identity(), list(argv), subscription["account"], subscription["organization"]]
    return "sha256:" + hashlib.sha256(json.dumps(proven).encode()).hexdigest()


def _require_unspent(db, binding):
    """The pool's one private pilot is unspent and a verified readiness check covers `binding`."""
    found = db and db.execute("SELECT 1 FROM sqlite_master WHERE name='pilot'").fetchone()
    if found and db.execute("SELECT 1 FROM pilot WHERE private").fetchone():
        raise admission.AdmissionError(
            "Managed triage denied: pilot-spent; the one private pilot was already attempted and "
            "is not repeated, however it ended. Triage the issue by hand on GitHub."
        )
    query = "SELECT 1 FROM pilot WHERE NOT private AND state='verified' AND binding=?"
    if not found or not db.execute(query, (binding,)).fetchone():
        raise admission.AdmissionError(
            "Managed triage denied: readiness-unverified; no readiness check verified on this "
            "installation covers this guest command, account and billing organization. Run "
            "agent-dispatcher triage-one --check-pilot and verify its result first."
        )


def _refuse_organization():
    raise admission.AdmissionError(
        "Managed triage denied: organization-unverified; two organizations can share a name, so "
        "the current quota reading and today's opening one must both identify the same billing "
        "organization by name and id. Run agent-dispatcher quota refresh --provider claude-code; "
        "a reading with no id cannot prove it, and if the opening one identified none or another, "
        "only a new local day's readings can."
    )


def effective_login():
    """What `claude auth status --json` reports where the worker will run; no build can ask yet."""
    return None


def _require_authority():
    controls.require_operator()
    if not controls.triage_available():
        raise admission.AdmissionError(
            "Managed triage denied: pool-disabled; no live triage route is installed, use "
            "agent-dispatcher triage-one --evidence-only."
        )


def _eligible_subscription(db, account):
    """The subscription this account may spend on a new triage launch now, or a refusal."""
    # A new attempt is never a continuation, so draining refuses it too.
    intent = admission.operator_intent(db)
    if intent != "running":
        raise admission.AdmissionError(
            "Managed triage denied: operator-%s; inspect local operator status before retrying."
            % intent
        )
    provider = admission.eligible_provider(db, ROUTE)
    subscription = admission.subscription_of(db, ROUTE)
    # A login found on another account outlives no reading, however fresh the last one is.
    if subscription["account"] != account or provider["last_read_reason"] == "identity-mismatch":
        raise admission.AdmissionError(
            "Managed triage denied: subscription-mismatched; sign in to the selected Claude "
            "account and refresh its quota before retrying."
        )
    # Triage spends only on a login the latest read confirmed; a later failure can also hide
    # an earlier mismatch.
    if provider["last_read_reason"] != "ok":
        raise admission.AdmissionError(
            "Managed triage denied: latest-read-failed (%s); run agent-dispatcher quota refresh "
            "--provider claude-code and retry once it succeeds." % provider["last_read_reason"]
        )
    if provider["quota"]["daily_used_percent"] is None:
        raise admission.AdmissionError(
            "Managed triage denied: daily-allowance-unproven; configure daily_limit_percent for "
            "claude-code and publish local-midnight evidence before retrying."
        )
    # With no reserve configured nothing else holds a spent window, and spending past it is billed
    # outside the subscription.
    observed = provider["observation"]
    if any(observed.get(name, {}).get("used_percent", 0) >= 100 for name in ("short", "weekly")):
        raise admission.AdmissionError(
            "Managed triage denied: allowance-exhausted; wait for the window to reset, then refresh "
            "claude-code's quota before retrying."
        )
    return subscription


def _require_unchanged(evidence, db, admitted, subscription):
    """The admission still stands at the last check before a launch."""
    if evidence != admitted:
        raise admission.AdmissionError(
            "Managed triage denied: evidence-changed; collect the evidence again and admit a "
            "new attempt."
        )
    _eligible_subscription(db, json.loads(subscription)["account"])


def _require_handoff(reservation_id, evidence):
    """What admitted this attempt still holds now that its guest is ready for the evidence."""
    report = effective_login()  # outside the transaction: asking a runner takes time
    _require_authority()
    query = "SELECT fingerprint,subscription FROM reservations WHERE id=? AND state='reserved'"
    with controls.control_database() as db:
        row = db.execute(query, (reservation_id,)).fetchone() if db else None
        if row is None:
            raise admission.AdmissionError(
                "Managed triage denied: attempt-settled; its reservation is no longer held, so it "
                "has no capacity to spend. Admit a new attempt."
            )
        _require_unchanged(evidence, db, *row)
        billed = billed_organization_at(db, ROUTE)
    admitted = json.loads(row[1])
    organization = admitted.get("organization")
    if organization is None or organization != billed:
        _refuse_organization()
    if (
        subscription_login(report) != admitted["account"]
        or organization_identity(report.get("orgName"), report.get("orgId")) != organization
    ):
        raise admission.AdmissionError(
            "Managed triage denied: login-unverified; the worker's login is not shown to be the "
            "admitted Claude account and billing organization on its own subscription. Sign in to "
            "that account and organization where the worker runs, with no API key, token or cloud "
            "provider selected, and admit a new attempt."
        )


def supervise(
    permit, *, evidence, argv, timeout, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL
):
    """Run one foreground child under an admitted permit; return its exit status.

    The child starts in an empty directory that is also its home, with no inherited variable, and
    reads and writes only the streams given here. That withholds; it does not contain: a live
    route needs real containment first.

    `evidence` is the digest as the caller last verified it, not the one it admitted. The
    reservation is settled only on a proven non-start, or once the child exited by itself and
    nothing it started is left. Every other ending keeps it held.
    """
    _require_authority()
    admission.start_once(permit, owner="triage", check=partial(_require_unchanged, evidence))
    with ExitStack() as cleanup:
        try:
            home = cleanup.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
            process, lifeline = _start(argv, home, stdin, stdout)
        except OSError:
            _settle(permit, "never-started")
            raise admission.AdmissionError(
                "Managed triage worker did not start; its reservation was released. Check the "
                "worker installation before admitting a new attempt."
            ) from None
        try:
            unproven = _unproven_end(process, lifeline, timeout)
        finally:
            os.close(lifeline)
    if unproven:
        raise admission.AdmissionError(
            "Managed triage unresolved: %s; the reservation stays held and nothing is relaunched. "
            "Inspect it with agent-dispatcher status --json and confirm the worker and its "
            "children stopped; no installed command releases it." % unproven
        )
    _settle(permit, "stopped")
    return process.returncode


def supervise_contained(permit, *, argv, payload, timeout):
    """Run one attempt in its own VM under an admitted permit; return its containment.Result.

    The permit must have been admitted for evidence_digest(payload), so that the guest can receive
    no other bytes.

    The pool records how far the attempt got, so a supervisor lost at any point leaves what
    reconcile needs. On the way out the reservation is settled only as far as that record proves.

    An attempt for anything but the synthetic readiness issue spends the private pilot as it is
    claimed, in the same transaction, so no other attempt, process or restart can spend it again.
    """
    _require_authority()
    reservation, evidence = permit["reservation_id"], evidence_digest(payload)

    def claim(db, admitted, subscription):
        _require_unchanged(evidence, db, admitted, subscription)
        spending = json.loads(subscription)
        if spending.get("organization") is None:
            _refuse_organization()
        query = "SELECT host,repository,number FROM reservations WHERE id=?"
        private = tuple(db.execute(query, (reservation,)).fetchone()) != READINESS_ISSUE
        binding = _binding(argv, spending)
        if private:
            _require_unspent(db, binding)
        db.execute(
            "INSERT INTO pilot (reservation_id,private,binding,state) VALUES (?,?,?,'claimed')",
            (reservation, private, binding),
        )
        db.execute(
            "INSERT INTO containment (reservation_id,state) VALUES (?,'unstarted')", (reservation,)
        )

    admission.start_once(permit, owner="triage", check=claim)
    held = ""
    try:
        result = containment.run(
            argv,
            payload,
            timeout=timeout,
            starting=partial(_starting, reservation),
            ended=partial(_ended, reservation),
            handoff=partial(_require_handoff, reservation, evidence),
        )
        if result.status == 0:
            _succeeded(reservation)
        return result
    except (containment.ContainmentError, controls.ControlError) as error:
        failure = str(error)
        # A shutdown or cleanup failure replaces the refusal it interrupted; say both.
        refusal = error.__context__
        if isinstance(refusal, (containment.ContainmentError, controls.ControlError)):
            failure = "%s %s" % (refusal, failure)
    finally:
        try:
            _settle_proven(reservation)
        except admission.AdmissionError as error:
            held = str(error)
    raise admission.AdmissionError(
        "%s %s" % (failure, held or "The attempt's reservation was released.")
    )


def reconcile(reservation_id):
    """Release one triage attempt's reservation on proof that it launched nothing or all of it ended.

    Only an operator may ask, and asking proves nothing. Releasing starts no work, so it needs
    neither authority to spend nor a running pool.
    """
    controls.require_operator()
    state, released = _settle_proven(reservation_id)
    with controls.control_database() as db:
        query = "SELECT container FROM containment WHERE reservation_id=?"
        record = db.execute(query, (reservation_id,)).fetchone() if db else None
    return {
        "reservation_id": reservation_id,
        "state": state,
        "released": released,
        # What may still hold the worker's output on this Mac.
        "container": record[0] if record else None,
    }


def _settle_proven(reservation_id):
    return admission.settle_proven(
        reservation_id, step="triage", owner="triage", proof=partial(_proof, reservation_id)
    )


def _proof(reservation_id, db, launched):
    """The evidence that releases this attempt, or a refusal that leaves it held."""
    if not launched:
        return "never-started"  # start_once claims a launch before anything can run
    record = db.execute(
        "SELECT state,boot FROM containment WHERE reservation_id=?", (reservation_id,)
    ).fetchone()
    if record is None:
        raise admission.AdmissionError(
            "Managed triage unresolved: unprovable; this worker ran with no containment boundary, "
            "so nothing can show that it and all it started ended. Its reservation stays held."
        )
    state, boot = record
    if state == "unstarted":
        return "never-started"
    if state == "empty":
        return "stopped"
    # No VM outlives the boot it started in.
    with suppress(containment.ContainmentError):
        if containment.boot_session() != boot:
            return "stopped"
    raise admission.AdmissionError(
        "Managed triage unresolved: termination-unproven; this Mac never reported that the "
        "attempt's VM exited, and elapsed time, a container's name or state and a process id prove "
        "nothing. Its reservation stays held: restart this Mac, which ends every VM, then run "
        "agent-dispatcher reconcile %s." % reservation_id
    )


def _starting(reservation_id, container):
    """Record the boot and container of a VM before it is asked for."""
    boot = containment.boot_session()
    with controls.control_database(write=True) as db:
        recorded = db.execute(
            "UPDATE containment SET state='started',boot=?,container=? WHERE reservation_id=? "
            "AND EXISTS (SELECT 1 FROM reservations WHERE id=? AND state='reserved')",
            (boot, container, reservation_id, reservation_id),
        ).rowcount
        if not recorded:
            raise admission.AdmissionError(
                "Managed triage denied: attempt-settled; it was reconciled before its VM was asked "
                "to start. Admit a new attempt."
            )


def _ended(reservation_id):
    """Keep the kernel's report that the original VM exited; only its watcher receives it."""
    with controls.control_database(write=True) as db:
        db.execute("UPDATE containment SET state='empty' WHERE reservation_id=?", (reservation_id,))


def _succeeded(reservation_id):
    with controls.control_database(write=True) as db:
        db.execute("UPDATE pilot SET state='succeeded' WHERE reservation_id=?", (reservation_id,))


def _start(argv, home, stdin, stdout):
    """A child leading its own process group, and the read end of a pipe only it can hold open."""
    reader, writer = os.pipe()
    try:
        process = subprocess.Popen(
            argv,
            cwd=home,
            # HOME is set, or the child would look up the operator's own in the password database.
            env={"HOME": home, "TMPDIR": home, "PATH": ""},
            stdin=stdin,
            stdout=stdout,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            pass_fds=(writer,),
        )
    except BaseException:
        os.close(reader)
        raise
    finally:
        os.close(writer)
    return process, reader


def _unproven_end(process, lifeline, timeout):
    """Why this child's end is uncertain, or None when it and all it started are gone."""
    try:
        process.wait(timeout)
    except subprocess.TimeoutExpired:
        return "timeout"
    finally:
        if process.returncode is None:
            # Unreaped, the child still owns its pid and group id, so this reaches nothing else.
            with suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
            process.kill()
            process.wait()
    if process.returncode < 0:
        return "interrupted"
    return None if _quiescent(lifeline, process.pid) else "possible-survivor"


def _quiescent(lifeline, group):
    """Whether nothing holds the child's pipe and nothing is left in its group.

    The pipe finds a descendant that left the group, the group one that closed the pipe. One that
    did both is invisible here, so a live route needs real containment first.
    """
    deadline = time.monotonic() + QUIESCENCE_SECONDS
    if not select.select([lifeline], [], [], QUIESCENCE_SECONDS)[0] or os.read(lifeline, 1):
        return False
    while time.monotonic() < deadline:
        try:
            os.killpg(group, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass  # macOS answers this for a group whose members are not yet reaped.
        time.sleep(0.01)
    return False


def _settle(permit, evidence):
    admission.release(
        permit["assignment_id"], permit["worker_id"], evidence=evidence, require_authority=True
    )
