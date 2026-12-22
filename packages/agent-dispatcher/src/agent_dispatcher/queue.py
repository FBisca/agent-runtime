"""Read-only proposals from current issue labels."""

READY_STEPS = {
    "ready-to-plan": "planning",
    "ready-to-build": "build-eligibility-check",
    "verify": "release-verification",
}
WAITING_STATUSES = {"building", "plan-review", "ready-to-review", "backlog"}
CANDIDATE_ORDER = {
    "release-verification": 0,
    "triage": 1,
    "build-eligibility-check": 2,
    "planning": 3,
    "backlog-reassessment": 4,
}


def route(labels: set[str]) -> tuple[str, str]:
    for pause in ("blocked", "needs-decision"):
        if pause in labels:
            return "waiting", pause
    statuses = {label for label in labels if label.startswith("status:")}
    if len(statuses) > 1:
        return "inspect", "conflicting-statuses"
    for status, step in READY_STEPS.items():
        if f"status:{status}" in labels:
            return step, status
    if "status:backlog" in labels:
        types = labels & {"bug", "debt", "chore", "feature", "docs"}
        if not types:
            return "inspect", "missing-backlog-type"
        if len(types) > 1:
            return "inspect", "conflicting-backlog-types"
        if types <= {"bug", "debt", "chore"}:
            return "backlog-reassessment", "backlog"
    for status in WAITING_STATUSES:
        if f"status:{status}" in labels:
            return "waiting", status
    if statuses:
        return "inspect", "unsupported-status"
    return "triage", "no-status"


def preview(issues: list[dict], step: str | None = None) -> dict:
    rows = []
    for issue in sorted(
        issues,
        key=lambda issue: (
            issue.get("created_at", ""),
            issue["repository"].casefold(),
            issue["number"],
        ),
    ):
        routed, reason = route({label["name"] for label in issue.get("labels", [])})
        rows.append(
            {
                "repository": issue["repository"],
                "number": issue["number"],
                "step": routed,
                "reason": reason,
            }
        )
    # A step narrows only the selection: the rows stay the general queue, still oldest first.
    eligible = CANDIDATE_ORDER if step is None else {step}
    first = min(
        (row for row in rows if row["step"] in eligible),
        key=lambda row: CANDIDATE_ORDER[row["step"]],
        default=None,
    )
    return {"rows": rows, "first_candidate": first}
