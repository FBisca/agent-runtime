"""The screen of a plan that the operator drives themselves: what waits, and what they can do."""

import json

import pytest
from agent_dispatcher import explaining, tui
from test_explaining import BOTH, desk, explained  # noqa: F401
from test_planning import home  # noqa: F401
from test_team_screen import opened
from test_tui import ago, answer, driven, need, select, text, world  # noqa: F401

pytestmark = [pytest.mark.spec("Plans driven outside Dispatcher")]
PULL = "https://github.com/acme/app/pull/12"
HOLD = "Do not merge until 1.2.3 is in the stores."


def shows(world, kind, lead="idle", ticket=None, **over):  # noqa: F811
    waits = {**driven("plan-a", 64, lead, merges=[("T2", 12)], done=1), "explains": BOTH, **over}
    world.overview = answer(
        projects=[("app", [waits])],
        needs=[need(kind, "app", "plan-a", ticket=ticket, since=ago(6))],
    )
    return world.screen()


def card(screen):
    return " ".join(" ".join(text(screen, 72, 120)).replace("│", " ").split())


def test_a_plan_with_only_its_merge_left_is_ready_and_not_an_alarm(world):  # noqa: F811
    screen = shows(world, "merges_left")
    said = card(screen)
    assert "NEEDS YOU" not in said and "Ready for you 1" in said and "to finish" in said
    assert "driver stopped" not in said


def seen(state="OPEN", holds="", trouble="", body=""):
    return {"state": state, "body": body, "holds": holds, "trouble": trouble}


FINISH = "pen its lead, and ask it to finish plan-a."


@pytest.mark.parametrize(
    ("said", "says"),
    [
        (seen(), f"Merge #12 on GitHub. Then: o{FINISH}"),
        (seen("MERGED", HOLD), f"#12 is merged. O{FINISH}"),
        (seen(holds=HOLD), f"#12 says: {HOLD} Once that has happened, merge #12 on GitHub."),
        (
            seen("CLOSED", trouble="was closed without a merge"),
            "#12 was closed without a merge. Open its lead, and ask it to go on with plan-a.",
        ),
        ({}, f"GitHub didn't answer about #12. Merge #12 on GitHub. Then: o{FINISH}"),
    ],
)
def test_it_says_what_to_do_with_what_github_says_of_the_merge(world, said, says):  # noqa: F811
    world.pulls = {PULL: said}
    screen = shows(world, "merges_left")
    shown = opened(world, screen, "plan-a") and card(screen)
    assert says in shown and ("T2 merged" in shown) is (said.get("state") == "MERGED")
    assert (HOLD in shown) is bool(said and said["holds"] and said["state"] == "OPEN")


def test_a_merge_that_stops_nothing_asks_for_no_lead(world):  # noqa: F811
    waits = driven("plan-a", 64, "working", merges=[("T2", 12)], done=1)
    world.overview = answer(projects=[("app", [waits])])
    screen = world.screen()
    assert opened(world, screen, "plan-a") and "Merge #12 on GitHub. " in card(screen)
    assert "Then:" not in card(screen) and "Explain" not in card(screen)


def test_an_older_answer_of_github_never_comes_last(world, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(tui, "read_pulls", lambda urls: asked.append(urls) or world.pulls)
    world.pulls = {PULL: seen()}
    screen = shows(world, "merges_left")
    select(screen, "plan-a")
    screen.press("enter")
    held, world.jobs[:] = list(world.jobs), []
    screen._load(tui.View("plan", ("/repos/app", "plan-a")))
    assert not [work for work, _ in world.jobs if work.args == ([PULL],)]
    world.jobs[:] = held
    world.settle()
    assert asked == [[PULL]], "one that is on its way is not asked for again"
    world.pulls = {PULL: seen("MERGED")}
    for _ in range(3):
        screen._load(tui.View("plan", ("/repos/app", "plan-a")))
        world.settle()
    assert asked == [[PULL]] * 2, "a merge is final"


@pytest.mark.parametrize(
    ("kind", "lead", "says"),
    [
        ("driver_gone", "stopped", "Open its lead, and ask it to go on with plan-a."),
        ("driver_gone", None, "Go to its lead's terminal, and ask it to go on with plan-a."),
        ("driver_gone", "gone", "Its lead is gone: open an agent in app, and ask it to go on"),
        ("lead_pending", "stopped", "Open its lead, and answer what it was asked about T1."),
        ("needs_you", "idle", "T1 is yours. Once it is done: open its lead, and say so."),
    ],
)
def test_each_thing_that_stops_it_says_what_to_do(world, kind, lead, says):  # noqa: F811
    screen = shows(world, kind, lead, ticket=None if kind == "driver_gone" else "T1")
    said = opened(world, screen, "plan-a") and card(screen)
    assert says in said and ("↳ Open its lead" in said) is (lead in tui.REACHED)


@pytest.mark.parametrize("name", [None, "my-lead"])
def test_its_lead_opens_as_the_session_it_is(world, monkeypatch, name):  # noqa: F811
    went = []
    monkeypatch.setattr(tui, "foreground", lambda *args: went.append(args))
    screen = shows(world, "merges_left")
    if name:
        world.overview["projects"][0]["plans"][0]["lead"]["name"] = name
    opened(world, screen, "plan-a")
    opened(world, screen, "Open its lead")
    assert went == [("attach", "lead", name or "lead")]


def test_its_pull_request_opens_and_nothing_else_does(world, monkeypatch):  # noqa: F811
    went = []
    monkeypatch.setattr(tui, "open_issue", lambda url: went.append(url) or "opened")
    screen = shows(world, "merges_left")
    opened(world, screen, "plan-a")
    opened(world, screen, "Open #12 on GitHub")
    assert went == [PULL]
    odd = [{"ticket": "T2", "pr": "file:///etc/x"}, {"ticket": "T3", "pr": None}]
    screen = shows(world, "merges_left", awaiting_merge=odd)
    assert "on GitHub" not in opened(world, screen, "plan-a").partition("Actions")[2]


def test_it_is_explained_with_its_tickets_and_its_pull_request(world, explained, tmp_path):  # noqa: F811
    at = tmp_path / "plan.yaml"
    at.write_text("schema: plan/2\n")
    at.with_name("brief.md").write_text("# Why\n")
    world.tickets = [{"id": "T1", "state": "COMPLETE", "reason": "closed early", "delivers": "x"}]
    world.pulls = {PULL: seen(holds=HOLD, body=HOLD)}
    screen = shows(world, "merges_left", path=str(at))
    screen.pulls["https://github.com/acme/other/pull/1"] = seen(body="of another plan")
    opened(world, screen, "plan-a")
    opened(world, screen, "Explain")
    ((said, _route),) = explained["about"]
    assert (said["repository"], said["number"], said["step"]) == ("app", "plan-a", "Plan")
    texts = said["texts"]
    assert texts["plan.yaml"] == "schema: plan/2\n" and texts["brief.md"] == "# Why\n"
    assert json.loads(texts["tickets.json"])[0]["reason"] == "closed early"
    assert json.loads(texts["pulls.json"]) == {PULL: world.pulls[PULL]}
    assert "What to do" in said["screen"] and explained["opened"]


@pytest.mark.integration
@pytest.mark.parametrize("route", BOTH)
def test_its_explanation_names_the_plan_and_holds_what_it_is_given(desk, route):  # noqa: F811
    about = {
        "repository": "app", "number": "a-plan-with-a-very-long-name-of-its-own", "run": "",
        "event": "e", "step": "Plan", "word": "to finish", "says": "", "screen": "The card.",
        "texts": {"pulls.json": "{}"},
    }  # fmt: skip
    _address, name = explaining.explain(about, route)
    assert len(name) <= tui.triage_terminal.NAME_CHARS and "a-plan-with" in name
    given = next(explaining.root().glob("explain-*/given"))
    assert (given / "pulls.json").read_text() == "{}"
    ((_name, program, _place),) = desk["opened"]
    assert "something about the plan a-plan-with-a-very-long-name-of-its-own waits" in str(program)


@pytest.mark.parametrize(
    ("said", "holds", "trouble"),
    [
        ({"body": "\n**Do not merge until 1.2.3 is live.** More.\n\nx"},
         "Do not merge until 1.2.3 is live. More.", ""),
        ({"body": "Adds an article.\n\nDo not merge conflicts by hand."}, "", ""),
        ({"body": None, "statusCheckRollup": None}, "", ""),
        ({"state": "CLOSED"}, "", "was closed without a merge"),
        ({"mergeable": "CONFLICTING"}, "", "conflicts with what is new"),
        ({"statusCheckRollup": [{"conclusion": "SUCCESS"}, {"conclusion": "FAILURE"}]},
         "", "fails its checks"),
        ({"statusCheckRollup": [{"state": "ERROR"}]}, "", "fails its checks"),
        ({"statusCheckRollup": [{"conclusion": "", "status": "IN_PROGRESS"}]}, "", ""),
        ({"state": "MERGED", "statusCheckRollup": [{"conclusion": "FAILURE"}]}, "", ""),
    ],
)  # fmt: skip
def test_what_github_says_is_read_with_what_keeps_a_merge_away(monkeypatch, said, holds, trouble):
    told = {"state": "OPEN", "body": "", "mergeable": "MERGEABLE", "statusCheckRollup": [], **said}

    def ran(argv, _timeout, **_):
        if argv[3] != PULL:
            raise ValueError("not found")
        return json.dumps(told)

    monkeypatch.setattr(tui, "run_command", ran)
    other = "https://github.com/acme/app/pull/13"
    found = tui.read_pulls([PULL, other])
    assert found == {PULL: seen(told["state"], holds, trouble, told["body"]), other: {}}
