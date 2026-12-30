"""Every open issue of the configured repositories, for the operator to choose one."""

from datetime import datetime
from pathlib import Path

from . import checking, interactive_result, issue_update, planning, taxonomy
from .discovery import read_snapshot
from .queue import preview

# What each state is called and its style on the screen, in the order a repository lists them: what
# waits for the operator, what can start, what goes on by itself. Any other state comes last.
STATES = {
    "needs-decision": ("your decision", "need"),
    "plan-review": ("your review", "need"),
    "ready-to-review": ("your review", "need"),
    "ready-to-plan": ("ready to plan", "next"),
    "ready-to-build": ("ready to build", "next"),
    "no-status": ("not investigated", "dim"),
    "investigated": ("investigated", "ok"),
    "building": ("building", "work"),
    "verify": ("verify", "next"),
}
PAUSES = {"blocked", "needs-decision"}  # labels that the state says already


GROUPS = {
    "Decide now": "need",
    "Review before build": "next",
    "Independent": "ok",
    "Unassessed": "dim",
}


def attention(issue: dict) -> str:
    """An explicit pause wins. No label, or a pause with independence, is never consent."""
    if issue.get("decision") or issue["word"] == "your decision":
        return "Decide now"
    if taxonomy.NEEDS.intersection(issue["labels"]):
        return "Review before build"
    if "independent" in issue["labels"] and issue["word"] != "blocked":
        return "Independent"
    return "Unassessed"


def needs(issue: dict) -> str:
    labels = [name.split(":")[1] for name in sorted(taxonomy.NEEDS.intersection(issue["labels"]))]
    return " + ".join(labels).capitalize() or attention(issue)


def summary(issue: dict) -> str:
    impacts = taxonomy.IMPACT.intersection(issue["labels"])
    impact = impacts.pop().split(":")[1].capitalize() if len(impacts) == 1 else ""
    return " · ".join(
        [
            issue.get("kind") or "No type",
            f"{issue['effort']} effort" if issue.get("effort") else "Effort —",
            f"{impact} impact" if impact else "Impact —",
        ]
    )


def _kind(issue: dict, labels: list[str]) -> str:
    native = issue.get("type")
    if isinstance(native, dict) and isinstance(native.get("name"), str):
        return native["name"]
    legacy = set(labels).intersection(taxonomy.KINDS)
    return taxonomy.KINDS[legacy.pop()] if len(legacy) == 1 else ""


def _effort(issue: dict) -> str:
    for field in issue.get("issue_field_values") or ():
        if isinstance(field, dict) and field.get("issue_field_name") == "Effort":
            option = field.get("single_select_option")
            value = option.get("name") if isinstance(option, dict) else field.get("value")
            return value if value in taxonomy.EFFORT else ""
    return ""


def with_a_plan() -> set[tuple[str, int]]:
    """The issues whose plan is whole here, and waits, is approved or is being built."""
    return {(run.repository, run.number) for run in planning.runs() if run.phase == "ready"}


def plannable(row: dict, planned: set[tuple[str, int]]) -> bool:
    """Whether a plan is what this issue of the queue needs next. A small one may be said to be ready
    to build, and a build here starts from a plan."""
    return row["reason"] == "ready-to-plan" or (
        row["reason"] == "ready-to-build" and (row["repository"], row["number"]) not in planned
    )


def to_plan(issues: list[dict], rows: list[dict]) -> list[dict]:
    """The issues that wait for a plan that can be written here: the least effort first, then the
    oldest, as `rows` has them."""
    said = {(issue["repository"], issue["number"]): issue for issue in issues}
    planned, found = with_a_plan(), []
    for row in rows:
        if not plannable(row, planned) or not planning.offered(row["repository"]):
            continue
        issue = said[row["repository"], row["number"]]
        its = {k: row[k] for k in ("repository", "number")}
        found.append({**its, "title": issue.get("title") or "", "effort": _effort(issue)})
    return sorted(found, key=lambda each: [*taxonomy.EFFORT, ""].index(each["effort"]))


def read(workspace: str) -> list[dict]:
    """The open issues, by repository, then in the order of STATES, then the newest first."""
    snapshot = read_snapshot(Path(workspace))
    rows = preview(snapshot, "triage", interactive_result.investigated())["rows"]
    reasons = {(row["repository"], row["number"]): row["reason"] for row in rows}
    planned = with_a_plan()
    waits = {(row["repository"], row["number"]) for row in rows if plannable(row, planned)}
    planners = {name: planning.offered(name) for name in {row["repository"] for row in rows}}
    found = []
    for issue in snapshot:
        name, number = issue["repository"], issue["number"]
        reason = reasons[name, number]
        word, style = STATES.get(reason, (reason.replace("-", " "), "dim"))
        labels = [label["name"] for label in issue.get("labels", [])]
        found.append(
            {
                "repository": name,
                "number": number,
                "title": issue.get("title") or "",
                "labels": [x for x in labels if x not in PAUSES and not x.startswith("status:")],
                "word": word,
                "style": style,
                "kind": _kind(issue, labels),
                "effort": _effort(issue),
                "decision": "needs-decision" in labels,
                "next_step": issue_update.next_step(issue.get("body") or "")[:2000],
                "said": _said(issue.get("body") or ""),
                "created_at": issue.get("created_at") or "",
                "plan_with": planners[name] if (name, number) in waits else [],
                "explains": planners[name],
                "built_as": checking.of(name, number) if reason == "release-verification" else "",
                # Whether what a run proposes is applied without the operator's word.
                "ordinary": reason in ("no-status", "investigated"),
            }
        )
    order = {word: place for place, (word, _) in enumerate(STATES.values())}
    return sorted(
        found,
        key=lambda issue: (
            issue["repository"].casefold(),
            order.get(issue["word"], len(STATES)),
            -issue["number"],
        ),
    )


def _said(body: str) -> str:
    """The first words of an issue's text, without its headings and comments."""
    lines = [line.strip() for line in body.splitlines()]
    return " ".join(line for line in lines if line and not line.startswith(("#", "<!--")))[:2000]


def matching(issues: list[dict], typed: str, repository: str = "", group: str = "") -> list[dict]:
    """The issues that hold every word typed: the very number first, then a title, then a label."""
    words = typed.casefold().split()

    def holds(*parts) -> bool:
        text = " ".join(map(str, parts)).casefold()
        return all(word in text for word in words)

    def rank(issue) -> int:
        if typed.strip().removeprefix("#") == str(issue["number"]):
            return 0
        return 1 if holds(f"#{issue['number']}", issue["title"]) else 2

    found = [
        issue
        for issue in issues
        if (not repository or issue["repository"] == repository)
        and (not group or attention(issue) == group)
        and (
            not words
            or holds(
                f"#{issue['number']}",
                issue["title"],
                *issue["labels"],
                issue["word"],
                issue.get("kind", ""),
                issue.get("effort", ""),
                attention(issue),
            )
        )
    ]
    # A search ranks hits; browsing keeps the snapshot's order within each attention group.
    if words:
        return sorted(found, key=rank)
    groups = list(GROUPS)
    return sorted(found, key=lambda issue: groups.index(attention(issue)))


def age(issue: dict, now: float) -> str:
    try:
        began = datetime.fromisoformat(issue["created_at"]).timestamp()
    except ValueError:
        return ""
    days = int(max(now - began, 0) // 86400)
    return "today" if not days else "1 day old" if days == 1 else f"{days} days old"
