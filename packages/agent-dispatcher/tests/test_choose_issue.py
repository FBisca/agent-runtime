"""Any open issue, chosen by the operator from every configured repository."""

import curses

import pytest
from agent_dispatcher import cli, interactive_result, issue_list, planning, tui
from test_queue_report import github, issue, machine, workspace  # noqa: F401
from test_tui import answer as answered
from test_tui import select, status, text, world  # noqa: F401

pytestmark = [pytest.mark.spec("Choose any open issue")]
APP, WEB = "acme/app", "acme/web"


def listed(repository, number, title, word="not investigated", **over):
    return {
        "repository": repository,
        "number": number,
        "title": title,
        "labels": ["bug", "progress"],
        "word": word,
        "style": "dim",
        "said": "The heaviest set wins.",
        "created_at": "2026-12-05T00:00:00Z",
        "plan_with": [],
        "ordinary": word == "not investigated",
        **over,
    }


ISSUES = [
    listed(APP, 9, "Lists load from the phone", labels=["assistant"]),
    listed(APP, 7, "Assisted lifts rank by the raw number"),
    listed(WEB, 31, "The help page is current", "blocked"),
    listed(WEB, 30, "Rope climbs use a rope", "ready to plan", plan_with=["pi-openai"]),
]


@pytest.fixture
def ran(monkeypatch):
    commands = []
    monkeypatch.setattr(issue_list, "read", lambda _workspace: ISSUES)
    monkeypatch.setattr(tui, "run_command", lambda argv, *_a, **_k: commands.append(argv[4:]) or "")
    monkeypatch.setattr(tui, "limits_on", lambda _status, _provider: [])
    return commands


def shows(world, pick=False, **queue):  # noqa: F811
    found = {"workspace": "/work/plans", "next": None, "by_step": {"triage": 3}, **queue}
    world.queue = {"queue": found, "way_out": None}
    world.overview = answered(dispatcher={**status(), "planning": [], "interactive_jobs": []})
    screen = tui.Screen(world.start, world.written.append, lambda: world.now, pick=pick)
    screen.refresh(queue=True)
    world.settle()
    return screen


def typed(world, screen, said):  # noqa: F811
    for key in said:
        screen.press(key)
        world.settle()


def names(screen):
    return [line.split()[0] for line in text(screen, 72, 50) if line.lstrip().startswith("#")]


def test_i_lists_every_open_issue_by_repository(world, ran):  # noqa: F811
    screen = shows(world)
    typed(world, screen, "i")
    assert names(screen) == ["#9", "#7", "#31", "#30"]
    said = "\n".join(text(screen, 72, 50))
    assert "all 4" in said and "app 2" in said and "web 2" in said
    assert "Lists load from the phone" in said and "blocked" in said


def test_typing_narrows_the_list_and_a_title_comes_before_a_label(world, ran):  # noqa: F811
    screen = shows(world)
    typed(world, screen, "iassist")
    assert names(screen) == ["#7", "#9"]
    typed(world, screen, ["escape", *"#31"])
    assert names(screen) == ["#31"]
    typed(world, screen, ["backspace"])
    assert names(screen) == ["#31", "#30"]
    typed(world, screen, "zz")
    assert names(screen) == [] and "No open issue matches." in "\n".join(text(screen, 72, 50))


def test_letters_that_are_keys_elsewhere_are_only_typed(world, ran):  # noqa: F811
    screen = shows(world)
    typed(world, screen, "i")
    before = list(world.ran)
    assert all(screen.press(key) for key in "qpdutgi")
    assert "qpdutgi" in "\n".join(text(screen, 72, 50)) and world.ran == before


def test_a_repository_is_listed_alone(world, ran):  # noqa: F811
    screen = shows(world)
    typed(world, screen, ["i", "\t"])
    assert names(screen) == ["#9", "#7"]
    typed(world, screen, ["right"])
    assert names(screen) == ["#31", "#30"]
    typed(world, screen, ["right"])
    assert len(names(screen)) == 4


@pytest.mark.parametrize("number", ["7", "31"], ids=["not investigated", "blocked"])
def test_the_chosen_issue_is_investigated_whatever_its_state(world, ran, number):  # noqa: F811
    screen = shows(world)
    typed(world, screen, ["i", *number, "enter"])
    said = " ".join("\n".join(text(screen, 72, 50)).split())
    assert "Choosing one approves it" in said
    assert ("waits for your word" in said) is (number == "31")
    select(screen, "Investigate with Pi")
    typed(world, screen, ["enter"])
    name = f"{APP if number == '7' else WEB}#{number}"
    assert ran[0][:5] == ["triage-interactive", "--investigate", "--issue", name, "--any"]
    assert "pi-openai/" in ran[0][-1]
    assert [view.kind for view in screen.views] == ["main"]


def test_only_an_issue_that_is_ready_is_planned(world, ran):  # noqa: F811
    screen = shows(world)
    typed(world, screen, ["i", *"30", "enter"])
    said = "\n".join(text(screen, 72, 50))
    assert "Plan with Pi" in said and "Plan with Claude" not in said
    select(screen, "Plan with Pi")
    typed(world, screen, ["enter"])
    assert ran == [["plan", f"{WEB}#30", "--agent", "pi", "--triage", ""]]


def test_a_limit_is_named_and_its_run_waits_for_a_review(world, ran, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tui, "limits_on", lambda _status, _provider: ["weekly reserve"])
    screen = shows(world)
    typed(world, screen, ["i", *"7", "enter"])
    said = "\n".join(text(screen, 72, 50))
    assert "weekly reserve" in said and "Investigate with Claude anyway" in said
    assert "approves it" not in said


@pytest.mark.parametrize("next_", [{"repository": APP, "number": 9}, None])
def test_the_menu_and_the_triage_screen_offer_another_issue(world, ran, next_):  # noqa: F811
    screen = shows(world, triage=next_)
    if next_:
        select(screen, "Investigate")
        screen.press("right")
    select(screen, "Choose another issue" if next_ else "Choose an issue")
    typed(world, screen, ["enter"])
    assert screen.views[-1].kind == "issues"

    screen = shows(world, triage=next_)
    typed(world, screen, "t")
    select(screen, "Choose another issue")
    typed(world, screen, ["enter"])
    assert screen.views[-1].kind == "issues" and len(names(screen)) == 4


def test_a_list_that_cannot_be_read_says_why(world, ran, monkeypatch):  # noqa: F811
    def refused(_workspace):
        raise ValueError("gh is signed out")

    monkeypatch.setattr(issue_list, "read", refused)
    screen = shows(world)
    typed(world, screen, "i")
    assert "gh is signed out" in "\n".join(text(screen, 72, 50))


# The popup


def test_the_popup_closes_once_the_run_is_approved(world, ran, monkeypatch):  # noqa: F811
    said, answers = "triage-" + "0" * 32, []
    monkeypatch.setattr(tui, "run_command", lambda *_a, **_k: said)
    monkeypatch.setattr(tui, "answer_choice", lambda start, _over: answers.append(start) or "")
    screen = shows(world, pick=True)
    assert len(names(screen)) == 4 and not screen.over
    typed(world, screen, ["7", "enter"])
    select(screen, "Investigate with Claude")
    screen.press("enter")
    assert not screen.over, "nothing approved it yet"
    world.settle()
    assert answers[0]["issue"] == f"{APP}#7" and screen.over


def test_the_popup_stays_to_say_what_is_left(world, ran, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tui, "run_command", lambda *_a, **_k: "triage-" + "0" * 32)
    monkeypatch.setattr(tui, "answer_choice", lambda *_said: "A limit holds this run now.")
    screen = shows(world, pick=True)
    typed(world, screen, ["7", "enter"])
    select(screen, "Investigate with Claude")
    typed(world, screen, ["enter"])
    assert not screen.over and "A limit holds this run now." in "\n".join(text(screen, 72, 50))


def test_escape_leaves_the_popup_only_from_the_whole_list(world, ran):  # noqa: F811
    screen = shows(world, pick=True)
    assert screen.press("7") and screen.press("enter") and screen.press("escape")
    assert screen.press("escape"), "it clears what was typed"
    assert not screen.press("escape")


# What is read, and what a start takes


def test_every_state_is_in_the_operators_words(machine, github, monkeypatch, tmp_path):  # noqa: F811
    issues, _, _ = github
    root = workspace(tmp_path, "repos: {app: ../app}\n")
    states = {
        1: [],
        2: ["status:ready-to-plan"],
        3: ["status:verify"],
        4: ["blocked"],
        5: ["status:ready-to-review"],
    }
    issues.update(
        plans=[],
        app=[
            {
                **issue(n),
                "title": f"Issue {n}",
                "body": "## What\n\nIt breaks.\n<!-- x -->",
                "labels": [{"name": name} for name in ("bug", *labels)],
            }
            for n, labels in states.items()
        ],
    )
    monkeypatch.setattr(interactive_result, "investigated", dict)
    monkeypatch.setattr(planning, "offered", lambda _repository: ["claude-code"])
    listed_ = issue_list.read(str(root))
    assert [each["number"] for each in listed_] == [5, 2, 1, 3, 4]
    found = {each["number"]: each for each in listed_}
    assert {n: each["word"] for n, each in found.items()} == {
        1: "not investigated",
        2: "ready to plan",
        3: "verify",
        4: "blocked",
        5: "your review",
    }
    assert [n for n, each in found.items() if each["plan_with"]] == [2]
    assert found[1]["said"] == "It breaks." and found[4]["labels"] == ["bug"]
    # The operator may start any of them; the queue's own pick stays as strict as it was.
    assert [cli.selection(root, f"acme/app#{n}", True) for n in (3, 4)] == [(APP, 3), (APP, 4)]
    assert cli.selection(root, "acme/app#4") is None
    assert cli.selection(root, "acme/app#6", True) is None


def test_backspace_reaches_the_screen_from_every_terminal():
    assert {tui.KEYS.get(key) for key in (curses.KEY_BACKSPACE, 127, 8)} == {"backspace"}
