"""One operator-authorized triage attempt inside the shared managed pool.

No installed build has a triage route, and no CLI or runtime tool reaches this module.
"""

import json
import os
import select
import signal
import subprocess
import tempfile
import time
import uuid
from contextlib import ExitStack, suppress

from . import managed_admission as admission
from . import managed_controls as controls
from .managed_identity import issue_identity

API_VERSION = 1
# Declares that a worker inherits no variable, directory or stream of its caller; the dispatcher
# refuses a runtime without it.
WORKER_VERSION = 1
# The one subscription a triage attempt may spend; no other route stands in for it.
ROUTE = "claude-code"
# How long the descendants of an exited child get to disappear before one counts as surviving.
QUIESCENCE_SECONDS = 1.0


def admit(*, issue, evidence, account, cli="claude", profile=None, model=None, version=API_VERSION):
    """Reserve shared capacity for this exact issue, evidence and account, or refuse.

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
    return subscription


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

    def unchanged(db, admitted, subscription):
        if evidence != admitted:
            raise admission.AdmissionError(
                "Managed triage denied: evidence-changed; collect the evidence again and admit a "
                "new attempt."
            )
        _eligible_subscription(db, json.loads(subscription)["account"])

    admission.start_once(permit, owner="triage", check=unchanged)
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
