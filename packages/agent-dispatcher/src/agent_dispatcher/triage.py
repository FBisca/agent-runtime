"""Rehearse one proposal with a caller-supplied test worker; nothing is ever published.

No installed command reaches this module, and an installed build admits no attempt. The worker's
reply is only data: it is checked against the evidence it was given and never followed.
"""

import hashlib
import json
import tempfile
from pathlib import Path

from . import cli, controls, triage_evidence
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


class Refused(PreviewError):
    """An input or a reply that yields no proposal; a reason code is all it says of either."""

    def __init__(self, reason: str, remedy: str = "collect the evidence again to propose anew"):
        super().__init__(
            f"the triage proposal was refused ({reason}); nothing was published and no other "
            f"worker is tried — {remedy}"
        )


def unusable_input(reason: str, built: triage_evidence.Packet) -> Refused:
    """A refusal of the packet itself, which collecting the same evidence would not change."""
    return Refused(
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
    # A proposal has to cite something, so a worker given nothing could only be refused.
    if not model["evidence"]:
        raise unusable_input("no-citable-evidence", built)
    payload = json.dumps(model, ensure_ascii=False).encode("utf-8", "backslashreplace")
    if len(payload) > INPUT_BYTES:
        raise unusable_input("oversized-input", built)
    runtime = controls.triage_boundary()
    digest = "sha256:" + hashlib.sha256(payload).hexdigest()
    issue = {"host": "github.com", "repository": built.repository, "number": built.number}
    with tempfile.TemporaryFile() as feed, tempfile.TemporaryFile() as answer:
        feed.write(payload)
        feed.seek(0)
        try:
            permit = runtime.admit(issue=issue, evidence=digest, account=account, version=1)
            status = runtime.supervise(
                permit, evidence=digest, argv=argv, timeout=timeout, stdin=feed, stdout=answer
            )
        except controls.runtime_boundary().ControlError as error:
            raise controls.ControlError(str(error)) from error
        answer.seek(0)
        # One byte over tells an oversized reply from one at the limit without reading it all.
        response = answer.read(OUTPUT_BYTES + 1)
    if status:
        raise Refused("worker-failed")
    if len(response) > OUTPUT_BYTES:
        raise Refused("oversized")
    reply = parsed(response)
    cited_from = {item["id"] for item in model["evidence"]}
    if reason := fault(reply, cited_from, bool(model["gaps"])):
        raise Refused(reason)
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


def rehearse(root: Path, *, account: str, argv: list[str], timeout: float) -> dict | None:
    """Take one test worker from selection to shutdown; None when no issue is eligible.

    The selection and investigation are triage-one's. The proposal is the only result: nothing is
    stored, published, scheduled or tried again. Raises as propose and triage-one do.
    """
    built = cli.investigation(root)
    return None if built is None else propose(built, account=account, argv=argv, timeout=timeout)
