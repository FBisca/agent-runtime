"""The card of a plan: only what a person can read in seconds, and what their answers say."""

import json

import pytest
from agent_dispatcher import interactive_result, plan_card
from agent_dispatcher.plan_check import Refused

pytestmark = [pytest.mark.spec("A plan is read in seconds")]
OPTIONS = [
    {"short": "yes", "says": "Yes, charge both books", "why": "The desk does so for a lost one."},
    {"short": "no", "says": "No, leave it out", "why": "One visit, one fee."},
]
ASK = {
    "title": "Two books late",
    "example": ["Last week: Ana borrows 3 books", "This week: 2 of them are late"],
    "question": "Does she pay for both?",
    "options": OPTIONS,
}
CARD = {
    "change": "A late book costs its reader a fee.",
    "today": "2 late books cost nothing",
    "after": "2 late books cost 4 euros",
    "affects": "31 readers with a late book",
    "live": "at the desk, the day it is merged",
    "pull_request": "feat(desk): charge a fee for a late book",
    "steps": {},
    "asks": [{"about": "D14", **ASK}],
}


@pytest.mark.parametrize(
    "title",
    [
        "A late book costs its reader a fee",
        "feat: Charge a fee",
        "feat(desk): charge a fee.",
        "feature(desk): charge a fee",
        "feat(desk):charge a fee",
        "feat(desk): charge a fee\nand more",
        "feat(desk): build T2",
        "feat(desk): charge a fee for #12",
        "fix(desk): resolve GH-12",
        "fix: closes https://github.com/o/r/issues/12",
        "fix: thank @ana",
        "fix: charge\ta fee",
        "fix: charge \u202e a fee",
        "fix: use ghp_" + "a1" * 18,
        "feat(late fees): charge a fee",
        "feat(desk): charge a fee " + "again " * 12,
        None,
    ],
)
def test_the_title_of_the_pull_request_is_a_conventional_commit(tmp_path, title):
    with pytest.raises(plan_card.Refused, match="pull_request"):
        plan_card.card(json.dumps({**CARD, "pull_request": title}), {"D14"}, {"D14", "T2"})


@pytest.mark.parametrize(
    "title",
    [
        str(CARD["pull_request"]),
        "fix!: x",
        "chore(app-core): keep `fee()` as it is",
        "feat(workout_plan): show a week",
        "feat(shared,web): show a week",
        "fix(api/v2): show a week",
        "feat: store pictures in S3",
        "feat: CSV exports hold every row",
    ],
)
def test_a_title_as_repositories_have_them_is_kept(tmp_path, title):
    said = plan_card.card(json.dumps({**CARD, "pull_request": title}), {"D14"}, {"D14", "T2"})
    plan_card.keep(tmp_path, said)
    assert said["pull_request"] == shown(tmp_path)["pull_request"] == title


def test_a_card_with_another_title_still_shows(tmp_path):
    plan_card.keep(tmp_path, {**CARD, "pull_request": "A fee", "asks": []})
    assert shown(tmp_path)["pull_request"] == "" and shown(tmp_path)["change"] == CARD["change"]


def shown(folder):
    said = plan_card.kept(folder)
    assert said is not None
    return said


def test_a_card_a_person_can_read_is_kept_with_what_they_answer(tmp_path):
    assert plan_card.kept(tmp_path) is None
    plan_card.keep(tmp_path, plan_card.card(json.dumps(CARD), {"D14"}))
    said = shown(tmp_path)
    (each,) = said["asks"]
    assert (each["id"], each["by"]) == ("D14", "plan")
    assert (plan_card.short(each, {}), plan_card.changes(said), plan_card.words(said)) == (
        "yes",
        0,
        "",
    )
    plan_card.pick(tmp_path / "answers.json", "D14", 1)
    said = shown(tmp_path)
    assert (plan_card.short(each, said["answers"]), plan_card.changes(said)) == ("no", 1)
    assert plan_card.words(said) == (
        "Keep this plan and change only what follows.\n"
        '- My answer: No, leave it out · The question was "Two books late · Last week: Ana borrows '
        '3 books · This week: 2 of them are late. Does she pay for both?"'
    )
    interactive_result.require_answer(plan_card.words(said))


def test_an_answer_can_be_the_operators_own_words_or_what_is_planned(tmp_path):
    plan_card.keep(tmp_path, plan_card.card(json.dumps(CARD), {"D14"}))
    plan_card.pick(tmp_path / "answers.json", "D14", "Only after 5 days.")
    said = shown(tmp_path)
    assert plan_card.short(said["asks"][0], said["answers"]) == "your own"
    assert plan_card.changes(said) == 1
    assert plan_card.words(said).count("- My answer: Only after 5 days. ·") == 1
    plan_card.pick(tmp_path / "answers.json", "D14", 0)
    said = shown(tmp_path)
    assert plan_card.changes(said) == 0
    assert plan_card.words(said).count("Yes, charge both books (as planned) ·") == 1
    with pytest.raises(interactive_result.Unavailable):
        plan_card.pick(tmp_path / "answers.json", "D14", " ")


def changed(**over):
    return {**CARD, "asks": [{"about": "D14", **ASK, **over}]}


@pytest.mark.parametrize(
    ("said", "why"),
    [
        ("no", "no JSON object"),
        ({**CARD, "more": "x"}, "holds exactly"),
        ({**CARD, "change": "x" * 121}, "at most 120"),
        ({**CARD, "change": "As D14 says, both are charged."}, "'D14'"),
        ({**CARD, "after": "`fee` is on"}, "plain words"),
        ({**CARD, "after": "chargeFee is on"}, "plain words"),
        ({**CARD, "after": "charge_fee is on"}, "plain words"),
        ({**CARD, "after": "S1a holds"}, "'S1a'"),
        ({**CARD, "today": "\u05d0\u05d1"}, "cannot draw"),
        ({**CARD, "today": "\u3164"}, "cannot draw|plain line"),
        ({**CARD, "asks": [{**ASK, "about": ["D14"]}]}, "not one of Your calls"),
        ({**CARD, "today": "See apps/api/src for it"}, "plain words"),
        ({**CARD, "today": "See late-fee.service.ts"}, "plain words"),
        ({**CARD, "asks": []}, "asks nothing about D14"),
        ({**CARD, "asks": CARD["asks"] * 2}, "twice"),
        ({**CARD, "asks": [{"about": "D2", **ASK}]}, "not one of Your calls"),
        ({**CARD, "asks": CARD["asks"] * 6}, "at most 5"),
        (changed(example=[]), "one to three lines"),
        (changed(options=OPTIONS[:1]), "two or three options"),
        (changed(options=[{"says": "Yes"}] * 2), "an option holds exactly"),
        (changed(question="Is\nthat progress?"), "one plain line"),
    ],
)
def test_a_card_that_a_person_cannot_follow_goes_back(said, why):
    with pytest.raises(Refused, match=why):
        plan_card.card(said if isinstance(said, str) else json.dumps(said), {"D14"}, {"D14", "S1a"})


def test_ordinary_words_are_no_code():
    for said in (
        "10 km/h or 1/2 and yes/no, T-shirt, e.g. 5. After it",
        "red/green/blue, 8/8/6 of them on 12/25/2026",
        "Vitamin D3 on an iPhone, a Galaxy S24 or macOS",
    ):
        plain = {**CARD, "today": said}
        assert plan_card.card(json.dumps(plain), {"D14"}, {"D14"})["today"] == said


def test_a_card_is_kept_as_the_screen_can_draw_it():
    said = {**CARD, "today": "Ana\u2019s  best          Approved \u2014 40 \u2192 20"}
    assert plan_card.card(json.dumps(said), {"D14"})["today"] == "Ana's best Approved - 40 -> 20"


@pytest.mark.parametrize(
    "held", ['{"D14": 7}', '{"D14": true}', '{"D14": null}', "[1]", "null", "{"]
)
def test_an_answer_that_is_none_is_passed_over(tmp_path, held):
    plan_card.keep(tmp_path, plan_card.card(json.dumps(CARD), {"D14"}))
    (tmp_path / "answers.json").write_text(held)
    assert shown(tmp_path)["answers"] == {}


@pytest.mark.parametrize("held", ["{}", "[]", '{"asks": 1}', json.dumps({**CARD, "asks": [1]})])
def test_a_card_that_does_not_hold_is_no_card(tmp_path, held):
    (tmp_path / "card.json").write_text(held)
    assert plan_card.kept(tmp_path) is None


def test_no_more_is_asked_than_a_person_decides_at_once():
    names = [f"D{n}" for n in range(1, 8)]
    asks = [{"about": name, **ASK} for name in names[:5]]
    assert len(plan_card.card(json.dumps({**CARD, "asks": asks}), set(names))["asks"]) == 5


def test_a_concern_the_planner_can_settle_is_a_gap_and_no_question(tmp_path):
    said = plan_card.card(json.dumps(CARD), {"D14"})
    said["asks"].append(plan_card.ask(ASK, "C1", "reviewer"))
    assert plan_card.gaps(said, [{"id": "C1"}, {"id": "C2"}]) == 1
    assert plan_card.words({**said, "answers": {}}, 1) == (
        "Keep this plan and change only what follows.\n"
        "- Settle the reviewer's concerns that I was not asked about."
    )


def test_two_steps_of_one_name_are_told_apart_first():
    said = {**CARD, "steps": {"T1": "Fee", "T2": "fee"}, "asks": []}
    with pytest.raises(plan_card.Refused, match="same name"):
        plan_card.card(json.dumps(said), set(), (), ("T1", "T2"))
