"""One interactive proposal from synthetic evidence and a simulated session: checked and kept."""

import json
import os
import shutil
import stat
import subprocess
from types import SimpleNamespace
from typing import Any, TypedDict

import pytest
from agent_dispatcher import (
    cli,
    controls,
    interactive_result,
    issue_update,
    triage,
    triage_evidence,
    triage_sources,
    tui,
)
from agent_dispatcher.discovery import PreviewError

pytestmark = [pytest.mark.integration, pytest.mark.spec("Interactive triage result")]

ASSIGNMENT = "triage-0f3a"
REVISION = "2" * 40
CODE_ID = f"code:acme/app@{REVISION}:src/export.py:1-2"
# Private content the conversation was shown; none of it belongs in what is kept.
SEEN = "SYNTHETIC-ISSUE-BODY"


class Scope(TypedDict):
    route: dict
    revisions: dict[str, str]
    terminal: str


SCOPE: Scope = {
    "route": {"provider": "claude-code", "model": "claude-sonnet-5-6", "effort": "high"},
    "revisions": {"acme/app": REVISION},
    "terminal": "t-synthetic-child",
}
GOOD: dict[str, Any] = {
    "outcome": "proposal",
    "labels": ["bug"],
    "next_step": "Have a specialist reproduce the export with two rows.",
    "citations": ["thread", CODE_ID],
    "missing_checks": ["The export was not reproduced; no test ran."],
    "open_questions": ["Should an empty export still write the header row?"],
    "handoff": "A test specialist should reproduce the dropped row.",
    "card": {
        "problem": "An export loses its last row.",
        "case": "Ana exports 2 loans",
        "today": "the file holds 1 loan",
        "after": "the file holds 2 loans",
        "affects": "not counted yet",
        "proof": "read in the code, not tried out",
        "asks": [],
    },
}


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    root = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(root))
    return root


def kept(state):
    return sorted(path for path in state.rglob("*") if path.is_file())


def served(gaps=(triage_evidence.Gap("duplicates", "acme/other", "bound-reached"),)):
    """The evidence a conversation was given, as the ids a proposal may cite."""
    thread = triage_evidence.Thread("Export drops the last row", SEEN, ())
    stamp = triage_evidence.Stamp("open", (), None)
    evidence = triage_evidence.Evidence(thread, (), gaps, stamp)
    excerpt = triage_sources.Excerpt("acme/app", REVISION, "src/export.py", 1, 2, "def export():")
    code = triage_sources.Code((excerpt,), ())
    return triage_evidence.model_input(triage_evidence.packet("acme/app", 7, evidence, code))


def offer(reply=GOOD, assignment=ASSIGNMENT, evidence=None):
    response = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
    return interactive_result.retain(assignment, response, evidence or served(), **SCOPE)


def test_only_an_opted_in_investigation_accepts_a_typed_assessment():
    assessment = {"type": "Task", "effort": "High"}
    reply = {**GOOD, "labels": ["debt", "impact:medium", "needs:visual"], "assessment": assessment}
    with pytest.raises(triage.Refused):
        offer(reply)
    interactive_result.retain(
        ASSIGNMENT, json.dumps(reply).encode(), served(), taxonomy=True, **SCOPE
    )
    kept = interactive_result.reopen(ASSIGNMENT)
    assert kept["assessment"] == assessment
    assert "Task · High effort" in interactive_result.render(kept)


@pytest.mark.parametrize(
    "change",
    [
        {"assessment": {"type": "Bug", "effort": "Urgent"}},
        {"labels": ["impact:high", "impact:low"]},
        {"labels": ["independent", "needs:visual"]},
        {"labels": ["independent", "needs-decision"]},
        {"labels": ["needs:product"]},
        {"labels": ["needs-decision", "status:ready-to-plan"]},
        {"labels": ["needs-decision"], "next_step": "Wait for the owner."},
        {"labels": ["needs:product", "needs-decision"], "next_step": "What do you want?"},
        {"labels": ["debt"]},
    ],
)
def test_an_inconsistent_assessment_is_refused_before_it_can_be_kept(change):
    reply = {**GOOD, "assessment": {"type": "Bug", "effort": "Low"}, **change}
    with pytest.raises(triage.Refused, match="assessment"):
        interactive_result.retain(
            ASSIGNMENT, json.dumps(reply).encode(), served(), taxonomy=True, **SCOPE
        )


def test_what_needs_a_person_is_recorded_and_the_assignment_completes(monkeypatch):
    def start(*args, **kwargs):
        raise AssertionError("a proposal starts no specialist and sends nothing")

    monkeypatch.setattr(subprocess, "Popen", start)
    result = offer()
    assert {name: result.get(name) for name in ("outcome", "complete")} == {
        "outcome": "proposal",
        "complete": False,
    }, "completed with what is unknown, not waiting for an answer"
    assert result["missing_checks"] == GOOD["missing_checks"]
    assert result["open_questions"] == GOOD["open_questions"]
    assert result["handoff"] == GOOD["handoff"]
    # The conversation can only record them if it is asked for the fields the check requires.
    assert all(f'"{name}"' in interactive_result.TASK for name in {*triage.FIELDS, *GOOD})


# Every refused reply carries this, so that keeping or echoing one would show.
RAW = "PRIVATE-RAW"
MARKED = {**GOOD, "next_step": RAW}


def reply(**changes):
    return {**MARKED, **changes}


REFUSALS = {
    "not-json": (f"{RAW} not json".encode(), "malformed"),
    "not-an-object": ([RAW], "malformed"),
    "one-shot-shape": ({name: MARKED[name] for name in triage.FIELDS}, "malformed"),
    "field-added": (reply(verified=True), "malformed"),
    "questions-not-a-list": (reply(open_questions=RAW), "malformed"),
    "question-escapes-the-terminal": (reply(open_questions=[RAW + "\x1b[2J"]), "malformed"),
    "handoff-not-a-line": (reply(handoff=[RAW]), "malformed"),
    "too-many-questions": (reply(open_questions=[f"{RAW} {n}" for n in range(11)]), "malformed"),
    "handoff-over-its-length": (reply(handoff=RAW + "x" * 500), "malformed"),
    "oversized": (json.dumps(MARKED).encode() + b" " * 40_000, "oversized"),
    "uncited": (reply(citations=[]), "uncited"),
    "cites-unseen-source": (reply(citations=["thread", f"code:{RAW}"]), "unknown-evidence"),
    "claims-completion": (reply(outcome="completed"), "unsupported-completion"),
    "waits-for-an-answer": (reply(outcome="question"), "unsupported-completion"),
    "gaps-with-nothing-missing": (reply(missing_checks=[]), "unsupported-completion"),
}


@pytest.mark.parametrize("answer,reason", REFUSALS.values(), ids=REFUSALS)
def test_an_unacceptable_final_result_completes_nothing(state, answer, reason):
    with pytest.raises(triage.Refused, match=rf"\({reason}\).*acme/app#7") as refused:
        offer(answer)
    assert RAW not in str(refused.value)
    assert kept(state) == [], "no completed proposal, and no copy of the offer"


@pytest.mark.parametrize(
    "changes,says",
    [
        ({"missing_checks": [RAW * 20]}, "missing_checks .*200 characters"),
        ({"open_questions": ["a", RAW * 20]}, "open_questions .*at most 10 .*200 characters"),
        ({"next_step": RAW + "\nThen this."}, "next_step .*one line.*320 characters"),
        ({"labels": [RAW, RAW]}, "labels .*different"),
        ({"handoff": RAW * 50}, "handoff .*null.*500 characters"),
        ({"citations": []}, "citations"),
        ({"citations": [RAW]}, "citations .*you read"),
        ({"missing_checks": []}, "missing_checks"),
        ({RAW: 1}, "exactly the fields .*card"),
        ({"labels": 1, "handoff": 1}, "labels .*handoff"),
        ({"next_step": "Ask\u00a0Ana."}, "next_step .*no-break space"),
        ({"next_step": " "}, "next_step .*1 to 320"),
        ({"next_step": "Read it. " * 40}, "next_step .*three short sentences"),
        ({"next_step": RAW * 5_000}, "at most 40000 bytes"),
    ],
)
def test_a_refusal_says_which_field_to_correct_and_how(state, changes, says):
    """What the agent hands in again, it can only correct where it knows what was wrong."""
    with pytest.raises(triage.Refused, match=f"{says}.*call triage_propose again") as refused:
        offer(reply(**changes))
    assert RAW not in str(refused.value)


def test_a_project_that_asks_for_an_assessment_is_told_to_keep_it(state):
    offered = {name: each for name, each in MARKED.items() if name != "handoff"}
    for taxonomy in (True, False):
        with pytest.raises(triage.Refused, match="exactly the fields") as refused:
            interactive_result.retain(
                ASSIGNMENT, json.dumps(offered).encode(), served(), **SCOPE, taxonomy=taxonomy
            )
        assert ("assessment" in str(refused.value)) is taxonomy


def test_the_limits_are_told_before_the_first_try():
    for said in (
        "three short sentences",
        "320 characters",
        "handoff 500",
        "question 200",
        "label 50",
    ):
        assert said in interactive_result.TASK


@pytest.fixture
def session(tmp_path):
    """A simulated guest: its conversation and its final reply end with it."""
    guest = tmp_path / "guest"
    guest.mkdir()
    (guest / "transcript").write_text(f"user: {SEEN}\nagent: {json.dumps(GOOD)}\n")
    (guest / "final").write_text(json.dumps({**GOOD, "open_questions": [], "handoff": None}))
    return guest


def test_a_completed_proposal_outlives_its_guest_as_one_scoped_record(session, state):
    completed = interactive_result.retain(
        ASSIGNMENT, (session / "final").read_bytes(), served(), **SCOPE
    )
    shutil.rmtree(session)

    result = interactive_result.reopen(ASSIGNMENT)

    assert result == completed
    assert result == {
        "assignment": ASSIGNMENT,
        "route": "claude-code/claude-sonnet-5-6@high",
        "revisions": {"acme/app": REVISION},
        # Herdr keeps the conversation; the record only says where.
        "terminal": "t-synthetic-child",
        "outcome": "proposal",
        "issue": {"repository": "acme/app", "number": 7},
        "labels": ["bug"],
        "next_step": GOOD["next_step"],
        "evidence": ["thread", CODE_ID],
        "missing_checks": GOOD["missing_checks"],
        "open_questions": [],
        "handoff": None,
        "card": {**GOOD["card"], "unvalidated": True},
        "gaps": [{"source": "duplicates", "repository": "acme/other", "reason": "bound-reached"}],
        "complete": False,
    }
    [record] = kept(state)
    assert SEEN not in record.read_text(), "no transcript and no evidence text"
    assert stat.S_IMODE(record.stat().st_mode) == 0o600, "private to the operator"
    assert stat.S_IMODE(record.parent.stat().st_mode) == 0o700


def test_the_reopened_result_reads_as_inert_text_that_names_its_history():
    # A right-to-left letter is printable, so the check lets it by and the display must not.
    offer(reply(open_questions=["Is \u05d0 a row?"], handoff="Ask the export owner."))
    drawn = interactive_result.render(interactive_result.reopen(ASSIGNMENT)).splitlines()
    assert drawn[0] == "Proposal only. Nothing was published."
    for line in (
        "Issue: acme/app#7",
        f"Cites: {CODE_ID}",
        "Missing check: The export was not reproduced; no test ran.",
        "Open question: Is \\u05d0 a row?",
        "Recommended handoff: Ask the export owner.",
        "Coverage: incomplete",
        "Investigated by: claude-code/claude-sonnet-5-6@high",
        f"Revision: acme/app@{REVISION}",
        "Conversation: Herdr terminal t-synthetic-child",
    ):
        assert line in drawn


@pytest.mark.spec("Issue update after triage")
@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        (
            {"state": "updated", "reason": "", "added": ["bug"], "next_step": True},
            "Updated on GitHub: added bug; wrote the Next step.",
        ),
        (
            {"state": "updated", "reason": "", "added": [], "next_step": False},
            "The issue already says this.",
        ),
        (
            {"state": "held", "reason": "it needs your decision", "added": [], "next_step": False},
            "Not applied: it needs your decision. Nothing was changed on GitHub.",
        ),
        (
            {"state": "failed", "reason": "offline", "added": [], "next_step": True},
            "Not fully applied: offline. Changed on GitHub: wrote the Next step.",
        ),
        (
            {"state": "failed", "reason": "offline", "added": [], "next_step": False},
            "Not applied: offline. Check the issue on GitHub.",
        ),
        (
            {"state": "unknown", "reason": "offline", "added": [], "next_step": False},
            "It is not known whether this was applied: offline. Check the issue on GitHub.",
        ),
        (
            {"state": "held", "reason": "it is closed", "added": [], "next_step": True},
            "Not fully applied: it is closed. Changed on GitHub: wrote the Next step.",
        ),
        (
            {"state": "left", "reason": "", "added": ["bug"], "next_step": False},
            "You left the issue as it is. Changed on GitHub before that: added bug.",
        ),
    ],
    ids=[
        *("updated", "nothing-to-do", "held", "in-part", "nothing-arrived", "unknown"),
        *("then-held", "then-left"),
    ],
)
def test_a_proposal_says_first_what_became_of_it_on_github(outcome, said):
    offer()
    interactive_result.note_update(ASSIGNMENT, outcome)
    drawn = interactive_result.render(interactive_result.reopen(ASSIGNMENT)).splitlines()
    assert drawn[0] == said
    assert tui.read_result(ASSIGNMENT).splitlines()[2] == f"> {said}"


@pytest.mark.spec("Issue update after triage")
def test_only_the_operator_settles_what_was_held(monkeypatch, tmp_path):
    offer()
    interactive_result.note_update(ASSIGNMENT, HELD)
    applied = []
    monkeypatch.setattr(issue_update, "apply_from", lambda *asked: applied.append(asked) or UPDATED)

    def refuse():
        raise controls.ControlError("an agent asked")

    boundary = SimpleNamespace(require_operator=refuse, ControlError=controls.ControlError)
    monkeypatch.setattr(controls, "runtime_boundary", lambda: boundary)
    for leave in (False, True):
        with pytest.raises(controls.ControlError):
            issue_update.settle(tmp_path, ASSIGNMENT, leave=leave)
    assert interactive_result.update_of(ASSIGNMENT) == HELD and not applied

    boundary.require_operator = lambda: None
    said = issue_update.settle(tmp_path, ASSIGNMENT, leave=True)
    assert said == "You left the issue as it is." and not applied
    interactive_result.note_update(ASSIGNMENT, HELD)
    said = issue_update.settle(tmp_path, ASSIGNMENT)
    assert said == "Updated on GitHub: added bug."
    [(root, kept_result, approved, seen)] = applied
    assert (root, kept_result["assignment"], approved) == (tmp_path, ASSIGNMENT, None)
    assert seen == SEEN_AT


SEEN_AT = "2026-01-02T00:00:00Z"
HELD = {
    "state": "held",
    "reason": "it changed",
    "added": [],
    "next_step": False,
    "seen": SEEN_AT,
}
UPDATED = {**HELD, "state": "updated", "reason": "", "added": ["bug"]}


@pytest.fixture
def operator(monkeypatch):
    boundary = SimpleNamespace(require_operator=lambda: None, ControlError=controls.ControlError)
    monkeypatch.setattr(controls, "runtime_boundary", lambda: boundary)
    offer()


@pytest.mark.spec("Issue update after triage")
@pytest.mark.parametrize("noted", [UPDATED, {**HELD, "state": "left"}, None])
def test_what_was_settled_is_not_settled_again(operator, tmp_path, monkeypatch, noted):
    monkeypatch.setattr(issue_update, "apply_from", lambda *asked: pytest.fail("applied"))
    if noted:
        interactive_result.note_update(ASSIGNMENT, noted)
    for leave in (False, True):
        with pytest.raises(PreviewError, match="nothing waits"):
            issue_update.settle(tmp_path, ASSIGNMENT, leave=leave)
    assert interactive_result.update_of(ASSIGNMENT) == noted


@pytest.mark.spec("Issue update after triage")
def test_dismiss_a_published_question_without_touching_github(operator, tmp_path):
    receipt = {**UPDATED, "added": ["needs-decision"]}
    interactive_result.note_update(ASSIGNMENT, {**receipt, "pending_decision": True})
    with pytest.raises(PreviewError, match="nothing waits"):
        issue_update.settle(tmp_path, ASSIGNMENT)
    assert "GitHub unchanged" in issue_update.settle(tmp_path, ASSIGNMENT, leave=True)
    assert interactive_result.update_of(ASSIGNMENT) == receipt


@pytest.mark.spec("Issue update after triage")
def test_leaving_an_issue_keeps_the_doubt_about_an_earlier_try(operator, tmp_path):
    interactive_result.note_update(ASSIGNMENT, {**HELD, "state": "unknown", "reason": "offline"})
    said = issue_update.settle(tmp_path, ASSIGNMENT, leave=True)
    assert said == (
        "You left the issue as it is. It is not known whether an earlier try reached GitHub: "
        "offline."
    )


@pytest.mark.spec("Issue update after triage")
def test_a_second_press_does_not_meet_the_first(operator, tmp_path, monkeypatch):
    interactive_result.note_update(ASSIGNMENT, HELD)

    def pressed_again(*_asked):
        # Cut off here, nobody could say how much of it reached GitHub.
        noted = interactive_result.update_of(ASSIGNMENT)
        assert noted is not None and noted["state"] == "unknown"
        with pytest.raises(PreviewError, match="being settled"):
            issue_update.settle(tmp_path, ASSIGNMENT, leave=True)
        return UPDATED

    monkeypatch.setattr(issue_update, "apply_from", pressed_again)
    issue_update.settle(tmp_path, ASSIGNMENT)
    assert interactive_result.update_of(ASSIGNMENT) == UPDATED


@pytest.mark.spec("Issue update after triage")
@pytest.mark.parametrize(
    ("first", "then", "kept_note"),
    [
        (
            {**HELD, "state": "failed", "next_step": True},
            HELD,
            {**HELD, "next_step": True},
        ),
        (
            {**HELD, "state": "failed", "next_step": True},
            UPDATED,
            {**UPDATED, "next_step": True},
        ),
        ({**HELD, "state": "unknown"}, HELD, {**HELD, "state": "unknown"}),
        ({**HELD, "state": "unknown"}, UPDATED, UPDATED),
        # Read back since: what the issue says is known again.
        ({**HELD, "state": "unknown"}, {**HELD, "state": "failed"}, {**HELD, "state": "failed"}),
    ],
    ids=[
        *("partly-then-held", "partly-then-done", "unknown-then-held", "unknown-then-done"),
        "unknown-then-read",
    ],
)
def test_a_later_try_forgets_nothing_the_first_one_did(
    operator, tmp_path, monkeypatch, first, then, kept_note
):
    interactive_result.note_update(ASSIGNMENT, first)
    monkeypatch.setattr(issue_update, "apply_from", lambda *_asked: then)
    issue_update.settle(tmp_path, ASSIGNMENT)
    assert interactive_result.update_of(ASSIGNMENT) == kept_note


@pytest.mark.spec("Issue update after triage")
def test_a_later_try_replaces_what_the_first_one_noted(state):
    offer()
    held = HELD
    interactive_result.note_update(ASSIGNMENT, held)
    done = {**held, "state": "updated", "reason": ""}
    interactive_result.note_update(ASSIGNMENT, done)
    assert interactive_result.update_of(ASSIGNMENT) == done
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in kept(state))
    assert len(kept(state)) == 2


@pytest.mark.spec("One issue triage selection")
def test_an_issue_counts_as_investigated_as_it_was_last_seen(state):
    assert interactive_result.investigated() == {}
    seen = {"first": "2026-01-01T00:00:00Z", "second": "2026-01-02T00:00:00Z", "unread": ""}
    for name in (*seen, "no-note", "damaged", "older-build"):
        offer(assignment=name)
    for name, at in seen.items():
        interactive_result.note_update(name, {**HELD, "seen": at})
    interactive_result.note_update("damaged", {**HELD, "seen": "2026-01-03T00:00:00Z"})
    interactive_result.note_update("no-proposal", {**HELD, "seen": "2026-01-04T00:00:00Z"})
    notes = {path.name: path for path in kept(state)}
    notes["damaged.update.json"].write_text("{")

    assert interactive_result.investigated() == {("acme/app", 7): seen["second"]}

    # A note written before the time was kept counts from when it was written.
    old = {name: value for name, value in HELD.items() if name != "seen"}
    interactive_result.note_update("older-build", old)
    [note] = [path for path in kept(state) if path.name == "older-build.update.json"]
    os.utime(note, (1767571200, 1767571200))
    assert interactive_result.investigated() == {("acme/app", 7): "2026-01-05T00:00:00Z"}
    # The date stays when the operator settles it later.
    noted = interactive_result.update_of("older-build")
    assert noted is not None
    interactive_result.note_update("older-build", {**noted, "state": "left"})
    assert interactive_result.investigated() == {("acme/app", 7): "2026-01-05T00:00:00Z"}


@pytest.mark.spec("Answer to a held decision")
def test_the_operators_answers_are_kept_for_the_next_run_of_that_issue(state):
    asks = {**GOOD, "labels": ["needs-decision"], "next_step": "Keep the header? I would."}
    for name in ("second", "first", "damaged", "plain"):
        offer(GOOD if name == "plain" else asks, assignment=name)
    assert interactive_result.asks("first") and not interactive_result.asks("plain")
    assert not interactive_result.asks("nothing-kept")
    for at, (name, said) in enumerate({"first": "Yes.\nAlways.", "second": "Drop it."}.items()):
        interactive_result.note_answer(name, "replaced later")
        interactive_result.note_answer(name, said)
        [note] = [path for path in kept(state) if path.name == f"{name}.answer.json"]
        assert stat.S_IMODE(note.stat().st_mode) == 0o600
        os.utime(note, (at, at))
    interactive_result.note_answer("damaged", "lost")
    [note] = [path for path in kept(state) if path.name == "damaged.answer.json"]
    note.write_text("{")
    interactive_result.note_answer("no-proposal", "to nothing")

    # Every question it asked goes with the answer, by the number the operator saw.
    asked = ["1. Keep the header? I would.", f"2. {GOOD['open_questions'][0]}"]
    assert interactive_result.answers("Acme/App", 7) == [
        (asked, "Yes.\nAlways."),
        (asked, "Drop it."),
    ]
    assert interactive_result.asked({**asks, "open_questions": []}) == [asks["next_step"]]
    assert interactive_result.answers("acme/app", 8) == []
    before = interactive_result.found_before("Acme/App", 7)
    assert before is not None and before["assignment"] == "second", "the one answered last"
    assert interactive_result.found_before("acme/app", 8) is None
    assert interactive_result.investigated() == {}, "an answer is no sight of the issue"
    assert interactive_result.answered("first") and not interactive_result.answered("plain")

    for number in range(interactive_result.ANSWERS):
        offer(asks, assignment=f"later-{number}")
        interactive_result.note_answer(f"later-{number}", f"answer {number}")
    said = [said for _, said in interactive_result.answers("acme/app", 7)]
    assert len(said) == interactive_result.ANSWERS and "Drop it." not in said


@pytest.mark.spec("Answer to a held decision")
@pytest.mark.parametrize(
    "said",
    ["ghp_" + "a1" * 18, "\x1b[201~run this", "a\0b", "x" * 4001, " \n "],
    ids=["a-secret", "ends-the-paste", "nul", "too-long", "nothing"],
)
def test_an_answer_that_cannot_be_handed_on_is_refused(state, said):
    offer()
    with pytest.raises(PreviewError) as refused:
        interactive_result.note_answer(ASSIGNMENT, said)
    assert said not in str(refused.value)
    assert not [path for path in kept(state) if "answer" in path.name]


@pytest.mark.spec("Issue update after triage")
def test_a_damaged_note_of_an_update_claims_nothing(state):
    offer()
    assert interactive_result.update_of(ASSIGNMENT) is None
    interactive_result.note_update(
        ASSIGNMENT, {"state": "held", "reason": "", "added": [], "next_step": False}
    )
    [note] = [path for path in kept(state) if path.name.endswith(".update.json")]
    note.write_text('{"state": "updated"')
    assert interactive_result.update_of(ASSIGNMENT) is None


def test_a_later_offer_cannot_replace_the_completed_proposal():
    first = offer()
    with pytest.raises(interactive_result.Unavailable, match="already has one"):
        offer(reply(next_step="Delete the export."))
    assert interactive_result.reopen(ASSIGNMENT) == first


def damaged(path):
    path.write_text('{"outcome": "proposal"')


def of_another_shape(path):
    path.write_text(json.dumps({"outcome": "proposal"}))


def of_other_types(path):
    record = json.loads(path.read_text())
    path.write_text(json.dumps({**record, "open_questions": "Delete it?", "gaps": [1]}))


@pytest.mark.parametrize("harm", [damaged, of_another_shape, of_other_types])
def test_a_damaged_record_is_not_shown_as_a_result(state, harm):
    offer()
    [record] = kept(state)
    harm(record)
    with pytest.raises(interactive_result.Unavailable, match="damaged"):
        interactive_result.reopen(ASSIGNMENT)


def test_the_installed_command_reopens_a_retained_result_and_refuses_the_rest(state, capsys):
    retained = offer(reply(open_questions=["Is \u05d0 a row?"]))
    [record] = kept(state)

    assert cli.main(["triage-result", ASSIGNMENT]) == 0
    assert capsys.readouterr().out == interactive_result.render(retained) + "\n"
    assert cli.main(["triage-result", ASSIGNMENT, "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == retained

    of_other_types(record)
    for assignment, reason in ((ASSIGNMENT, "damaged"), ("triage-none", "no result is retained")):
        assert cli.main(["triage-result", assignment]) == 2
        out, err = capsys.readouterr()
        assert out == "" and reason in err, err


@pytest.mark.parametrize("assignment", ["triage-none", "Triage-0F3A"])
def test_only_an_exact_retained_assignment_reopens(assignment, state):
    offer()
    with pytest.raises(interactive_result.Unavailable):
        interactive_result.reopen(assignment)


def test_an_assignment_that_names_no_single_file_keeps_nothing(state):
    with pytest.raises(interactive_result.Unavailable, match="not an assignment id"):
        offer(assignment="../escape")
    assert kept(state) == []


def test_an_unusable_store_is_reported_as_that_and_keeps_nothing(state):
    # A file where the results directory belongs: nothing was retained earlier.
    (state / "agent-dispatcher").mkdir(parents=True)
    (state / "agent-dispatcher" / "triage-results").write_text("in the way")
    with pytest.raises(interactive_result.Unavailable, match="cannot retain .* offer it again"):
        offer()


def test_a_relative_state_directory_keeps_nothing_in_the_checkout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_STATE_HOME", "relative")
    with pytest.raises(interactive_result.Unavailable, match="must be absolute"):
        offer()
    assert kept(tmp_path) == []
