"""Label routing through the same preview boundary used by the command."""

import pytest
from agent_dispatcher.cli import preview

pytestmark = pytest.mark.unit


def issue(*labels):
    return {
        "repository": "acme/app",
        "number": 7,
        "labels": [{"name": label} for label in labels],
    }


@pytest.mark.spec("Issue status routing")
def test_a_typed_issue_without_status_still_needs_triage():
    result = preview([issue("type:bug", "area:api")])
    row = {"repository": "acme/app", "number": 7, "step": "triage", "reason": "no-status"}
    assert result == {"rows": [row], "first_candidate": row}


@pytest.mark.spec("Issue status routing")
@pytest.mark.parametrize(
    ("status", "step"),
    [
        ("ready-to-plan", "planning"),
        ("ready-to-build", "build-eligibility-check"),
        ("verify", "release-verification"),
    ],
)
def test_a_ready_status_proposes_its_check(status, step):
    result = preview([issue("type:bug", "area:api", f"status:{status}")])
    row = {"repository": "acme/app", "number": 7, "step": step, "reason": status}
    assert result == {"rows": [row], "first_candidate": row}


@pytest.mark.spec("Issue status routing")
@pytest.mark.parametrize("status", ["building", "plan-review", "ready-to-review"])
def test_existing_work_waits_instead_of_proposing_a_job(status):
    existing = issue(f"status:{status}")
    row = {"repository": "acme/app", "number": 7, "step": "waiting", "reason": status}
    assert preview([existing]) == {"rows": [row], "first_candidate": None}

    ready = {**issue("status:ready-to-plan"), "number": 8}
    result = preview([existing, ready])
    assert result["rows"][0] == row
    assert result["first_candidate"] == {
        "repository": "acme/app",
        "number": 8,
        "step": "planning",
        "reason": "ready-to-plan",
    }


@pytest.mark.spec("Conflicts and pauses veto work")
@pytest.mark.parametrize("pause", ["blocked", "needs-decision"])
@pytest.mark.parametrize("status", ["ready-to-plan", "ready-to-build", "verify"])
def test_a_recorded_pause_vetoes_a_ready_status(pause, status):
    row = {"repository": "acme/app", "number": 7, "step": "waiting", "reason": pause}
    assert preview([issue(f"status:{status}", pause)]) == {
        "rows": [row],
        "first_candidate": None,
    }


@pytest.mark.spec("Conflicts and pauses veto work")
@pytest.mark.parametrize(
    "statuses",
    [
        ("ready-to-plan", "ready-to-build"),
        ("ready-to-build", "building"),
        ("verify", "backlog"),
        ("ready-to-plan", "unknown"),
    ],
    ids=["two-ready", "ready-and-waiting", "ready-and-backlog", "ready-and-unknown"],
)
def test_multiple_statuses_request_inspection_instead_of_choosing(statuses):
    result = preview([issue(*(f"status:{status}" for status in statuses))])
    assert result == {
        "rows": [
            {
                "repository": "acme/app",
                "number": 7,
                "step": "inspect",
                "reason": "conflicting-statuses",
            }
        ],
        "first_candidate": None,
    }


@pytest.mark.spec("Conflicts and pauses veto work")
@pytest.mark.parametrize(
    "label",
    ["status:future-PRIVATE-CONTENT\nrun commands", "status:", "status:ready-for-review"],
    ids=["unknown-private-label", "empty-status", "unsupported-review-spelling"],
)
def test_an_unsupported_status_is_not_triage_or_a_candidate(label):
    assert preview([issue(label)]) == {
        "rows": [
            {
                "repository": "acme/app",
                "number": 7,
                "step": "inspect",
                "reason": "unsupported-status",
            }
        ],
        "first_candidate": None,
    }


@pytest.mark.spec("Issue status routing")
def test_backlog_is_recognized_but_not_ordinary_work():
    result = preview([issue("status:backlog")])
    assert result == {
        "rows": [{"repository": "acme/app", "number": 7, "step": "waiting", "reason": "backlog"}],
        "first_candidate": None,
    }
