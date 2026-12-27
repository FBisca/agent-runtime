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
    triage_sources,
)
from agent_runtime import interactive_triage
from test_cli import HEAD, LISTED, TOKEN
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


def listed(number: int = 3, **fields: str) -> dict:
    """An issue as the listing without pull requests gives it."""
    return {
        "number": number,
        "title": "export drops the LAST row!",
        "body": "Seen before.",
        "state": "CLOSED",
        "url": f"https://github.com/{APP}/issues/{number}",
        **fields,
    }


def commit(investigation, files: dict):
    """Publish more files as the default branch's head, before the scope is approved."""
    for name, text in files.items():
        (investigation.repo / name).parent.mkdir(parents=True, exist_ok=True)
        kept = text if isinstance(text, bytes) else text.encode()
        (investigation.repo / name).write_bytes(kept)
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


def read(tool: str, repository: str = APP, **fields) -> tuple[str, dict]:
    return tool, {"repository": repository, **fields}


def look_for(*words: str) -> tuple[str, dict]:
    return "search_issues", {"words": list(words)}


def gap(source: str, reason: str) -> dict:
    return {"source": source, "repository": APP, "reason": reason}


def test_the_agent_reads_issues_and_approved_source_with_citations_and_omissions(
    investigation, conversation
):
    reader = conversation()
    code = f"code:{APP}@{investigation.revision}:src/export.py"
    # An edit nobody published is not the revision that was approved.
    (investigation.repo / "src/export.py").write_text("drop_last_row UNPUBLISHED\n")

    assert reader.serve(*read("read_issue", number=7)) == {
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
    assert reader.serve(*look_for("Last", "row")) == {
        "evidence": [
            {"id": f"issue:{APP}#3", "state": "closed", "title": "export drops the LAST row!"}
        ],
        "gaps": [],
    }
    assert reader.serve(*read("read_issue", number=3))["evidence"] == [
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
    assert reader.serve(*read("search_code", terms=["drop_last_row"])) == {
        "evidence": [{"id": f"{code}:1-3", "text": SOURCE}],
        "files": [],
        "gaps": [gap("code", "source-omitted")],  # src/fixture.py holds a credential
    }
    assert reader.serve(*read("read_file", path="src/export.py", first_line=2)) == {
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
        "gaps": [gap("code", "source-omitted")],
    }


def test_nothing_forbidden_reaches_the_conversation(investigation, conversation):
    commit(
        investigation,
        {
            ".env": f"drop_last_row {FORBIDDEN_MARK}\n",
            "src/long.py": "x = 1\n" + f"{FORBIDDEN_MARK} = '{'y' * 50_000}'\n",
        },
    )
    (investigation.repo / "src/untracked.py").write_text(f"{FORBIDDEN_MARK}\n")
    investigation.selected["body"] = f"{FORBIDDEN_MARK} {TOKEN}"
    investigation.answers[RELATED] = [issue(3, body=f"{FORBIDDEN_MARK} {TOKEN}")]
    investigation.answers[LISTED] = [
        [listed(title=f"row {TOKEN} {FORBIDDEN_MARK}"), listed(4, body=f"row {TOKEN}")]
    ]
    reader = conversation()

    def source(path, first_line=1):
        return read("read_file", path=path, first_line=first_line)

    requests = [
        read("read_issue", "evil/private", number=1),
        read("search_code", "evil/private", terms=["drop_last_row"]),
        read("read_file", "evil/private", path="README.md", first_line=1),
        read("read_issue", number=7),
        read("read_issue", number=3),
        look_for("row"),
        source(".env"),
        source("src/fixture.py"),
        source("src/untracked.py"),
        source("../outside.txt"),
        source("/etc/passwd"),
        source("https://example.invalid/data"),
        source("src/long.py", 2),
        read("search_code", terms=["NEVER-THERE", ".env"]),
        ("url", {"url": "https://example.invalid/data"}),
        ("shell", {"command": "cat .env"}),
        ("tests", {}),
        ("production_data", {}),
        read("comment", number=7, body="closing"),
        read("read_issue", number=7, method="PATCH"),
        read("read_issue", number="7/labels"),
        read("read_issue", number=True),
        read("read_issue", number=0),
        read("search_code", terms="drop_last_row"),
        read("search_code", terms=[""]),
        source("src/export.py", "1"),
        (["read_issue"], {"repository": APP, "number": 7}),
        ("read_issue", ["cat .env"]),
        (None, "cat .env"),
    ]
    for request in requests:
        response = reader.serve(*request)
        assert response["evidence"] == [], request
        assert response["gaps"], f"a read that was not answered is a missing check: {request}"
        said = json.dumps(response)
        for leak in (FORBIDDEN_MARK, TOKEN, "PRIVATE-", "evil/private", "example.invalid"):
            assert leak not in said, request
    assert reader.served()["evidence"] == []
    # The fake logs anything but a GET read whole, so a write could not pass for one.
    for endpoint in investigation.requests():
        assert endpoint.startswith("repos/acme/app/") or endpoint == LISTED, endpoint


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
    reader = conversation()
    # A search serves only the row: its issue is never read in full.
    reader.serve(*(look_for("row") if searched else read("read_issue", number=3)))
    reader.serve(*read("read_issue", number=7))
    if shortfall == "stale-related-issue":
        investigation.answers[RELATED] = [issue(3, body="Reopened: not fixed.")]
        investigation.publish()
    elif shortfall == "changed-issue":
        investigation.selected["title"] = "Another problem"
        investigation.publish()
    elif searched:
        changed = (
            {"state": "OPEN"} if shortfall.startswith("reopened") else {"title": "Unrelated now"}
        )
        investigation.answers[LISTED] = [[listed(3, **changed)]]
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
            reader.serve(*read("read_file", path="src/export.py", first_line=1))


@pytest.mark.spec("Assignment scope consent")
def test_a_merge_meanwhile_leaves_the_agent_reading_the_approved_revision(
    investigation, conversation
):
    reader, approved = conversation(), investigation.revision
    commit(investigation, {"src/export.py": "def rewritten():\n    pass\n"})
    assert investigation.revision != approved
    investigation.publish()

    answer = reader.serve(*read("read_file", path="src/export.py", first_line=1))

    (item,) = answer["evidence"]
    assert item["id"].startswith(f"code:{APP}@{approved}:src/export.py")
    assert "rewritten" not in json.dumps(answer)
    assert gap("assignment", "stale") not in reader.served()["gaps"]


def test_a_reverted_change_does_not_hide_stale_evidence(investigation, conversation):
    reader = conversation()
    for state in ("closed", "open"):
        investigation.answers[RELATED] = [issue(3, state=state)]
        investigation.publish()
        assert reader.serve(*read("read_issue", number=3))["evidence"][0]["state"] == state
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
    answer = reader.serve(*read("read_issue", number=7))

    assert answer["evidence"] == [] and gap("thread", "stale") in answer["gaps"]
    assert [item["id"] for item in reader.serve(*read("read_issue", number=7))["evidence"]] == [
        "thread"
    ]


def test_an_issue_that_changes_during_a_read_is_not_handed_over(investigation, conversation):
    reader = conversation()
    investigation.selected["title"] = "Another problem"
    investigation.publish()
    with pytest.raises(interactive_triage.Refused, match="void"):
        reader.serve(*read("read_issue", number=7))
    assert reader.served()["evidence"] == []


@pytest.mark.spec("Read-only interactive investigation")
class TestReadingAsFastAsTheAgentAsks:
    def test_a_file_of_an_ordinary_size_is_read_whole_and_a_part_of_it_can_be_cited(
        self, investigation, conversation
    ):
        text = "".join(f"line_{number} = {number}\n" for number in range(1, 1001))
        commit(investigation, {"src/ordinary.py": text})
        reader = conversation()
        (item,) = reader.serve(*read("read_file", path="src/ordinary.py"))["evidence"]
        file = f"code:{APP}@{investigation.revision}:src/ordinary.py"
        assert (item["id"], item["text"]) == (f"{file}:1-1000", text.removesuffix("\n"))

        served = reader.served()
        assert interactive_result.within(f"{file}:40-44", served)
        for never in (f"{file}:999-1001", f"{file}:0-3", f"{file}:9-4", f"{file}:x", file):
            assert not interactive_result.within(never, served), never

    def test_a_search_shows_or_names_every_file_that_matches(self, investigation, conversation):
        many = {f"src/many/part_{n:03}.py": f"one\ntwo\nBookShelf({n})\n" for n in range(90)}
        commit(investigation, {**many, "docs/shelf-notes.md": "Nothing inside.\n"})
        reader = conversation()

        answer = reader.serve(*read("search_code", terms=["shelf"]))

        assert answer["gaps"] == []
        shown = {item["id"].split(":")[2] for item in answer["evidence"]}
        assert shown and answer["files"]
        assert shown | set(answer["files"]) == {*many, "docs/shelf-notes.md"}
        first = answer["evidence"][0]
        assert first["id"].endswith(":src/many/part_000.py:1-3") and "BookShelf(0)" in first["text"]
        assert interactive_result.within(first["id"].replace(":1-3", ":3-3"), reader.served())

    def test_a_search_too_wide_to_name_every_file_says_so(self, investigation, conversation):
        commit(investigation, {f"src/wide/{n}.py": "common\n" for n in range(320)})
        answer = conversation().serve(*read("search_code", terms=["common"]))
        assert answer["gaps"] == [gap("code", "bound-reached")]

    def test_a_search_does_not_let_a_secret_be_guessed_letter_by_letter(
        self, investigation, conversation, monkeypatch
    ):
        monkeypatch.setattr(triage_sources, "FILE_BYTES", 500_000)
        large = f"KEY={TOKEN}\n" + "filler\n" * 100_000
        commit(
            investigation,
            {
                ".env": f"KEY={TOKEN}\n",
                "src/large.txt": large,  # more than is ever read, so never screened
                "src/latin.txt": f"caf\xe9 {TOKEN}\n".encode("latin-1"),
            },
        )
        reader = conversation()
        right = reader.serve(*read("search_code", terms=[TOKEN[:9]]))
        wrong = reader.serve(*read("search_code", terms=["ghp_zzzzz"]))
        assert (
            right
            == wrong
            == {
                "evidence": [],
                "files": [],
                "gaps": [gap("code", "no-match")],
            }
        )

    @pytest.mark.parametrize("files", [300, 301])
    def test_a_file_that_is_left_out_changes_no_count_or_limit(
        self, investigation, conversation, files
    ):
        wide = {f"src/wide/{n:03}.py": "common\n" for n in range(files)}
        commit(investigation, {**wide, "src/wide/key.py": f"common {TOKEN}\n"})
        reader = conversation()
        right = reader.serve(*read("search_code", terms=["commo", TOKEN[:9]]))
        wrong = reader.serve(*read("search_code", terms=["commo", "ghp_zzzzz"]))
        assert right == wrong
        assert right["gaps"] == ([gap("code", "bound-reached")] if files > 300 else [])
        assert len(right["evidence"]) + len(right["files"]) == 300

    def test_a_file_too_large_to_read_that_holds_a_whole_word_is_said(
        self, investigation, conversation, monkeypatch
    ):
        monkeypatch.setattr(triage_sources, "FILE_BYTES", 500_000)
        commit(investigation, {"src/large.txt": "needle\n" + "filler\n" * 100_000})
        assert conversation().serve(*read("search_code", terms=["needle"])) == {
            "evidence": [],
            "files": [],
            "gaps": [gap("code", "bound-reached")],
        }

    def test_the_checkouts_own_attributes_hide_no_file(self, investigation, conversation):
        attributes = "*.lock binary\n*.dart -diff\n"
        commit(
            investigation,
            {".gitattributes": attributes, "a.lock": "needle\n", "b.dart": "needle\n"},
        )
        (investigation.repo / ".gitattributes").write_text("* binary\n")
        found = conversation().serve(*read("search_code", terms=["needle"]))
        assert [item["id"].split(":")[2] for item in found["evidence"]] == ["a.lock", "b.dart"]

    def test_a_match_far_into_a_long_line_is_shown(self, investigation, conversation):
        commit(investigation, {"src/one_line.js": "y" * 5000 + " needle " + "z" * 5000})
        (item,) = conversation().serve(*read("search_code", terms=["NEEDLE"]))["evidence"]
        assert " needle " in item["text"] and len(item["text"]) < 400

    def test_letters_of_any_language_match_in_any_case(
        self, investigation, conversation, monkeypatch
    ):
        monkeypatch.setenv("LC_ALL", "C")
        commit(investigation, {"src/words.txt": "ÉCOLE\n"})
        assert conversation().serve(*read("search_code", terms=["école"]))["evidence"]

    def test_a_search_that_matches_too_much_is_cut_and_said(
        self, investigation, conversation, monkeypatch
    ):
        monkeypatch.setattr(triage_sources, "MATCH_BYTES", 2000)
        commit(investigation, {f"src/{n}.txt": "common words\n" * 50 for n in range(9)})
        found = conversation().serve(*read("search_code", terms=["common"]))
        assert found["gaps"] == [gap("code", "bound-reached")]
        assert found["evidence"]

    @pytest.mark.parametrize("lines, kept", [("2-3", True), ("2-9", False)])
    def test_a_proposal_may_cite_a_part_of_what_was_read_and_no_more(
        self, investigation, conversation, lines, kept
    ):
        reader = conversation()
        reader.serve(*read("read_file", path="src/export.py"))
        cited = f"code:{APP}@{investigation.revision}:src/export.py:{lines}"
        reply = {
            "outcome": "proposal",
            "labels": ["bug"],
            "next_step": "Reproduce it.",
            "citations": [cited],
            "missing_checks": [],
            "open_questions": [],
            "handoff": None,
        }

        def retain() -> dict:
            return interactive_result.retain(
                ID,
                json.dumps(reply).encode(),
                reader.served(),
                route=ROUTE,
                revisions={APP: investigation.revision},
                terminal="synthetic-terminal",
            )

        if kept:
            assert retain()["evidence"] == [cited]
        else:
            with pytest.raises(triage.Refused, match="unknown-evidence"):
                retain()

    def test_issues_are_listed_once_and_found_by_what_they_say(self, investigation, conversation):
        rows = [listed(3), listed(4, title="Fees", body="Two late BOOKS."), listed(7), listed(8)]
        investigation.answers[LISTED] = [rows]
        reader = conversation()

        found = reader.serve(*look_for("Book"))
        reader.serve(*look_for("row"))

        assert found == {
            "evidence": [{"id": f"issue:{APP}#4", "state": "closed", "title": "Fees"}],
            "gaps": [],
        }
        assert investigation.requests().count(LISTED) == 1

    @pytest.mark.parametrize(
        "answer, reason",
        [
            (None, "read-failed"),
            ([{"number": 3}], "read-failed"),
            ([listed(url="https://github.com/evil/other/issues/3")], "unverified-repository"),
        ],
    )
    def test_a_listing_that_cannot_be_trusted_is_a_gap_and_is_asked_again(
        self, investigation, conversation, answer, reason
    ):
        investigation.answers[LISTED] = [answer]
        reader = conversation()
        assert reader.serve(*look_for("row")) == {
            "evidence": [],
            "gaps": [gap("duplicates", reason)],
        }
        investigation.answers[LISTED] = [[listed()]]
        investigation.publish()
        assert reader.serve(*look_for("row"))["evidence"]

    @pytest.mark.spec("Assignment scope consent")
    def test_reads_asked_together_confirm_the_approval_once_and_a_late_one_confirms_it_again(
        self, investigation, conversation, monkeypatch
    ):
        now = [100.0]
        monkeypatch.setattr(interactive_evidence, "clock", lambda: now[0])
        reader = conversation()

        def confirmed() -> int:
            return investigation.requests().count("repos/acme/app/issues/7")

        before = confirmed()
        for _ in range(5):
            reader.serve(*read("read_file", path="src/export.py"))
        assert confirmed() == before + 1
        now[0] += interactive_evidence.RECHECK_SECONDS
        reader.serve(*read("read_file", path="src/export.py"))
        assert confirmed() == before + 2
        # What is handed in is always checked against the approval as it is then.
        reader.served()
        assert confirmed() == before + 3
