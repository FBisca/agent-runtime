"""Read-only proposals from current issue labels."""

READY_STEPS = {
    "ready-to-plan": "planning",
    "ready-to-build": "build-eligibility-check",
    "verify": "release-verification",
}
WAITING_STATUSES = {"building", "plan-review", "ready-to-review", "backlog"}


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
    for status in WAITING_STATUSES:
        if f"status:{status}" in labels:
            return "waiting", status
    if statuses:
        return "inspect", "unsupported-status"
    return "triage", "no-status"


def preview(issues: list[dict]) -> dict:
    rows = []
    for issue in issues:
        step, reason = route({label["name"] for label in issue.get("labels", [])})
        rows.append(
            {
                "repository": issue["repository"],
                "number": issue["number"],
                "step": step,
                "reason": reason,
            }
        )
    first = next((row for row in rows if row["step"] not in {"waiting", "inspect"}), None)
    return {"rows": rows, "first_candidate": first}
