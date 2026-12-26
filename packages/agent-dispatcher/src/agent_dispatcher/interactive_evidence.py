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

from . import controls, interactive_consent, triage_evidence, triage_sources
from .discovery import PreviewError
from .triage_evidence import CANDIDATE_LIMIT, SENSITIVE_TEXT, Gap

TEXT_CHARS = 500


def _is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= TEXT_CHARS


def _is_number(value) -> bool:
    return type(value) is int and value > 0


def _is_words(value) -> bool:
    """Something to look for: a search for nothing must not read as one that found nothing."""
    return (
        isinstance(value, list)
        and 0 < len(value) <= triage_sources.TERM_LIMIT
        and all(_is_text(word) and re.search(r"\w", word) for word in value)
    )


# Every request there is, and what each of its fields must be.
READS = {
    "issue": {"repository": _is_text, "number": _is_number},
    "search_issues": {"words": _is_words},
    "search_source": {"repository": _is_text, "terms": _is_words},
    "source": {"repository": _is_text, "path": _is_text, "first_line": _is_number},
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
        self._reads_as.pop("taxonomy", None)  # native fields are checked separately before writing
        self._approved = {name.casefold(): (name, at) for name, at in scope["revisions"]}
        self._evidence: dict[str, None] = {}
        self._gaps: dict[Gap, None] = {}
        # What was served of issues the grant does not watch, to be read again by served().
        self._related: dict[tuple[str, int], tuple] = {}
        self._rows: dict[tuple[str, int], tuple[str, str]] = {}

    def serve(self, request) -> dict:
        """Answer one request as {"evidence", "gaps"}, with "refused" when it cannot be asked.

        Raises the runtime's Refused once the grant covers nothing more; nothing is handed over
        then, and the conversation has to end.
        """
        kind = request.get("read") if isinstance(request, dict) else None
        fields = READS.get(kind) if isinstance(kind, str) else None
        if (
            fields is None
            or set(request) != {"read", *fields}
            or not all(valid(request[name]) for name, valid in fields.items())
        ):
            offered = "; ".join(f"{name} with {', '.join(READS[name])}" for name in READS)
            return self._refuse(
                "unsupported-request",
                f"no such read — ask for one of: {offered}. Nothing else can be run, fetched or "
                f"changed here; {RECORD_IT}",
            )
        arguments = {name: request[name] for name in fields}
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
        evidence, gaps = getattr(self, f"_{kind}")(**arguments)
        # Last, so that a source that changed during the read voids the grant before the handoff.
        self._authorize(*approved)
        self._evidence.update(dict.fromkeys(item["id"] for item in evidence))
        return self._answer(evidence, gaps)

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
        for (repository, number), row in self._rows.items():
            try:
                checkout = self._checkout(repository)
                issue = triage_evidence.read_issue(checkout, repository, number)
            except PreviewError:
                issue = {}
            if (issue.get("state"), issue.get("title")) != row:
                self._gaps[Gap("duplicates", repository, "stale")] = None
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
        try:
            self._grant.authorize(self._assignment, *read)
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

    def _issue(self, repository: str, number: int) -> tuple[list[dict], list[Gap]]:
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
        """Open and closed issues whose titles share a word, matched here and never sent out."""
        wanted = set(triage_evidence.words(" ".join(words)))
        found, gaps = {}, []
        for repository, _ in self._approved.values():
            try:
                listed = triage_evidence.issues(self._checkout(repository), repository)
                for item in listed:
                    identity = (repository, item["number"])
                    shared = len(wanted.intersection(triage_evidence.words(item["title"])))
                    if not shared or identity == self._selected:
                        continue
                    if SENSITIVE_TEXT.search(item["title"]):
                        gaps.append(Gap("duplicates", repository, "sensitive-content"))
                        continue
                    found[identity] = (shared, item)
            except triage_evidence.Unfinished as error:
                gaps.append(Gap("duplicates", repository, error.reason))
            except PreviewError:
                gaps.append(Gap("duplicates", repository, "read-failed"))
        ranked = sorted(found, key=lambda row: (-found[row][0], row[0].casefold(), row[1]))
        gaps += [Gap("duplicates", name, "bound-reached") for name, _ in ranked[CANDIDATE_LIMIT:]]
        evidence = []
        for repository, number in ranked[:CANDIDATE_LIMIT]:
            item = found[repository, number][1]
            row = (item["state"], item["title"])
            if self._rows.setdefault((repository, number), row) != row:
                gaps.append(Gap("duplicates", repository, "stale"))
            evidence.append(
                {
                    "id": f"issue:{repository}#{number}",
                    "state": item["state"],
                    "title": item["title"],
                }
            )
        return evidence, gaps

    def _search_source(self, repository: str, terms: list[str]) -> tuple[list[dict], list[Gap]]:
        revision = self._approved[repository.casefold()][1]
        try:
            checkout = self._checkout(repository)
            excerpts, reasons = triage_sources.search(
                checkout, repository, revision, terms, terms, (".",)
            )
        except PreviewError:
            return [], [Gap("code", repository, "revision-unavailable")]
        if not excerpts and not reasons:
            reasons = ["no-match"]
        evidence = [{"id": triage_evidence.code_id(row), "text": row.text} for row in excerpts]
        return evidence, [Gap("code", repository, reason) for reason in reasons]

    def _source(self, repository: str, path: str, first_line: int) -> tuple[list[dict], list[Gap]]:
        revision = self._approved[repository.casefold()][1]
        try:
            checkout = self._checkout(repository)
            excerpt, total = triage_sources.read_lines(
                checkout, repository, revision, path, first_line
            )
        except triage_evidence.Unfinished as error:
            return [], [Gap("code", repository, error.reason)]
        except PreviewError:
            return [], [Gap("code", repository, "revision-unavailable")]
        item = {"id": triage_evidence.code_id(excerpt), "text": excerpt.text, "lines": total}
        return [item], []
