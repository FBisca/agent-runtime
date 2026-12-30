"""Explain: an agent of its own tells the operator in plain words what waits for them."""

import json
import subprocess
import threading
from pathlib import Path

import pytest
from agent_dispatcher import explaining, planning, run_place, seat, tui
from agent_dispatcher.places import Refused
from test_attention import asks_nothing
from test_build_screen import build
from test_open_issue import builds, runs
from test_plan_screen import HELP, carded, plan, shows
from test_planning import built, home  # noqa: F401
from test_team_screen import opened
from test_tui import HELD, job, over, select, text, world  # noqa: F401

pytestmark = [pytest.mark.spec("Explain what waits")]
APP = "acme/app"
BOTH = ["claude-code", "pi-openai"]


@pytest.fixture
def desk(home, monkeypatch):  # noqa: F811
    """What opens a session, with the terminals that are live."""
    kept = {"live": [], "opened": []}

    def beside(name, program, _cwd):
        folder = next(iter(explaining.root().glob("explain-*/seat/start.json"))).parent
        said = json.loads((folder / "start.json").read_text())
        kept["opened"].append((name, said["program"], json.loads(place(said).read_text())))
        kept["live"].append({"address": f"t{len(kept['opened'])}", "name": name})
        return kept["live"][-1]["address"]

    def place(said):
        return Path(said["env"]["AGENT_RUNTIME_PLACE"])

    monkeypatch.setattr(seat.triage_terminal, "beside", beside)
    monkeypatch.setattr(planning, "may_start", lambda *_a: None)
    monkeypatch.setattr(planning, "_live", lambda: list(kept["live"]))
    monkeypatch.setattr(planning, "free", lambda _name: None)
    return kept


def about(run="", **over):
    return {
        "repository": APP, "number": 7, "run": run, "event": f"asks {run}", "step": "Build",
        "word": "asks you", "says": "Have you done it already?", "screen": "The card.", **over,
    }  # fmt: skip


def uses():
    return [json.loads(line) for line in (explaining.root() / explaining.USES).open()]


@pytest.mark.integration
@pytest.mark.parametrize("route", BOTH)
def test_it_reads_the_screen_and_what_the_run_keeps_and_can_change_neither(desk, route):
    run = planning.Run("planning-0123456789ab", APP, 7, "Last row", "claude", phase="ready")
    run.save()
    (run.folder / "brief.md").write_text("Every row is kept.")
    (run.folder / "driver.log").write_text("a log")
    address, name = explaining.explain(about(run.id), route)
    ((opened_as, program, place),) = desk["opened"]
    assert (address, name) == ("t1", opened_as) and name.startswith("explain-app-7-")
    given = next(explaining.root().glob("explain-*/given"))
    assert {each.name for each in given.iterdir()} == {"screen.md", "brief.md"}
    assert (given / "screen.md").read_text() == (
        "Build · asks you · Have you done it already?\n\nThe card.\n"
    )
    said = " ".join(program)
    assert str(given) in said and explaining.FIRST in said and "unvalidated" not in said
    assert "{given}" not in said and "{also}" not in said
    assert str(given) in place["read"]
    assert not any(str(given).startswith(each) for each in place["write"])
    assert not any(str(run.folder).startswith(each) for each in place["write"] + place["read"])


@pytest.mark.integration
def test_the_same_question_opens_the_same_session_until_it_is_closed(desk):
    first = explaining.explain(about("a"), BOTH[0])
    assert explaining.explain(about("a"), BOTH[0]) == first and len(desk["opened"]) == 1
    old = next(explaining.root().glob("explain-*/seat"))
    began = subprocess.Popen(["sleep", "60"], start_new_session=True)
    threading.Thread(target=began.wait, daemon=True).start()
    said = {"pid": began.pid, "began": seat.drive.began(began.pid)}
    (old / "began.json").write_text(json.dumps(said))
    assert explaining.explain(about("b"), BOTH[0]) != first, "another question has another one"
    assert began.wait(5) is not None and not old.exists(), "and the one before it ends"
    desk["live"].clear()
    explaining.explain(about("a"), BOTH[0])
    assert len(desk["opened"]) == 3
    assert len(list(explaining.root().glob("explain-*"))) == 1, "what was closed is cleaned up"
    assert [(each["run"], each["screen"]) for each in uses()] == [
        ("a", "The card."), ("b", "The card."), ("a", "The card."),
    ]  # fmt: skip


@pytest.mark.integration
def test_one_that_does_not_open_leaves_nothing(desk, monkeypatch):
    def fails(*_a):
        raise Refused("no terminal")

    monkeypatch.setattr(seat.triage_terminal, "beside", fails)
    with pytest.raises(Refused, match="no terminal"):
        explaining.explain(about(), BOTH[0])
    assert not list(explaining.root().glob("explain-*"))
    assert not list(run_place.folder("x").parent.glob("explain-*"))
    assert not (explaining.root() / explaining.USES).exists()


@pytest.fixture
def explained(monkeypatch):
    kept = {"about": [], "opened": []}

    def explain(said, route):
        kept["about"].append((said, route))
        return "t9", "explain-app-7"

    monkeypatch.setattr(explaining, "explain", explain)
    monkeypatch.setattr(planning, "offered", lambda *_a: BOTH)
    monkeypatch.setattr(tui, "foreground", lambda *args: kept["opened"].append(args))
    return kept


SCREENS = {
    "a result": lambda w: runs(
        w, {**over("a", "completed", result=1)[0], "update": HELD}, ["triage"]
    ),
    "a start to approve": lambda w: runs(w, {**job("a", "approval"), "request": "r"}, ["triage"]),
    "a failed triage": lambda w: runs(w, job("a", "failed"), ["triage"]),
    "a plan": lambda w: shows(w, carded(asks=(HELP,))),
    "a plan to approve": lambda w: shows(w, asks_nothing()),
    "a plan that asks": lambda w: shows(w, plan("asking")),
    "a build": lambda w: builds(w, build("ready")),
    "a failed build": lambda w: builds(w, build("failed")),
}


@pytest.mark.parametrize("beside", ["alone", "beside a paused issue"])
@pytest.mark.parametrize("of", SCREENS)
def test_each_screen_that_needs_the_operator_offers_it(world, explained, of, beside):  # noqa: F811
    screen = SCREENS[of](world)
    told = world.overview["dispatcher"]
    for name in ("interactive_jobs", "planning", "building"):
        for each in told.get(name, ()):
            each["explains"] = BOTH
    screen.refresh()
    world.settle()
    if beside != "alone":
        paused(screen, 9)
    opened(world, screen, "app #7")
    opened(world, screen, "Explain")
    ((said, _route),) = explained["about"]
    assert (said["repository"], said["number"]) == (APP, 7) and said["word"]
    assert "#7" in said["screen"] and "╭" not in said["screen"]
    assert explained["opened"] == [("attach", "t9", "explain-app-7")]


def paused(screen, number):
    """An issue that waits for its decision on GitHub: it asks, and no run of it does."""
    issue = {"repository": APP, "number": number}
    screen.queue = {"queue": {"workspace": "/w", "next": None, "by_step": {}, "paused": [issue]}}
    return screen


def test_a_paused_issue_is_explained_with_what_its_triage_found(world, explained):  # noqa: F811
    done = {**over("triage-a", "completed", result=1)[0], "update": {"state": "updated"}}
    screen = paused(shows(world, jobs=[done]), 7)
    (row,) = screen._explain_rows(60, {"repository": APP, "number": 7, "explains": BOTH})
    row.open()
    world.settle()
    ((said, _route),) = explained["about"]
    assert said["run"] == "triage-a" and said["word"]


def test_enter_never_explains_before_something_else_is_there(world, explained, monkeypatch):  # noqa: F811
    screen = runs(world, {**job("a", "approval"), "request": "r", "explains": BOTH}, ["triage"])
    opened(world, screen, "app #7")
    screen.views[-1].selected = None
    keys = [("explain", APP, "#7"), ("github", "u")]
    rows = [tui.Row(tui.Line("x"), key, lambda: None) for key in keys]
    monkeypatch.setattr(screen, "_rows", lambda *_a: rows)
    screen.frame(60, 30)
    assert screen.views[-1].selected is None


def test_what_needs_nobody_is_not_explained(world, explained):  # noqa: F811
    screen = shows(world, plan("planning", board=None, explains=BOTH))
    opened(world, screen, "app #7")
    assert "Explain" not in " ".join(text(screen, 72, 120))


def test_without_a_place_to_run_it_is_not_offered(world, explained):  # noqa: F811
    screen = shows(world, carded(asks=(HELP,)))
    opened(world, screen, "app #7")
    assert "Explain" not in " ".join(text(screen, 72, 120))


def test_an_operator_who_left_is_not_pulled_back(world, explained):  # noqa: F811
    screen = shows(world, carded(asks=(HELP,)) | {"explains": BOTH})
    opened(world, screen, "app #7")
    select(screen, "Explain")
    screen.press("enter")
    screen.press("escape")
    world.settle()
    assert explained["about"] and not explained["opened"]
