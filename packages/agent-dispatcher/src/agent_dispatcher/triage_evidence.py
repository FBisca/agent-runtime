"""Collect one issue's evidence through bounded read-only requests; issue content is only data."""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .discovery import PreviewError, read, repository_identity, workspace_checkouts

PAGE_SIZE = 100
THREAD_PAGES = 10
THREAD_CHARS = 200_000
SEARCH_PAGES = 20
CANDIDATE_LIMIT = 20
STOP_WORDS = {"and", "are", "for", "from", "not", "that", "the", "this", "when", "with"}


class Unfinished(Exception):
    """A list could not be read to its end; the reason code is all that may be reported."""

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


def search(
    repositories: dict, selected: tuple[str, int], title: str
) -> tuple[tuple[Candidate, ...], list[Gap]]:
    """Match titles locally, so that no issue content is ever sent out as a query."""
    found, gaps = {}, []
    for key, (repository, checkout) in repositories.items():
        endpoint = (
            f"repos/{repository}/issues?state=all&sort=created&direction=desc&per_page={PAGE_SIZE}"
        )
        try:
            for page in pages(checkout, endpoint, SEARCH_PAGES):
                for item in page:
                    if not is_issue(item):
                        raise Unfinished("read-failed")
                    identity = (key, item["number"])
                    if "pull_request" in item or identity == selected:
                        continue
                    if reason := match(title, item["title"]):
                        found[identity] = Candidate(
                            repository, item["number"], item["state"], reason
                        )
        except Unfinished as error:
            gaps.append(Gap("duplicates", repository, error.reason))
    ranked = sorted(
        found.values(),
        key=lambda row: (row.reason != "same-title", row.repository.casefold(), row.number),
    )
    for repository in dict.fromkeys(row.repository for row in ranked[CANDIDATE_LIMIT:]):
        gaps.append(Gap("duplicates", repository, "bound-reached"))
    return tuple(ranked[:CANDIDATE_LIMIT]), gaps


def read_issue(checkout: Path, repository: str, number: int) -> dict:
    """The selected issue, only if GitHub answers for that exact identity."""
    issue = github(checkout, f"repos/{repository}/issues/{number}")
    if (
        not is_issue(issue)
        or not isinstance(issue.get("body"), str | None)
        or not isinstance(issue.get("repository_url"), str)
    ):
        raise PreviewError("GitHub returned an invalid issue — check gh and retry")
    # gh follows the redirect of a moved issue, so the answer names where it came from.
    origin = f"https://api.github.com/repos/{repository}"
    if issue["number"] != number or issue["repository_url"].casefold() != origin.casefold():
        raise PreviewError(
            "the selected issue moved or its repository was renamed — "
            "check origin's URL and run the preview again"
        )
    if "pull_request" in issue:
        raise PreviewError("the selection is a pull request — run the preview again")
    return issue


def read_thread(checkout: Path, repository: str, number: int) -> tuple[Thread, list[Gap]]:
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
    return Thread(title, body, tuple(comments)), gaps


def configured_repositories(root: Path) -> dict[str, tuple[str, Path]]:
    """Each configured repository once, under its casefolded name."""
    repositories = {}
    for checkout in workspace_checkouts(root):
        name = repository_identity(checkout)
        repositories.setdefault(name.casefold(), (name, checkout))
    return repositories


def collect(root: Path, repository: str, number: int) -> Evidence:
    """Gather the selected thread and possible duplicates from the configured repositories only.

    Raises PreviewError when there is nothing to investigate; every later shortfall is a gap.
    """
    repositories = configured_repositories(root)
    if repository.casefold() not in repositories:
        raise PreviewError(
            "the selection is not one of the configured repositories — run the preview again"
        )
    repository, checkout = repositories[repository.casefold()]
    thread, thread_gaps = read_thread(checkout, repository, number)
    candidates, search_gaps = search(repositories, (repository.casefold(), number), thread.title)
    return Evidence(thread, candidates, (*thread_gaps, *search_gaps))
