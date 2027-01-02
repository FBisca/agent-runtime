"""What a run's agents tell the operator: kept on this host, checked, and answered by a person."""

import json
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from agent_dispatcher import building, cli, controls, team_board
from agent_runtime import agent_runtime

REQUIRE_OPERATOR = team_board._require_operator  # before any test stands in for the person
pytestmark = [pytest.mark.integration, pytest.mark.spec("Team in sight of the operator")]

RUN, BUILD = "planning-0f3a", "building-0f3a"
GATHER = {"tell": "agent", "name": "gather", "state": "working", "doing": "Reads the issue."}
DECISION = {
    "tell": "decision",
    "id": "D1",
    "choice": "Keep the header row in an empty export.",
    "rejected": "An empty file.",
    "why": "The import refuses a file with no header.",
    "source": "src/export.py:1-3",
    "yours": True,
}
PULL = {
    "tell": "pull_request",
    "repository": "acme/app",
    "number": 12,
    "title": "Keep the last row",
    "into": "trunk/keep-last-row",
    "state": "open",
}
ASK = {
    "tell": "question",
    "id": "Q1",
    "agent": "decision",
    "question": "May the old column be deleted?",
    "recommendation": "No, keep it until the next release.",
    "why": "Deleting it cannot be undone, and no rule covers it.",
}
CONCERN = {
    "tell": "concern",
    "id": "C1",
    "agent": "reviewer",
    "about": "T1",
    "concern": "No scenario covers a table of one row.",
    "suggestion": "Add one, or say why it is left out.",
}


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(team_board, "_require_operator", lambda: None)
    return tmp_path / "state"


def board_now():
    seen = team_board.read(RUN)
    assert seen is not None
    return seen


def test_the_board_holds_the_latest_of_each_agent_decision_and_pull_request():
    board = team_board.Board(RUN, clock=lambda: 100.0)
    for told in (GATHER, DECISION, PULL):
        assert board.tell(told) == {"kept": True}
    team_board.Board(RUN, clock=lambda: 160.0).tell({**GATHER, "state": "done", "doing": "Done."})
    seen = board_now()
    assert seen["agents"] == [{"name": "gather", "state": "done", "doing": "Done.", "since": 160.0}]
    assert [row["id"] for row in seen["decisions"]] == ["D1"]
    assert seen["decisions"][0]["why"] == DECISION["why"]
    assert [(row["number"], row["into"]) for row in seen["pull_requests"]] == [
        (12, "trunk/keep-last-row")
    ]


def test_an_agent_keeps_its_time_while_it_only_says_more_of_the_same():
    team_board.Board(RUN, clock=lambda: 100.0).tell(GATHER)
    team_board.Board(RUN, clock=lambda: 130.0).tell({**GATHER, "doing": "Reads the code."})
    (agent,) = board_now()["agents"]
    assert (agent["doing"], agent["since"]) == ("Reads the code.", 100.0)


def test_a_reviewers_concern_is_kept_for_the_operator_to_read():
    board = team_board.Board(RUN)
    assert board.tell(CONCERN) == {"kept": True}
    (kept,) = board_now()["concerns"]
    assert (kept["about"], kept["concern"]) == ("T1", CONCERN["concern"])
    assert team_board.waiting(RUN) == []  # it holds nothing up by itself


def test_a_run_that_told_nothing_has_no_board():
    assert team_board.read(RUN) is None
    assert team_board.waiting(RUN) == []


@pytest.mark.parametrize(
    "told",
    [
        None,
        {},
        {**GATHER, "tell": "surprise"},
        {**GATHER, "extra": 1},
        {**GATHER, "state": "approved"},
        {**GATHER, "name": "gather\x1b[2J"},
        {**GATHER, "doing": "two\nlines"},
        {**GATHER, "doing": "x" * (team_board.LINE_CHARS + 1)},
        {**GATHER, "doing": "ghp_" + "a1" * 18},
        {**GATHER, "doing": 'password = "hunter2hunter2"'},
        {**DECISION, "why": ""},
        {key: value for key, value in DECISION.items() if key != "source"},
        {**DECISION, "yours": "yes"},
        {**PULL, "number": True},
        {**PULL, "state": "merged by me"},
        {**ASK, "recommendation": " "},
        {**CONCERN, "suggestion": None},
    ],
)
def test_what_is_not_plain_and_whole_is_not_kept(told):
    answer = team_board.Board(RUN).tell(told)
    assert answer["kept"] is False and answer["refused"]
    assert team_board.read(RUN) is None


def test_a_board_does_not_grow_without_a_bound():
    board = team_board.Board(RUN)
    answers = [board.tell({**GATHER, "name": f"agent-{at}"}) for at in range(team_board.ROWS + 1)]
    assert answers[-2] == {"kept": True} and answers[-1]["kept"] is False
    assert board.tell({**GATHER, "name": "agent-0", "state": "done"}) == {"kept": True}


def test_a_question_waits_until_the_operator_answers_it():
    board = team_board.Board(RUN)
    board.tell(ASK)
    assert board.answer_to("Q1") is None
    (question,) = team_board.waiting(RUN)
    assert (question["question"], question["agent"]) == (ASK["question"], "decision")
    team_board.answer(RUN, "Q1", "Keep it.\nDelete it in the next plan.")
    assert board.answer_to("Q1") == "Keep it.\nDelete it in the next plan."
    assert team_board.waiting(RUN) == []


def test_only_the_operator_answers(monkeypatch):
    team_board.Board(RUN).tell(ASK)

    def refuse():
        raise team_board.Unavailable("only you can answer")

    monkeypatch.setattr(team_board, "_require_operator", refuse)
    with pytest.raises(team_board.Unavailable, match="only you"):
        team_board.answer(RUN, "Q1", "yes")
    assert team_board.Board(RUN).answer_to("Q1") is None


@pytest.fixture
def agent(tmp_path, monkeypatch):
    """An agent's own session on this Mac, where the operator's is asked for in vain."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("AGENT_RUNTIME_PLACE", raising=False)
    monkeypatch.setattr(team_board, "_require_operator", REQUIRE_OPERATOR)
    monkeypatch.setattr(agent_runtime, "ps_entry", lambda _pid: (1, "claude"))
    team_board.door().parent.mkdir(parents=True)
    return lambda run=BUILD: cli.main(["answer", run, "Q1", "Go on with these facts."])


def test_an_agent_answers_a_build_only_where_its_operator_lets_it(agent, capsys):
    board = team_board.Board(BUILD)
    board.tell(ASK)
    assert agent() == 2 and board.answer_to("Q1") is None
    assert str(team_board.door()) in capsys.readouterr().err
    team_board.door().touch()
    assert agent() == 0
    said = board.answer_to("Q1")
    assert said == "From an agent of the operator's, not from the operator: Go on with these facts."
    assert agent() == 2, "a question takes one answer"
    with pytest.raises(team_board.Unavailable):
        team_board.answer(BUILD, "Q1", "Yes.")


def test_an_open_door_lets_no_agent_of_a_run_and_no_answer_to_a_plan_through(agent, monkeypatch):
    team_board.door().touch()
    for run in (RUN, BUILD):
        team_board.Board(run).tell(ASK)
    assert agent(RUN) == 2, "what a plan asks is the operator's to decide"
    monkeypatch.setenv("AGENT_RUNTIME_PLACE", "/a/place.json")
    assert agent() == 2
    assert len(team_board.waiting(RUN)) == len(team_board.waiting(BUILD)) == 1


@pytest.mark.parametrize("said", ["Yes.", "leave it out", "Done", "go on without it"])
def test_no_answer_of_an_agent_counts_as_the_operators_own_yes(said):
    words = (building.YES, building.DID, building.OPEN)
    assert any(each.fullmatch(said) for each in words)
    assert not any(each.fullmatch(team_board.AGENT + said) for each in words)


def test_an_answer_belongs_to_the_question_that_was_read():
    board = team_board.Board(RUN)
    board.tell(ASK)
    # The agent cannot put another question under the answer, before or after it is given.
    assert board.tell({**ASK, "question": "May everything be deleted?"})["kept"] is False
    team_board.answer(RUN, "Q1", "Yes.")
    assert board.tell({**ASK, "question": "May everything be deleted?"})["kept"] is False
    assert board.tell(ASK) == {"kept": True}  # said again by an agent that lost its reply
    assert board_now()["questions"][0]["question"] == ASK["question"]


@pytest.mark.parametrize("said", ["", "  \n", "\x1b[2J", "x" * 4_001, "ghp_" + "a1" * 18])
def test_an_answer_is_plain_text(said):
    team_board.Board(RUN).tell(ASK)
    with pytest.raises(team_board.Unavailable):
        team_board.answer(RUN, "Q1", said)
    assert len(team_board.waiting(RUN)) == 1


def test_a_question_is_answered_once_and_must_exist():
    team_board.Board(RUN).tell(ASK)
    with pytest.raises(team_board.Unavailable):
        team_board.answer(RUN, "Q2", "Yes.")
    team_board.answer(RUN, "Q1", "Yes.")
    with pytest.raises(team_board.Unavailable):
        team_board.answer(RUN, "Q1", "No.")
    assert team_board.Board(RUN).answer_to("Q1") == "Yes."


def test_the_board_is_private_and_a_damaged_one_is_not_shown(state):
    team_board.Board(RUN).tell(GATHER)
    (path,) = [path for path in state.rglob("*.board.json")]
    assert path.stat().st_mode & 0o077 == 0 and path.parent.stat().st_mode & 0o077 == 0
    path.write_text(json.dumps({"agents": "gather"}))
    assert team_board.read(RUN) is None
    assert team_board.Board(RUN).tell(GATHER)["kept"] is False  # and it is not written over


def test_an_assignment_names_no_other_place(state):
    with pytest.raises(team_board.Unavailable):
        team_board.Board("../escape").tell(GATHER)
    assert not os.path.exists(state / "escape.board.json")


def test_two_answers_at_once_are_both_kept_and_one_question_takes_one():
    board = team_board.Board(RUN)
    for at in range(20):
        board.tell({**ASK, "id": f"Q{at}"})

    def give(at):
        try:
            team_board.answer(RUN, f"Q{at // 2}", f"answer {at}")
        except team_board.Unavailable:
            return None
        return at // 2, f"answer {at}"

    with ThreadPoolExecutor(8) as pool:
        given = [said for said in pool.map(give, range(40)) if said]
    assert len(given) == 20
    assert all(board.answer_to(f"Q{at}") == said for at, said in given)


def test_an_answer_that_cannot_be_read_is_never_replaced(state):
    board = team_board.Board(RUN)
    board.tell(ASK)
    team_board.answer(RUN, "Q1", "Yes.")
    (path,) = [path for path in state.rglob("*.answer-*.json")]
    path.write_text("damaged")
    with pytest.raises(team_board.Unavailable):
        team_board.answer(RUN, "Q1", "No.")
    assert path.read_text() == "damaged" and board.answer_to("Q1") is None


def test_spaces_cannot_push_words_to_a_line_of_their_own():
    team_board.Board(RUN).tell({**ASK, "question": "Tidy it?" + " " * 120 + "Recommends: No."})
    assert team_board.waiting(RUN)[0]["question"] == "Tidy it? Recommends: No."


def test_the_runtime_decides_who_the_operator_is(monkeypatch):
    team_board.Board(RUN).tell(ASK)
    monkeypatch.setattr(team_board, "_require_operator", REQUIRE_OPERATOR)
    runtime = controls.runtime_boundary()

    def refuse():
        raise runtime.ControlError("not at the operator's terminal")

    monkeypatch.setattr(runtime, "require_operator", refuse)
    with pytest.raises(team_board.Unavailable, match="operator's terminal"):
        team_board.answer(RUN, "Q1", "Yes.")
    assert len(team_board.waiting(RUN)) == 1


def test_an_agent_reads_its_answer_by_the_id_it_gave():
    board = team_board.Board(RUN)
    board.tell({**ASK, "id": " Q  1"})
    team_board.answer(RUN, "Q 1", "Yes.")
    assert board.answer_to(" Q  1") == "Yes."
