"""A kept proposal applied to its own issue, against a GitHub this file keeps in memory."""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
from agent_dispatcher import interactive_consent, issue_update, taxonomy, triage_evidence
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
        self.comments, self.writes, self.private = [], [], True
        self.before = lambda method: None

    def get(self, _checkout, endpoint):
        path, _, query = endpoint.partition("?")
        first = query.endswith("&page=1")
        if path == f"repos/{REPO}":
            return {"private": self.private}
        if path == f"repos/{REPO}/issues/7":
            return json.loads(json.dumps(self.issue))
        if path == f"repos/{REPO}/issues/7/comments":
            return [{"body": each} for each in self.comments] if first else []
        assert path == f"repos/{REPO}/labels", endpoint
        return [{"name": name} for name in LABELS] if first else []

    def send(self, _checkout, method, endpoint, payload):
        self.before(method)
        self.issue["updated_at"] = f"2026-12-24T11:00:0{len(self.writes)}Z"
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
        "assignment": "triage-new",
        "issue": {"repository": REPO, "number": 7},
        "labels": ["bug", "status:ready-to-plan"],
        "next_step": "Plan it.",
        **over,
    }


def applied(scope=None, **over):
    return issue_update.apply(HERE, proposal(**over), scope or approved())


NATIVE: dict = {
    "type": "Bug",
    "effort": "Low",
    "id": "issue7",
    "types": {"Bug": "b", "Task": "t", "Feature": "f"},
}


@pytest.mark.parametrize("bad", [None, "moved", "partial", "hidden"])
def test_effort_is_read_by_field_name_only_on_the_expected_issue(monkeypatch, bad):
    issue = {
        "number": 7,
        "state": "OPEN",
        "id": "issue7",
        "repository": {"nameWithOwner": "other/repo" if bad == "moved" else REPO},
        "viewerCanType": True,
        "viewerCanSetFields": bad != "hidden",
        "issueType": {"name": "Bug"},
        "issueFieldValues": {
            "pageInfo": {"hasNextPage": bad == "partial"},
            "nodes": [
                {"name": "High", "field": {"name": "Priority"}},
                {"name": "Low", "field": {"name": "Effort"}},
            ],
        },
    }
    repo = {
        "issue": issue,
        "issueTypes": {"nodes": [{"id": i, "name": n} for n, i in NATIVE["types"].items()]},
        "issueFields": {
            "nodes": [
                {"name": "Effort", "options": [{"name": n} for n in ("Low", "Medium", "High")]}
            ]
        },
    }
    monkeypatch.setattr(taxonomy, "read", lambda *_: json.dumps({"data": {"repository": repo}}))
    if bad:
        with pytest.raises(PreviewError):
            taxonomy.current(HERE, REPO, 7)
    else:
        assert taxonomy.current(HERE, REPO, 7) == NATIVE


@pytest.fixture
def classified(github, monkeypatch):
    made = github(labels=("keep-me", "bug", "impact:low", "independent"))
    monkeypatch.setattr(taxonomy, "current", lambda *_: dict(made.native))
    monkeypatch.setattr(
        issue_update, "_labels", lambda *_: set(LABELS) | taxonomy.IMPACT | taxonomy.ATTENTION
    )
    made.native = dict(NATIVE)

    def send(checkout, method, endpoint, payload):
        if endpoint == "graphql":
            assert method == "POST" and "updateIssue(" in payload["query"]
            data = payload["variables"]["input"]
            assert data["id"] == "issue7"
            assert data["issueTypeId"] == "t"
            assert data["issueFieldUpdates"] == [
                {"fieldName": "Effort", "operation": "SET", "value": "High"}
            ]
            assert set(data) <= {"id", "issueTypeId", "issueFieldUpdates", "body"}
            if "body" in data:
                made.issue["body"] = data["body"]
            made.native.update(type="Task", effort="High")
            made.writes.append((method, endpoint, payload))
        elif method == "DELETE":
            assert endpoint.startswith("repos/acme/app/issues/7/labels/")
            made.issue["labels"].remove({"name": endpoint.split("/")[-1]})
            made.writes.append((method, endpoint, payload))
        else:
            made.send(checkout, method, endpoint, payload)

    monkeypatch.setattr(issue_update, "send", send)
    return made


CHOICE: dict = {
    "assessment": {"type": "Task", "effort": "High"},
    "labels": ["debt", "impact:high", "needs:product", "needs:prototype", "needs-decision"],
    "next_step": "Which interaction? Try the shorter one first.",
}


def test_an_assessment_replaces_only_its_own_labels_and_publishes_the_pause(classified):
    done = applied({**approved(), "taxonomy": NATIVE}, **CHOICE)
    assert done["state"] == "updated", done
    assert set(classified.names()) == {"keep-me", *CHOICE["labels"]}
    assert CHOICE["next_step"] in classified.issue["body"]
    assert classified.native == {**NATIVE, **CHOICE["assessment"]}
    assert "needs-decision" in classified.writes[0][2]["labels"], "pause before other edits"
    assert not any(name.startswith("status:") for name in classified.names())


@pytest.mark.parametrize("pause", ["needs-decision", "blocked"])
def test_a_pause_withdraws_independence_even_without_another_attention_label(classified, pause):
    done = applied({**approved(), "taxonomy": NATIVE}, **{**CHOICE, "labels": [pause]})
    assert done["state"] == "updated"
    assert pause in classified.names() and "independent" not in classified.names()


@pytest.mark.parametrize("label", ["needs-decision", "blocked", "status:ready-to-plan"])
def test_no_automatic_reclassification_after_triage(classified, label):
    classified.issue["labels"].append({"name": label})
    assert applied({**approved(), "taxonomy": NATIVE}, **CHOICE)["state"] == "held"
    assert not classified.writes


@pytest.mark.parametrize(
    "answer",
    [
        "Use my private example.",
        "- Use my private example.",
        "2. Use my private example.",
        '- My answer: Use my private example. · The question was "Which?"',
        '- My answer: Another. · The question was "Where?"\nUse my private example.',
        '- Before that I wrote: Use my private example. · The question was "Which?"',
    ],
)
def test_a_private_answer_cannot_be_echoed_on_the_issue(classified, monkeypatch, answer):
    from agent_dispatcher import interactive_result

    monkeypatch.setattr(interactive_result, "answers", lambda *_: [(["Which?"], answer)])
    done = applied(
        {**approved(), "taxonomy": NATIVE},
        **{**CHOICE, "next_step": "Which? Use my private example."},
    )
    assert done["state"] == "held" and not classified.writes


@pytest.mark.parametrize("answer", ["A", "2", "Yes", "No", "plan"])
def test_a_short_answer_is_not_a_substring_ban_on_the_next_step(classified, monkeypatch, answer):
    from agent_dispatcher import interactive_result

    monkeypatch.setattr(interactive_result, "answers", lambda *_: [(["Which?"], answer)])
    classified.issue["labels"].append({"name": "needs-decision"})
    done = issue_update.apply(
        HERE,
        proposal(
            assessment=CHOICE["assessment"],
            labels=["debt"],
            next_step="Now check yesterday's 20 rows before planning.",
        ),
        None,
    )
    assert done["state"] == "updated", done


PLANNED: dict = {
    "assessment": CHOICE["assessment"],
    "labels": ["debt", "needs:product", "status:ready-to-plan"],
}


def test_a_blocked_issue_is_not_given_a_ready_status_even_on_manual_apply(classified):
    classified.issue["labels"] += [{"name": "blocked"}, {"name": "needs-decision"}]
    done = issue_update.apply(HERE, proposal(**PLANNED), None)
    assert done["state"] == "held" and not classified.writes


def test_the_operators_approval_lifts_their_pause_after_all_else(classified):
    classified.issue["labels"].append({"name": "needs-decision"})
    done = issue_update.apply(HERE, proposal(**PLANNED), None)
    assert done["state"] == "updated" and "needs-decision" in done["reason"], done
    assert set(classified.names()) == {"keep-me", "impact:low", *PLANNED["labels"]}
    assert classified.writes[-1][:2] == ("DELETE", "repos/acme/app/issues/7/labels/needs-decision")


def test_a_pause_stays_when_the_issue_could_not_be_changed(classified, monkeypatch):
    classified.issue["labels"].append({"name": "needs-decision"})

    def refused(*_args):
        raise PreviewError("no")

    monkeypatch.setattr(issue_update, "send", refused)
    assert issue_update.apply(HERE, proposal(**PLANNED), None)["state"] == "failed"
    assert "needs-decision" in classified.names()


@pytest.fixture
def results(monkeypatch, tmp_path):
    """Keeps a result of the issue, with what the operator answered."""
    from agent_dispatcher import interactive_result

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    folder = tmp_path / "agent-dispatcher" / "triage-results"
    folder.mkdir(parents=True)
    record: dict = dict.fromkeys(("route", "terminal", "outcome", "next_step"), "x")
    record |= dict.fromkeys(("labels", "evidence", "missing_checks", "gaps", "open_questions"), [])
    record |= {"revisions": {}, "complete": True, "handoff": None}

    def keep(name, at, answer="", **over):
        its = {"assignment": name, "issue": {"repository": REPO, "number": 7}}
        path = folder / f"{name}.json"
        path.write_text(json.dumps({**record, **its, **over}))
        os.utime(path, (at, at))
        if answer:
            interactive_result.note_answer(name, answer)

    return keep


ASKS = {"labels": ["needs-decision"], "next_step": "Build it? I would."}


def given():
    """The approval of a run that starts now, with the answer it is given."""
    from agent_dispatcher import interactive_result

    answer = interactive_result.resolving("Acme/App", 7, "triage-new")
    return {**approved(), "taxonomy": NATIVE, **({"answer": answer} if answer else {})}


def paused(classified, *others):
    classified.issue["labels"] += [{"name": name} for name in ("needs-decision", *others)]


@pytest.mark.parametrize("again", [False, True], ids=["goes on", "asks again"])
def test_an_answer_lifts_the_pause_it_answers_without_another_approval(classified, results, again):
    from agent_dispatcher import interactive_result

    paused(classified)
    results("triage-old", 100, "Go ahead.", **ASKS)
    results("triage-held", 150)  # it was given the answer too, and changed nothing
    interactive_result.note_update("triage-held", issue_update.outcome_of("held", "it changed"))
    scope = given()
    results("triage-new", 200)
    done = applied(scope, **(CHOICE if again else PLANNED))
    assert done["state"] == "updated", done
    assert ("needs-decision" in classified.names()) is again


@pytest.mark.parametrize(
    "case",
    ["none", "late", "changed", "updated", "left", "a damaged result", "blocked too", "aside"],
)
def test_a_pause_that_the_answer_does_not_settle_stays(classified, results, case):
    from agent_dispatcher import interactive_result

    paused(classified, *(["blocked"] if case == "blocked too" else []))
    ask: dict = {"id": "A1", "by": "triage", "title": "It", "example": ["Ana pays 2 euros"]}
    ask |= {
        "question": "Build it?",
        "options": [{"short": s, "says": s, "why": s} for s in ("yes", "no")],
    }
    card: dict = {
        "problem": "It costs.",
        "case": "Ana pays",
        "today": "4 euros",
        "after": "2 euros",
    }
    card |= {"affects": "not counted yet", "proof": "read", "asks": [ask, {**ask, "id": "A2"}]}
    more = {"card": card} if case == "aside" else {}
    results("triage-old", 100, "" if case in ("none", "late") else "Go ahead.", **ASKS, **more)
    if case == "aside":
        kept = interactive_result.card_of("triage-old")
        assert kept and [each["id"] for each in kept["asks"]] == ["A1", "A2"]
        interactive_result.note_answer(
            "triage-old", '- My answer: no · The question was "Build it?"'
        )
    if case in ("updated", "left"):  # one that was left may have changed the issue before that
        results("triage-between", 150)
        interactive_result.note_update("triage-between", issue_update.outcome_of(case, ""))
    if case == "a damaged result":
        results("triage-between", 150, revisions="lost")
    scope = given()
    if case in ("late", "changed"):
        interactive_result.note_answer("triage-old", "No, never build it.")
    done = applied(scope, **PLANNED)
    assert done["state"] == "held" and not classified.writes, done


@pytest.mark.parametrize("lost", ["labels", "status"])
def test_a_pause_is_lifted_only_once_all_else_arrived(classified, monkeypatch, lost):
    paused(classified)
    send = issue_update.send

    def failing(checkout, method, endpoint, payload):
        status = "status:ready-to-plan" in payload.get("labels", ())
        if "labels" in payload and status is (lost == "status"):
            raise PreviewError("GitHub refused the change")
        send(checkout, method, endpoint, payload)

    monkeypatch.setattr(issue_update, "send", failing)
    done = issue_update.apply(HERE, proposal(**PLANNED), None)
    assert done["state"] == "failed" and "needs-decision" in classified.names()
    assert "removed bug, independent" in done["reason"]


def test_a_choice_that_can_wait_for_the_plan_needs_no_pause():
    step = "Plan it. The plan asks which of the two."
    assert taxonomy.valid(PLANNED["assessment"], PLANNED["labels"], step)


def test_an_agent_cannot_apply_a_ready_status_to_an_unconfirmed_native_change(
    classified, monkeypatch
):
    send = issue_update.send

    def failed(*args):
        send(*args)
        if args[2] == "graphql":
            classified.native["effort"] = "Low"

    monkeypatch.setattr(issue_update, "send", failed)
    done = applied(
        {**approved(), "taxonomy": NATIVE},
        assessment=CHOICE["assessment"],
        labels=["status:ready-to-plan"],
    )
    assert done["state"] == "failed" and "status:ready-to-plan" not in classified.names()


def test_a_changed_effort_holds_the_whole_proposal(classified):
    classified.native["effort"] = "Medium"
    done = applied({**approved(), "taxonomy": NATIVE}, **CHOICE)
    assert done["state"] == "held" and "changed" in done["reason"]
    assert not classified.writes


@pytest.mark.parametrize("lost", ["type", "effort", "label", "withdrawal"])
def test_a_partial_classification_is_never_success(classified, monkeypatch, lost):
    send = issue_update.send

    def partial(checkout, method, endpoint, data):
        if method == "DELETE" and lost == "withdrawal":
            return
        send(checkout, method, endpoint, data)
        if endpoint == "graphql" and lost in ("type", "effort"):
            classified.native[lost] = NATIVE[lost]
        if "labels" in data and lost == "label" and "needs:product" in classified.names():
            classified.issue["labels"].remove({"name": "needs:product"})

    monkeypatch.setattr(issue_update, "send", partial)
    assert applied({**approved(), "taxonomy": NATIVE}, **CHOICE)["state"] == "failed"


def test_labels_are_added_and_the_next_step_written_then_read_back(github):
    made = github(labels=("bug", "keep-me"))

    done = applied()

    assert done == {
        "state": "updated",
        "reason": "",
        "added": ["status:ready-to-plan"],
        "next_step": True,
        "seen": "2026-12-24T11:00:01Z",  # after both writes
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
        (
            {"labels": ["bug", "status:verify", "status:ready-to-plan"]},
            "status:ready-to-plan and status:verify",
        ),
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
        (
            "<!--\n## Next step\nhint\n-->\n\nReport.",
            "<!--\n## Next step\nhint\n-->\n\nReport.\n\n## Next step\n\nNew.\n",
        ),
        (
            "````\n```\n## Next step\n```\n````\nEnd",
            "````\n```\n## Next step\n```\n````\nEnd\n\n## Next step\n\nNew.\n",
        ),
        (
            "**Next step:** old\n**Owner:** Sam\n**Blocked by:** #3",
            "**Next step:** New.\n**Owner:** Sam\n**Blocked by:** #3",
        ),
        ("**Next step:** old\n## Notes\nB", "**Next step:** New.\n## Notes\nB"),
        ("**Next step:** old\n<!-- moved:16 -->", "**Next step:** New.\n<!-- moved:16 -->"),
        ("## Next step\n\nOld\n\n  ## Notes\nB", "## Next step\n\nNew.\n\n  ## Notes\nB"),
        ("## Next step\n\nOld\n\n---\nB", "## Next step\n\nNew.\n\n---\nB"),
        (
            "## Next step\n\nOld\n\n**Owner:** Sam\n",
            "## Next step\n\nNew.\n\n**Owner:** Sam\n",
        ),
        ("**Next step:**\n**Owner:** Sam", "**Next step:** New.\n**Owner:** Sam"),
        ("## Next step\n\n## Notes\nB", "## Next step\n\nNew.\n\n## Notes\nB"),
        (
            "## Next step\n\n<!-- one line -->\n",
            "## Next step\n\nNew.\n\n<!-- one line -->\n",
        ),
        ("A --> B", "A --> B\n\n## Next step\n\nNew.\n"),
        ("Close `<!--` here", "Close `<!--` here\n\n## Next step\n\nNew.\n"),
    ],
    ids=[
        *("empty", "section", "subsection", "inline", "crlf", "marker", "quoted", "with-code"),
        *("template-comment", "nested-fence", "inline-labels", "inline-heading", "inline-marker"),
        *("indented-heading", "rule", "label-after", "unfilled-label"),
        *("unfilled-heading", "unfilled-hint", "arrow", "comment-in-code"),
    ],
)
def test_only_the_next_step_of_the_text_changes(body, expected):
    assert issue_update.with_next_step(body, "New.") == expected


@pytest.mark.parametrize(
    "body",
    [
        "## Next step\nA\n## Next step\nB",
        "A\n```\nnever closed",
        "A\n````\nnever closed\n```\n",
        "A <!-- never closed",
        "## Next step\nOld\n\nNotes\n=====\nB",
        "<details>\n\n## Next step\nOld\n\n</details>\n\nB",
        "**Next step:** old <b>\nbold</b>",
        "## Next step\nOld <!-- hidden\n## Notes\n-->",
        "## Next step\n\nOld\n\nNotes\n---\n\nImportant",
        "**Next step:** old\n---\nB",
        "1. a\n\n   ## Next step\n   old\n\n2. b",
        "See [spec][1]\n\n## Next step\n\nOld\n\n[1]: https://example.com",
        "See[^a]\n\n## Next step\n\nOld\n\n[^a]: A note.",
        "## Next step\n\n<!-- hint -->\n\nOld step",
        "## Next step\n\n**Decision needed:** old",
        "**Next step:**\n\nOld step",
    ],
    ids=[
        *("two", "open-code", "shorter-close", "open-comment"),
        *("underlined-heading", "details", "inline-html", "comment-inside"),
        *("dashed-heading", "inline-is-a-heading", "in-a-list", "link-target", "footnote"),
        *("step-after-hint", "step-is-a-label", "step-in-next-paragraph"),
    ],
)
def test_a_text_whose_next_step_cannot_be_told_is_held(github, body):
    made = github(body=body)
    assert (applied()["state"], made.writes) == ("held", [])


@pytest.mark.parametrize(
    ("step", "written"),
    [
        (
            "Ask @someone about `@types/node` and `a < b` <!-- hide",
            "Ask @&#8203;someone about `@types/node` and `a < b` &lt;!-- hide",
        ),
        (r"Ask \@someone", r"Ask \\@&#8203;someone"),
        (r"\` @someone <details> \`", r"\\\` @&#8203;someone &lt;details> \\\`"),
        ("``` @someone `", r"\`\`\` @&#8203;someone \`"),
        ("&#64;someone", "&amp;#64;someone"),
        ("~~~ hide", r"\~~~ hide"),
        ("# Loud", r"\# Loud"),
        ("1. ~~~ hide", r"1\. ~~~ hide"),
        ("Compare a --> b.", "Compare a --&gt; b."),
        ("[a]: https://example.com", r"\[a]: https://example.com"),
        ("See ![x](https://example.com/?q=1)", r"See !\[x](https://example.com/?q=1)"),
        ("## Next step: Plan it.", "Plan it."),
        ("**Next step:** Plan it.", "Plan it."),
        ("**Owner:** decide.", "Owner: decide."),
    ],
)
@pytest.mark.parametrize("body", ["A", "**Next step:** old\n**Owner:** Sam"])
def test_the_agents_words_notify_nobody_and_change_no_other_text(github, step, written, body):
    made = github(body=body)
    assert applied(next_step=step)["state"] == "updated"
    after = made.issue["body"]
    if body == "A":
        assert after == f"A\n\n## Next step\n\n{written}\n"
    else:
        assert after == f"**Next step:** {written}\n**Owner:** Sam"
    # Applied again, it changes nothing.
    applied(next_step=step)
    assert made.issue["body"] == after


def test_a_step_that_would_not_read_as_one_is_held(github, monkeypatch):
    made = github()
    monkeypatch.setattr(issue_update, "_plain", lambda _step: "## Next step")
    assert (applied()["state"], made.writes) == ("held", [])


def test_a_step_that_says_nothing_is_held(github):
    made = github()
    assert (applied(next_step="## Next step")["state"], made.writes) == ("held", [])


def test_an_edit_made_while_the_issue_was_read_is_not_written_over(github, monkeypatch):
    made = github()
    scope, get = approved(), made.get

    def edited(checkout, endpoint):
        answer = get(checkout, endpoint)
        if "/comments" in endpoint:
            made.issue["body"] = "A person's edit."
        return answer

    monkeypatch.setattr(triage_evidence, "github", edited)
    done = applied(scope)
    assert (done["state"], made.writes) == ("held", []) and "changed" in done["reason"]


@pytest.mark.parametrize("word", [True, False], ids=["approved", "operator"])
def test_an_issue_is_not_given_a_second_status(github, word):
    made = github(labels=("bug", "status:building"))
    scope = approved() if word else None
    done = issue_update.apply(HERE, proposal(), scope)
    assert (done["state"], made.writes) == ("held", []) and "status:building" in done["reason"]


@pytest.mark.spec("Choose any open issue")
@pytest.mark.parametrize("had", ["blocked", "status:verify", "needs-decision"])
def test_an_issue_past_triage_changes_only_by_the_operators_word(github, had):
    made = github(labels=("bug", had))
    done = applied(labels=["bug"])
    assert (done["state"], made.writes) == ("held", []) and "past triage or paused" in done[
        "reason"
    ]
    assert issue_update.apply(HERE, proposal(labels=["bug"]), None)["state"] == "updated"


@pytest.mark.parametrize("private", [False, None], ids=["public", "not-said"])
def test_a_public_issue_waits_for_the_operator(github, private):
    made = github()
    made.private = private
    done = applied()
    assert (done["state"], made.writes) == ("held", []) and "public" in done["reason"]
    assert issue_update.apply(HERE, proposal(), None)["state"] == "updated"


@pytest.mark.parametrize("answer", [[{"name": None}], PreviewError("offline")])
def test_labels_that_cannot_be_read_hold_the_proposal(github, monkeypatch, answer):
    made = github()
    scope, get = approved(), made.get

    def broken(checkout, endpoint):
        if "/labels?" not in endpoint:
            return get(checkout, endpoint)
        if isinstance(answer, Exception):
            raise answer
        return answer if endpoint.endswith("&page=1") else []

    monkeypatch.setattr(triage_evidence, "github", broken)
    done = applied(scope)
    assert (done["state"], made.writes) == ("held", [])
    assert "labels could not be read" in done["reason"]


@pytest.mark.spec("One issue triage selection")
@pytest.mark.parametrize(
    ("commented", "seen"),
    [(False, "2026-12-24T11:00:01Z"), (True, "2026-12-24T10:00:00Z")],
    ids=["nothing-new", "a-comment-since"],
)
def test_applying_later_does_not_hide_what_was_said_since(github, commented, seen):
    made = github()
    if commented:
        made.comments.append("Only the web app does.")
        made.issue["updated_at"] = "2026-12-24T10:30:00Z"
    done = issue_update.apply(HERE, proposal(), None, "2026-12-24T10:00:00Z")
    assert (done["state"], done["seen"]) == ("updated", seen)


@pytest.mark.spec("One issue triage selection")
def test_a_comment_made_during_the_update_is_not_taken_for_its_own_change(github):
    made = github()
    made.before = lambda _method: made.comments.append("Wait, the app needs it.")
    done = issue_update.apply(HERE, proposal(), approved(), "2026-12-24T10:00:00Z")
    assert (done["state"], done["seen"]) == ("updated", "2026-12-24T10:00:00Z")


@pytest.mark.spec("One issue triage selection")
def test_what_was_held_keeps_how_the_issue_was_seen(github):
    made = github()
    scope = approved()
    made.comments.append("Only the web app does.")
    done = issue_update.apply(HERE, proposal(), scope, "2026-12-24T10:00:00Z")
    assert (done["state"], done["seen"]) == ("held", "2026-12-24T10:00:00Z")


def test_an_unmapped_repository_holds_the_proposal(monkeypatch):
    monkeypatch.setattr(triage_evidence, "configured_repositories", lambda _root: {})
    assert issue_update.apply_from(HERE, proposal(), None)["state"] == "held"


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
    assert done["state"] == "unknown" and "could not be read back" in done["reason"]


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
