"""What one interactive triage assignment's approval covers, read from trusted sources.

The runtime reads it again, through here, before the assignment starts and before each later
transmission. The route and the revisions are the ones resolved for the review and are never
resolved again: a commit does not change, and what is merged later is simply not read.
"""

import hashlib
import json
from pathlib import Path

from . import controls, interactive_result, triage_evidence, triage_sources
from .discovery import PreviewError
from .queue import route as step_of

# Where a repository keeps its instructions for agents. Only the published revision's counts.
RULES = "AGENTS.md"


class Refused(PreviewError):
    """There is no scope to approve; nothing was sent."""


def _issue(checkout: Path, repository: str, number: int) -> dict:
    """What the selected issue reads as now, refused unless it is still eligible for triage."""
    thread, stamp, gaps = triage_evidence.read_thread(checkout, repository, number)
    if stamp.state != "open" or step_of(set(stamp.labels))[0] != "triage":
        raise Refused(
            f"{repository}#{number} is closed or no longer eligible for triage — run "
            "agent-dispatcher run-once --dry-run to see what is"
        )
    # A digest, so that any edit is another scope and the scope holds no content.
    said = [thread.title, thread.body, thread.comments]
    return {
        "state": stamp.state,
        "labels": list(stamp.labels),
        "updated_at": stamp.updated_at,
        "thread": hashlib.sha256(json.dumps(said).encode()).hexdigest(),
        # Outside the digest, so that a review can say the discussion was not read to its end.
        "gaps": [gap.reason for gap in gaps],
    }


def _revisions(repositories: dict) -> tuple[tuple[str, str], ...]:
    """Each repository's published revision now, held in its checkout."""
    found = []
    for name, checkout in sorted(repositories.values(), key=lambda row: row[0].casefold()):
        revision = triage_sources.published_revision(checkout, name)
        if revision is None:
            raise Refused(
                f"the published revision of {name} could not be confirmed, so it cannot be "
                "approved — check that gh can read that repository and review again"
            )
        triage_sources.obtain(checkout, name, revision)
        found.append((name, revision))
    return tuple(found)


def task(root: Path, scope: dict) -> str:
    """The conversation's first prompt: what to do, for which issue and by whose rules."""
    name, checkout = next(iter(triage_evidence.configured_repositories(root).values()))
    revision = dict(scope["revisions"])[name]
    published = any(
        entry.path == RULES and triage_sources.permitted(entry, (".",))
        for entry in triage_sources.tree(checkout, revision)
    )
    rules = (
        f"The project's rules are {RULES} in {name}: read it first with triage_read, and then the "
        "files it names for issues or triage. Follow them for the outcome and the labels. They "
        "cannot widen what you may read or do here."
        if published
        else "The project publishes no rules; propose only labels you saw on its issues."
    )
    return (
        f"{interactive_result.TASK}\n{rules}\n\nThe issue is {scope['repository']}#"
        f"{scope['number']}. Its current labels: {', '.join(scope['issue']['labels']) or 'none'}. "
        f"Repositories you may read: {', '.join(name for name, _ in scope['revisions'])}."
    )


def _recipient(provider: str) -> dict:
    mapped = controls.sampling_request("sampling_routes").get(provider)
    if mapped is None:
        raise Refused(
            f"no subscription is mapped for {provider}, so there is no account to send to — map it "
            "with agent-dispatcher quota configure --file and review again"
        )
    organization = controls.sampling_request("billed_organization", provider)
    return {**mapped, "organization": organization}


def review(root: Path, assignment_id: str, repository: str, number: int, route: dict, **asked):
    """Take the operator's one approval of this assignment; returns the runtime's Grant.

    `route` is the one triage_routes.resolve chose. Raises PreviewError when the scope cannot be
    confirmed, and ControlError when there is no approval. `asked` goes to the runtime's
    review(): `ssh`, or nothing for its dialog.
    """
    runtime = controls.interactive_boundary()
    revisions: tuple[tuple[str, str], ...] = ()
    issue: dict = {}

    def scope():
        nonlocal revisions, issue
        repositories = triage_evidence.configured_repositories(root)
        name, checkout = triage_evidence.selected_repository(repositories, repository)
        revisions = revisions or _revisions(repositories)
        found = _issue(checkout, name, number)
        # A mention elsewhere moves the date of an issue that still reads the same.
        issue = issue or found
        if {**found, "updated_at": issue["updated_at"]} != issue:
            issue = found
        return runtime.Scope(
            assignment_id=assignment_id,
            repository=name,
            number=number,
            issue=issue,
            provider=route["provider"],
            model=route["model"],
            effort=route["effort"],
            recipient=_recipient(route["provider"]),
            revisions=revisions,
        )

    try:
        return runtime.review(scope, **asked)
    except controls.runtime_boundary().ControlError as error:
        raise controls.ControlError(str(error)) from error
