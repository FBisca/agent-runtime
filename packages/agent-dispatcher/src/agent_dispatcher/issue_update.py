"""Apply one kept proposal to the issue it is about: its labels and its Next step, nothing else.

The proposal is the guest's, so it is only data. This host decides what of it may be written, and
only while the issue still reads as it did when the operator started the run. What it cannot
settle is held for the operator and nothing is written.
"""

import json
import re
import subprocess
from pathlib import Path

from . import controls, interactive_consent, interactive_result, triage_evidence
from .discovery import PreviewError

# Where triage may move an issue by itself. Every other status follows a step of a person's.
STATUSES = {"status:ready-to-plan", "status:verify"}
TYPES = {"bug", "feature", "debt", "chore", "docs"}
LABEL_PAGES = 5
FENCED = re.compile(r"^(```|~~~).*?^\1", re.MULTILINE | re.DOTALL)
HEADING = re.compile(r"^(#{1,6})[ \t]+next step:?[ \t]*\r?$", re.MULTILINE | re.IGNORECASE)
INLINE = re.compile(r"^\*\*next step(?::\*\*|\*\*:?)", re.MULTILINE | re.IGNORECASE)


class Held(PreviewError):
    """The operator has to settle this; nothing was written."""


def settle(root: Path, assignment: str, *, leave: bool = False) -> str:
    """The operator's word on a proposal that was held: apply it to the issue as it is now, or
    leave the issue alone. Returns what became of it."""
    controls.runtime_boundary().require_operator()
    kept = interactive_result.reopen(assignment)
    outcome = _outcome("left", "") if leave else apply_from(root, kept, None)
    interactive_result.note_update(assignment, outcome)
    return interactive_result.became(assignment)


def apply_from(root: Path, kept: dict, approved: dict | None) -> dict:
    """apply() in the checkout that `root` maps to the issue's repository."""
    try:
        repositories = triage_evidence.configured_repositories(root)
        _, checkout = triage_evidence.selected_repository(repositories, kept["issue"]["repository"])
    except PreviewError as error:
        return _outcome("held", str(error))
    return apply(checkout, kept, approved)


def apply(checkout: Path, kept: dict, approved: dict | None) -> dict:
    """Write the proposal to its issue and read it back; what happened, as a record to keep.

    `approved` is how the issue read when the run was approved, or None where the operator, having
    read the proposal, asks for it anyway: their word settles what was held for them. The state is "updated" only when
    the issue was seen to say it, "held" when nothing was written, and "failed" otherwise.
    """
    repository, number = kept["issue"]["repository"], kept["issue"]["number"]
    try:
        known = _labels(checkout, repository)
        # Last before the writes: GitHub cannot be told to write only over what was read.
        read = triage_evidence.read_thread(checkout, repository, number)
        if read[1].state != "open":
            raise Held("the issue is closed")
        if approved and interactive_consent.reads_as(read) != approved:
            raise Held("the issue changed after this run started")
        before, had = read[0], read[1].labels
        if unknown := [label for label in kept["labels"] if label not in known]:
            raise Held(f"the repository has no label {', '.join(unknown)}")
        if approved:
            _require_ordinary(kept["labels"], had)
        added = [label for label in kept["labels"] if label not in had]
        body = with_next_step(before.body, _plain(kept["next_step"]))
    except PreviewError as error:
        return _outcome("held", str(error))
    endpoint, lost = f"repos/{repository}/issues/{number}", ""
    try:
        if body != before.body:
            send(checkout, "PATCH", endpoint, {"body": body})
        if added:
            send(checkout, "POST", f"{endpoint}/labels", {"labels": added})
    except PreviewError as error:
        lost = str(error)
    try:
        after, stamp, _ = triage_evidence.read_thread(checkout, repository, number)
    except PreviewError:
        return _outcome("failed", "the issue could not be read back; check it on GitHub")
    arrived = [label for label in added if label in stamp.labels]
    stepped = body != before.body and _same(after.body, body)
    if arrived == added and _same(after.body, body):
        return _outcome("updated", "", added, stepped)
    said = "only part of it arrived" if arrived or stepped else "nothing changed"
    return _outcome("failed", f"{said}: {lost or 'the issue does not say it'}", arrived, stepped)


def _outcome(state: str, reason: str, added=(), next_step=False) -> dict:
    return {"state": state, "reason": reason, "added": list(added), "next_step": next_step}


def _same(one: str, other: str) -> bool:
    return one.replace("\r\n", "\n").rstrip() == other.replace("\r\n", "\n").rstrip()


def _labels(checkout: Path, repository: str) -> set[str]:
    """The labels the repository has: GitHub would create any other that an issue is given."""
    found = set()
    try:
        for page in triage_evidence.pages(
            checkout, f"repos/{repository}/labels?per_page=100", LABEL_PAGES
        ):
            if not triage_evidence.is_label_list(page):
                raise Held("the repository's labels could not be read")
            found.update(label["name"] for label in page)
    except triage_evidence.Unfinished as error:
        raise Held("the repository's labels could not be read") from error
    return found


def _require_ordinary(proposed: list[str], had: tuple[str, ...]) -> None:
    """Refuse labels that only the operator can settle. None of the issue's own is ever taken off,
    so another type would stand beside the one it has."""
    if "needs-decision" in proposed:
        raise Held("it needs your decision")
    statuses = [label for label in proposed if label.startswith("status:")]
    if len(statuses) > 1:
        raise Held("it proposes more than one status")
    if not STATUSES.issuperset(statuses):
        raise Held(f"{statuses[0]} is yours to give")
    if len(types := sorted(TYPES.intersection([*had, *proposed]))) > 1:
        raise Held(f"it would leave the issue with the types {' and '.join(types)}")


def _plain(step: str) -> str:
    """The guest's line as text that notifies nobody and cannot hide what follows it."""
    if triage_evidence.SENSITIVE_TEXT.search(step):
        raise Held("its Next step may hold a secret")
    return re.sub(
        r"(`[^`]*`)|(@\w[\w/-]*)|<",
        lambda found: found[1] or (f"`{found[2]}`" if found[2] else "&lt;"),
        step,
    )


def with_next_step(body: str, step: str) -> str:
    """The issue's text with this Next step in place of its own, or after everything else."""
    # Same length, so that a place found here is the same place in the text.
    seen = FENCED.sub(lambda found: " " * len(found[0]), body)
    if re.search(r"^(```|~~~)", seen, re.MULTILINE) or seen.count("<!--") != seen.count("-->"):
        raise Held("the issue's text has a block that never closes")
    line = "\r\n" if "\r\n" in body else "\n"
    headings, inline = list(HEADING.finditer(seen)), list(INLINE.finditer(seen))
    if len(headings) + len(inline) > 1:
        raise Held("the issue has more than one Next step")
    if inline:
        start = inline[0].end()
        end = re.compile(r"\r?\n[ \t]*\r?\n|\s*\Z").search(seen, start)
        return f"{body[:start]} {step}{body[end.start() if end else len(body) :]}"
    if not headings:
        before = body.rstrip() + line * 2 if body.strip() else ""
        return f"{before}## Next step{line * 2}{step}{line}"
    start = headings[0].end()
    level = len(headings[0][1])
    end = re.compile(rf"^(?:#{{1,{level}}}[ \t]|<!--)", re.MULTILINE).search(seen, start)
    rest = line + body[end.start() :] if end else ""
    return f"{body[:start].rstrip()}{line * 2}{step}{line}{rest}"


def send(checkout: Path, method: str, endpoint: str, payload: dict) -> None:
    """One write to GitHub. What it writes goes through stdin, where no other process sees it."""
    command = ["gh", "api", "--method", method, "--hostname", "github.com", "--input", "-"]
    try:
        done = subprocess.run(
            [*command, endpoint],
            input=json.dumps(payload).encode(),
            cwd=checkout,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PreviewError("GitHub did not confirm the change") from error
    if done.returncode:
        raise PreviewError("GitHub refused the change; check gh's access to the repository")
