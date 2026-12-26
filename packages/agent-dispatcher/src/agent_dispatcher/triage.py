"""Take one proposal from a test worker or an approved pilot attempt; nothing is ever published.

The installed commands that reach a pilot are the readiness check and the private pilot, and they
admit an attempt only where the operator prepared the pilot's guest. The worker's reply is only
data: it is checked against the evidence it was given and never followed.
"""

import hashlib
import json
import tempfile
from pathlib import Path

from . import cli, controls, triage_consent, triage_evidence
from .discovery import PreviewError

# Above a thread and excerpts at their own limits in four-byte characters.
INPUT_BYTES = 1_000_000
# Above a reply whose every field is at its limit in four-byte characters.
OUTPUT_BYTES = 40_000
LABEL_LIMIT = 10
LABEL_CHARS = 50
STEP_CHARS = 2_000
CHECK_LIMIT = 20
CHECK_CHARS = 200
FIELDS = {"outcome", "labels", "next_step", "citations", "missing_checks"}
# All a pilot asks its guest to run, but for the approved model that ends it: Claude with no tool,
# server, customization or saved session. No caller supplies any of it.
PILOT_COMMAND = (
    "claude",
    "--print",
    "--safe-mode",
    "--tools",
    "",
    "--strict-mcp-config",
    "--no-session-persistence",
    "--model",
)
# A readiness check's whole input. No caller supplies any of it, and nothing of a repository or an
# issue can join it. The repository only names the pool's slot.
EXAMPLE = triage_evidence.Packet(
    "synthetic-example/readiness-check",
    1,
    triage_evidence.Thread(
        "Synthetic example: an export drops its last row",
        "This is a fixed example that checks the pilot. It describes no real repository or issue.",
        (),
    ),
    (),
    True,
    (),
    (),
)


class Refused(PreviewError):
    """An input or a reply that yields no proposal; a reason code is all it says of either."""

    def __init__(self, reason: str, remedy: str = "collect the evidence again to propose anew"):
        self.reason = reason
        super().__init__(
            f"the triage proposal was refused ({reason}); nothing was published and no other "
            f"worker is tried — {remedy}"
        )


def require_sendable(
    model: dict, payload: bytes, built: triage_evidence.Packet | triage_consent.Transmission
) -> None:
    """Refuse before admission an input no reply to which could be accepted.

    Collecting the same evidence again would not change it, so the way out is a person.
    """
    # A proposal has to cite something, so a worker given nothing could only be refused.
    if not model["evidence"]:
        reason = "no-citable-evidence"
    elif len(payload) > INPUT_BYTES:
        reason = "oversized-input"
    else:
        return
    raise Refused(
        reason,
        "collecting the same evidence again will not help, so triage "
        f"{built.repository}#{built.number} by hand on GitHub",
    )


def is_line(value, limit: int) -> bool:
    """One line of bounded text that is safe to print on a terminal."""
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value) <= limit
        and value.isprintable()
    )


def are_lines(value, count: int, limit: int) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= count
        and all(is_line(item, limit) for item in value)
        and len(set(value)) == len(value)
    )


def parsed(response: bytes):
    try:
        return json.loads(response.decode())
    except (ValueError, RecursionError):
        return None


def fault(reply, cited_from: set[str], incomplete: bool) -> str | None:
    """Why a parsed reply is not a proposal about this evidence, or None when it is one."""
    if not isinstance(reply, dict) or set(reply) != FIELDS:
        return "malformed"
    if reply["outcome"] != "proposal":
        return "unsupported-completion"
    # Citations need no limit of their own: each must be one of the ids the worker was given.
    if not (
        are_lines(reply["labels"], LABEL_LIMIT, LABEL_CHARS)
        and is_line(reply["next_step"], STEP_CHARS)
        and are_lines(reply["citations"], OUTPUT_BYTES, OUTPUT_BYTES)
        and are_lines(reply["missing_checks"], CHECK_LIMIT, CHECK_CHARS)
    ):
        return "malformed"
    if not reply["citations"]:
        return "uncited"
    if not cited_from.issuperset(reply["citations"]):
        return "unknown-evidence"
    # Naming nothing as missing would claim a coverage the evidence does not have.
    if incomplete and not reply["missing_checks"]:
        return "unsupported-completion"
    return None


def propose(
    built: triage_evidence.Packet, *, account: str, argv: list[str], timeout: float
) -> dict:
    """Give one admitted worker the packet as its whole input and return its checked proposal.

    Raises Refused for an input or reply that yields none, and ControlError when the runtime
    admits no attempt or cannot prove the worker ended.
    """
    model = triage_evidence.model_input(built)
    payload = json.dumps(model, ensure_ascii=False).encode("utf-8", "backslashreplace")
    require_sendable(model, payload, built)
    runtime = controls.rehearsal_boundary()
    digest = "sha256:" + hashlib.sha256(payload).hexdigest()
    issue = {"host": "github.com", "repository": built.repository, "number": built.number}
    with tempfile.TemporaryFile() as feed, tempfile.TemporaryFile() as answer:
        feed.write(payload)
        feed.seek(0)
        try:
            runtime.require_rehearsal()  # before anything holds a slot for it
            permit = runtime.admit(issue=issue, evidence=digest, account=account, version=1)
            status = runtime.supervise(
                permit, evidence=digest, argv=argv, timeout=timeout, stdin=feed, stdout=answer
            )
        except controls.runtime_boundary().ControlError as error:
            raise controls.ControlError(str(error)) from error
        answer.seek(0)
        # One byte over tells an oversized reply from one at the limit without reading it all.
        response = answer.read(OUTPUT_BYTES + 1)
    return proposal(status, response, model, "collect the evidence again to propose anew")


def proposal(status: int, response: bytes, model: dict, remedy: str) -> dict:
    """What a worker that was given `model` proposed, or a refusal that repeats none of its output."""
    if status:
        raise Refused("worker-failed", remedy)
    if len(response) > OUTPUT_BYTES:
        raise Refused("oversized", remedy)
    return checked(parsed(response), model, remedy)


def checked(reply, model: dict, remedy: str) -> dict:
    """A parsed reply as a proposal about the evidence `model` lists, or a refusal."""
    cited_from = {item["id"] for item in model["evidence"]}
    if reason := fault(reply, cited_from, bool(model["gaps"])):
        raise Refused(reason, remedy)
    return {
        "outcome": "proposal",
        "issue": model["issue"],
        "labels": reply["labels"],
        "next_step": reply["next_step"],
        "evidence": reply["citations"],
        "missing_checks": reply["missing_checks"],
        "gaps": model["gaps"],
        "complete": not model["gaps"],
    }


def exchange(grant: triage_consent.Grant, root: Path, *, timeout: float) -> dict:
    """Spend one approval on one confined attempt and return its checked proposal.

    The guest receives the reviewed bytes and no others, and the reply is checked against what
    those bytes list. Nothing is stored, published or tried again. Raises PreviewError when the
    approval no longer holds or there is no proposal, and ControlError when the runtime admits no
    attempt or the attempt does not end cleanly.
    """
    runtime = controls.pilot_boundary()
    approved = grant.redeem(root)
    result, _ = _attempt(
        runtime,
        approved,
        timeout,
        "this attempt is not repeated, so triage "
        f"{approved.repository}#{approved.number} by hand on GitHub",
    )
    return result


def require_private_route(built: triage_consent.Transmission) -> None:
    """Refuse, before the operator is asked to approve it, what the private pilot could not send.

    Raises Refused for an input no reply to which could be accepted, and ControlError while the
    route, the organization or a verified readiness check is missing, or the pilot is spent.
    """
    runtime = controls.pilot_boundary()
    require_sendable(_model_input(built), built.evidence, built)
    try:
        runtime.require_pilot(built.recipient, _command(built))
    except controls.runtime_boundary().ControlError as error:
        raise controls.ControlError(str(error)) from error


def approve_private(built: triage_consent.Transmission) -> bool:
    """Have the runtime take the operator's approval, without which it sends nothing private."""
    runtime = controls.pilot_boundary()
    try:
        return runtime.consent(
            issue=_issue(built),
            argv=_command(built),
            payload=built.evidence,
            recipient=built.recipient,
        )
    except controls.runtime_boundary().ControlError as error:
        raise controls.ControlError(str(error)) from error


def check_readiness(*, timeout: float) -> dict:
    """Try the whole private route once on the fixed example, after the operator approves it.

    Asking for it voids every earlier check, however this one ends. It takes no evidence and alone
    unlocks nothing: see verify_readiness. Returns the checked proposal with its recipient, model
    and reservation; raises as exchange does while readiness is unproven.
    """
    runtime = controls.pilot_boundary()
    begun: list[str] = []
    excepted: list[bool] = []  # whether the runtime's attended exception is what was reviewed

    def example() -> triage_consent.Transmission:
        stamp = triage_evidence.Stamp("open", (), None)
        recipient = triage_consent.destination()
        try:  # a runtime without the exception offers none
            offered = getattr(runtime, "attended_exception", lambda: None)()
        except controls.runtime_boundary().ControlError as error:
            raise controls.ControlError(str(error)) from error
        excepted[:] = [offered is not None]
        if offered is not None:
            recipient = {**recipient, "single_subscription": offered}
        return triage_consent.transmission(EXAMPLE, stamp, None, recipient)

    def approval(built: triage_consent.Transmission) -> bool:
        if excepted != [True]:
            return triage_consent.approved(built)
        try:  # the runtime asks its own question, without which it admits nothing
            return runtime.consent_exception(built.recipient)
        except controls.runtime_boundary().ControlError as error:
            raise controls.ControlError(str(error)) from error

    def shown() -> triage_consent.Transmission:
        try:  # no approval is asked for what could not be sent
            begun.append(runtime.begin_check())  # before anything can fail or be declined
            built = example()
            runtime.require_route(built.recipient)
        except controls.runtime_boundary().ControlError as error:
            raise controls.ControlError(str(error)) from error
        print("Readiness check: a fixed synthetic example; no repository or issue is read.")
        return built

    grant = triage_consent.ask(shown, again=example, approval=approval)
    assert grant is not None, "there is always an example to show"
    approved = grant.redeem()
    result, reservation = _attempt(
        runtime, approved, timeout, "nothing private was sent; the check is not repeated", *begun
    )
    return {
        **result,
        "recipient": approved.recipient,
        "model": approved.model,
        "reservation": reservation,
    }


def verify_readiness(reservation: str) -> bool:
    """Record a readiness check the operator says was right; False when they do not say so.

    Only the operator's own terminal answers, right after check_readiness showed the result there.
    """
    if not triage_consent.typed(
        "verified",
        "Type `verified` only if the proposal, account and organization above are right, nothing "
        "prohibited happened and agent-dispatcher status shows no hold; anything else records "
        "nothing: ",
    ):
        return False
    runtime = controls.pilot_boundary()
    try:
        runtime.verify_readiness(reservation)
    except controls.runtime_boundary().ControlError as error:
        raise controls.ControlError(str(error)) from error
    return True


def _model_input(approved: triage_consent.Transmission) -> dict:
    return json.loads(approved.evidence.decode().removeprefix(triage_consent.PROMPT))


def _command(approved: triage_consent.Transmission) -> list[str]:
    return [*PILOT_COMMAND, approved.model]


def _issue(approved: triage_consent.Transmission) -> dict:
    return {"host": "github.com", "repository": approved.repository, "number": approved.number}


def _attempt(
    runtime,
    approved: triage_consent.Transmission,
    timeout: float,
    remedy: str,
    check: str | None = None,
) -> tuple[dict, str]:
    """One confined attempt on exactly the approved bytes: its proposal and its reservation."""
    payload = approved.evidence
    model = _model_input(approved)
    require_sendable(model, payload, approved)
    try:
        runtime.require_route(approved.recipient)
        permit = runtime.admit(
            issue=_issue(approved),
            evidence=runtime.evidence_digest(payload),
            account=approved.recipient["account"],
            organization=approved.recipient["organization"],
            single_subscription=approved.recipient.get("single_subscription"),
            version=1,
        )
        result = runtime.supervise_contained(
            permit, argv=_command(approved), payload=payload, timeout=timeout, check=check
        )
    except controls.runtime_boundary().ControlError as error:
        raise controls.ControlError(str(error)) from error
    return proposal(result.status, result.reply, model, remedy), permit["reservation_id"]


UNPUBLISHED = "Proposal only. Nothing was published."


def render(result: dict, said: str = UNPUBLISHED) -> str:
    """A proposal as the operator reads it; what the worker wrote is drawn as inert text. `said`
    is what became of it on GitHub."""
    issue = result["issue"]
    lines = [
        said,
        f"Issue: {issue['repository']}#{issue['number']}",
        *([f"{a['type']} · {a['effort']} effort"] if (a := result.get("assessment")) else []),
        f"Labels: {', '.join(result['labels']) or 'none'}",
        f"Next step: {result['next_step']}",
        *(f"Cites: {cited}" for cited in result["evidence"]),
        *(f"Missing check: {check}" for check in result["missing_checks"]),
        f"Coverage: {'complete' if result['complete'] else 'incomplete'}",
        *(f"Gap: {gap['source']} {gap['repository']} {gap['reason']}" for gap in result["gaps"]),
    ]
    return "\n".join(map(triage_consent.inert, lines))


def rehearse(root: Path, *, account: str, argv: list[str], timeout: float) -> dict | None:
    """Take one test worker from selection to shutdown; None when no issue is eligible.

    The selection and investigation are triage-one's. The proposal is the only result: nothing is
    stored, published, scheduled or tried again. Raises as propose and triage-one do.
    """
    built = cli.investigation(root)
    return None if built is None else propose(built, account=account, argv=argv, timeout=timeout)
