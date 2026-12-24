"""A kept proposal applied to its own issue, against a GitHub this file keeps in memory."""

import json
import re
import subprocess
from pathlib import Path

import pytest
from agent_dispatcher import interactive_consent, issue_update, triage_evidence
from agent_dispatcher.discovery import PreviewError

pytestmark = pytest.mark.spec("Issue update after triage")

REPO, HERE = "acme/app", Path()
LABELS = ["bug", "debt", "training", "blocked", "needs-decision"]
LABELS += [f"status:{name}" for name in ("ready-to-plan", "ready-to-build", "building", "verify")]


class GitHub:
    """One issue, its comments and its repository's labels. `before` runs ahead of each write."""

    def __init__(self, body="It loses a row.", labels=("bug",)):
        self.issue: dict = {
            "number": 7,
            "title": "Export drops a row",
            "state": "open",
            "body": body,
            "labels": [{"name": name} for name in labels],
            "repository_url": f"https://api.github.com/repos/{REPO}",
            "updated_at": "2026-12-24T10:00:00Z",
        }
        self.comments, self.writes = [], []
        self.before = lambda method: None

    def get(self, _checkout, endpoint):
        path, _, query = endpoint.partition("?")
        first = query.endswith("&page=1")
        if path == f"repos/{REPO}/issues/7":
            return json.loads(json.dumps(self.issue))
        if path == f"repos/{REPO}/issues/7/comments":
            return [{"body": each} for each in self.comments] if first else []
        assert path == f"repos/{REPO}/labels", endpoint
        return [{"name": name} for name in LABELS] if first else []

    def send(self, _checkout, method, endpoint, payload):
        self.before(method)
        self.writes.append((method, endpoint, payload))
        if method == "PATCH":
            assert (endpoint, set(payload)) == (f"repos/{REPO}/issues/7", {"body"})
            self.issue["body"] = payload["body"]
        else:
            assert (method, endpoint) == ("POST", f"repos/{REPO}/issues/7/labels")
            self.issue["labels"] += [{"name": name} for name in payload["labels"]]

    def names(self):
        return [label["name"] for label in self.issue["labels"]]


@pytest.fixture
def github(monkeypatch):
    def start(**issue):
        made = GitHub(**issue)
        monkeypatch.setattr(triage_evidence, "github", made.get)
        monkeypatch.setattr(issue_update, "send", made.send)
        return made

    return start


def approved():
    return interactive_consent.reads_as(triage_evidence.read_thread(HERE, REPO, 7))


def proposal(**over):
    return {
        "issue": {"repository": REPO, "number": 7},
        "labels": ["bug", "status:ready-to-plan"],
        "next_step": "Plan it.",
        **over,
    }


def applied(scope=None, **over):
    return issue_update.apply(HERE, proposal(**over), scope or approved())


def test_labels_are_added_and_the_next_step_written_then_read_back(github):
    made = github(labels=("bug", "keep-me"))

    done = applied()

    assert done == {
        "state": "updated",
        "reason": "",
        "added": ["status:ready-to-plan"],
        "next_step": True,
    }
    assert made.names() == ["bug", "keep-me", "status:ready-to-plan"]
    assert made.issue["body"] == "It loses a row.\n\n## Next step\n\nPlan it.\n"
    # The label moves the issue on, so it comes last.
    assert [method for method, *_ in made.writes] == ["PATCH", "POST"]


def test_an_issue_that_already_says_so_is_not_written_to(github):
    made = github(body="## Next step\n\nPlan it.\n", labels=("bug", "status:ready-to-plan"))
    assert applied()["state"] == "updated"
    assert made.writes == []


@pytest.mark.parametrize(
    "edit",
    [
        lambda made: made.issue.update(body="Edited."),
        lambda made: made.issue.update(title="Edited"),
        lambda made: made.issue.update(state="closed"),
        lambda made: made.issue["labels"].append({"name": "training"}),
        lambda made: made.comments.append("Already fixed."),
    ],
    ids=["text", "title", "closed", "label", "comment"],
)
def test_an_issue_that_changed_since_the_run_started_is_left_alone(github, edit):
    made = github()
    scope = approved()
    edit(made)
    done = applied(scope)
    assert (done["state"], made.writes) == ("held", [])
    assert re.search("changed|is closed", done["reason"])


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"labels": ["bug", "needs-decision"]}, "decision"),
        ({"labels": ["bug", "status:ready-to-build"]}, "status:ready-to-build"),
        ({"labels": ["bug", "status:building"]}, "status:building"),
        ({"labels": ["bug", "enhancement"]}, "enhancement"),
        ({"labels": ["debt"]}, "bug"),
        ({"labels": ["bug", "status:verify", "status:ready-to-plan"]}, "more than one status"),
        ({"next_step": "Use token = 'abcd1234efgh'."}, "secret"),
    ],
    ids=["decision", "approval", "not-triage", "unknown", "other-type", "two-statuses", "secret"],
)
def test_what_is_the_codeowners_to_settle_is_held_and_nothing_is_written(github, over, why):
    made = github()
    done = applied(**over)
    assert (done["state"], made.writes) == ("held", [])
    assert why in done["reason"]


@pytest.mark.parametrize(
    "labels",
    [["bug", "needs-decision"], ["bug", "status:ready-to-build"], ["debt"]],
    ids=["decision", "approval", "other-type"],
)
def test_the_operators_word_applies_what_was_held_for_them(github, labels):
    made = github()
    made.issue["body"] = "Edited since."
    done = issue_update.apply(HERE, proposal(labels=labels), None)
    assert done["state"] == "updated"
    assert made.names() == [*dict.fromkeys(["bug", *labels])]
    assert made.issue["body"].startswith("Edited since.")


@pytest.mark.parametrize(
    "over",
    [{"labels": ["enhancement"]}, {"next_step": "Use token = 'abcd1234efgh'."}],
    ids=["unknown-label", "secret"],
)
def test_the_operators_word_creates_no_label_and_publishes_no_secret(github, over):
    made = github()
    assert issue_update.apply(HERE, proposal(**over), None)["state"] == "held"
    assert made.writes == []


def test_the_operators_word_reaches_no_closed_issue(github):
    made = github()
    made.issue["state"] = "closed"
    assert issue_update.apply(HERE, proposal(), None)["state"] == "held"
    assert made.writes == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("", "## Next step\n\nNew.\n"),
        (
            "A\n\n## Next step\n\nOld\n\nmore\n\n## Notes\n\nB",
            "A\n\n## Next step\n\nNew.\n\n## Notes\n\nB",
        ),
        ("## Next step\nOld\n### Detail\nx\n# End", "## Next step\n\nNew.\n\n# End"),
        ("**Next step:** old\nstill old\n\nB", "**Next step:** New.\n\nB"),
        ("A\r\n\r\n## Next step\r\n\r\nOld\r\n", "A\r\n\r\n## Next step\r\n\r\nNew.\r\n"),
        (
            "## Next step\n\nOld\n\n<!-- moved:16 -->\n",
            "## Next step\n\nNew.\n\n<!-- moved:16 -->\n",
        ),
        ("```\n## Next step\n```\nA", "```\n## Next step\n```\nA\n\n## Next step\n\nNew.\n"),
        ("## Next step\n```\n# not a heading\n```\n## B", "## Next step\n\nNew.\n\n## B"),
    ],
    ids=["empty", "section", "subsection", "inline", "crlf", "marker", "quoted", "with-code"],
)
def test_only_the_next_step_of_the_text_changes(body, expected):
    assert issue_update.with_next_step(body, "New.") == expected


@pytest.mark.parametrize(
    "body",
    ["## Next step\nA\n## Next step\nB", "A\n```\nnever closed", "A <!-- never closed"],
    ids=["two", "open-code", "open-comment"],
)
def test_a_text_whose_next_step_cannot_be_told_is_held(github, body):
    made = github(body=body)
    assert (applied()["state"], made.writes) == ("held", [])


def test_the_agents_words_notify_nobody_and_hide_nothing(github):
    made = github()
    applied(next_step="Ask @someone about `@types/node` and `a < b` <!-- hide")
    written = made.issue["body"].splitlines()[-1]
    assert written == "Ask `@someone` about `@types/node` and `a < b` &lt;!-- hide"


def test_a_write_that_did_not_arrive_says_that_nothing_changed(github):
    made = github()

    def refuse(_method):
        raise PreviewError("GitHub refused")

    made.before = refuse
    done = applied()
    assert (done["state"], done["added"], done["next_step"]) == ("failed", [], False)
    assert "nothing changed" in done["reason"]


def test_a_write_that_only_half_arrived_says_what_changed(github):
    made = github()

    def refuse_labels(method):
        if method == "POST":
            raise PreviewError("GitHub refused")

    made.before = refuse_labels
    done = applied()
    assert (done["state"], done["added"], done["next_step"]) == ("failed", [], True)


def test_a_write_whose_answer_was_lost_counts_by_what_the_issue_says(github, monkeypatch):
    made = github()
    send = made.send

    def lost(*asked):
        send(*asked)
        raise PreviewError("timed out")

    monkeypatch.setattr(issue_update, "send", lost)
    # The labels are not sent once the text was not confirmed; what did arrive is said.
    done = applied()
    assert (done["state"], done["added"], done["next_step"]) == ("failed", [], True)

    done = applied()  # the operator's own second try, on the issue as it is now
    assert (done["state"], done["added"]) == ("updated", ["status:ready-to-plan"])


def test_an_issue_that_cannot_be_read_back_is_not_called_updated(github, monkeypatch):
    made = github()
    scope = approved()
    get = made.get

    def gone(checkout, endpoint):
        if made.writes:
            raise PreviewError("offline")
        return get(checkout, endpoint)

    monkeypatch.setattr(triage_evidence, "github", gone)
    done = applied(scope)
    assert done["state"] == "failed" and "could not be read back" in done["reason"]


def test_a_write_goes_to_github_as_data_and_never_as_an_argument(monkeypatch):
    ran = []

    def run(argv, **options):
        ran.append((argv, options))
        return subprocess.CompletedProcess(argv, 0, b"{}", b"")

    monkeypatch.setattr(issue_update.subprocess, "run", run)
    issue_update.send(HERE, "PATCH", "repos/acme/app/issues/7", {"body": "private"})
    ((argv, options),) = ran
    assert argv == [
        *("gh", "api", "--method", "PATCH", "--hostname", "github.com"),
        *("--input", "-", "repos/acme/app/issues/7"),
    ]
    assert json.loads(options["input"]) == {"body": "private"} and options["timeout"]


def test_a_write_github_refuses_is_an_error(monkeypatch):
    refused = subprocess.CompletedProcess([], 1, b"", b"HTTP 403")
    monkeypatch.setattr(issue_update.subprocess, "run", lambda *_, **__: refused)
    with pytest.raises(PreviewError):
        issue_update.send(HERE, "PATCH", "repos/acme/app/issues/7", {})
