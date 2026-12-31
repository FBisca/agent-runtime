"""Every issue an agent worked on, the last one first, with how far it got."""

import json
from datetime import datetime

import pytest
from agent_dispatcher import (
    attention,
    controls,
    following,
    history,
    interactive_result,
    issue_list,
    overview,
    planning,
    tui,
)
from test_attention import asks_nothing
from test_build_screen import BUILD, build
from test_plan_screen import RUN, carded, plan
from test_team_screen import opened
from test_tui import answer, job, need, select, selected, status, text, world  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.spec("History of the issues")]
DAY = 86400
NOON = datetime(2026, 12, 31, 12, 0).timestamp()  # a Thursday, in the zone the tests run in


def triaged(number, at, phase="completed", **over):
    done = {"result": 1, "update": {"state": "updated"}} if phase == "completed" else {}
    ran = {"started_at": at, "title": f"Issue {number}", "board": None}
    name = over.pop("name", f"triage-{number}")
    return {**job(name, phase, number=number), **ran, **done, **over}


def planned(number, at, phase="ready", **over):
    over = {"board": None, **over}
    return plan(
        phase,
        number=number,
        began_at=at,
        title=f"Issue {number}",
        **{"assignment_id": f"planning-{number}", **over},
    )


def waits(number, at):
    """A plan that is ready and leaves nothing to decide."""
    return {**asks_nothing(number=number, began_at=at), "assignment_id": f"planning-{number}"}


def built(number, at, phase="ready", **over):
    return {
        **build(phase, number=number, began_at=at, title=f"Issue {number}"),
        "assignment_id": f"building-{number}",
        **over,
    }


def aside(row, **over):
    """The same run once the operator set it aside, as `history.past` tells of it."""
    return {**row, "phase": "set aside", "live": False, "board": None, **over}


def shows(world, *jobs, plans=(), builds=(), past=(), needs=None, **how):  # noqa: F811
    world.now = NOON
    said = {
        **status(),
        "interactive_jobs": list(jobs),
        "planning": list(plans),
        "building": list(builds),
        "past": list(past),
    }
    world.queue = {"queue": {"workspace": "/work", "next": None, "triage": None, "by_step": {}}}
    world.overview = answer(needs=needs or overview.run_needs(said, {}), dispatcher=said)
    return world.screen(**how)


@pytest.fixture(autouse=True)
def github(monkeypatch):
    """The open issues as the picker lists them, and what each issue that is asked for is called."""
    asked = []

    def gh(*args):
        asked.append(args[2])
        return {"title": f"From GitHub {args[2]}"}

    monkeypatch.setattr(issue_list, "read", lambda _workspace: [])
    monkeypatch.setattr(planning, "_gh", gh)
    monkeypatch.setattr(interactive_result, "note_title", lambda *_: None)
    return asked


def lines(screen, **size):
    said = [" ".join(line.strip("│╭╮╰╯─ ").split()) for line in text(screen, **size)]
    return [line for line in said if line]


def recent(screen, **size):
    said = lines(screen, **size)
    if "Recent [h] History" not in said:
        return []
    said = said[said.index("Recent [h] History") + 1 :]
    return said[: next(i for i, line in enumerate(said) if line[:1] in "→A" or "Ready to" in line)]


# The list


def test_history_has_one_entry_for_each_issue_the_last_first_by_day(world):  # noqa: F811
    runs = [
        triaged(3, NOON - 3600),
        triaged(4, NOON - DAY),
        triaged(5, NOON - 2 * DAY),
        triaged(6, NOON - 2 * DAY - 60),
        triaged(7, NOON - 400 * DAY),
        triaged(8, None),
    ]
    screen = shows(world, *runs)
    screen.press("h")
    said = lines(screen)
    assert said[:-1] == [
        "‹ History 6 issues",
        *("Today", "#3 Issue 3", "✓ Triage 11:00"),
        *("Yesterday", "#4 Issue 4", "✓ Triage 12:00"),
        *("Tuesday 29 December", "#5 Issue 5", "✓ Triage 12:00", "#6 Issue 6", "✓ Triage 11:59"),
        *(f"{datetime.fromtimestamp(NOON - 400 * DAY):%A} 26 November 2025", "#7 Issue 7"),
        "✓ Triage 12:00",
        *("Earlier", "#8 Issue 8", "✓ Triage"),
    ]
    assert said[-1] == "↑↓ move ↵ open / search ← back q quit"


def test_an_entry_shows_each_step_its_issue_went_through(world):  # noqa: F811
    merged = aside(built(7, NOON - 5 * DAY), became="merged")
    was = aside(planned(7, NOON - 6 * DAY), build="merged")
    screen = shows(
        world,
        triaged(7, NOON - 60),
        triaged(8, NOON - 7200),
        triaged(9, NOON - 7300),
        plans=[waits(8, NOON - 7000), planned(9, NOON - 7100, "planning")],
        past=[merged, was],
    )
    screen.press("h")
    said = lines(screen)
    assert "✓ Triage ✓ Plan ✓ Build 11:59" in said, "triaged again after it was built"
    assert "✓ Triage ◆ Plan 10:03" in said
    moving = next(line for line in said if line.endswith("now"))
    assert moving.startswith("✓ Triage ") and moving.endswith(" Plan now")
    assert said.index("#9 Issue 9") < said.index("#7 Issue 7"), "what goes on stands first"


@pytest.mark.parametrize(
    ("runs", "says"),
    [
        ([("completed", 9), ("cancelled", 1)], "✓ Triage"),
        ([("completed", 9), ("failed", 1)], "✓ Triage"),
        ([("cancelled", 1)], "○ Triage"),
    ],
    ids=["done-then-cancelled", "done-then-failed", "cancelled"],
)
def test_a_step_that_was_done_once_stays_done(world, runs, says):  # noqa: F811
    jobs = [
        triaged(7, NOON - ago * 60, phase, name=f"triage-{phase}") for phase, ago in reversed(runs)
    ]
    seen = lambda needs: history.entries({"interactive_jobs": jobs}, needs)[0]  # noqa: E731
    ((step, state),) = seen({}).steps
    assert f"{tui.STEP_LOOKS[state][0]} {step}" == says
    ((_, state),) = seen({jobs[0]["assignment_id"]: attention.URGENT}).steps
    assert tui.STEP_LOOKS[state][0] == "!", "what asks is never hidden behind what was done"


def test_a_plan_that_nobody_built_is_not_done(world):  # noqa: F811
    left = aside(planned(7, NOON - 60))
    ((step, state),) = history.entries({"past": [left]}, {})[0].steps
    assert (step, tui.STEP_LOOKS[state][0]) == ("Plan", "○")


def test_the_repository_is_named_where_it_is_not_the_usual_one(world):  # noqa: F811
    past = [
        aside(built(5, NOON - 90), became="merged", repository="acme/phone-app"),
        aside(planned(5, NOON - 95), build="merged", repository="acme/phone-app"),
    ]
    jobs = [
        *(triaged(n, NOON - n) for n in (1, 2, 3)),
        triaged(4, NOON - 60, repository="acme/phone-app"),
        triaged(5, NOON - 99, repository="acme/phone-app"),
    ]
    screen = shows(world, *jobs, past=past)
    screen.press("h")
    said = lines(screen)
    assert "✓ Triage phone-app 11:59" in said and "✓ Triage 11:59" in said
    assert "#5 phone-app · Issue 5" in said, "with no room beside three steps it leads the title"
    assert all(len(line.left) <= 46 for line in screen.frame(46, 60))
    assert "✓ Triage ✓ Plan ✓ Build phone-app 11:58" in lines(screen, width=72)


def test_a_check_is_about_no_issue(world):  # noqa: F811
    check = {**triaged(1, NOON), "assignment_id": "check-a", "repository": tui.CHECK_REPOSITORY}
    screen = shows(world, check)
    assert not recent(screen)
    screen.press("h")
    assert "No agent worked on an issue yet." in lines(screen)
    assert recent(shows(world, check, debug=True)), "who tests the agents still finds them"


# Its search


def test_history_is_searched_by_number_word_and_repository(world):  # noqa: F811
    jobs = [
        triaged(11, NOON - 60, title="Muted crew gets no push"),
        triaged(12, NOON - 70, title="Quick quote search"),
        triaged(13, NOON - 80, title="Trophies", repository="acme/phone"),
    ]
    screen = shows(world, *jobs)
    screen.press("h")
    for typed, found in (
        ("quick q", [12]),
        ("why?", []),
        ("13", [13]),
        ("phone", [13]),
        ("zz", []),
    ):
        screen.press("/")
        for key in typed:
            assert screen.press(key), "a letter is only typed"
        said = " ".join(lines(screen))
        assert [n for n in (11, 12, 13) if f"#{n} " in said] == found
        assert f"> {typed}" in said and ("No issue matches." in said) == (not found)
        screen.press("escape")
    assert len(screen.views) == 2 and "#11" in " ".join(lines(screen))
    screen.press("/")
    screen.press("1")
    screen.press("2")
    screen.press("backspace")
    screen.press("3")
    screen.press("enter")
    world.settle()
    assert screen.views[-1].target[1:] == ("acme/phone", 13)
    screen.press("left")
    assert "> 13" in " ".join(lines(screen)), "back where it was"
    screen.press("escape")
    screen.press("escape")
    assert len(screen.views) == 1


# The main screen


def test_what_just_ended_stays_in_sight_and_the_rest_is_one_key_away(world):  # noqa: F811
    jobs = [triaged(n, NOON - 60 * n) for n in range(1, 6)]
    screen = shows(world, *jobs)
    assert recent(screen) == [
        *("#1 Issue 1", "✓ Triage 11:59", "#2 Issue 2", "✓ Triage 11:58"),
        *("#3 Issue 3", "✓ Triage 11:57", "▸ 2 more"),
    ]
    select(screen, "2 more")
    screen.press("right")
    assert screen.views[-1].kind == "history"
    screen.press("left")
    screen.press("h")
    assert screen.views[-1].kind == "history"


def test_one_of_another_day_says_which(world):  # noqa: F811
    screen = shows(world, triaged(1, NOON - 2 * DAY))
    assert recent(screen) == ["#1 Issue 1", "✓ Triage 29 Dec"]


def test_what_goes_on_or_waits_stands_above_and_not_twice(world):  # noqa: F811
    going = triaged(1, NOON - 60, "investigating")
    screen = shows(world, going, triaged(2, NOON - 90), plans=[waits(2, NOON - 80)])
    assert not recent(screen)
    said = " ".join(lines(screen))
    assert "Working 1" in said and "Ready for you 1" in said
    assert "[h] history" in said
    world.overview["dispatcher"]["interactive_jobs"][0] = triaged(1, NOON - 60)
    screen.refresh()
    world.settle()
    assert recent(screen) == ["#1 Issue 1", "✓ Triage 11:59"], "it never went missing"


def test_clear_tidies_the_main_screen_and_nothing_of_history(world, tmp_path):  # noqa: F811
    folds = tmp_path / "folds.json"
    past = [aside(built(3, NOON - 180), became="merged")]
    runs = triaged(1, NOON - 60), triaged(2, NOON - 120)
    screen = shows(world, *runs, past=past, folds=folds)
    assert "↳ Clear 3 finished" in lines(screen)
    select(screen, "Clear")
    screen.press("enter")
    assert recent(screen) == ["▸ 3 in History"]
    assert screen.views[-1].selected == ("history",), "the next key acts on what is there"
    assert "Clear" not in " ".join(lines(screen))
    again = shows(world, triaged(4, NOON - 10), *runs, past=past, folds=folds)
    assert recent(again) == ["#4 Issue 4", "✓ Triage 11:59", "▸ 3 more"]
    again.press("h")
    assert "‹ History 4 issues" in lines(again) and "#3 Issue 3" in lines(again)


def test_a_run_that_goes_on_after_a_clear_is_seen_when_it_fails(world, tmp_path):  # noqa: F811
    folds = tmp_path / "folds.json"
    screen = shows(world, plans=[planned(7, NOON - 60, "stopped")], folds=folds)
    select(screen, "Clear")
    screen.press("enter")
    assert recent(screen) == ["▸ 1 in History"]
    went_on = planned(7, NOON - 30, "stopped")  # under the id it had
    assert recent(shows(world, plans=[went_on], folds=folds))[0] == "#7 Issue 7"
    failed = {**went_on, "phase": "failed", "note": "no quota"}
    said = " ".join(lines(shows(world, plans=[failed], folds=folds)))
    assert "NEEDS YOU 1" in said and "Nothing needs you" not in said
    assert not attention.cleared(folds), "what a clear keeps silences no alert"


def test_an_issue_that_is_paused_for_the_operator_is_not_over(world):  # noqa: F811
    paused = [{"repository": "acme/app", "number": 7}]
    screen = shows(world, triaged(7, NOON - 60))
    world.queue["queue"]["paused"] = paused
    screen.refresh(queue=True)
    world.settle()
    said = lines(screen)
    assert "! NEEDS YOU 1" in said and not recent(screen)
    assert "Clear" not in " ".join(said)


# What an issue is called


def test_a_title_that_was_not_kept_is_found(world, github, monkeypatch):  # noqa: F811
    noted = []
    monkeypatch.setattr(interactive_result, "note_title", lambda *said: noted.append(said))
    jobs = [
        triaged(1, NOON - 60, title=""),
        triaged(1, NOON - 90, name="triage-older", title="Kept by an older run"),
        triaged(2, NOON - 120, title=""),
        triaged(3, NOON - 130, title=""),
    ]
    monkeypatch.setattr(
        issue_list, "read", lambda _: [{"repository": "acme/app", "number": 3, "title": "Listed"}]
    )
    screen = shows(world, *jobs)
    assert "#1 Kept by an older run" in recent(screen) and "#2 app" in recent(screen)
    assert not github, "the main screen asks GitHub for none"
    check = {**triaged(1, NOON), "repository": tui.CHECK_REPOSITORY, "title": ""}
    history.titles(history.entries({"interactive_jobs": [check]}, {}, checks=True))
    assert not github, "a check is about no issue there"
    screen.last_issues = ("/work", issue_list.read(""))
    screen.press("h")
    world.settle()
    assert github == ["2"] and noted == [("triage-2", "From GitHub 2")], "kept for the next time"
    assert {"#2 From GitHub 2", "#3 Listed"} <= set(lines(screen))
    screen.press("left")
    screen.press("h")
    world.settle()
    assert github == ["2"], "asked once"


def test_github_that_does_not_answer_leaves_the_rest(world, monkeypatch):  # noqa: F811
    def gh(*_):
        raise planning.Refused("GitHub did not answer")

    monkeypatch.setattr(planning, "_gh", gh)
    screen = shows(world, triaged(1, NOON - 60, title=""), triaged(2, NOON - 70))
    screen.press("h")
    world.settle()
    assert {"#1 app", "#2 Issue 2"} <= set(lines(screen)) and "did not answer" not in " ".join(
        lines(screen)
    )


# One issue


def test_an_issue_shows_what_ran_on_it_and_opens_each(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(planning, "kept", lambda name: {**plan("ready"), "assignment_id": name})
    past = [
        aside(built(7, NOON - DAY), became="merged"),
        aside(planned(7, NOON - 2 * DAY), build="merged", assignment_id="planning-b"),
        aside(planned(7, NOON - 3 * DAY), assignment_id="planning-a"),
    ]
    old = triaged(7, NOON - 4 * DAY, "failed", name="triage-old")
    screen = shows(world, triaged(7, NOON - 60, route="pi-openai"), old, past=past)
    said = opened(world, screen, "#7")
    assert said.index("Issue 7") < said.index("What ran on it 5 runs")
    assert "✓ Triage updated · Pi 11:59" in said
    assert "✓ Build merged · Claude 30 Dec" in said and "✓ Plan built · Claude 29 Dec" in said
    assert "▸ 2 earlier" in said and "failed" not in said
    said = opened(world, screen, "2 earlier")
    assert "○ Plan set aside · Claude 28 Dec" in said and "✕ Triage failed · Claude 27 Dec" in said
    opened(world, screen, "○ Plan")
    assert screen.views[-1].target[1] == "planning-a"
    screen.press("left")
    opened(world, screen, "✕ Triage")
    assert (screen.views[-1].kind, screen.views[-1].target[1]) == ("run", "triage-old")


def listed(monkeypatch, *names):
    """The workspace's open issues: one in each of these repositories."""
    rows = [{"repository": name, "number": 1, "title": "Another"} for name in names]
    monkeypatch.setattr(issue_list, "read", lambda _workspace: rows)


def test_an_issue_that_is_closed_still_shows_its_runs(world, monkeypatch):  # noqa: F811
    listed(monkeypatch, "Acme/App")
    screen = shows(world, triaged(7, NOON - 60))
    said = opened(world, screen, "#7")
    assert "It is not open any more." in said and "✓ Triage updated" in said
    assert "Open on GitHub" in said and "was not read" not in said


def test_an_issue_of_another_workspace_is_not_called_closed(world, monkeypatch):  # noqa: F811
    listed(monkeypatch, "acme/web")
    said = opened(world, shows(world, triaged(7, NOON - 60)), "#7")
    assert "not open any more" not in said
    assert "It is not among this workspace's open issues." in said


def test_an_issue_waits_for_its_workspace_and_says_so_without_one(world, monkeypatch):  # noqa: F811
    listed(monkeypatch, "acme/app")
    screen = shows(world, triaged(7, NOON - 60))
    known, world.queue = world.queue, {"queue": None, "way_out": "no workspace lists it"}
    screen.queue = None  # it was not read yet
    assert "reading the issue…" in opened(world, screen, "#7")
    screen.refresh(queue=True)
    world.settle()
    said = " ".join(lines(screen))
    assert "no workspace lists it" in said and "reading the issue…" not in said
    world.queue = known
    screen.refresh(queue=True)
    world.settle()
    assert "It is not open any more." in " ".join(lines(screen))


@pytest.mark.parametrize("phase", ["approval", "investigating"])
def test_a_run_that_was_never_started_is_not_an_earlier_one(world, phase):  # noqa: F811
    old = triaged(7, NOON - DAY, name="triage-old")
    new = triaged(7, None, phase, name="triage-new", request="r")
    ran = {"interactive_jobs": [new, old]}
    (entry,) = history.entries(ran, {"triage-new": attention.HIGH} if phase == "approval" else {})
    assert [run["assignment_id"] for run in entry.runs] == ["triage-new", "triage-old"]
    screen = shows(world, new, old, triaged(8, NOON))
    screen.press("h")
    said = lines(screen)
    assert said[1:3] == ["Today", "#7 Issue 7"] and "Earlier" not in said


def test_one_that_ended_before_it_was_approved_is_the_last_of_its_issue():
    jobs = [triaged(7, None, "cancelled", name="triage-new"), triaged(7, NOON, name="triage-old")]
    (entry,) = history.entries({"interactive_jobs": jobs}, {})
    assert entry.runs[0]["assignment_id"] == "triage-new", "listed the last first, with no time"


def test_what_asks_is_never_folded_or_outdone(world):  # noqa: F811
    stuck = triaged(7, NOON - DAY, "blocked", name="triage-stuck")
    new = triaged(7, NOON - 60, "investigating", name="triage-new")
    asks = {"triage-stuck": attention.URGENT}
    ((_, state),) = history.entries({"interactive_jobs": [new, stuck]}, asks)[0].steps
    assert state == "asks"
    needs = [{**need("triage_blocked", "acme/app", ticket="#7"), "assignment_id": "triage-stuck"}]
    screen = shows(world, new, stuck, needs=needs)
    screen._open(screen._issue_view("acme/app", 7))
    world.settle()
    said = " ".join(lines(screen))
    assert "2 runs" in said and "earlier" not in said


def test_a_build_whose_pull_request_was_closed_is_not_done():
    closed = built(7, NOON, became="closed")
    ((_, state),) = history.entries({"building": [closed]}, {})[0].steps
    assert state == "dropped"


def test_a_state_of_a_newer_dispatcher_is_named_as_it_is(world):  # noqa: F811
    odd = triaged(7, NOON - 60, "resting", held=False)
    past = [aside(planned(7, NOON - 90), phase="parked")]
    screen = shows(world, odd, past=past)
    screen._open(screen._issue_view("acme/app", 7))
    world.settle()
    said = " ".join(lines(screen))
    assert "Triage resting" in said and "Plan parked" in said


def test_a_status_that_cannot_be_read_is_no_empty_history(world):  # noqa: F811
    screen = shows(world)
    world.overview = answer(dispatcher={"error": "the store is locked"})
    screen.refresh()
    world.settle()
    screen.press("h")
    said = " ".join(lines(screen))
    assert "the store is locked" in said and "No agent worked" not in said


def test_an_issue_nobody_worked_on_looks_as_it_did(world):  # noqa: F811
    screen = shows(world)
    screen._open(screen._issue_view("acme/app", 7))
    world.settle()
    assert "What ran on it" not in " ".join(lines(screen))


# A run that was set aside


@pytest.fixture
def kept(tmp_path, monkeypatch):
    """Runs as this Mac keeps them."""
    monkeypatch.setattr(planning, "_runs", lambda kind="planning": tmp_path / kind)
    monkeypatch.setattr(planning, "_live", list)

    def make(name, **over):
        from agent_dispatcher import building

        kind = building.Build if name.startswith("building-") else planning.Run
        run = kind(name, "acme/app", 7, "Late fees", "claude", **over)
        run.save()
        (run.folder / "plan.yaml").write_text("tickets: []\n")
        (run.folder / "brief.md").write_text("# Late fees\n")
        return run

    return make


def test_what_was_set_aside_is_told_of_and_not_listed(kept):
    kept(RUN, phase="set aside", plan="late-fees", began=5.0, note="waits for you")
    kept(BUILD, phase="set aside", became="merged", of=RUN, began=9.0)
    kept("planning-ffffffffffff", phase="ready", plan="other", began=7.0)
    past = {each["assignment_id"]: each for each in history.past()}
    assert set(past) == {RUN, BUILD}
    assert past[RUN]["build"] == "merged" and past[BUILD]["became"] == "merged"
    assert past[RUN]["began_at"] == 5.0 and past[RUN]["title"] == "Late fees"
    assert [each["assignment_id"] for each in planning.listed()] == ["planning-ffffffffffff"]


@pytest.mark.parametrize("name", [RUN, BUILD])
def test_a_run_that_was_set_aside_opens_to_be_read_only(world, kept, name):  # noqa: F811
    kept(RUN, phase="set aside", plan="late-fees", note="waits for you", ended=9.0)
    kept(BUILD, phase="set aside", became="merged", of=RUN, goal="Late fees", ended=9.0)
    screen = shows(world, past=history.past())
    opened(world, screen, "#7")
    said = opened(world, screen, "Plan" if name == RUN else "Build")
    assert screen.views[-1].target[1] == name and "Late fees" in said
    assert ("✓ built" if name == RUN else "✓ merged") in said
    for action in ("Set aside", "Approve", "Build", "Send back", "Go on", "Stop", "It works"):
        assert f"↳ {action}" not in said
    assert "waits for you" not in said and "Open on GitHub" in said
    if name == RUN:
        world.paged.clear()
        opened(world, screen, "Read plan")
        assert world.paged and "# Late fees" in world.paged[0][0]


def test_the_questions_of_a_built_plan_are_not_asked_again(world, kept, monkeypatch):  # noqa: F811
    kept(RUN, phase="set aside", plan="late-fees", ended=9.0)
    kept(BUILD, phase="set aside", became="merged", of=RUN)
    card = carded()["card"]
    monkeypatch.setattr(planning.plan_card, "kept", lambda _folder: card)
    screen = shows(world, past=history.past())
    opened(world, screen, "#7")
    said = opened(world, screen, "Plan")
    assert card["change"][:20] in said, "what it changes is still told"
    assert card["asks"][0]["title"] not in said and "for you" not in said


def test_a_build_set_aside_before_its_merge_still_names_its_pull_request(world, kept):  # noqa: F811
    url = "https://github.com/acme/app/pull/9"
    kept(BUILD, phase="set aside", of=RUN, goal="Late fees", pull=url, unvalidated=True)
    screen = shows(world, past=history.past())
    opened(world, screen, "#7")
    said = opened(world, screen, "Build")
    assert url in said.replace(" ", "") and "○ set aside" in said
    assert tui.prompts.SAID in said, "wherever its result is shown"


def test_a_merged_build_set_aside_is_not_offered_for_a_check(world, kept):  # noqa: F811
    kept(BUILD, phase="set aside", became="merged", of=RUN, goal="x", after={"live": "yes"})
    screen = shows(world, past=history.past())
    assert "✓ Build merged" in opened(world, screen, "#7")
    said = opened(world, screen, "Build")
    assert "✓ merged" in said and "check it live" not in said


def test_one_odd_run_takes_nothing_else_with_it(kept):
    kept(RUN, phase="set aside")
    odd = kept(BUILD, phase="set aside", of=RUN)
    odd.cli = "another"
    odd.save()
    assert {run["route"] for run in history.past()} == {"claude-code", "another"}


def test_one_that_stopped_with_no_plan_offers_none_to_read(world, kept):  # noqa: F811
    kept(RUN, phase="set aside", note="the lead agent stopped", ended=9.0)
    screen = shows(world, past=history.past())
    opened(world, screen, "#7")
    said = opened(world, screen, "Plan")
    assert "○ set aside" in said and "the lead agent stopped" in said and "Read plan" not in said


def test_a_run_that_is_not_kept_any_more_says_so(world, kept):  # noqa: F811
    screen = shows(world, past=[aside(planned(7, NOON - 60), assignment_id=RUN)])
    opened(world, screen, "#7")
    assert "is not kept on this Mac" in opened(world, screen, "Plan")


def test_the_status_tells_of_what_was_set_aside(kept, monkeypatch):
    kept(RUN, phase="set aside", plan="late-fees")
    monkeypatch.setattr(following, "due", list)
    monkeypatch.setattr(planning, "offered", lambda *_: [])
    monkeypatch.setattr(controls, "request", lambda _asked: {})
    said = overview.dispatcher_status()
    assert [each["assignment_id"] for each in said["past"]] == [RUN] and json.dumps(said)
    assert not attention.runs(said), "nothing of it asks or alerts"
