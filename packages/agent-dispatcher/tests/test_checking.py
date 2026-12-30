"""What was merged, looked at by an agent in the version people use."""

import json
import subprocess
from types import SimpleNamespace

import pytest
from agent_dispatcher import (
    attention,
    building,
    checking,
    controls,
    following,
    overview,
    planning,
    prompts,
    publishing,
    run_place,
)
from test_build_screen import BUILD, ran, seen, shows  # noqa: F401
from test_build_screen import build as built
from test_building import ONE, PLAN, build, goes_on, home, quick  # noqa: F401
from test_building import again as held
from test_following import APP, GitHub, github, merged, now, told  # noqa: F401
from test_team_screen import opened
from test_tui import world  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.spec("A merged change checked where people use it"),
    pytest.mark.timeout(60),
]
RULES = f"# Issues\n\n{following.ALLOWED}\n{checking.ALLOWED}\n"
PAGE = "# How this is checked\n\nRun it with made-up data.\n"
ASKED = "## Why\n\n- It matters.\n\n## Done when\n\n- 12 rows give 12.\n  Also in a file.\n- [ ] No row is new.\n\n## Next step\n\n- Build it.\n"


def row(name, how, short="12 rows give 12", proof="Exported 12 rows and counted 12."):
    return {"id": name, "result": how, "short": short, "proof": proof}


LINES = ["12 rows give 12. Also in a file.", "No row is new.", "An old one stays."]


ALL = [row("C1", "works"), row("C2", "works", "No row is new")]
SOME = [ALL[0], row("C2", "unsure", "No row is new", "Only real exports have old rows.")]
BAD = [ALL[0], row("C2", "fails", "No row is new", "The file had 13 rows.")]


def found(rows, **over):
    rows = [{**each, "asks": line} for each, line in zip(rows, LINES, strict=False)]
    return {
        "at": 1.0,
        "commit": "abcdef0123456789",
        "live": True,
        "judged": False,
        "rows": rows,
    } | over


# When one starts --------------------------------------------------------------------------------


@pytest.fixture
def live(github, merged, monkeypatch):  # noqa: F811
    """A merge that is live in a repository that says how it is checked, and what is started for it."""
    github.rules, github.page, github.deployed = RULES, PAGE, ["success"]
    github.issue["body"] = ASKED
    github.status = {"total_count": 1, "state": "success"}
    started, real = [], subprocess.run

    def run(command, *given, **named):
        if "agent_dispatcher.cli" not in command:
            return real(command, *given, **named)
        started.append(command[4:])
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(checking.subprocess, "run", run)
    said = {"operator_intent": "running", "providers": {}}
    said["providers"]["claude-code"] = {"quota": {"state": "eligible"}}
    monkeypatch.setattr(controls, "request", lambda _what: said)
    github.started, github.controls = started, said
    return github


def test_a_live_merge_is_checked_once_and_by_itself(live):
    for _ in range(3):
        following.follow()
    assert live.started == [["build", "--check", BUILD]]


def test_it_starts_only_once_the_merge_is_live(live):
    live.deployed = ["pending"]
    following.follow()
    assert not live.started
    live.deployed = ["success"]
    following.follow()
    assert len(live.started) == 1


@pytest.mark.parametrize("without", ["rule", "page"])
def test_nothing_starts_without_the_published_rule_and_the_page(live, without):
    if without == "rule":
        live.rules = f"{following.ALLOWED}\n"
    else:
        live.page = ""
    following.follow()
    assert not live.started and not now().github
    assert now().after["page"] == (without == "rule"), "its owner can start one without the rule"
    live.rules, live.page = RULES, PAGE
    following.follow()
    assert len(live.started) == 1, "it is asked again"


@pytest.mark.parametrize(
    ("held_by", "says"),
    [
        ({"operator_intent": "paused"}, "Dispatcher is resumed"),
        ({"operator_intent": "draining"}, "Dispatcher is resumed"),
        ({"providers": {"claude-code": {"quota": {"state": "held"}}}}, "Claude's limit allows it"),
        ({"providers": {}}, "Claude's limit allows it"),
    ],
)
def test_a_limit_holds_what_starts_by_itself_and_says_so(live, held_by, says):
    free = dict(live.controls)
    live.controls |= held_by
    following.follow()
    assert not live.started and any(says in each for each in told())
    live.controls |= free
    following.follow()
    assert len(live.started) == 1


def test_it_waits_for_a_build_that_goes_on(live, merged):  # noqa: F811
    other = building.Build("building-aaaaaaaaaaaa", APP, 8, "Other", "claude", phase="building")
    other.save()
    following.follow()
    assert not live.started and any("the other build is over" in each for each in told())


def test_one_that_cannot_start_says_why_and_is_not_tried_again(live, monkeypatch):
    calls, real = [], subprocess.run

    def refuses(command, *given, **named):
        if "agent_dispatcher.cli" not in command:
            return real(command, *given, **named)
        calls.append(command)
        return subprocess.CompletedProcess(command, 2, "", "no sandbox here")

    monkeypatch.setattr(checking.subprocess, "run", refuses)
    following.follow()
    for _ in range(2):
        assert any("no sandbox here" in each for each in told()), "it says so until one starts"
        following.follow()
    assert len(calls) == 1


def test_one_that_its_owner_sets_aside_meanwhile_does_not_come_back(live, monkeypatch):
    real = checking.launch
    monkeypatch.setattr(checking, "launch", lambda name: (planning.set_aside(name), real(name)))
    following.follow()
    assert not live.started and now().phase == "set aside"


def test_another_screen_that_looks_too_starts_no_second_one(live):
    following.follow()
    assert not checking.begin(now()) and len(live.started) == 1


@pytest.fixture
def pressed(live, monkeypatch):
    """What the operator's press comes to, without its terminal."""
    monkeypatch.setattr(planning, "may_start", lambda *_step: None)
    monkeypatch.setattr(planning, "opened", lambda run: run)
    monkeypatch.setattr(planning, "lives", lambda _run: False)
    monkeypatch.setattr(planning, "free", lambda _name: None)
    return live


def test_a_build_that_was_set_aside_can_be_checked_and_comes_back(pressed, merged):  # noqa: F811
    merged.phase = "set aside"
    merged.after, merged.unvalidated = {"owes": 1.0, "found": found(BAD)}, False
    merged.save()
    assert checking.of(APP, 7) == BUILD
    run = checking.start(BUILD)
    assert (run.phase, run.checks) == ("starting", True)
    assert not {"found", "owes"} & set(run.after), "what an earlier check saw is gone"
    assert run.after["live"] == "yes" and not run.unvalidated, "nor does it say how it was built"
    assert [each["assignment_id"] for each in planning.listed("building")] == [BUILD]


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"became": ""}, "only a merged build"),
        ({"after": {"closed": True}}, "still open"),
        ({"phase": "failed"}, "only a finished build"),
    ],
)
def test_only_a_merged_build_with_an_open_issue_is_checked(pressed, merged, over, why):  # noqa: F811
    for name, value in over.items():
        setattr(merged, name, value)
    merged.save()
    with pytest.raises(building.Refused, match=why):
        checking.start(BUILD)


@pytest.mark.parametrize(
    ("deployed", "why"), [(["pending"], "is not live yet"), (["failure"], "did not go live")]
)
def test_what_is_not_live_cannot_be_checked(pressed, world, deployed, why):  # noqa: F811
    pressed.deployed = deployed
    with pytest.raises(building.Refused, match=why):
        checking.start(BUILD)
    pressed.deployed = []
    assert checking.start(BUILD).checks, "GitHub tells nothing of some, and their owner knows"


def test_a_repository_without_the_page_is_left_to_its_owner(pressed):
    pressed.page = ""
    with pytest.raises(building.Refused, match="which says how to check it"):
        checking.start(BUILD)


# What it looks at -------------------------------------------------------------------------------


def test_the_issue_says_what_has_to_be_true(merged):  # noqa: F811
    assert checking.wanted(merged, ASKED) == ["12 rows give 12. Also in a file.", "No row is new."]
    assert checking.wanted(merged, "## Done when\n\nIt works\nfor all.\n") == ["It works for all."]


def test_nothing_it_asked_for_is_left_out(merged):  # noqa: F811
    many = "".join(f"- Case {at}.\n" for at in range(30))
    body = f"### Done when:\n\n{many}\n#### On a phone\n\n1. It fits.\n\n### Next\n\n- Build.\n"
    assert checking.wanted(merged, body)[-2:] == ["Case 29.", "It fits."]
    assert len(checking.wanted(merged, body)) == 31


@pytest.mark.parametrize("fence", ["```", "~~~"])
def test_a_block_of_code_ends_nothing_it_asks_for(merged, fence):  # noqa: F811
    body = f"{fence}\n## Done when\n- No.\n{fence}\n## Done when\n\n- Run this:\n  {fence}sh\n  # export\n"
    body += f"  - x\n  {fence}\n- No row is new.\n"
    assert checking.wanted(merged, body) == ["Run this: # export - x", "No row is new."]


def test_without_that_the_plan_does_but_for_the_steps_left_over(merged):  # noqa: F811
    merged.own = {"T2": "done"}
    assert checking.wanted(merged, "") == ["a phone opens the export → it shows 12 rows"]
    merged.own = {"T2": "open"}
    with pytest.raises(planning.Failed, match="says what has to be true"):
        checking.wanted(merged, "")


@pytest.mark.parametrize(
    ("rows", "wrong"),
    [
        (None, "Hand in `what: checked`"),
        ([ALL[0]], "exactly one entry for each of C1, C2"),
        ([ALL[0], ALL[0]], "exactly one entry"),
        ([ALL[0], {**ALL[1], "result": "probably"}], "C2: `result` is one of"),
        ([ALL[0], {**ALL[1], "proof": " "}], "C2: `proof` is one plain line"),
        ([ALL[0], {**ALL[1], "short": "x" * 61}], "at most 60"),
        ([ALL[0], {**ALL[1], "proof": "password=hunter2hunter2"}], "may hold a secret"),
    ],
)
def test_what_it_hands_in_has_to_be_whole(rows, wrong):
    kept, why = checking.judged({"results": rows}, ["C1", "C2"])
    assert not kept and wrong in why


def test_one_thing_that_fails_outweighs_all_others():
    for rows, how in ((ALL, "works"), (SOME, "unsure"), ([*SOME, BAD[1]], "fails"), ([], "")):
        assert checking.result({"found": found(rows)}) == how


# A whole check with a stand-in agent ------------------------------------------------------------


@pytest.fixture
def check(build, goes_on, monkeypatch, tmp_path, home):  # noqa: F811
    """A merged build, and what its check comes to with these turns of its agent."""
    asked = GitHub()
    run = build(PLAN, ONE)
    assert run.phase == "ready", run.note
    newest = planning._git("ls-remote", "origin", "HEAD", cwd=home / "work/app").split("\t")[0]
    asked.rules, asked.page, asked.issue["body"] = RULES, PAGE, ASKED
    asked.commits = [newest, "abc"]
    asked.deployed, asked.status = ["success"], {"total_count": 0, "state": "pending"}
    monkeypatch.setattr(publishing, "_gh", asked)
    monkeypatch.setattr(publishing, "move", lambda *_args: None)
    issue = {"title": "Last row", "url": "https://example.com/7", "body": ASKED, "comments": []}
    monkeypatch.setattr(planning, "_gh", lambda *_args: issue)
    run.became, run.after = "merged", {"live": "yes", "moved": True}
    run.save()

    def press(*turns):
        for each in (tmp_path / "programs").glob("turn-*"):
            each.unlink()
        (tmp_path / "programs/turns.json").write_text(json.dumps(turns))
        return held(checking.start(BUILD).id)

    return SimpleNamespace(press=press, newest=newest, github=asked)


@pytest.mark.parametrize("build", ["claude", "pi"], indirect=True)
def test_an_agent_runs_the_live_version_and_says_what_it_saw(check, tmp_path):
    half = {"hands": ["checked", {"results": ALL[:1]}]}
    run = check.press(half, {"hands": ["checked", {"results": SOME}]})
    assert (run.phase, run.checks) == ("ready", False)
    assert run.note == "checked live: something is left for you"
    said = run.after["found"]
    assert [{k: each[k] for k in row("", "")} for each in said["rows"]] == SOME
    assert [each["asks"] for each in said["rows"]] == LINES[:2]
    assert (said["live"], said["judged"]) == (True, False)
    assert "What was asked" in checking.read(BUILD) and LINES[0] in checking.read(BUILD)
    assert run.after["found"]["commit"] == check.newest, "the version people use, not the merge"
    first = json.loads(next((tmp_path / "programs").glob("turn-*")).read_text())[0][-1]
    assert "Check that a merged change works" in first and "wanted.md" in first
    assert not (run.folder / checking.ROOM).exists()
    assert not (run_place.folder(checking._place(run))).exists()


def test_it_gets_the_whole_version_and_what_is_left_over(check, monkeypatch, home):  # noqa: F811
    copied, real, kept = [], planning._copied, {}
    monkeypatch.setattr(planning, "_copied", lambda *a, **k: (copied.append(k), real(*a, **k))[1])
    monkeypatch.setattr(following, "left", lambda _run: ["T1"])
    gone = checking.dropped

    def dropped(run):
        given = run.folder / checking.ROOM / "given"
        kept.update({each.name: each.read_text() for each in given.glob("*")})
        gone(run)

    monkeypatch.setattr(checking, "dropped", dropped)
    check.press({"hands": ["checked", {"results": ALL}]})
    assert copied == [{"whole": True, "revision": check.newest}], "with its pictures"
    assert "## Left over" in kept["wanted.md"] and {"plan.yaml", "brief.md"} <= set(kept)
    kept.clear()
    check.github.public = {APP}
    check.press({"hands": ["checked", {"results": ALL}]})
    assert set(kept) == {"wanted.md", "page.md", "issue.md"}, "what it says there is public"


def test_it_leaves_the_status_of_its_issue_alone(check, monkeypatch):
    moved = []
    monkeypatch.setattr(publishing, "move", lambda *_args: moved.append(1))
    check.press({"hands": ["checked", {"results": ALL}]})
    assert not moved


def test_one_that_ends_while_another_run_starts_keeps_what_it_saw(live, merged, monkeypatch):  # noqa: F811
    merged.phase, merged.checks, merged.began = "checking", True, 1.0
    merged.save()

    def ends(run):
        run = now()
        run.after["found"], run.checks = found(BAD), False
        run.enter("ready", "checked")
        return False

    monkeypatch.setattr(planning, "lives", ends)
    planning._settled("building")
    assert checking.result(now().after) == "fails" and now().note == "checked"


def test_a_second_check_begins_a_new_conversation(check, tmp_path):
    check.press({"hands": ["checked", {"results": SOME}]})
    kept = json.loads((planning.load(BUILD).folder / "sessions.json").read_text())
    run = check.press({"hands": ["checked", {"results": ALL}]})
    again = json.loads((run.folder / "sessions.json").read_text())
    assert kept["claude"]["tester"] != again["claude"]["tester"]
    assert checking.result(run.after) == "works"


def test_a_check_that_ends_early_leaves_the_build_as_merged(check):
    run = check.press(*[{"hands": ["checked", {"results": []}]}] * 5)
    assert (run.phase, run.became, run.checks) == ("ready", "merged", False)
    assert run.note.startswith(checking.CUT) and "found" not in run.after
    following.follow()
    assert planning.load(BUILD).phase == "ready", "and it does not start again by itself"
    (kept,) = planning.listed("building")
    assert kept["told"]["cut"].startswith(checking.CUT)


def test_what_people_use_is_the_newest_that_is_live(live, merged):  # noqa: F811
    live.commits, live.gone = ["new", "mid", "abc", "old"], {"new"}
    assert checking._live(merged) == ("mid", True)
    live.gone = {"new", "mid", "abc"}
    assert checking._live(merged) == ("abc", False), "GitHub tells of none, so it is the merge"
    assert "the merged version" in checking.report(found(ALL, live=False))


# What comes of it -------------------------------------------------------------------------------


@pytest.fixture
def checked(live, merged):  # noqa: F811
    following.follow()

    def give(rows, **over):
        run = now()
        run.after["found"] = found(rows, **over)
        run.save()

    return give


def test_what_does_not_work_stands_first_and_what_works_last(checked):
    checked([ALL[0], SOME[1], {**BAD[1], "id": "C3"}])
    assert told()[0] == "It is live"
    said = [each for each in told() if each != "It is live" and "Left over" not in each]
    assert said == [
        "Doesn't work: No row is new. The file had 13 rows.",
        "For you: No row is new. Only real exports have old rows.",
        "12 rows give 12",
    ]


def test_the_proof_closes_the_issue_with_one_press(checked, live):
    checked(ALL)
    assert "closed, with the proof on it" in following.close(BUILD)
    (said,) = live.said
    assert "**Works:** 12 rows give 12. Exported 12 rows and counted 12." in said
    assert "`abcdef012`" in said and live.issue["state"] == "closed"


@pytest.mark.parametrize("rows", [SOME, BAD])
def test_without_a_whole_proof_only_the_owners_words_close_it(checked, live, rows):
    checked(rows)
    with pytest.raises(building.Refused, match="say what you saw"):
        following.close(BUILD)
    assert live.issue["state"] == "open"
    following.close(BUILD, "An old export has 12 rows too.")
    (said,) = live.said
    assert "An old export has 12 rows too." in said and "12 rows give 12" in said


@pytest.mark.parametrize("judged", [True, False])
def test_it_closes_by_itself_only_once_its_owner_judged_live_runs(
    checked,
    live,
    monkeypatch,
    judged,
):
    monkeypatch.setattr(prompts, "unvalidated", lambda _step: False)
    checked(SOME, judged=judged)
    following.follow()
    assert live.issue["state"] == "open", "whatever was judged, something is left for them"
    checked(ALL, judged=judged)
    following.follow()
    assert live.issue["state"] == ("closed" if judged else "open"), "what it was when it ran counts"
    assert len(live.said) == int(judged)
    assert ("Its issue is closed" in told()) == judged


@pytest.mark.parametrize("why", ["not live", "no rule", "asks more"])
def test_no_issue_closes_by_itself_on_less_than_the_whole_proof(checked, live, why):
    checked(ALL, judged=True)
    if why == "not live":
        run = now()
        run.after["live"], live.deployed = "no", ["pending"]
        run.save()
    if why == "no rule":
        live.rules = f"{following.ALLOWED}\n"
    if why == "asks more":
        live.issue["body"] = ASKED.replace("## Next", "- It is fast.\n\n## Next")
        with pytest.raises(building.Refused, match="asks for something else"):
            following.close(BUILD)
    following.follow()
    assert live.issue["state"] == "open" and not live.said


def test_an_issue_closed_elsewhere_does_not_go_back(checked, live):
    checked(BAD)
    live.issue["state"] = "closed"
    with pytest.raises(building.Refused, match="closed on GitHub"):
        following.take_back(BUILD)
    assert not live.said and now().phase == "ready"


def test_what_does_not_work_goes_back_to_triage_with_the_proof(checked, live):
    checked(BAD)
    live.fails = ("DELETE",)
    with pytest.raises(publishing.Trouble):
        following.take_back(BUILD)
    live.fails = ()
    assert "waits for triage again" in following.take_back(BUILD)
    (said,) = live.said
    assert "It does not work yet" in said and "The file had 13 rows." in said
    assert live.issue["state"] == "open"
    assert not [each for each in live.issue["labels"] if each.startswith("status:")]
    assert now().phase == "set aside"
    following.follow()
    assert "status:verify" not in live.issue["labels"], "nobody moves it back"


def test_one_that_came_back_to_be_checked_can_go_back_to_triage_too(checked, live):
    run = now()
    run.after = {}  # its label was set by hand, before anybody followed merged builds
    run.save()
    checked(BAD)
    (kept,) = planning.listed("building")
    assert overview.to_check(kept)
    following.take_back(BUILD)
    following.follow()
    assert not [each for each in live.issue["labels"] if each.startswith("status:")]


def test_nobody_follows_a_merge_while_it_is_checked(live, merged):  # noqa: F811
    stale = planning.runs("building")
    merged.phase, merged.checks = "checking", True
    merged.save()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(planning, "runs", lambda _kind: stale)
        assert not following.follow()
    assert now().after == {} and not live.sent


def test_only_what_does_not_work_goes_back(checked, live):
    checked(ALL)
    with pytest.raises(building.Refused, match="nothing that does not work"):
        following.take_back(BUILD)
    assert not live.said


# The screen -------------------------------------------------------------------------------------


def shown(rows=None, **over):
    after = {"live": "yes", "moved": True, "page": True}
    after |= {"found": found(rows)} if rows else {}
    return built("ready", became="merged", ended_at=1.0, after=after | over)


@pytest.mark.parametrize(
    ("rows", "level", "word", "first"),
    [
        (None, "high", "check it live", "Check it live"),
        (ALL, "high", "works, close it", "Close the issue"),
        (SOME, "high", "checked, 1 left for you", "Read check"),
        (BAD, "urgent", "doesn't work live", "Back to triage"),
    ],
)
def test_each_result_has_its_level_and_a_way_on(world, rows, level, word, first):  # noqa: F811
    run = shown(rows)
    (need,) = attention.rated(overview.run_needs({"building": [run]}, {}), {"building": [run]})
    assert (need["level"], need["word"]) == (level, word)
    screen = shows(world, builds=[run])
    assert word in seen(screen)
    said = opened(world, screen, "app #7")
    actions = said[said.index("Actions") :]
    listed = ("Check it live", "Close the issue", "Back to triage", "Read check", "It works")
    assert min((each for each in listed if each in actions), key=actions.index) == first
    assert "It works" in actions, "the owner always has the last word"
    assert ("Check it again" in actions) == bool(rows)


def test_a_repository_without_the_page_offers_no_check(world):  # noqa: F811
    said = opened(world, shows(world, builds=[shown(page=False)]), "app #7")
    assert "Check it live" not in said and "It works" in said


def test_one_press_starts_it(world, ran):  # noqa: F811
    screen = shows(world, builds=[shown()])
    opened(world, screen, "app #7")
    opened(world, screen, "Check it live")
    assert ran == [["build", "--check", BUILD]]


def test_while_it_goes_on_it_works_and_its_session_opens(world):  # noqa: F811
    run = shown(phase="checking") | {"phase": "checking", "live": True, "ended_at": None}
    tester = {"name": "tester", "state": "working", "doing": "checks it", "since": 1.0}
    run["board"] = {**run["board"], "agents": [tester]}
    run["told"] = {"change": "Keep it.", "today": "", "after": "", "steps": [], "checks": []}
    run["told"] |= {"pull": "", "doing": "an agent runs the live version", "cut": ""}
    screen = shows(world, builds=[run])
    assert "Build · checks it live" in seen(screen) and "Nothing needs you" in seen(screen)
    said = opened(world, screen, "app #7")
    assert "Runs the live version" in said and "It works" not in said


@pytest.mark.parametrize("became", ["merged", "closed", ""])
def test_an_issue_that_waits_to_be_verified_offers_the_check_of_its_build(merged, became):  # noqa: F811
    merged.became, merged.phase = became, "set aside"
    merged.save()
    assert checking.of(APP, 7) == (BUILD if became == "merged" else "")
    assert checking.of(APP, 8) == ""
