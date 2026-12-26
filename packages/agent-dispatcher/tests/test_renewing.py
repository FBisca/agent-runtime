"""A finished build brought up to date with the default branch, when its owner asks for it."""

import json
import sys

import pytest
import stand_ins
from agent_dispatcher import building, planning, publishing, renewing, tui
from test_build_screen import BUILD, TEAM, ran, seen, shows  # noqa: F401
from test_build_screen import build as built
from test_building import BOTH, TWO, again, build, goes_on, home, on, owner, pulls  # noqa: F401
from test_plan_card import ASK
from test_planning import quick, terminals_beneath  # noqa: F401
from test_team_screen import opened
from test_tui import world  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.spec("A finished build made ready to merge"),
    pytest.mark.timeout(60),
]
TRUNK, ONE = "trunk/keep-last-row", "tests/test_one.py"
FITTED = {ONE: "ours and theirs\n"}
SOLVED = {"files": FITTED, "hands": ["solved", {"did": "Both tests are kept."}]}
FINE = {"hands": ["problems", {"problems": []}]}


def git(*args):
    return stand_ins.git(stand_ins.world() / "origin", *args)


def moves(home, files):  # noqa: F811
    """The default branch gets these files."""
    work = home / "work/app"
    stand_ins.git(work, "pull", "-q", "origin", "main")
    for name, text in files.items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(text)
        stand_ins.git(work, "add", name)
    stand_ins.git(work, "commit", "-q", "-m", "theirs")
    stand_ins.git(work, "push", "-q", "origin", "HEAD:main")
    return stand_ins.git(work, "rev-parse", "HEAD")


@pytest.fixture
def renew(build, goes_on, monkeypatch, tmp_path):  # noqa: F811
    """A build that is done, and what its owner's press then comes to with these turns of agents."""
    for name in ("CHECK_SECONDS", "BEGIN_SECONDS"):
        monkeypatch.setattr(renewing, name, 0.02)
    beside = terminals_beneath(monkeypatch)
    run = build(TWO, BOTH)
    assert run.phase == "ready", run.note

    def press(*turns, failing=0):
        for each in (tmp_path / "programs").glob("turn-*"):
            each.unlink()
        stand_ins.keep("failing.json", failing)
        (tmp_path / "programs/turns.json").write_text(json.dumps(turns))
        run = again(building.renew(BUILD).id)
        for each in beside:  # ended with its run, whatever came of that
            assert each.wait(5) is not None
        return run

    return press


def conflicts() -> bool:
    building.notice_ended()
    run = planning.load(BUILD)
    assert isinstance(run, building.Build)
    return run.clash


def replies(tmp_path):
    file = tmp_path / "programs/replies"
    return [json.loads(each) for each in file.read_text().splitlines()] if file.exists() else []


def test_what_fits_is_brought_in_and_tested_without_an_agent(renew, home, tmp_path):  # noqa: F811
    before, theirs = git("rev-parse", TRUNK), moves(home, {"src/other.py": "y = 2\n"})
    run = renew()
    assert (run.phase, run.note) == ("ready", "it is up to date with main and waits for you")
    assert git("rev-list", "--parents", "-1", TRUNK).split()[1:] == [before, theirs]
    assert git("log", "-1", "--format=%s", TRUNK) == f"chore: merge main into {TRUNK}"
    assert {ONE, "src/other.py"} <= set(on(TRUNK)) and ONE not in on("main"), "the owner merges"
    assert (run.renews, run.renewed["read"], len(replies(tmp_path))) == (False, False, 0)
    (row,) = [each for each in building.checks(run, {}) if "has all of main" in each[1]]
    assert row[0] and "GitHub's tests passed" in row[1]
    assert not (run.folder / "renew").exists()

    at = git("rev-parse", TRUNK)
    assert renew().phase == "ready" and git("rev-parse", TRUNK) == at, "nothing is new"


@pytest.mark.parametrize("build", ["claude", "pi"], indirect=True)
def test_a_conflict_is_solved_by_one_agent_and_checked_by_another(renew, home, tmp_path):  # noqa: F811
    before, theirs = git("rev-parse", TRUNK), moves(home, {ONE: "theirs\n"})
    assert conflicts()
    half = {"files": {ONE: "<<<<<<< HEAD\nours\n"}, "hands": SOLVED["hands"]}
    lost = {"hands": ["problems", {"problems": ["The test of the first row is gone."]}]}
    better = {"files": {ONE: "whole\n"}, "hands": ["solved", {"did": "It is back."}]}
    run = renew(half, SOLVED, lost, SOLVED | {"files": {}}, better, FINE)
    assert (run.phase, run.note) == ("ready", "it is up to date with main and waits for you")
    assert git("show", f"{TRUNK}:{ONE}") == "whole"
    assert git("rev-list", "--parents", "-1", TRUNK).split()[1:] == [before, theirs]
    said = [each["says"] for each in replies(tmp_path) if not each["kept"]]
    assert "marks of a conflict: tests/test_one.py" in said[0] and "Nothing changed" in said[1]
    asked = [json.loads(each.read_text())[0][-1] for each in (tmp_path / "programs").glob("turn-*")]
    assert any("found: (1) The test of the first row is gone." in each for each in asked)
    assert not run.clash and [
        True,
        "What did not fit was solved, and another agent checked it",
    ] in (building.checks(run, {}))
    assert not conflicts()


def test_a_file_that_gets_another_name_is_kept_under_it(renew, home, tmp_path, monkeypatch):  # noqa: F811
    moves(home, {ONE: "theirs\n"})
    real, seen = renewing.Desk.unknown, []

    def unknown(desk):
        found = real(desk)
        if "tests/test_new.py" in found and not seen:  # the agent adds it once it was told
            seen.append(found)
            stand_ins.git(desk.code, "add", "tests/test_new.py")
        return found

    monkeypatch.setattr(renewing.Desk, "unknown", unknown)
    new = {"files": {ONE: "both\n", "tests/test_new.py": "x = 1\n"}, "hands": SOLVED["hands"]}
    run = renew(new, SOLVED | {"files": {}}, FINE)
    assert run.phase == "ready" and run.renewed, run.note
    assert "does not know these new files: tests/test_new.py" in replies(tmp_path)[0]["says"]
    assert git("show", f"{TRUNK}:tests/test_new.py") == "x = 1"


def test_nothing_is_published_that_its_reviewer_does_not_pass(renew, home):  # noqa: F811
    before = git("rev-parse", TRUNK)
    moves(home, {ONE: "theirs\n"})
    lost = {"hands": ["problems", {"problems": ["A row is gone."]}]}
    tries = [SOLVED | {"files": {ONE: f"try {at}\n"}} for at in range(3)]
    run = renew(*(turn for each in tries for turn in (each, lost)))
    assert run.phase == "ready" and "A row is gone" in run.note
    assert git("rev-parse", TRUNK) == before
    assert conflicts()


def test_what_fits_as_text_and_fails_githubs_tests_is_mended(renew, home, tmp_path):  # noqa: F811
    moves(home, {"src/other.py": "y = 2\n"})
    run = renew(SOLVED, FINE, failing=1)
    assert (run.phase, run.renewed["read"]) == ("ready", True), run.note
    assert git("log", "-2", "--format=%s", TRUNK).splitlines() == [
        "fix: fit it to what main has now",
        f"chore: merge main into {TRUNK}",
    ]
    first = json.loads((tmp_path / "programs/turn-0").read_text())[0][-1]
    assert "solve it, and hand in what you did" in first


def test_tests_that_go_on_failing_are_said_and_the_pull_request_still_waits(renew, home):  # noqa: F811
    moves(home, {"src/other.py": "y = 2\n"})
    again_ = SOLVED | {"files": {ONE: "another try\n"}}
    run = renew(SOLVED, FINE, again_, FINE, failing=9)
    assert run.phase == "ready" and "GitHub's tests fail with main: unit" in run.note
    (row,) = [each for each in building.checks(run, {}) if "has all of main" in each[1]]
    assert not row[0] and row[1].endswith("GitHub's tests fail: unit")
    assert planning.listed("building")[0]["phase"] == "ready"


def test_one_that_is_stopped_before_its_tests_are_over_says_so(renew, home, monkeypatch):  # noqa: F811
    moves(home, {"src/other.py": "y = 2\n"})
    monkeypatch.setattr(renewing, "_failed", lambda *_: sys.exit(1))
    run = renew()
    assert (run.phase, run.renews) == ("ready", False) and "you stopped it" in run.note
    (row,) = [each for each in building.checks(run, {}) if "has all of main" in each[1]]
    assert not row[0] and "nobody saw GitHub's tests pass" in row[1]


def test_the_owner_is_asked_where_both_cannot_be_kept(renew, home, owner):  # noqa: F811
    asked = owner("Keep the fee")
    moves(home, {ONE: "theirs\n"})
    run = renew({"hands": ["question", ASK]}, SOLVED, FINE)
    assert asked == [ASK["question"]] and run.phase == "ready", run.note
    assert git("show", f"{TRUNK}:{ONE}") == "ours and theirs"


def test_what_an_agent_does_to_git_itself_is_not_published(renew, home, monkeypatch):  # noqa: F811
    before, theirs = git("rev-parse", TRUNK), moves(home, {ONE: "theirs\n"})
    real = renewing.Desk.keep

    def keep(desk):
        stand_ins.git(desk.code, "add", "-u")
        stand_ins.git(desk.code, "commit", "-q", "-m", "mine")
        stand_ins.git(desk.code, "commit", "-q", "--allow-empty", "-m", "mine too")
        return real(desk)

    monkeypatch.setattr(renewing.Desk, "keep", keep)
    run = renew(SOLVED, FINE)
    assert run.phase == "ready" and run.renewed, run.note
    assert git("rev-list", "--parents", "-1", TRUNK).split()[1:] == [before, theirs]


@pytest.mark.parametrize(
    ("over", "said"),
    [
        ({"state": "MERGED"}, "not open any more"),
        ({"headRefName": "main"}, "no run changes"),
        ({"isCrossRepository": True}, "no run changes"),
        ({"baseRefName": "other"}, "not into main"),
    ],
)
def test_no_other_branch_is_ever_changed(renew, home, over, said):  # noqa: F811
    moves(home, {"src/other.py": "y = 2\n"})
    before = git("for-each-ref")
    held = pulls()
    stand_ins.keep("pulls.json", held | {"3": held["3"] | over})
    run = renew()
    assert run.phase == "ready" and said in run.note
    assert git("for-each-ref") == before


def test_somebody_elses_commit_is_never_overwritten(renew, home, monkeypatch):  # noqa: F811
    moves(home, {"src/other.py": "y = 2\n"})
    real = renewing.Desk.push

    def push(desk):
        tree = git("rev-parse", f"{TRUNK}^{{tree}}")
        theirs.append(git("commit-tree", tree, "-p", TRUNK, "-m", "theirs"))
        git("update-ref", f"refs/heads/{TRUNK}", theirs[0])
        return real(desk)

    theirs = []
    monkeypatch.setattr(renewing.Desk, "push", push)
    run = renew()
    assert run.phase == "ready" and "not brought up to date" in run.note
    assert git("rev-parse", TRUNK) == theirs[0]


def test_one_that_is_cut_short_waits_for_its_owner_as_before(renew, monkeypatch):
    run = planning.load(BUILD)
    assert isinstance(run, building.Build)
    run.renews, run.phase, run.began = True, "building", 0.0
    run.save()
    monkeypatch.setattr(planning, "lives", lambda _run: False)
    (row,) = planning.listed("building")
    assert (row["phase"], row["live"], row["told"]["pull"]) == ("ready", False, run.pull)
    assert row["note"] == "It was not brought up to date: its terminal closed"
    monkeypatch.setattr(renewing, "_renewed", lambda _run: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        renew()
    assert planning.load(BUILD).phase == "ready"
    monkeypatch.setattr(renewing, "_renewed", lambda _run: sys.exit(1))
    run = renew()
    assert (run.phase, run.note) == ("ready", "It was not brought up to date: you stopped it")


def test_only_a_finished_build_that_waits_can_be_made_ready(renew):
    run = planning.load(BUILD)
    for over in ({"phase": "failed"}, {"became": "merged"}, {"pull": ""}):
        for name, value in over.items():
            before = getattr(run, name)
            setattr(run, name, value)
            run.save()
            with pytest.raises(building.Refused, match="can be made ready"):
                building.renew(BUILD)
            setattr(run, name, before)
            run.save()


def test_an_issue_stays_ready_to_review_meanwhile(home, monkeypatch):  # noqa: F811
    run = building.Build(BUILD, "acme/app", 7, "Last row", "claude", phase="building")
    run.save()
    assert publishing.status(run) == publishing.BUILDING
    run.renews = True
    run.save()
    assert publishing.status(run) == publishing.FINISHED


def test_who_works_on_it_is_seen_and_opens(world, monkeypatch):  # noqa: F811
    told = {"change": "x", "today": "", "after": "", "steps": [], "checks": [], "pull": ""}
    agents = [
        {"name": name, "state": state, "doing": "", "since": 1.0}
        for name, state in (("lead", "done"), ("merger", "waiting"), ("reviewer", "working"))
    ]
    doing = {"told": told | {"doing": "another agent checks it"}, "live": True, "address": "t1"}
    at_work = built("reviewing", **doing) | {"board": {**TEAM, "agents": agents}}
    said = opened(world, shows(world, builds=[at_work]), "app #7")
    assert "Another agent checks it" in said and "Leader" not in said
    asked = []
    monkeypatch.setattr(tui.Screen, "_foreground", lambda _self, *what: asked.append(what))
    for name in ("Solves what", "Checks it"):
        screen = shows(world, builds=[at_work])
        opened(world, screen, "app #7")
        opened(world, screen, name)
    assert asked == [("agent", BUILD, "merger"), ("agent", BUILD, "reviewer")]


def test_a_conflict_is_seen_and_one_press_makes_it_ready(world, ran):  # noqa: F811
    screen = shows(world, builds=[built("ready", clash=True)])
    said = seen(screen)
    assert said.count("PR conflicts") == 2 and "PR to merge" not in said, "the row, and Needs you"
    assert "Get it ready" in opened(world, screen, "acme/app")
    opened(world, screen, "Get it ready")
    assert ran == [["build", "--renew", BUILD]]
    merged = shows(world, builds=[built("ready", became="merged", clash=True)])
    assert "Get it ready" not in opened(world, merged, "app #7")
