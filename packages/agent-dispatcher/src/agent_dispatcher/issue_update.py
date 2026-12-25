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
from .queue import route as step_of

# Where triage may move an issue by itself. Every other status follows a step of a person's.
STATUSES = {"status:ready-to-plan", "status:verify"}
TYPES = {"bug", "feature", "debt", "chore", "docs"}
LABEL_PAGES = 5
FENCE = re.compile(r" {0,3}(`{3,}(?=[^`]*$)|~{3,})")
CODE = re.compile(r"(?<!`)`[^`\n]+`(?!`)")
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+next step:?[ \t]*\r?$", re.MULTILINE | re.IGNORECASE)
INLINE = re.compile(r"^\*\*next step(?::\*\*|\*\*:?)", re.MULTILINE | re.IGNORECASE)
# A line that starts something else than the Next step it follows: a marker, a rule or a label.
OTHER = r"<!--|([-*_])[ \t]*(?:\1[ \t]*){2,}\r?$|\*\*[^*\n]+(?::\*\*|\*\*:)"
# What a replaced text may not hold, because something outside it could depend on it: a tag, a
# comment, or what a link or a footnote elsewhere points to.
ENTANGLED = re.compile(r"<[A-Za-z/!?]|-->|^ {0,3}\[[^\]\n]+\]:", re.MULTILINE)
# A line that turns the one above it into a heading.
UNDERLINED = re.compile(r"\S[^\n]*\n {0,3}(?:=+|-+)[ \t]*\r?$", re.MULTILINE)


class Held(PreviewError):
    """The operator has to settle this; nothing was written."""


def settle(root: Path, assignment: str, *, leave: bool = False) -> str:
    """The operator's word on a proposal that was held: apply it to the issue as it is now, or
    leave the issue alone. Returns what became of it."""
    controls.runtime_boundary().require_operator()
    with interactive_result.settling(assignment) as noted:
        if not noted or noted["state"] not in interactive_result.WAITS:
            raise PreviewError("nothing waits for you here: the proposal was settled")
        if leave:
            doubt = noted["reason"] if noted["state"] == "unknown" else ""
            outcome = {**noted, "state": "left", "reason": doubt}
            interactive_result.note_update(assignment, outcome)
        else:
            _write(root, assignment, None, noted)
    return interactive_result.became(assignment)


def first(root: Path, assignment: str, approved: dict) -> str:
    """Apply the proposal of a run that just ended, whose approval said how the issue read."""
    with interactive_result.settling(assignment) as noted:
        _write(root, assignment, approved, noted or outcome_of("held", ""))
    return interactive_result.became(assignment)


def _write(root: Path, assignment: str, approved: dict | None, noted: dict) -> None:
    """Apply the proposal and note what came of it, with what an earlier try had done."""
    kept = interactive_result.reopen(assignment)
    # Stands only if this is cut off, when nobody can say how much of it arrived.
    cut = {**noted, "state": "unknown", "reason": "it was cut off while it was being applied"}
    interactive_result.note_update(assignment, cut)
    done = apply_from(root, kept, approved, noted["seen"])
    state = done["state"]
    if noted["state"] == "unknown" and state == "held":
        state = "unknown"
    added = list(dict.fromkeys([*noted["added"], *done["added"]]))
    stepped = noted["next_step"] or done["next_step"]
    outcome = {**done, "state": state, "added": added, "next_step": stepped}
    interactive_result.note_update(assignment, outcome)


def last_change(root: Path, repository: str, number: int) -> str:
    """The date GitHub gives the issue now, or "" when it cannot be read."""
    try:
        repositories = triage_evidence.configured_repositories(root)
        _, checkout = triage_evidence.selected_repository(repositories, repository)
        return triage_evidence.read_issue(checkout, repository, number).get("updated_at") or ""
    except PreviewError:
        return ""


def apply_from(root: Path, kept: dict, approved: dict | None, seen: str | None = "") -> dict:
    """apply() in the checkout that `root` maps to the issue's repository."""
    try:
        repositories = triage_evidence.configured_repositories(root)
        _, checkout = triage_evidence.selected_repository(repositories, kept["issue"]["repository"])
    except PreviewError as error:
        return outcome_of("held", str(error), seen=seen)
    return apply(checkout, kept, approved, seen)


def apply(checkout: Path, kept: dict, approved: dict | None, seen: str | None = "") -> dict:
    """Write the proposal to its issue and read it back; what happened, as a record to keep.

    `approved` is how the issue read when the run was approved, or None where the operator, having
    read the proposal, asks for it anyway: their word settles what was held for them. The state is
    "updated" only when the issue was seen to say it, "held" when nothing was written, "failed"
    when it was seen not to say all of it, and "unknown" when it could not be read back.

    `seen` is the date the issue had when the run knew all it said. It moves on to the date of this
    update, unless something the run did not know was said in between.
    """
    repository, number = kept["issue"]["repository"], kept["issue"]["number"]
    try:
        (before, stamp), body, added = _decided(checkout, kept, approved)
    except PreviewError as error:
        return outcome_of("held", str(error), seen=seen)
    endpoint, lost = f"repos/{repository}/issues/{number}", ""
    try:
        if body != before.body:
            send(checkout, "PATCH", endpoint, {"body": body})
        if added:
            send(checkout, "POST", f"{endpoint}/labels", {"labels": added})
    except PreviewError as error:
        lost = str(error)
    try:
        after, stamped, _ = triage_evidence.read_thread(checkout, repository, number)
    except PreviewError:
        return outcome_of("unknown", "the issue could not be read back; check it", seen=seen)
    known = approved or (seen and stamp.updated_at and stamp.updated_at <= seen)
    if known and after.comments == before.comments:
        seen = stamped.updated_at or seen
    arrived = [label for label in added if label in stamped.labels]
    stepped = body != before.body and _same(after.body, body)
    if arrived == added and _same(after.body, body):
        return outcome_of("updated", "", added, stepped, seen)
    said = "only part of it arrived" if arrived or stepped else "nothing changed"
    why = f"{said}: {lost or 'the issue does not say it'}"
    return outcome_of("failed", why, arrived, stepped, seen)


def _decided(checkout: Path, kept: dict, approved: dict | None) -> tuple:
    """How the issue reads, the text to give it and the labels to add. Raises where the operator
    has to settle it."""
    repository, number = kept["issue"]["repository"], kept["issue"]["number"]
    known = _labels(checkout, repository)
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
        if triage_evidence.github(checkout, f"repos/{repository}").get("private") is not True:
            raise Held("the repository is public and the run could read private code")
    statuses = {label for label in [*had, *kept["labels"]] if label.startswith("status:")}
    if len(statuses) > 1:
        raise Held(f"it would leave the issue with {' and '.join(sorted(statuses))}")
    added = [label for label in kept["labels"] if label not in had]
    step = _plain(kept["next_step"])
    body = with_next_step(before.body, step)
    if with_next_step(body, step) != body:
        raise Held("its Next step would not read as one")
    if approved and step_of(set(had))[0] != "triage" and (added or body != before.body):
        raise Held("the issue was past triage or paused already")
    # Last before the writes: GitHub cannot be told to write only over what was read.
    now = triage_evidence.read_issue(checkout, repository, number)
    labels = tuple(sorted(label["name"] for label in now.get("labels", [])))
    if (now.get("body") or "", now["state"], labels) != (before.body, "open", had):
        raise Held("the issue changed while it was being read")
    return read[:2], body, added


def outcome_of(state: str, reason: str, added=(), next_step=False, seen: str | None = "") -> dict:
    return {
        "state": state,
        "reason": reason,
        "added": list(added),
        "next_step": next_step,
        "seen": seen,
    }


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
    if not STATUSES.issuperset(statuses):
        raise Held(f"{statuses[0]} is yours to give")
    if len(types := sorted(TYPES.intersection([*had, *proposed]))) > 1:
        raise Held(f"it would leave the issue with the types {' and '.join(types)}")


def _plain(step: str) -> str:
    """The guest's line as one paragraph of text: it notifies nobody, loads nothing, and neither
    hides nor restructures what stands around it."""
    if triage_evidence.SENSITIVE_TEXT.search(step):
        raise Held("its Next step may hold a secret")
    step = re.sub(
        r"^(?:#+\s+)?(?:\*\*)?next step(?::\*\*|\*\*:?|:|$)", "", step.strip(), flags=re.I
    )
    step = re.sub(r"^\*\*([^*]+)\*\*", r"\1", step.strip())
    if not step:
        raise Held("its Next step says nothing")
    # Only where every backtick plainly opens or closes a span is the text between them code.
    plain = "\\" not in step and "``" not in step and step.count("`") % 2 == 0
    parts = re.split(r"(`[^`]*`)", step) if plain else [step]
    escaped = "".join(part if plain and at % 2 else _escaped(part) for at, part in enumerate(parts))
    block = r"#|~~~|=|\||>|[-+*_](?=[-+*_\s]*$|\s)|\[(?=[^\]]*\]:)"
    escaped = re.sub(r"^(\d+)(?=[.)](?:\s|$))", r"\1\\", escaped)
    return re.sub(rf"^(?={block})", r"\\", escaped)


def _escaped(text: str) -> str:
    text = re.sub(r"[\\`]", r"\\\g<0>", text).replace("&", "&amp;").replace("<", "&lt;")
    text = text.replace("-->", "--&gt;")
    # An unseen character parts the @ from the name; a picture would be fetched by its reader.
    return text.replace("@", "@&#8203;").replace("![", r"!\[")


def _seen(body: str) -> str:
    """The text with code and comments blanked, each place kept: a place found here is the same
    place in the issue's own text."""
    lines, fence = [], ""
    for line in body.split("\n"):
        mark = FENCE.match(line.rstrip("\r"))
        if fence:
            text = line.strip()
            if mark and text.startswith(fence) and not text.strip(fence[0]):
                fence = ""
        elif mark:
            fence = mark[1]
        else:
            lines.append(CODE.sub(lambda found: "." * len(found[0]), line))
            continue
        lines.append(re.sub(r"[^\r]", ".", line))
    # What a comment holds is blanked, never its two ends.
    seen = re.sub(
        r"(?<=<!--).*?(?=-->)",
        lambda found: re.sub(r"[^\r\n]", ".", found[0]),
        "\n".join(lines),
        flags=re.DOTALL,
    )
    if fence or re.search(r"<!--(?!.*?-->)", seen, re.DOTALL):
        raise Held("the issue's text has a block that never closes")
    return seen


def _require_text(seen: str, found: re.Match, stop: int) -> None:
    """Refuse a Next step, the one `found` opens, that is not plainly the text up to `stop`."""
    start, inline = found.end(), found.re is INLINE
    # The line it stops at may be the underline of a heading.
    after = seen.find("\n", stop + 1)
    ended = len(seen) if after < 0 else after
    if (
        found[0].startswith(" ")  # it may stand inside a list
        or ENTANGLED.search(seen, start, stop)
        or UNDERLINED.search(seen, found.start() if inline else start, ended)
    ):
        raise Held("the issue's Next step holds more than text; change it on GitHub")
    if not seen[start:stop].strip():
        rest = re.sub(r"<!--.*?-->", "", seen[stop:], flags=re.DOTALL).lstrip()
        label = r"|\*\*[^*\n]+(?::\*\*|\*\*:)" if inline else ""
        if rest and not re.match(
            rf"#{{1,6}}\s|([-*_])[ \t]*(?:\1[ \t]*){{2,}}\r?(?:\n|$){label}", rest
        ):
            raise Held("it can't be told where the issue's Next step ends; change it on GitHub")


def with_next_step(body: str, step: str) -> str:
    """The issue's text with this Next step in place of its own, or after everything else."""
    seen = _seen(body)
    line = "\r\n" if "\r\n" in body else "\n"
    headings, inline = list(HEADING.finditer(seen)), list(INLINE.finditer(seen))
    if len(headings) + len(inline) > 1:
        raise Held("the issue has more than one Next step")
    if not headings and not inline:
        before = body.rstrip() + line * 2 if body.strip() else ""
        return f"{before}## Next step{line * 2}{step}{line}"
    start = (headings or inline)[0].end()
    level = len(headings[0][1]) if headings else 6
    blank = "" if headings else r"|[ \t]*\r?$"
    ends = re.compile(
        rf"\n(?= {{0,3}}(?:#{{1,{level}}}(?:[ \t]|\r?$)|{OTHER}){blank})", re.MULTILINE
    )
    end = ends.search(seen, start)
    stop = end.start() if end else len(body)
    _require_text(seen, (headings or inline)[0], stop)
    if inline:
        # A line's own ending stays with what follows it.
        kept = body[stop - 1 :] if end and body[stop - 1] == "\r" else body[stop:]
        return f"{body[:start]} {step}{kept}"
    rest = line + body[stop + 1 :] if end else ""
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
