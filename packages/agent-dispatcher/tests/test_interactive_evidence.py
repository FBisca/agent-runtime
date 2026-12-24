"""What one approved conversation can read, from a synthetic checkout, GitHub and subscription."""

import json
import subprocess

import pytest
from agent_dispatcher import (
    interactive_consent,
    interactive_evidence,
    interactive_result,
    triage,
    triage_evidence,
)
from agent_runtime import interactive_triage
from test_cli import HEAD, SEARCH, TOKEN
from test_interactive_consent import ROUTE
from test_interactive_triage import ID
from test_triage_consent import BODY, COMMENTS

pytest_plugins = ["test_cli", "test_triage_consent", "test_interactive_triage"]
pytestmark = [pytest.mark.integration, pytest.mark.spec("Read-only interactive investigation")]

APP = "acme/app"
RELATED = "repos/acme/app/issues/3"
RELATED_COMMENTS = f"{RELATED}/comments?per_page=100&page=1"
SOURCE = "# PRIVATE-SOURCE\ndef drop_last_row(rows):\n    return rows[:-1]"
FORBIDDEN_MARK = "FORBIDDEN-CONTENT"


def issue(number: int, **fields) -> dict:
    return {
        "number": number,
        "title": "export drops the LAST row!",
        "body": "Seen before.",
        "state": "closed",
        "repository_url": f"https://api.github.com/repos/{APP}",
        **fields,
    }


def commit(investigation, files: dict):
    """Publish more files as the default branch's head, before the scope is approved."""
    for name, text in files.items():
        (investigation.repo / name).write_text(text, encoding="utf-8")
    for args in (("add", "-A"), ("commit", "-qm", "more"), ("rev-parse", "HEAD")):
        command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
        result = subprocess.run(
            command,
            cwd=investigation.repo,
            env=investigation.env,
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
    move(investigation, result.stdout.strip())


def move(investigation, revision: str):
    investigation.revision = revision
    url = f"https://api.github.com/repos/{APP}/commits/{revision}"
    investigation.answers[HEAD] = [{"sha": revision, "url": url}]


@pytest.fixture
def conversation(investigation, subscription, operator):
    investigation.answers[RELATED] = [issue(3)]
    investigation.answers[RELATED_COMMENTS] = [[{"body": "Fixed once already."}]]

    def start():
        investigation.publish()
        grant = interactive_consent.review(investigation.repo, ID, APP, 7, ROUTE)
        grant.claim(ID)
        return interactive_evidence.Reader(grant, investigation.repo, ID)

    return start


def read(kind: str, repository: str = APP, **fields) -> dict:
    return {"read": kind, "repository": repository, **fields}


def gap(source: str, reason: str) -> dict:
    return {"source": source, "repository": APP, "reason": reason}


def test_the_agent_reads_issues_and_approved_source_with_citations_and_omissions(
    investigation, conversation
):
    reader = conversation()
    code = f"code:{APP}@{investigation.revision}:src/export.py"
    # An edit nobody published is not the revision that was approved.
    (investigation.repo / "src/export.py").write_text("drop_last_row UNPUBLISHED\n")

    assert reader.serve(read("issue", number=7)) == {
        "evidence": [
            {
                "id": "thread",
                "repository": APP,
                "number": 7,
                "state": "open",
                "title": "Export drops the last row",
                "body": BODY,
                "comments": ["PRIVATE-COMMENT"],
            }
        ],
        "gaps": [],
    }
    assert reader.serve({"read": "search_issues", "words": ["Last", "row"]}) == {
        "evidence": [
            {"id": f"issue:{APP}#3", "state": "closed", "title": "export drops the LAST row!"}
        ],
        "gaps": [gap("duplicates", "read-failed")],  # the fake's second page fails
    }
    assert reader.serve(read("issue", number=3))["evidence"] == [
        {
            "id": f"issue:{APP}#3",
            "repository": APP,
            "number": 3,
            "state": "closed",
            "title": "export drops the LAST row!",
            "body": "Seen before.",
            "comments": ["Fixed once already."],
        }
    ]
    assert reader.serve(read("search_source", terms=["drop_last_row"])) == {
        "evidence": [{"id": f"{code}:1-3", "text": SOURCE}],
        "gaps": [gap("code", "source-omitted")],  # src/fixture.py holds a credential
    }
    assert reader.serve(read("source", path="src/export.py", first_line=2)) == {
        "evidence": [{"id": f"{code}:2-3", "text": SOURCE.split("\n", 1)[1], "lines": 3}],
        "gaps": [],
    }
    assert reader.served() == {
        "issue": {"repository": APP, "number": 7},
        "evidence": [
            {"id": "thread"},
            {"id": f"issue:{APP}#3"},
            {"id": f"{code}:1-3"},
            {"id": f"{code}:2-3"},
        ],
        "gaps": [gap("duplicates", "read-failed"), gap("code", "source-omitted")],
    }


def test_nothing_forbidden_reaches_the_conversation(investigation, conversation):
    commit(
        investigation,
        {
            ".env": f"drop_last_row {FORBIDDEN_MARK}\n",
            "src/long.py": "x = 1\n" + f"{FORBIDDEN_MARK} = '{'y' * 5000}'\n",
        },
    )
    (investigation.repo / "src/untracked.py").write_text(f"{FORBIDDEN_MARK}\n")
    investigation.selected["body"] = f"{FORBIDDEN_MARK} {TOKEN}"
    investigation.answers[RELATED] = [issue(3, body=f"{FORBIDDEN_MARK} {TOKEN}")]
    investigation.answers[f"{SEARCH}&page=1"] = [[issue(3, title=f"row {TOKEN} {FORBIDDEN_MARK}")]]
    reader = conversation()

    def source(path, first_line=1):
        return read("source", path=path, first_line=first_line)

    requests = [
        read("issue", "evil/private", number=1),
        read("search_source", "evil/private", terms=["drop_last_row"]),
        read("source", "evil/private", path="README.md", first_line=1),
        read("issue", number=7),
        read("issue", number=3),
        {"read": "search_issues", "words": ["row"]},
        source(".env"),
        source("src/fixture.py"),
        source("src/untracked.py"),
        source("../outside.txt"),
        source("/etc/passwd"),
        source("https://example.invalid/data"),
        source("src/long.py", 2),
        read("search_source", terms=[FORBIDDEN_MARK, ".env"]),
        {"read": "url", "url": "https://example.invalid/data"},
        {"read": "shell", "command": "cat .env"},
        {"read": "tests"},
        {"read": "production_data"},
        read("comment", number=7, body="closing"),
        read("issue", number=7, method="PATCH"),
        read("issue", number="7/labels"),
        read("issue", number=True),
        read("issue", number=0),
        read("search_source", terms="drop_last_row"),
        read("search_source", terms=[""]),
        source("src/export.py", "1"),
        {"read": ["issue"]},
        ["shell", "cat .env"],
        "cat .env",
    ]
    for request in requests:
        response = reader.serve(request)
        assert response["evidence"] == [], request
        assert response["gaps"], f"a read that was not answered is a missing check: {request}"
        said = json.dumps(response)
        for leak in (FORBIDDEN_MARK, TOKEN, "PRIVATE-", "evil/private", "example.invalid"):
            assert leak not in said, request
    assert reader.served()["evidence"] == []
    # The fake logs anything but a GET read whole, so a write could not pass for one.
    for endpoint in investigation.requests():
        assert endpoint.startswith("repos/acme/app/"), endpoint


@pytest.mark.parametrize(
    "shortfall, reason",
    [
        ("withheld", ("thread", "sensitive-content")),
        ("incomplete", ("thread", "read-failed")),
        ("stale-related-issue", ("duplicates", "stale")),
        ("changed-issue", ("assignment", "stale")),
        ("reopened-search-row", ("duplicates", "stale")),
        ("retitled-search-row", ("duplicates", "stale")),
    ],
)
def test_no_proposal_presents_a_withheld_incomplete_or_stale_source_as_checked(
    investigation, conversation, shortfall, reason
):
    if shortfall == "withheld":
        investigation.answers[COMMENTS] = [[{"body": f"token {TOKEN}"}]]
    elif shortfall == "incomplete":
        investigation.answers[COMMENTS] = [None]
    searched = shortfall.endswith("search-row")
    if searched:
        # The listing is read to its end, so that only the recheck can leave a gap.
        investigation.answers[f"{SEARCH}&page=2"] = [[]]
    reader = conversation()
    # A search serves only the row: its issue is never read in full.
    reader.serve(
        {"read": "search_issues", "words": ["row"]} if searched else read("issue", number=3)
    )
    reader.serve(read("issue", number=7))
    if shortfall == "stale-related-issue":
        investigation.answers[RELATED] = [issue(3, body="Reopened: not fixed.")]
        investigation.publish()
    elif shortfall == "changed-issue":
        investigation.selected["title"] = "Another problem"
        investigation.publish()
    elif searched:
        changed = (
            {"state": "open"} if shortfall.startswith("reopened") else {"title": "Unrelated now"}
        )
        investigation.answers[RELATED] = [issue(3, **changed)]
        investigation.publish()

    served = reader.served()

    assert gap(*reason) in served["gaps"]

    def offer(citation, missing):
        reply = {
            "outcome": "proposal",
            "labels": ["bug"],
            "next_step": "Reproduce it.",
            "citations": [citation],
            "missing_checks": missing,
            "open_questions": [],
            "handoff": None,
        }
        return interactive_result.retain(
            ID,
            json.dumps(reply).encode(),
            served,
            route=ROUTE,
            revisions={APP: investigation.revision},
            terminal="synthetic-terminal",
        )

    with pytest.raises(triage.Refused, match="unsupported-completion"):
        offer(f"issue:{APP}#3", [])
    result = offer(f"issue:{APP}#3", ["The whole discussion"])
    assert result["complete"] is False and gap(*reason) in result["gaps"]
    if shortfall == "withheld":
        with pytest.raises(triage.Refused, match="unknown-evidence"):
            offer("thread", ["The whole discussion"])
    if shortfall == "changed-issue":
        with pytest.raises(interactive_triage.Refused, match="void"):
            reader.serve(read("source", path="src/export.py", first_line=1))


@pytest.mark.spec("Assignment scope consent")
def test_a_merge_meanwhile_leaves_the_agent_reading_the_approved_revision(
    investigation, conversation
):
    reader, approved = conversation(), investigation.revision
    commit(investigation, {"src/export.py": "def rewritten():\n    pass\n"})
    assert investigation.revision != approved
    investigation.publish()

    answer = reader.serve(read("source", path="src/export.py", first_line=1))

    (item,) = answer["evidence"]
    assert item["id"].startswith(f"code:{APP}@{approved}:src/export.py")
    assert "rewritten" not in json.dumps(answer)
    assert gap("assignment", "stale") not in reader.served()["gaps"]


@pytest.mark.parametrize("search", [True, False])
def test_a_reverted_change_does_not_hide_stale_evidence(investigation, conversation, search):
    listing = f"{SEARCH}&page=1"
    investigation.answers[listing] = [[issue(3)]]
    investigation.answers[f"{SEARCH}&page=2"] = [[]]
    reader = conversation()
    request = {"read": "search_issues", "words": ["row"]} if search else read("issue", number=3)
    for state in ("closed", "open"):
        investigation.answers[listing] = [[issue(3, state=state)]]
        investigation.answers[RELATED] = [issue(3, state=state)]
        investigation.publish()
        assert reader.serve(request)["evidence"][0]["state"] == state
    investigation.answers[RELATED] = [issue(3)]
    investigation.publish()
    assert gap("duplicates", "stale") in reader.served()["gaps"]


@pytest.mark.spec("Assignment scope consent")
def test_text_added_to_the_issue_and_taken_back_during_a_read_is_not_handed_over(
    investigation, conversation, monkeypatch
):
    """Only what the operator approved is served, even when the issue reads the same again."""
    reader, real = conversation(), triage_evidence.read_thread

    def briefly(*asked):
        monkeypatch.setattr(triage_evidence, "read_thread", real)
        approved = investigation.answers.get(COMMENTS, [[]])
        investigation.answers[COMMENTS] = [[{"body": "NEVER-APPROVED"}]]
        investigation.publish()
        try:
            return real(*asked)
        finally:
            investigation.answers[COMMENTS] = approved
            investigation.publish()

    monkeypatch.setattr(triage_evidence, "read_thread", briefly)
    answer = reader.serve(read("issue", number=7))

    assert answer["evidence"] == [] and gap("thread", "stale") in answer["gaps"]
    assert [item["id"] for item in reader.serve(read("issue", number=7))["evidence"]] == ["thread"]


def test_an_issue_that_changes_during_a_read_is_not_handed_over(investigation, conversation):
    reader = conversation()
    investigation.selected["title"] = "Another problem"
    investigation.publish()
    with pytest.raises(interactive_triage.Refused, match="void"):
        reader.serve(read("issue", number=7))
    assert reader.served()["evidence"] == []
