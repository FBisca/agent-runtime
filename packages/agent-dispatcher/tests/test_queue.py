"""Label routing through the same preview boundary used by the command."""

from datetime import datetime, timezone
from itertools import permutations

import pytest
from agent_dispatcher.cli import preview

pytestmark = pytest.mark.unit


def issue(*labels, repository="acme/app", number=7, created_at="2026-01-01T00:00:00Z"):
    return {
        "repository": repository,
        "number": number,
        "created_at": created_at,
        "labels": [{"name": label} for label in labels],
    }


@pytest.mark.spec("One issue triage selection")
@pytest.mark.parametrize(
    ("changed", "step"),
    [
        ("2026-01-02T00:00:00Z", "waiting"),
        ("2026-01-02T00:00:09Z", "waiting"),
        ("2026-01-02T00:00:11Z", "triage"),
        (None, "triage"),
        ("unreadable", "triage"),
    ],
    ids=["unchanged", "changed-by-the-run", "changed-since", "not-said", "damaged"],
)
def test_an_investigated_issue_waits_until_something_on_it_changes(changed, step):
    first = {**issue("bug", repository="Acme/App"), "updated_at": changed}
    second = issue("bug", number=8, created_at="2026-01-03T00:00:00Z")
    done = datetime(2026, 1, 2, 0, 0, 10, tzinfo=timezone.utc).timestamp()

    result = preview([first, second], "triage", {("acme/app", 7): done})

    assert [row["step"] for row in result["rows"]] == [step, "triage"]
    assert result["first_candidate"]["number"] == (8 if step == "waiting" else 7)
    if step == "waiting":
        assert result["rows"][0]["reason"] == "investigated"


@pytest.mark.spec("One issue triage selection")
def test_an_investigated_issue_with_a_status_goes_on_as_its_status_says():
    ready = {**issue("bug", "status:verify"), "updated_at": "2026-01-01T00:00:00Z"}
    assert preview([ready], None, {("acme/app", 7): 9e9})["first_candidate"]["step"] == (
        "release-verification"
    )


@pytest.mark.spec("Issue status routing")
def test_a_typed_issue_without_status_still_needs_triage():
    result = preview([issue("bug", "area:api")])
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
    result = preview([issue("bug", "area:api", f"status:{status}")])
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
@pytest.mark.parametrize("status", ["ready-to-plan", "ready-to-build", "verify", "backlog"])
def test_a_recorded_pause_vetoes_a_ready_status(pause, status):
    row = {"repository": "acme/app", "number": 7, "step": "waiting", "reason": pause}
    assert preview([issue(f"status:{status}", "bug", pause)]) == {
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


@pytest.mark.spec("Reproducible queue order")
def test_candidate_classes_rank_verification_triage_build_checks_then_planning():
    candidates = [
        issue("status:ready-to-plan", number=1, created_at="2026-01-01T00:00:00Z"),
        issue("status:ready-to-build", number=2, created_at="2026-01-02T00:00:00Z"),
        issue("bug", number=3, created_at="2026-01-03T00:00:00Z"),
        issue("status:verify", number=4, created_at="2026-01-04T00:00:00Z"),
    ]
    for response in permutations(candidates):
        remaining = list(response)
        for number, step, reason in [
            (4, "release-verification", "verify"),
            (3, "triage", "no-status"),
            (2, "build-eligibility-check", "ready-to-build"),
            (1, "planning", "ready-to-plan"),
        ]:
            first = preview(remaining)["first_candidate"]
            assert first == {
                "repository": "acme/app",
                "number": number,
                "step": step,
                "reason": reason,
            }
            remaining = [entry for entry in remaining if entry["number"] != number]


@pytest.mark.spec("Reproducible queue order")
def test_oldest_candidate_wins_then_repository_then_numeric_issue_number():
    candidates = [
        issue(number=1, created_at="2026-01-03T00:00:00Z"),
        issue(repository="acme/z", number=1),
        issue(number=10),
        issue(number=2),
        issue(number=3, created_at="2026-01-02T00:00:00Z"),
    ]
    expected = [("acme/app", 2), ("acme/app", 10), ("acme/z", 1), ("acme/app", 3), ("acme/app", 1)]
    for response in permutations(candidates):
        remaining = list(response)
        for repository, number in expected:
            first = preview(remaining)["first_candidate"]
            assert first == {
                "repository": repository,
                "number": number,
                "step": "triage",
                "reason": "no-status",
            }
            remaining = [
                entry
                for entry in remaining
                if (entry["repository"], entry["number"]) != (repository, number)
            ]


@pytest.mark.spec("One issue triage selection")
def test_triage_selection_takes_the_oldest_no_status_issue_without_reordering_the_queue():
    candidates = [
        issue("status:verify", number=4, created_at="2025-01-01T00:00:00Z"),
        issue(number=1, created_at="2026-01-02T00:00:00Z"),
        issue(repository="acme/z", number=1),
        issue(number=10),
        issue(number=2),
    ]
    for response in permutations(candidates):
        general = preview(list(response))
        triage = preview(list(response), step="triage")
        assert triage["first_candidate"] == {
            "repository": "acme/app",
            "number": 2,
            "step": "triage",
            "reason": "no-status",
        }
        assert general["first_candidate"]["step"] == "release-verification"
        assert triage["rows"] == general["rows"]


@pytest.mark.spec("Backlog is spare work")
@pytest.mark.parametrize("kind", ["bug", "debt", "chore"])
def test_an_eligible_backlog_issue_proposes_reassessment_not_build(kind):
    row = {
        "repository": "acme/app",
        "number": 7,
        "step": "backlog-reassessment",
        "reason": "backlog",
    }
    assert preview([issue("status:backlog", kind)]) == {
        "rows": [row],
        "first_candidate": row,
    }


@pytest.mark.spec("Backlog is spare work")
@pytest.mark.parametrize(
    ("status", "step", "reason"),
    [
        (None, "triage", "no-status"),
        ("ready-to-plan", "planning", "ready-to-plan"),
        ("ready-to-build", "build-eligibility-check", "ready-to-build"),
        ("verify", "release-verification", "verify"),
    ],
    ids=["triage", "planning", "build-check", "verification"],
)
def test_ordinary_work_wins_even_when_a_backlog_bug_is_older(status, step, reason):
    backlog = issue("status:backlog", "bug", number=7)
    ordinary = issue(
        *([f"status:{status}"] if status else []),
        number=8,
        created_at="2026-02-01T00:00:00Z",
    )
    for response in ([backlog, ordinary], [ordinary, backlog]):
        assert preview(response)["first_candidate"] == {
            "repository": "acme/app",
            "number": 8,
            "step": step,
            "reason": reason,
        }


@pytest.mark.spec("Issue status routing")
@pytest.mark.spec("Backlog is spare work")
def test_backlog_is_recognized_but_not_ordinary_work():
    result = preview([issue("status:backlog", "feature")])
    assert result == {
        "rows": [{"repository": "acme/app", "number": 7, "step": "waiting", "reason": "backlog"}],
        "first_candidate": None,
    }


@pytest.mark.spec("Backlog is spare work")
@pytest.mark.parametrize(
    ("types", "step", "reason"),
    [
        (["docs"], "waiting", "backlog"),
        ([], "inspect", "missing-backlog-type"),
        (["bug", "debt"], "inspect", "conflicting-backlog-types"),
        (["bug", "feature"], "inspect", "conflicting-backlog-types"),
    ],
    ids=["docs", "missing-type", "two-eligible-types", "mixed-types"],
)
def test_ineligible_backlog_is_not_a_candidate(types, step, reason):
    result = preview([issue("status:backlog", *types)])
    assert result["first_candidate"] is None
    assert result["rows"] == [
        {"repository": "acme/app", "number": 7, "step": step, "reason": reason}
    ]
