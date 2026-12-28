"""Answer one interactive triage conversation's reads from its approved scope.

The host reads for the conversation, through a closed set of requests, and a request is only data:
nothing here runs a command of the guest's choosing, fetches an address it names or writes to
GitHub or a repository. Every answer is cited, and every shortfall is kept as a gap that the
conversation's proposal has to answer for.
"""

import contextlib
import re
from dataclasses import asdict
from pathlib import Path
from time import monotonic as clock

from . import controls, interactive_consent, triage_evidence, triage_sources
from .discovery import PreviewError
from .triage_evidence import SENSITIVE_TEXT, Gap

TEXT_CHARS = 500
ISSUE_LIMIT = 60  # rows of one search: a title each
# How long a confirmed approval stands for the reads that follow it. Asking GitHub again takes
# seconds, and an agent asks for many files at once; the proposal is always checked anew.
RECHECK_SECONDS = 15


def _is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= TEXT_CHARS


def _is_number(value) -> bool:
    return type(value) is int and value > 0


def _is_words(value) -> bool:
    """Something to look for: a search for nothing must not read as one that found nothing."""
    return (
        isinstance(value, list)
        and 0 < len(value) <= triage_sources.TERM_LIMIT
        and all(_is_text(word) and word.isprintable() and re.search(r"\w", word) for word in value)
    )


# Every tool that reads, and what each of its fields must be. Only first_line may be left out.
READS = {
    "read_issue": {"repository": _is_text, "number": _is_number},
    "search_issues": {"words": _is_words},
    "read_file": {"repository": _is_text, "path": _is_text, "first_line": _is_number},
    "search_code": {"repository": _is_text, "terms": _is_words},
}
RECORD_IT = "record what you could not check as a missing check"


class Reader:
    """One claimed assignment's reads. The grant is asked before anything is handed over."""

    def __init__(self, grant, root: Path, assignment_id: str):
        self._grant = grant
        self._root = root
        self._assignment = assignment_id
        scope = grant.approved()
        self._selected = (scope["repository"], scope["number"])
        self._reads_as = dict(scope["issue"])
        for ours in ("taxonomy", "answer"):  # checked separately before writing
            self._reads_as.pop(ours, None)
        self._approved = {name.casefold(): (name, at) for name, at in scope["revisions"]}
        self._evidence: dict[str, None] = {}
        self._gaps: dict[Gap, None] = {}
        # What was served of issues the grant does not watch, to be read again by served().
        self._related: dict[tuple[str, int], tuple] = {}
        self._rows: dict[tuple[str, int], tuple[str, str]] = {}
        # Each repository's issues, listed once, and when the approval was last confirmed.
        self._issues: dict[str, tuple[list[dict], bool]] = {}
        self._confirmed: float | None = None

    def serve(self, tool, given) -> dict:
        """Answer one tool's call as {"evidence", "gaps"}, with "refused" when it cannot be asked.

        Raises the runtime's Refused once the grant covers nothing more; nothing is handed over
        then, and the conversation has to end.
        """
        fields = READS.get(tool) if isinstance(tool, str) else None
        given = dict(given) if isinstance(given, dict) else {}
        if fields and "first_line" in fields:
            given.setdefault("first_line", 1)
        if (
            fields is None
            or set(given) != set(fields)
            or not all(valid(given[name]) for name, valid in fields.items())
        ):
            offered = "; ".join(f"{name} with {', '.join(READS[name])}" for name in READS)
            return self._refuse(
                "unsupported-request",
                f"no such read — ask for one of: {offered}. Nothing else can be run, fetched or "
                f"changed here; {RECORD_IT}",
            )
        arguments = given
        approved = ()
        if "repository" in arguments:
            approved = self._approved.get(arguments["repository"].casefold(), ())
            if not approved:
                return self._refuse(
                    "outside-scope",
                    "that repository is not on the approved review — ask only about "
                    f"{', '.join(name for name, _ in self._approved.values())}; {RECORD_IT}",
                )
            arguments["repository"] = approved[0]
        evidence, gaps, *more = getattr(self, f"_{tool}")(**arguments)
        # Last, so that a source that changed during the read voids the grant before the handoff.
        if self._confirmed is None or clock() - self._confirmed >= RECHECK_SECONDS:
            self._authorize(*approved)
        self._evidence.update(dict.fromkeys(item["id"] for item in evidence))
        return {**self._answer(evidence, gaps), **(more[0] if more else {})}

    def served(self) -> dict:
        """What the conversation was given and what is missing, to check its proposal against.

        Call it while the grant is live: whatever cannot be confirmed as current is a stale gap.
        """
        for (repository, number), read in self._related.items():
            try:
                current = self._snapshot(repository, number)
            except PreviewError:
                current = None
            if current != read:
                self._gaps[Gap("duplicates", repository, "stale")] = None
        for listed in {repository for repository, _ in self._rows}:
            try:
                rows = triage_evidence.every_issue(self._checkout(listed), listed)[0]
            except (triage_evidence.Unfinished, PreviewError):
                rows = []
            now = {(listed, item["number"]): (item["state"], item["title"]) for item in rows}
            if any(now.get(at) != row for at, row in self._rows.items() if at[0] == listed):
                self._gaps[Gap("duplicates", listed, "stale")] = None
        # The refusal is already recorded as a gap, which is all a finished conversation needs.
        with contextlib.suppress(controls.runtime_boundary().ControlError):
            self._authorize()
        repository, number = self._selected
        return {
            "issue": {"repository": repository, "number": number},
            "evidence": [{"id": identity} for identity in self._evidence],
            "gaps": [asdict(gap) for gap in self._gaps],
        }

    def _authorize(self, *read: str) -> None:
        self._confirmed = None
        try:
            self._grant.authorize(self._assignment, *read)
            self._confirmed = clock()
        except controls.runtime_boundary().ControlError:
            self._gaps[Gap("assignment", self._selected[0], "stale")] = None
            raise

    def _answer(self, evidence: list[dict], gaps: list[Gap]) -> dict:
        gaps = list(dict.fromkeys(gaps))
        self._gaps.update(dict.fromkeys(gaps))
        return {"evidence": evidence, "gaps": [asdict(gap) for gap in gaps]}

    def _refuse(self, reason: str, way_out: str) -> dict:
        # Under the selected repository: what the guest asked for is not repeated to anyone.
        answer = self._answer([], [Gap("request", self._selected[0], reason)])
        return {**answer, "refused": f"{reason}: {way_out}."}

    def _checkout(self, repository: str) -> Path:
        repositories = triage_evidence.configured_repositories(self._root)
        return triage_evidence.selected_repository(repositories, repository)[1]

    def _snapshot(self, repository: str, number: int) -> tuple:
        return triage_evidence.read_thread(self._checkout(repository), repository, number)

    def _read_issue(self, repository: str, number: int) -> tuple[list[dict], list[Gap]]:
        selected = (repository, number) == self._selected
        source = "thread" if selected else "duplicates"
        try:
            read = self._snapshot(repository, number)
        except PreviewError:
            return [], [Gap(source, repository, "read-failed")]
        thread, stamp, shortfalls = read
        gaps = [Gap(source, repository, gap.reason) for gap in shortfalls]
        if any(
            SENSITIVE_TEXT.search(part) for part in (thread.title, thread.body, *thread.comments)
        ):
            return [], [*gaps, Gap(source, repository, "sensitive-content")]
        # An edit taken back before the grant is asked again would otherwise be handed over.
        if selected and interactive_consent.reads_as(read) != self._reads_as:
            return [], [*gaps, Gap(source, repository, "stale")]
        if not selected and self._related.setdefault((repository, number), read) != read:
            gaps.append(Gap(source, repository, "stale"))
        item = {
            "id": "thread" if selected else f"issue:{repository}#{number}",
            "repository": repository,
            "number": number,
            "state": stamp.state,
            "title": thread.title,
            "body": thread.body,
            "comments": list(thread.comments),
        }
        return [item], gaps

    def _search_issues(self, words: list[str]) -> tuple[list[dict], list[Gap]]:
        """Open and closed issues that say one of the words, matched here and never sent out."""
        wanted = [word.casefold() for word in words]
        found, gaps = [], []
        for repository, _ in self._approved.values():
            try:
                if repository not in self._issues:
                    listed = triage_evidence.every_issue(self._checkout(repository), repository)
                    self._issues[repository] = listed
            except triage_evidence.Unfinished as error:
                gaps.append(Gap("duplicates", repository, error.reason))
                continue
            except PreviewError:
                gaps.append(Gap("duplicates", repository, "read-failed"))
                continue
            items, whole = self._issues[repository]
            if not whole:
                gaps.append(Gap("duplicates", repository, "bound-reached"))
            for item in items:
                if (repository, item["number"]) == self._selected:
                    continue
                if any(SENSITIVE_TEXT.search(item[part]) for part in ("title", "body")):
                    # Said whatever was looked for, so that no search can probe what it holds.
                    gaps.append(Gap("duplicates", repository, "sensitive-content"))
                    continue
                title, body = item["title"].casefold(), item["body"].casefold()
                in_title = sum(word in title for word in wanted)
                if in_title or any(word in body for word in wanted):
                    in_body = sum(word in body for word in wanted)
                    rank = (-in_title, -in_body, repository.casefold(), item["number"])
                    found.append((rank, repository, item))
        found.sort(key=lambda row: row[0])
        gaps += [Gap("duplicates", row[1], "bound-reached") for row in found[ISSUE_LIMIT:]]
        evidence = []
        for _, repository, item in found[:ISSUE_LIMIT]:
            self._rows[repository, item["number"]] = (item["state"], item["title"])
            evidence.append(
                {
                    "id": f"issue:{repository}#{item['number']}",
                    "state": item["state"],
                    "title": item["title"],
                }
            )
        return evidence, gaps

    def _search_code(self, repository: str, terms: list[str]) -> tuple[list[dict], list[Gap], dict]:
        revision = self._approved[repository.casefold()][1]
        try:
            found = triage_sources.matches(self._checkout(repository), repository, revision, terms)
        except PreviewError:
            return [], [Gap("code", repository, "revision-unavailable")], {"files": []}
        reasons = list(found.reasons)
        if not (found.passages or found.files or reasons):
            reasons = ["no-match"]
        evidence = [
            {"id": triage_evidence.code_id(row), "text": row.text} for row in found.passages
        ]
        gaps = [Gap("code", repository, reason) for reason in reasons]
        return evidence, gaps, {"files": list(found.files)}

    def _read_file(
        self, repository: str, path: str, first_line: int
    ) -> tuple[list[dict], list[Gap]]:
        revision = self._approved[repository.casefold()][1]
        try:
            excerpt, total = triage_sources.read_lines(
                self._checkout(repository),
                repository,
                revision,
                path,
                first_line,
                triage_sources.PAGE_CHARS,
            )
        except triage_evidence.Unfinished as error:
            return [], [Gap("code", repository, error.reason)]
        except PreviewError:
            return [], [Gap("code", repository, "revision-unavailable")]
        item = {"id": triage_evidence.code_id(excerpt), "text": excerpt.text, "lines": total}
        return [item], []
