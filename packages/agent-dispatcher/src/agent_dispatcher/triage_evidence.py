"""Collect one issue's evidence through bounded read-only requests; issue content is only data."""

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .discovery import PreviewError, read, repository_identity, workspace_checkouts
from .queue import route

if TYPE_CHECKING:
    from .triage_sources import Code, Excerpt

PAGE_SIZE = 100
THREAD_PAGES = 10
THREAD_CHARS = 200_000
SEARCH_PAGES = 20
CANDIDATE_LIMIT = 20
LIST_LIMIT = 1000
STOP_WORDS = {"and", "are", "for", "from", "not", "that", "the", "this", "when", "with"}
# A heuristic: it recognises common credential shapes and cannot show that a file holds none.
SENSITIVE_TEXT = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_\w{30,}"
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}|\bsk-[A-Za-z0-9_-]{20,}"
    r"|://[^/\s:@'\"]+:[^/\s@'\"{}$]+@"
    # A literal of letters and digits assigned to a credential's name. Bare values count, as
    # configuration files write them, but not ones that open as a call or an index in code.
    # The repeats are bounded so that a long unbroken line cannot make the scan quadratic.
    r"|(?i:password|passwd|secret|token|api[_-]?key)[\w-]{0,64}[\"']?\s*(?::=|=>|[:=])"
    r"(?:\s*[\"'](?=[^\"'\s]*[0-9])(?=[^\"'\s]*[A-Za-z])[^\"'\s]{8,}[\"']"
    r"|[^\S\n]*(?![\w.]*[(\[{<])(?=[^\"'\s]{0,256}?[0-9])(?=[^\"'\s\\]{0,256}?[A-Za-z])"
    r"[^\"'\s]{8})"
)


class Unfinished(Exception):
    """A source could not be read as far as asked; the reason code is all that may be reported."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Thread:
    # Content stays out of reprs, so a traceback or a log line cannot carry it.
    title: str = field(repr=False)
    body: str = field(repr=False)
    comments: tuple[str, ...] = field(repr=False)


@dataclass(frozen=True)
class Stamp:
    """What can change about an issue, and end its eligibility, without changing its thread."""

    state: str
    labels: tuple[str, ...] = field(repr=False)
    updated_at: str | None


@dataclass(frozen=True)
class Candidate:
    repository: str
    number: int
    state: str
    reason: str


@dataclass(frozen=True)
class Gap:
    source: str
    repository: str
    reason: str


@dataclass(frozen=True)
class Evidence:
    thread: Thread
    candidates: tuple[Candidate, ...]
    gaps: tuple[Gap, ...]
    stamp: Stamp

    @property
    def no_duplicate_found(self) -> bool:
        """Only a search that finished everywhere may say it found nothing."""
        return not self.candidates and not self.gaps


def github(checkout: Path, endpoint: str):
    raw = read(
        ["gh", "api", "--method", "GET", "--hostname", "github.com", endpoint],
        checkout,
    )
    try:
        return json.loads(raw)
    except ValueError as error:
        raise PreviewError("GitHub returned invalid JSON — check gh and retry") from error


def pages(checkout: Path, endpoint: str, limit: int):
    """Yield up to `limit` pages; only an empty page proves there is nothing further."""
    for page in range(1, limit + 2):
        try:
            items = github(checkout, f"{endpoint}&page={page}")
        except PreviewError as error:
            raise Unfinished("read-failed") from error
        if not isinstance(items, list):
            raise Unfinished("read-failed")
        if not items:
            return
        if page > limit:
            raise Unfinished("bound-reached")
        yield items


def words(title: str) -> list[str]:
    return re.findall(r"\w+", title.casefold())


def exact(title: str) -> list[str]:
    # A title of symbols alone has no words, and must not equal every other one.
    return words(title) or title.split()


def match(selected: str, other: str) -> str | None:
    """Why two titles may describe the same work: a lead to check, never a verdict."""
    if exact(selected) == exact(other):
        return "same-title"
    first, second = (
        {word for word in words(title) if len(word) > 2 and word not in STOP_WORDS}
        for title in (selected, other)
    )
    shared = first & second
    if len(shared) >= 2 and 2 * len(shared) >= len(first | second):
        return "similar-title"
    return None


def is_issue(item) -> bool:
    return (
        isinstance(item, dict)
        and type(item.get("number")) is int
        and item["number"] > 0
        and isinstance(item.get("title"), str)
        and item.get("state") in ("open", "closed")
    )


def answered_for(item: dict, repository: str) -> bool:
    """gh follows redirects, so an answer counts only if it names the repository that was asked."""
    url = item.get("repository_url")
    origin = f"https://api.github.com/repos/{repository}"
    return isinstance(url, str) and url.casefold() == origin.casefold()


def issues(checkout: Path, repository: str):
    """Yield every issue of one repository, open and closed, newest first, verified as its own.

    Raises Unfinished when the list cannot be read to its end.
    """
    endpoint = (
        f"repos/{repository}/issues?state=all&sort=created&direction=desc&per_page={PAGE_SIZE}"
    )
    for page in pages(checkout, endpoint, SEARCH_PAGES):
        for item in page:
            if not is_issue(item):
                raise Unfinished("read-failed")
            # A redirected origin would list another repository's issues as its own.
            if not answered_for(item, repository):
                raise Unfinished("unverified-repository")
            if "pull_request" not in item:
                yield item


def every_issue(checkout: Path, repository: str) -> tuple[list[dict], bool]:
    """Every issue of one repository, open and closed, with its text, and whether that is all.

    One request, where the list that issues() reads also holds every pull request. Raises
    Unfinished when it cannot be read or answers for another repository.
    """
    command = ["gh", "issue", "list", "--repo", f"github.com/{repository}", "--state", "all"]
    fields = ["--limit", str(LIST_LIMIT), "--json", "number,title,state,body,url"]
    try:
        listed = json.loads(read([*command, *fields], checkout))
    except (PreviewError, ValueError) as error:
        raise Unfinished("read-failed") from error
    found = []
    for item in listed if isinstance(listed, list) else [None]:
        if not isinstance(item, dict) or not isinstance(item.get("state"), str):
            raise Unfinished("read-failed")
        item = {**item, "state": item["state"].casefold()}
        if not is_issue(item) or not isinstance(item.get("body"), str):
            raise Unfinished("read-failed")
        # A renamed repository answers for the old name too.
        own = f"https://github.com/{repository}/issues/{item['number']}"
        if str(item.get("url")).casefold() != own.casefold():
            raise Unfinished("unverified-repository")
        found.append(item)
    return found, len(found) < LIST_LIMIT


def search(
    repositories: dict, selected: tuple[str, int], title: str
) -> tuple[tuple[Candidate, ...], list[Gap]]:
    """Match titles locally, so that no issue content is ever sent out as a query."""
    found, gaps = {}, []
    for key, (repository, checkout) in repositories.items():
        try:
            for item in issues(checkout, repository):
                identity = (key, item["number"])
                if identity == selected:
                    continue
                if reason := match(title, item["title"]):
                    found[identity] = Candidate(repository, item["number"], item["state"], reason)
        except Unfinished as error:
            gaps.append(Gap("duplicates", repository, error.reason))
    ranked = sorted(
        found.values(),
        key=lambda row: (row.reason != "same-title", row.repository.casefold(), row.number),
    )
    for repository in dict.fromkeys(row.repository for row in ranked[CANDIDATE_LIMIT:]):
        gaps.append(Gap("duplicates", repository, "bound-reached"))
    return tuple(ranked[:CANDIDATE_LIMIT]), gaps


def is_label_list(labels) -> bool:
    return isinstance(labels, list) and all(
        isinstance(label, dict) and isinstance(label.get("name"), str) for label in labels
    )


def read_issue(checkout: Path, repository: str, number: int) -> dict:
    """The selected issue, only if GitHub answers for that exact identity."""
    issue = github(checkout, f"repos/{repository}/issues/{number}")
    if (
        not is_issue(issue)
        or not is_label_list(issue.get("labels", []))
        or not isinstance(issue.get("body"), str | None)
        or not isinstance(issue.get("repository_url"), str)
    ):
        raise PreviewError("GitHub returned an invalid issue — check gh and retry")
    if issue["number"] != number or not answered_for(issue, repository):
        raise PreviewError(
            "the selected issue moved or its repository was renamed — "
            "check origin's URL and run the preview again"
        )
    if "pull_request" in issue:
        raise PreviewError("the selection is a pull request — run the preview again")
    return issue


def read_thread(checkout: Path, repository: str, number: int) -> tuple[Thread, Stamp, list[Gap]]:
    issue = read_issue(checkout, repository, number)
    title, body = issue["title"], issue.get("body") or ""
    comments, gaps = [], []
    size = len(title) + len(body)
    endpoint = f"repos/{repository}/issues/{number}/comments?per_page={PAGE_SIZE}"
    try:
        for page in pages(checkout, endpoint, THREAD_PAGES):
            for comment in page:
                text = comment.get("body") if isinstance(comment, dict) else None
                if not isinstance(text, str):
                    raise Unfinished("read-failed")
                size += len(text)
                if size > THREAD_CHARS:
                    raise Unfinished("bound-reached")
                comments.append(text)
    except Unfinished as error:
        gaps.append(Gap("thread", repository, error.reason))
    labels = tuple(sorted(label["name"] for label in issue.get("labels", [])))
    stamp = Stamp(issue["state"], labels, issue.get("updated_at"))
    return Thread(title, body, tuple(comments)), stamp, gaps


def configured_repositories(root: Path) -> dict[str, tuple[str, Path]]:
    """Each configured repository once, under its casefolded name."""
    repositories = {}
    for checkout in workspace_checkouts(root):
        name = repository_identity(checkout)
        repositories.setdefault(name.casefold(), (name, checkout))
    return repositories


def selected_repository(repositories: dict, repository: str) -> tuple[str, Path]:
    """The configured name and checkout of a repository; no other repository is ever read."""
    if repository.casefold() not in repositories:
        raise PreviewError(
            "the selection is not one of the configured repositories — run the preview again"
        )
    return repositories[repository.casefold()]


def collect(root: Path, repository: str, number: int) -> Evidence:
    """Gather the selected thread and possible duplicates from the configured repositories only.

    Raises PreviewError when there is nothing to investigate; every later shortfall is a gap.
    """
    repositories = configured_repositories(root)
    repository, checkout = selected_repository(repositories, repository)
    thread, stamp, thread_gaps = read_thread(checkout, repository, number)
    candidates, search_gaps = search(repositories, (repository.casefold(), number), thread.title)
    return Evidence(thread, candidates, (*thread_gaps, *search_gaps), stamp)


def revalidate(root: Path, repository: str, number: int, evidence: Evidence) -> None:
    """Read the issue again and refuse the handoff unless it is unchanged and still eligible."""
    repository, checkout = selected_repository(configured_repositories(root), repository)
    thread, stamp, gaps = read_thread(checkout, repository, number)
    earlier = tuple(gap for gap in evidence.gaps if gap.source == "thread")
    if (
        (thread, stamp, tuple(gaps)) != (evidence.thread, evidence.stamp, earlier)
        or stamp.state != "open"
        or route(set(stamp.labels))[0] != "triage"
    ):
        raise PreviewError(
            f"{repository}#{number} changed, closed, stopped being eligible or could not be "
            "confirmed unchanged, so this investigation is discarded — run triage-one again"
        )


@dataclass(frozen=True)
class Packet:
    """The bounded model input: screened sources, references and gaps. Not permission to send it."""

    repository: str
    number: int
    thread: Thread | None
    candidates: tuple[Candidate, ...]
    no_duplicate_found: bool
    excerpts: tuple["Excerpt", ...]
    gaps: tuple[Gap, ...]


def packet(repository: str, number: int, evidence: Evidence, code: "Code") -> Packet:
    """Withhold the whole thread if any part of it looks like it holds a credential.

    The source collector has already left out the files that failed its own screen.
    """
    thread, withheld = evidence.thread, ()
    if any(SENSITIVE_TEXT.search(part) for part in (thread.title, thread.body, *thread.comments)):
        thread, withheld = None, (Gap("thread", repository, "sensitive-content"),)
    return Packet(
        repository,
        number,
        thread,
        evidence.candidates,
        evidence.no_duplicate_found,
        code.excerpts,
        (*withheld, *evidence.gaps, *code.gaps),
    )


def report(built: Packet) -> dict:
    """References and coverage only, named field by field so that no content can come along."""
    return {
        "candidate": {"repository": built.repository, "number": built.number},
        "thread": "withheld" if built.thread is None else "included",
        "duplicates": [
            {
                "repository": row.repository,
                "number": row.number,
                "state": row.state,
                "reason": row.reason,
            }
            for row in built.candidates
        ],
        "no_duplicate_found": built.no_duplicate_found,
        "code": [
            {
                "repository": row.repository,
                "revision": row.revision,
                "path": row.path,
                "first_line": row.first_line,
                "last_line": row.last_line,
            }
            for row in built.excerpts
        ],
        "gaps": [
            {"source": gap.source, "repository": gap.repository, "reason": gap.reason}
            for gap in built.gaps
        ],
        "complete": not built.gaps,
    }


def code_id(excerpt: "Excerpt") -> str:
    """The citation of a source excerpt: repository, revision, path and lines."""
    return (
        f"code:{excerpt.repository}@{excerpt.revision}:{excerpt.path}:"
        f"{excerpt.first_line}-{excerpt.last_line}"
    )


def model_input(built: Packet) -> dict:
    """The packet as a worker reads it: each piece of evidence under the id a proposal cites."""
    evidence = []
    if built.thread is not None:
        evidence.append(
            {
                "id": "thread",
                "title": built.thread.title,
                "body": built.thread.body,
                "comments": list(built.thread.comments),
            }
        )
    evidence += [
        {"id": f"duplicate:{row.repository}#{row.number}", "state": row.state, "reason": row.reason}
        for row in built.candidates
    ]
    evidence += [{"id": code_id(row), "text": row.text} for row in built.excerpts]
    return {
        "issue": {"repository": built.repository, "number": built.number},
        "evidence": evidence,
        "gaps": [asdict(gap) for gap in built.gaps],
        "no_duplicate_found": built.no_duplicate_found,
    }
