"""One operator-authorized triage attempt inside the shared managed pool.

Admission only: nothing here starts a worker, and no CLI or runtime tool reaches it.
"""

import json
import uuid

from . import managed_admission as admission
from . import managed_controls as controls
from .managed_identity import issue_identity

API_VERSION = 1
# The one subscription a triage attempt may spend; no other route stands in for it.
ROUTE = "claude-code"


def admit(*, issue, evidence, account, cli="claude", profile=None, model=None, version=API_VERSION):
    """Reserve shared capacity for this exact issue, evidence and account, or refuse.

    The caller settles the returned reservation with managed_admission.release.
    """
    if type(version) is not int or version != API_VERSION:
        raise admission.AdmissionError(
            "Managed triage API is incompatible; upgrade agent-runtime and agent-dispatcher."
        )
    controls.require_operator()
    if not controls.triage_available():
        raise admission.AdmissionError(
            "Managed triage denied: pool-disabled; no live triage route is installed, use "
            "agent-dispatcher triage-one --evidence-only."
        )
    if admission.resolved_route(cli, profile or {}, model) != ROUTE:
        raise admission.AdmissionError(
            "Managed triage denied: route-unverified; select the Claude Code subscription."
        )
    issue = issue_identity(issue)
    admission.require_identity(evidence, account)
    permit = {"assignment_id": "triage-" + uuid.uuid4().hex, "worker_id": uuid.uuid4().hex}
    with controls.control_database(write=True) as db:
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
        if (
            subscription["account"] != account
            or provider["last_read_reason"] == "identity-mismatch"
        ):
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
