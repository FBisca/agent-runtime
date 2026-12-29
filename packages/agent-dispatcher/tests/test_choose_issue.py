"""Any open issue, chosen by the operator from every configured repository."""

import curses
import queue
from types import SimpleNamespace

import pytest
from agent_dispatcher import (
    cli,
    controls,
    interactive_result,
    issue_list,
    overview,
    planning,
    queue_report,
    tui,
)
from test_queue_report import github, issue, machine, workspace  # noqa: F401
from test_tui import answer as answered
from test_tui import report, status, styles, text, world  # noqa: F401
from test_tui import select as moved_to

pytestmark = [pytest.mark.spec("Choose any open issue")]
APP, WEB = "acme/app", "acme/web"
RUN = "triage-" + "0" * 32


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
    monkeypatch.setattr(queue_report, "find_workspace", lambda cwd: (cwd / "plans", []))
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


def select(screen, part):
    """Moves to the row, as someone who had the time to read the card it stands on."""
    moved_to(screen, part)
    screen.asked_at = float("-inf")


def typed(world, screen, said):  # noqa: F811
    for key in said:
        screen.press(key)
        world.settle()


def whole(screen):
    return " ".join("\n".join(text(screen, 72, 50)).split())


def names(screen):
    return [line.split()[0] for line in text(screen, 72, 50) if line.lstrip().startswith("#")]


def test_i_lists_every_open_issue_by_repository(world, ran):  # noqa: F811
    screen = shows(world)
    typed(world, screen, "i")
    assert names(screen) == ["#9", "#7", "#31", "#30"]
    said = "\n".join(text(screen, 72, 50))
    assert "all 4" in said and "app 2" in said and "web 2" in said
    assert "Lists load from the phone" in said and "blocked" in said


def upcoming(world, number=30, repository=WEB):  # noqa: F811
    return shows(world, next={"repository": repository, "number": number, "step": "planning"})


def test_the_next_issue_opens_its_card_from_the_main_screen(world, ran):  # noqa: F811
    screen = upcoming(world)
    select(screen, "web #30")
    screen.press("enter")
    assert "reading the issue…" in whole(screen) and "Plan with" not in whole(screen)
    world.settle()
    assert "Rope climbs use a rope" in whole(screen) and "Plan with Pi" in whole(screen)
    screen.press("left")
    assert len(screen.views) == 1
    select(screen, "web #30")
    screen.press("right")
    said = whole(screen)
    assert "Rope climbs use a rope" in said, "what was read before stands there at once"
    assert "Plan with" not in said and "reading what it says now…" in said


@pytest.mark.parametrize("read, why", [
    (lambda _workspace: ISSUES, "it is not open any more"),
    (lambda _workspace: 1 / 0, "division by zero"),
])  # fmt: skip
def test_a_next_issue_that_cannot_be_shown_says_why(world, ran, monkeypatch, read, why):  # noqa: F811
    monkeypatch.setattr(issue_list, "read", read)
    screen = upcoming(world, number=99)
    select(screen, "web #99")
    screen.press("enter")
    world.settle()
    assert f"the issue was not read: {why}" in whole(screen)
    assert "Open on GitHub" in whole(screen) and "Investigate" not in whole(screen)


def test_an_enter_from_before_the_card_was_read_starts_nothing(world, ran):  # noqa: F811
    screen = upcoming(world)
    select(screen, "web #30")
    for _ in range(2):
        screen.press("enter")
        world.settle()
        text(screen)
    assert ran == [] and screen.views[-1].kind == "issue"
    world.now += tui.TWICE_SECONDS
    screen.press("enter")
    world.settle()
    assert ran and ran[0][0] == "plan"


def test_the_timer_leaves_a_card_alone_that_could_not_be_read(world, ran, monkeypatch):  # noqa: F811
    reads = []
    monkeypatch.setattr(issue_list, "read", lambda _workspace: reads.append(1) or ISSUES)
    screen = upcoming(world, number=99)
    select(screen, "web #99")
    screen.press("enter")
    world.settle()
    screen.refresh()
    world.settle()
    assert len(reads) == 1
    select(screen, "Open on GitHub")
    screen.press("g")
    assert "Open on GitHub" in " ".join(text(screen))
    world.settle()
    assert len(reads) == 2


def test_a_card_left_during_its_read_does_not_bring_back_an_older_list(world, ran):  # noqa: F811
    screen = upcoming(world)
    select(screen, "web #30")
    screen.press("enter")
    screen.press("left")
    screen.last_issues = newer = ("/work/plans", ISSUES[:1])
    world.settle()
    assert screen.last_issues is newer and len(screen.views) == 1


def assessed(monkeypatch):
    found = [
        listed(APP, 7, "Old bug", "blocked", labels=["independent"]),
        listed(
            APP, 8, "Clean up", "ready to plan", labels=["independent"], kind="Task", effort="High"
        ),
        listed(
            WEB,
            7,
            "Swipe to log",
            "your decision",
            decision=True,
            kind="Feature",
            effort="Medium",
            labels=["needs:product", "needs:prototype", "impact:high"],
            next_step="Log on swipe? Try Undo first.",
        ),
        listed(
            WEB,
            52,
            "Missed taps",
            "ready to plan",
            kind="Bug",
            effort="Low",
            labels=["needs:visual", "impact:medium"],
            next_step="Show both targets.",
        ),
    ]
    monkeypatch.setattr(issue_list, "read", lambda _: found)
    return found


def test_attention_groups_cross_repositories_without_confusing_equal_numbers(
    world,  # noqa: F811
    ran,
    monkeypatch,
):
    assessed(monkeypatch)
    screen = shows(world, pick=True)
    words = whole(screen)
    assert "Decide now" in words and "Review before build" in words
    assert "Independent" in words and "Unassessed" in words
    assert names(screen) == ["#7", "#52", "#8", "#7"]
    assert "#7 web Swipe to log" in words and "#7 app Old bug" in words
    typed(world, screen, ["\x06"])
    assert names(screen) == ["#7"] and "Swipe to log" in whole(screen)
    typed(world, screen, ["\x06"])
    assert names(screen) == ["#52"]
    typed(world, screen, ["\x06", "f"])
    assert not names(screen) and "> f" in whole(screen)
    typed(world, screen, ["escape", "h", "i", "g", "h"])
    assert names(screen) == ["#8"] and not ran


def test_the_preview_moves_with_the_cursor_on_phone_and_beside_a_wide_list(world, ran, monkeypatch):  # noqa: F811
    assessed(monkeypatch)
    screen = shows(world, pick=True)

    def phone():
        return "\n".join(text(screen, 42, 26))

    assert "[All] Decide Review" in phone() and "Missed taps" in phone()
    assert "\n\nReview before build" in phone() and "\n\nIndependent" in phone()
    assert "Feature · Medium effort · High impact" in phone()
    assert "Product + prototype" in phone() and "Log on swipe? Try Undo first." in phone()
    screen.press("down")
    assert "Show both targets." in phone() and "Log on swipe" not in phone()
    assert "Visual" in next(line for line in phone().splitlines() if line.startswith("#52"))
    assert not world.jobs and not ran
    screen.notice = "Long notice. " * 60
    assert "esc back" in phone()
    screen.notice = ""
    writes = []
    window = SimpleNamespace(
        getmaxyx=lambda: (26, 120),
        erase=lambda: None,
        refresh=lambda: None,
        addstr=lambda y, x, s, style: writes.append((x, s)),
    )
    tui.draw(window, screen, dict.fromkeys(styles(), 0))
    assert any(x >= 72 and "Show both targets." in s for x, s in writes)
    assert all(x + tui.cells(s) <= 120 for x, s in writes)
    screen.press("enter")
    assert "Low effort" in whole(screen) and "Show both targets." in whole(screen)


def test_a_refresh_moves_the_preview_by_identity_or_clears_it(world, ran, monkeypatch):  # noqa: F811
    found = assessed(monkeypatch)
    screen = shows(world)
    typed(world, screen, ["i", "escape"])
    monkeypatch.setattr(issue_list, "read", lambda _: [found[0], found[1]])
    screen.press("i")
    assert "refreshing" in whole(screen) and "Log on swipe?" in whole(screen)
    screen.press("enter")
    world.settle()
    assert "Old bug" in whole(screen) and "The heaviest set wins" not in whole(screen)
    screen.press("enter")
    assert "Investigate with" not in whole(screen) and not ran


def test_reopening_shows_the_last_list_but_cannot_open_an_old_or_replaced_issue(
    world,  # noqa: F811
    ran,
    monkeypatch,
):
    screen = shows(world)
    typed(world, screen, ["i", "escape"])
    monkeypatch.setattr(issue_list, "read", lambda _: ISSUES[1:])
    screen.press("i")
    assert names(screen) == ["#9", "#7", "#31", "#30"]
    assert "refreshing" in whole(screen)
    screen.press("enter")
    assert names(screen)[0] == "#9"
    world.settle()
    assert names(screen)[0] == "#7"
    screen.press("enter")
    assert names(screen)[0] == "#7" and not ran

    typed(world, screen, ["escape"])
    world.queue["queue"]["workspace"] = "/other"
    screen.refresh(queue=True)
    world.settle()
    screen.press("i")
    assert not names(screen), "another workspace's cached titles must not appear"


def test_a_workspace_change_closes_the_old_issue_card(world, ran):  # noqa: F811
    screen = shows(world)
    typed(world, screen, ["i", "7", "enter"])
    select(screen, "Investigate with Claude")
    world.queue = {"queue": {**world.queue["queue"], "workspace": "/other"}}
    screen.press("g")
    world.settle()
    assert "workspace changed" in whole(screen)
    assert "Investigate with Claude" not in whole(screen) and not ran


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


def test_search_keeps_question_mark_while_a_long_error_is_shown(world, ran):  # noqa: F811
    screen = shows(world)
    screen.press("p")
    world.refusal = "bad status " * 20
    world.settle()
    typed(world, screen, ["i", "?"])
    said = whole(screen)
    assert "> ?▏" in said and "[^E] Details" in said and not world.paged
    screen.press("\x05")
    assert world.refusal in world.paged[-1][0] and not ran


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
    assert "Enter approves one Claude run" in said
    assert ("No automatic edits" in said) is (number == "31")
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


def test_only_the_matching_published_decision_can_be_answered_from_the_picker(
    world,  # noqa: F811
    ran,
    monkeypatch,
):
    from test_tui import need, over

    assessed(monkeypatch)
    screen = shows(world, pick=True)
    job, _ = over(
        RUN,
        "completed",
        repository=WEB,
        number=7,
        result=1,
        asks=True,
        update={"state": "updated", "pending_decision": True},
    )
    other = {**job, "repository": APP, "assignment_id": "other"}
    screen.answer = answered(
        dispatcher={**status(), "interactive_jobs": [other, job]},
        needs=[
            {
                **need("triage_held", j["repository"], ticket="#7"),
                "assignment_id": j["assignment_id"],
            }
            for j in (other, job)
        ],
    )
    assert "Log on swipe?" in whole(screen)
    typed(world, screen, ["enter"])
    said = whole(screen)
    assert "Answer and continue" in said and "Dismiss question" in said
    assert "Read whole report" in said and "↳ Approve" not in said and "Plan with" not in said
    calls = []
    monkeypatch.setattr(tui, "ask", lambda assignment, *_: calls.append(assignment) or "")
    select(screen, "Answer and continue")
    screen.press("enter")
    assert calls == [RUN] and not ran
    typed(world, screen, ["left", "down", "down", "down", "enter"])
    assert "Answer and continue" not in whole(screen) and not ran


def test_a_limit_is_named_and_its_run_waits_for_a_review(world, ran, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tui, "limits_on", lambda _status, _provider: ["weekly reserve"])
    screen = shows(world)
    typed(world, screen, ["i", *"7", "enter"])
    said = "\n".join(text(screen, 72, 50))
    assert "weekly reserve" in said and "Review Claude limit" in said
    assert "Enter approves" not in said and "Review only" in said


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


@pytest.mark.parametrize("changed", [True, False])
def test_a_failed_refresh_never_opens_a_cached_issue(world, ran, monkeypatch, changed):  # noqa: F811
    screen = shows(world)
    typed(world, screen, ["i", "escape"])

    def refused(_workspace):
        raise ValueError("gh is signed out")

    monkeypatch.setattr(issue_list, "read", refused)
    screen.press("i")
    assert names(screen)
    screen.press("\t")
    if changed:
        world.queue["queue"]["workspace"] = "/other"
    typed(world, screen, ["7", "enter", "\t"])
    assert ("workspace changed" if changed else "gh is signed out") in whole(screen)
    assert not names(screen) and not ran


def test_a_list_that_cannot_be_read_says_why(world, ran, monkeypatch):  # noqa: F811
    def refused(_workspace):
        raise ValueError("gh is signed out")

    monkeypatch.setattr(issue_list, "read", refused)
    screen = shows(world)
    typed(world, screen, "i")
    assert "gh is signed out" in "\n".join(text(screen, 72, 50))


# The popup


def test_the_popup_only_reads_the_issues_once_and_never_scans_projects(
    world,  # noqa: F811
    ran,
    monkeypatch,
):
    calls = []
    monkeypatch.setattr(tui, "read_queue", lambda: calls.append("queue") or world.queue)
    monkeypatch.setattr(overview, "overview", lambda: calls.append("projects") or world.overview)
    monkeypatch.setattr(issue_list, "read", lambda path: calls.append("issues") or ISSUES)
    screen = shows(world, pick=True)
    screen.tick(0)
    screen.tick(60)
    world.settle()
    assert calls == ["issues"]
    assert names(screen)[0] == "#9"
    typed(world, screen, ["enter"])
    assert "Investigate with Claude" in whole(screen)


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


@pytest.mark.parametrize("ending", ["failed", "cancelled", "blocked"])
def test_the_popup_never_takes_a_failed_run_for_an_approved_one(world, ran, monkeypatch, ending):  # noqa: F811
    monkeypatch.setattr(tui, "run_command", lambda *_a, **_k: RUN)
    listed_ = {"interactive_jobs": [{"assignment_id": RUN, "phase": ending, "request": None}]}
    monkeypatch.setattr(controls.interactive_boundary().jobs, "status", lambda: listed_)
    screen = shows(world, pick=True)
    typed(world, screen, ["7", "enter"])
    select(screen, "Investigate with Claude")
    typed(world, screen, ["enter"])
    assert not screen.over and "ended before it was approved" in whole(screen)


def test_the_popup_waits_for_every_run_started_from_it(world, ran, monkeypatch):  # noqa: F811
    ids = iter((RUN, RUN.replace("0", "1")))
    monkeypatch.setattr(tui, "run_command", lambda *_a, **_k: next(ids))
    monkeypatch.setattr(tui, "answer_choice", lambda *_said: "")
    screen = shows(world, pick=True)
    typed(world, screen, ["7", "enter"])
    select(screen, "Investigate with Claude")
    screen.press("enter")
    work, done = world.jobs.pop(0)
    done(work(), None)
    first, answered_ = world.jobs.pop(0)  # its approval stays on its way
    world.settle()
    select(screen, "Investigate with Pi")
    screen.press("enter")
    answered_(first(), None)
    assert not screen.over, "the other start is still running"
    world.settle()
    assert screen.over


def test_the_popup_stays_for_an_approval_on_its_way(world, ran, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tui, "run_command", lambda *_a, **_k: RUN)
    monkeypatch.setattr(tui, "answer_choice", lambda *_said: "")
    screen = shows(world, pick=True)
    typed(world, screen, [*"30", "enter"])
    select(screen, "Investigate with Claude")
    screen.press("enter")
    work, done = world.jobs.pop(0)
    done(work(), None)
    approval, approved = world.jobs.pop(0)
    world.settle()
    typed(world, screen, ["up", "up", "enter"])
    assert "Plan with Pi, web #30: opened" in whole(screen)
    assert not screen.over, "the plan is under way, the investigation is not approved yet"
    approved(approval(), None)
    assert screen.over


def test_a_later_start_hides_nothing_that_still_waits(world, ran, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tui, "run_command", lambda *_a, **_k: RUN)
    said = iter(["A limit holds this run now.", ""])
    monkeypatch.setattr(tui, "answer_choice", lambda *_said: next(said))
    screen = shows(world, pick=True)
    typed(world, screen, ["7", "enter"])
    for agent in ("Claude", "Pi"):
        select(screen, f"Investigate with {agent}")
        typed(world, screen, ["enter"])
        if agent == "Claude":
            assert screen.views[-1].kind == "run", "what still waits comes up by itself"
            typed(world, screen, ["left"])
    assert not screen.over and "A limit holds this run now." in whole(screen)


@pytest.mark.parametrize("fails", [False, True])
def test_the_popup_closes_once_a_plan_is_under_way(world, ran, monkeypatch, fails):  # noqa: F811
    def run(*_args, **_kwargs):
        if fails:
            raise ValueError("no sandbox")
        return ""

    monkeypatch.setattr(tui, "run_command", run)
    screen = shows(world, pick=True)
    typed(world, screen, [*"30", "enter"])
    select(screen, "Plan with Pi")
    typed(world, screen, ["enter"])
    assert screen.over is not fails and ("no sandbox" in whole(screen)) is fails


def test_a_run_that_needs_a_review_keeps_the_popup_open(world, ran, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tui, "limits_on", lambda _status, _provider: ["weekly reserve"])
    screen = shows(world, pick=True)
    typed(world, screen, [*"30", "enter"])
    select(screen, "Review Claude limit")
    typed(world, screen, ["enter"])
    typed(world, screen, ["up", "up", "enter"])
    said = whole(screen)
    assert "Plan with Pi, web #30: opened" in said
    assert not screen.over and "it starts once you approve it" in said


@pytest.mark.parametrize("over", [True, False])
def test_the_terminal_is_left_once_the_popup_is_over(world, ran, monkeypatch, over):  # noqa: F811
    keys = iter([-1, ord("q")] if not over else [-1])
    window = SimpleNamespace(timeout=lambda _ms: None, getch=lambda: next(keys))
    monkeypatch.setattr(tui, "palette", dict)
    monkeypatch.setattr(tui, "draw", lambda *_args: None)
    monkeypatch.setattr(tui.curses, "curs_set", lambda _on: None)
    monkeypatch.setattr(tui.curses, "set_escdelay", lambda _ms: None)
    screen = shows(world)
    screen.over = over
    tui.loop(window, screen, queue.SimpleQueue())
    assert next(keys, None) is None


@pytest.mark.parametrize("pick", [True, False])
def test_pick_reaches_the_screen_which_then_stays_out_of_herdrs_list(monkeypatch, pick):
    made, wrote = [], []
    monkeypatch.setattr(tui.curses, "wrapper", lambda _loop, screen, _results: made.append(screen))
    monkeypatch.setattr(tui.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    out = SimpleNamespace(isatty=lambda: True, fileno=lambda: 1, write=len, flush=lambda: None)
    monkeypatch.setattr(tui.sys, "stdout", out)
    monkeypatch.setattr(tui.os, "write", lambda *said: wrote.append(said))
    assert cli.main(["tui", *(["--pick"] if pick else [])]) == 0
    assert [view.kind for view in made[0].views] == ["issues" if pick else "main"]
    wrote.clear()
    made[0].terminal(b"x")
    assert bool(wrote) is not pick


# The screens around it


@pytest.mark.parametrize("height", [14, 20, 60])
def test_the_triage_report_opens_at_its_top_and_scrolls(world, ran, height):  # noqa: F811
    world.report = report(code=12)
    screen = shows(world)
    typed(world, screen, "t")
    assert "Triage  app #742" in "\n".join(text(screen, 46, height)).replace("│ ", "")
    first = text(screen, 46, 14)
    screen.press("down")
    assert text(screen, 46, 14) != first


def test_agents_that_cannot_be_read_are_offered_all_the_same(world, ran, monkeypatch):  # noqa: F811
    def refused():
        raise controls.ControlError("no launcher")

    monkeypatch.setattr(controls, "agents", refused)
    screen = shows(world)
    typed(world, screen, ["i", "7", "enter"])
    assert "Investigate with Claude" in whole(screen) and "Investigate with Pi" in whole(screen)


def test_an_answer_goes_on_with_an_issue_whatever_its_state(world, ran, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tui, "ask", lambda *_said: "Yes.")
    monkeypatch.setattr(interactive_result, "note_answer", lambda *_said: None)
    screen = shows(world)
    job = {"assignment_id": RUN, "repository": WEB, "number": 31, "route": "claude-code"}
    screen._reply(job, "/work/plans")
    world.settle()
    assert ran[0][2:5] == ["--issue", f"{WEB}#31", "--any"]


def test_the_owner_distinguishes_identical_repository_names(world, ran, monkeypatch):  # noqa: F811
    monkeypatch.setattr(
        issue_list, "read", lambda _: [listed(name, 7, "Same") for name in (APP, "other/app")]
    )
    screen = shows(world, pick=True)
    assert "#7 acme/app" in whole(screen) and "#7 other/app" in whole(screen)
    typed(world, screen, ["down", "enter"])
    assert "other/app #7" in whole(screen)


def test_the_very_number_comes_first(world, ran, monkeypatch):  # noqa: F811
    monkeypatch.setattr(issue_list, "read", lambda _w: [listed(APP, 17, "a"), listed(WEB, 7, "b")])
    screen = shows(world)
    typed(world, screen, "i7")
    assert names(screen) == ["#7", "#17"]


def test_a_list_that_was_read_outlives_a_queue_that_was_not(world, ran):  # noqa: F811
    screen = shows(world)
    screen.queue_failure = "timed out"
    typed(world, screen, "i")
    assert len(names(screen)) == 4


# What is read, and what a start takes


def test_the_picker_reads_the_assessment_and_next_step_from_the_same_snapshot(monkeypatch):
    snapshot = [
        {
            **issue(8, "feature", "impact:medium"),
            "repository": APP,
            "type": {"name": "Bug"},
            "issue_field_values": [
                {"issue_field_name": "Priority", "single_select_option": {"name": "High"}},
                {"issue_field_name": "Effort", "single_select_option": {"name": "Low"}},
            ],
            "body": "<!-- ## Next step -->\n## Why\nThe problem.\n## Next step\nShow the change.\n## Notes\nOther text.",
        },
        {
            **issue(7, "debt"),
            "repository": WEB,
            "body": "**Next step:** Compare A &amp; B with @&#8203;ana.\n\n**Why:** More text.",
        },
        {
            **issue(6, "bug", "feature"),
            "repository": WEB,
            "body": "```\n## Next step\nNot a step.\n```",
            "issue_field_values": None,
        },
    ]
    monkeypatch.setattr(issue_list, "read_snapshot", lambda _: snapshot)
    monkeypatch.setattr(interactive_result, "investigated", dict)
    monkeypatch.setattr(planning, "offered", lambda _: [])
    by_id = {row["number"]: row for row in issue_list.read("/plans")}
    assert by_id[8].get("kind") == "Bug" and by_id[8]["effort"] == "Low"
    assert by_id[8]["next_step"] == "Show the change."
    assert by_id[7]["kind"] == "Task" and by_id[7]["next_step"] == "Compare A & B with @ana."
    assert not by_id[6]["kind"] and not by_id[6]["next_step"] and not by_id[6]["effort"]


def test_every_state_is_in_the_operators_words(machine, github, monkeypatch, tmp_path):  # noqa: F811
    issues, _, _ = github
    root = workspace(tmp_path, "repos: {app: ../app}\n")
    states = {
        1: [],
        2: ["status:ready-to-plan"],
        3: ["status:verify"],
        4: ["blocked"],
        5: ["status:ready-to-review"],
        6: ["status:ready-to-build"],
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
    assert [each["number"] for each in listed_] == [5, 2, 6, 1, 3, 4]
    found = {each["number"]: each for each in listed_}
    assert {n: each["word"] for n, each in found.items()} == {
        1: "not investigated",
        2: "ready to plan",
        3: "verify",
        4: "blocked",
        5: "your review",
        6: "ready to build",
    }
    assert [n for n, each in found.items() if each["plan_with"]] == [2, 6]
    assert all(each["explains"] == ["claude-code"] for each in listed_)
    assert [n for n, each in found.items() if each["ordinary"]] == [1]
    assert found[1]["said"] == "It breaks." and found[4]["labels"] == ["bug"]
    # The operator may start any of them; the queue's own pick stays as strict as it was.
    assert [cli.selection(root, f"acme/app#{n}", True) for n in (3, 4)] == [(APP, 3), (APP, 4)]
    assert cli.selection(root, "acme/app#4") is None
    assert cli.selection(root, "acme/app#7", True) is None


@pytest.mark.spec("Triaged issues in line for a plan")
def test_the_main_screen_lists_what_can_be_planned_next(world, ran):  # noqa: F811
    line = [
        {"repository": APP, "number": number, "title": f"Issue {number}", "effort": effort}
        for number, effort in ((7, "Low"), (8, "Low"), (9, ""), (10, ""), (11, ""))
    ]
    screen = shows(world, to_plan=line)
    said = whole(screen)
    assert "Ready to plan 5" in said and "#7 Issue 7" in said and "app · Low effort" in said
    assert "app · no effort set" in said and "#10" not in said and "▸ 2 more" in said
    assert "✓ Nothing needs you" in said, "it asks for nothing"
    typed(world, select(screen, "2 more") or screen, ["enter"])
    assert "#11 Issue 11" in whole(screen) and "show fewer" in whole(screen)
    typed(world, select(screen, "show fewer") or screen, ["left"])
    assert "#11" not in whole(screen)
    typed(world, screen, ["up"] * 9)
    typed(world, select(screen, "#7 ") or screen, ["enter"])
    assert screen.views[-1].kind == "issue" and screen.views[-1].target[1:] == (APP, 7)


@pytest.mark.spec("Triaged issues in line for a plan")
def test_an_issue_leaves_the_line_once_its_plan_starts(world, ran):  # noqa: F811
    screen = shows(world, to_plan=[{"repository": APP, "number": 7, "title": "A", "effort": ""}])
    assert "Ready to plan" in whole(screen)
    planned = {
        "assignment_id": "planning-0123456789ab", "repository": APP, "number": 7, "live": True,
        "phase": "planning", "route": "claude-code", "board": None, "began_at": 1.0,
    }  # fmt: skip
    world.overview = answered(dispatcher={**status(), "planning": [planned]})
    screen.refresh()
    world.settle()
    assert "Ready to plan" not in whole(screen)


def test_backspace_reaches_the_screen_from_every_terminal():
    assert {tui.KEYS.get(key) for key in (curses.KEY_BACKSPACE, 127, 8)} == {"backspace"}


def test_an_issue_page_shows_its_next_step_as_short_lines(world, ran, monkeypatch):  # noqa: F811
    step = "Plan the switch. Ana checks both values. Done when a typo stops it. " + "Then " * 70
    monkeypatch.setattr(
        issue_list,
        "read",
        lambda _: [listed(APP, 7, "Settings", next_step=step), listed(APP, 6, "B")],
    )
    screen = shows(world, pick=True)
    assert "Next: Plan the switch. Ana checks both values. Done when a typo stops it. …" in whole(
        screen
    )
    typed(world, screen, ["enter"])
    lines = [line.strip() for line in text(screen, 46, 60)]
    at = next(n for n, line in enumerate(lines) if line.startswith("Next step"))
    assert lines[at].endswith("more on GitHub")
    assert lines[at + 1 : at + 4] == [
        "Plan the switch.",
        "Ana checks both values.",
        "Done when a typo stops it.",
    ]
    assert not any("Then" in line for line in lines)


def test_a_plan_from_the_issue_page_gets_what_triage_found(world, ran, monkeypatch):  # noqa: F811
    from test_tui import over

    ready = listed(APP, 7, "Settings", "ready to plan", plan_with=["claude-code"])
    monkeypatch.setattr(issue_list, "read", lambda _: [ready])
    given = []
    monkeypatch.setattr(tui, "start_plan", lambda *said: given.append(said) or "")
    screen = shows(world, pick=True)
    runs = [
        over(name, "completed", repository=APP, number=7, result=result, next_step=step)[0]
        for name, result, step in (
            ("triage-none", 0, ""),
            ("triage-damaged", 1, ""),
            ("triage-new", 1, "Plan it."),
            ("triage-old", 1, "Ask Ana."),
        )
    ]
    screen.answer = answered(dispatcher={**status(), "planning": [], "interactive_jobs": runs})
    assert "Settings" in whole(screen)
    typed(world, screen, ["enter"])
    select(screen, "Plan with Claude")
    typed(world, screen, ["enter"])
    assert [said[-1] for said in given] == ["triage-new"]
