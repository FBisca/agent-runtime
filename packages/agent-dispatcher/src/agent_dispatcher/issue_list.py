"""Every open issue of the configured repositories, for the operator to choose one."""

from datetime import datetime
from pathlib import Path

from . import interactive_result, planning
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


def read(workspace: str) -> list[dict]:
    """The open issues, by repository, then in the order of STATES, then the newest first."""
    snapshot = read_snapshot(Path(workspace))
    rows = preview(snapshot, "triage", interactive_result.investigated())["rows"]
    reasons = {(row["repository"], row["number"]): row["reason"] for row in rows}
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
                "said": _said(issue.get("body") or ""),
                "created_at": issue.get("created_at") or "",
                "plan_with": planners[name] if reason == "ready-to-plan" else [],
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


def matching(issues: list[dict], typed: str, repository: str = "") -> list[dict]:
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
        and holds(f"#{issue['number']}", issue["title"], *issue["labels"], issue["word"])
    ]
    return sorted(
        found, key=lambda issue: (bool(rank(issue)), issue["repository"].casefold(), rank(issue))
    )


def age(issue: dict, now: float) -> str:
    try:
        began = datetime.fromisoformat(issue["created_at"]).timestamp()
    except ValueError:
        return ""
    days = int(max(now - began, 0) // 86400)
    return "today" if not days else "1 day old" if days == 1 else f"{days} days old"
