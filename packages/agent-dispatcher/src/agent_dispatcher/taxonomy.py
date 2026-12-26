"""An opted-in workspace's issue classification. Neither a status nor permission to start."""

import json
from pathlib import Path

from . import triage_sources
from .discovery import PreviewError, read

KINDS = {"bug": "Bug", "feature": "Feature", "debt": "Task", "docs": "Task", "chore": "Task"}
EFFORT = ("Low", "Medium", "High")
IMPACT = {"impact:low", "impact:medium", "impact:high"}
NEEDS = {"needs:product", "needs:visual", "needs:prototype", "needs:approach"}
ATTENTION = NEEDS | {"independent"}


QUERY = """query($owner:String!, $repo:String!, $number:Int!) {
  repository(owner:$owner, name:$repo) {
    issueTypes(first:100) { nodes { id name } }
    issueFields(first:100) { nodes { ... on IssueFieldSingleSelect { name options { name } } } }
    issue(number:$number) {
      id number state repository { nameWithOwner }
      viewerCanType viewerCanSetFields issueType { name }
      issueFieldValues(first:100) {
        pageInfo { hasNextPage }
        nodes { ... on IssueFieldSingleSelectValue { name field { ... on IssueFieldSingleSelect { name } } } }
      }
    }
  }
}"""


def enabled(root: Path, revision: str) -> bool:
    """Only the workspace's published policy opts in, never the guest, issue or working tree."""
    for entry in triage_sources.tree(root, revision):
        if entry.path == "company/issues.md" and triage_sources.permitted(entry, (".",)):
            if entry.size > triage_sources.FILE_BYTES:
                raise PreviewError("issue policy too large — shorten company/issues.md")
            (policy,) = triage_sources.contents(root, [entry])
            return b"<!-- dispatcher:issue-taxonomy-v1 -->" in policy.splitlines()
    return False


def current(checkout: Path, repository: str, number: int) -> dict:
    """Read native values and repository-specific type IDs. Never treat a partial read as unset."""
    owner, repo = repository.split("/")
    raw = read(
        [
            "gh",
            "api",
            "graphql",
            "--hostname",
            "github.com",
            "-f",
            f"query={QUERY}",
            "-f",
            f"owner={owner}",
            "-f",
            f"repo={repo}",
            "-F",
            f"number={number}",
        ],
        checkout,
    )
    try:
        answer = json.loads(raw)
        project = answer["data"]["repository"]
        issue = project["issue"]
        values = issue["issueFieldValues"]
        types = {row["name"]: row["id"] for row in project["issueTypes"]["nodes"]}
        (field,) = [f for f in project["issueFields"]["nodes"] if f.get("name") == "Effort"]
        if (
            answer.get("errors")
            or issue["repository"]["nameWithOwner"].casefold() != repository.casefold()
            or issue["number"] != number
            or issue["state"] != "OPEN"
            or issue["viewerCanType"] is not True
            or issue["viewerCanSetFields"] is not True
            or values["pageInfo"]["hasNextPage"] is not False
            or not set(EFFORT) <= {option["name"] for option in field["options"]}
            or not all(types[kind] for kind in KINDS.values())
            or not issue["id"]
        ):
            raise ValueError
        efforts = [v["name"] for v in values["nodes"] if v.get("field", {}).get("name") == "Effort"]
        (effort,) = efforts or [None]
        kind = issue["issueType"]["name"] if issue["issueType"] is not None else None
        if kind not in (*KINDS.values(), None) or effort not in (*EFFORT, None):
            raise ValueError
        return {"id": issue["id"], "types": types, "type": kind, "effort": effort}
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise PreviewError(
            "cannot confirm this open issue's type and Effort — check GitHub access and fields"
        ) from error


def obsolete(had: tuple[str, ...], labels: list[str], kind: str) -> list[str]:
    """Only withdraw known labels superseded by this assessment. Pauses are never withdrawn."""
    wanted = set(labels)
    replace = {name for name, old in KINDS.items() if old != kind}
    replace.add("independent")  # independence must be affirmed on each assessment
    for group in (IMPACT, ATTENTION, {"debt", "chore", "docs"}):
        if group & wanted:
            replace.update(group)
    return sorted((replace & set(had)) - wanted)


def changes(native: dict, assessment: dict) -> dict:
    patch = {}
    if native["type"] != assessment["type"]:
        patch["issueTypeId"] = native["types"][assessment["type"]]
    if native["effort"] != assessment["effort"]:
        patch["issueFieldUpdates"] = [
            {"fieldName": "Effort", "operation": "SET", "value": assessment["effort"]}
        ]
    return patch


def valid(assessment, labels: list[str], step: str) -> bool:
    """Only these fields and combinations may cross from a proposal to a GitHub change."""
    if not isinstance(assessment, dict) or set(assessment) != {"type", "effort"}:
        return False
    kind = assessment["type"]
    if kind not in KINDS.values() or assessment["effort"] not in EFFORT:
        return False
    names = set(labels)
    subtypes = names.intersection(KINDS)
    if len(subtypes) > 1 or any(KINDS[label] != kind for label in subtypes):
        return False
    if len(names & IMPACT) > 1:
        return False
    if "independent" in names and names & (NEEDS | {"blocked", "needs-decision"}):
        return False
    if "needs:product" in names and "needs-decision" not in names:
        return False
    if "needs-decision" in names:
        question, _, advice = step.partition("?")
        if not question.strip() or not advice.strip():
            return False
    return not (
        names & {"needs-decision", "blocked"} and any(name.startswith("status:") for name in names)
    )
