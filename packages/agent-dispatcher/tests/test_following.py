"""What Dispatcher does for an issue once its owner merged what was built for it."""

import fcntl
import json
from datetime import datetime, timezone

import pytest
import yaml
from agent_dispatcher import (
    building,
    controls,
    following,
    plan_card,
    planning,
    publishing,
    tui,
)
from test_build_screen import BUILD, seen, shows
from test_build_screen import build as built
from test_plan_card import CARD
from test_planning import git, home, published  # noqa: F401
from test_team_screen import opened
from test_tui import world  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.spec("An issue followed after the merge"),
]
EARLIER, LATER = "2020-01-01T10:00:00Z", "2126-12-26T10:00:00Z"  # than the build began
MERGED = datetime.now(timezone.utc).isoformat()
APP, PHONE, PLANS = "acme/app", "acme/phone", "acme/plans"
PULL = f"https://github.com/{APP}/pull/9"
LATE = {
    "id": "T2",
    "owner": "the phone team, in `../phone`",
    "delivers": "The phone shows the last row. See #3 and @ana.",
    "satisfies": ["S2"],
}
CASE = {"id": "S2", "when": "a phone opens the export", "then": "it shows 12 rows"}
PLANNED = {
    "tickets": [{"id": "T1", "delivers": "The rows"}, LATE],
    "requirements": {"added": [{"title": "Rows", "scenarios": [CASE]}]},
}


class GitHub:
    def __init__(self):
        self.rules = f"# Issues\n\n{following.ALLOWED}\n"
        self.page = ""  # how the repository says that it is checked
        self.commits = ["abc"]  # the newest first
        self.gone: set[str] = set()  # commits that nobody deployed
        self.issue: dict = {
            "number": 7,
            "title": "Last row",
            "body": "",
            "state": "open",
            "type": None,
        }
        self.issue["labels"] = ["bug", "progress", "impact:low", "status:ready-to-review"]
        self.others: dict[str, list[dict]] = {APP: [], PHONE: []}
        self.deployed: list[str] = []
        self.status = {"total_count": 0, "state": "pending"}
        self.said, self.sent = [], []
        self.public: set[str] = set()
        self.fails: tuple[str, ...] = ()  # what GitHub refuses now: parts of what is asked

    def __call__(self, *args, given=None):
        asked = " ".join(args)
        if any(each in asked for each in self.fails):
            raise publishing.Trouble(f"GitHub refused {args[0]}")
        if args[0] != "api":
            return json.dumps(self.named(*args))
        where = next(each for each in args if each.startswith(("repos/", "search/")))
        if given is not None or "DELETE" in args:
            return self.changed(where, given)
        if where.startswith("search/"):
            return json.dumps({"items": []})
        if "/contents/" in where:
            if not (text := self.rules if where.endswith(following.RULES) else self.page):
                raise publishing.Trouble("GitHub refused api: Not Found (HTTP 404)")
            return text
        if "/commits" in where or "/deployments" in where:
            return json.dumps(self.live(where))
        if where == f"repos/{APP}/issues/7":
            named = [{"name": each} for each in self.issue["labels"]]
            return json.dumps({**self.issue, "labels": named})
        repository = "/".join(where.partition("?")[0].split("/")[1:3])
        if "/issues?" in where:
            return json.dumps(self.others[repository])
        kind = "Organization" if repository == PHONE else "User"
        return json.dumps({"owner": {"type": kind}})

    def live(self, where):
        """What it says of commits and of what was deployed of them."""
        if "/commits?" in where:
            return [{"sha": each} for each in self.commits]
        if "/deployments?" in where:
            gone = where.partition("sha=")[2].partition("&")[0] in self.gone
            return [] if gone else [{"id": at} for at in range(len(self.deployed))]
        if "/deployments/" in where:
            return [{"state": self.deployed[int(where.split("/")[4])]}]
        return self.status

    def named(self, what, _view, repository, *_):
        if what == "label":
            names = ("bug", "progress", publishing.REVIEW, publishing.AFTER)
            return [{"name": each} for each in names]
        if what == "pr":
            return {"mergeCommit": {"oid": "abc"}, "mergedAt": MERGED}
        kind = "PUBLIC" if repository in self.public else "PRIVATE"
        branch = {"name": "main"}
        return {"visibility": kind, "nameWithOwner": repository, "defaultBranchRef": branch}

    def changed(self, where, given):
        if where.endswith("/labels"):
            self.issue["labels"] += given["labels"]
        elif "/labels/" in where:
            self.issue["labels"].remove(where.rpartition("/")[2].replace("%3A", ":"))
        elif where.endswith("/comments"):
            self.said.append(given["body"])
        elif where.endswith("/issues/7"):
            self.issue |= given
        else:
            repository = "/".join(where.split("/")[1:3])
            self.sent.append((repository, given))
            at = 49 + len(self.sent)
            made = {"number": at, "html_url": f"https://github.com/{repository}/issues/{at}"}
            made |= {"state": "open", "created_at": LATER}
            self.others[repository].append({**given, **made})
            return json.dumps(made)
        return json.dumps([])


@pytest.fixture
def github(home, monkeypatch):  # noqa: F811
    published(home / "work/phone", {"a.txt": "x"})
    for name, repository in (("app", APP), ("phone", PHONE), ("plans", PLANS)):
        there = f"https://github.com/{repository}"
        git(home / "work" / name, "remote", "set-url", "origin", there)
    settings = home / "work/plans/.orchestrate/config.yaml"
    settings.parent.mkdir(exist_ok=True)
    settings.write_text("repos:\n  app: ../app\n  phone: ../phone\n")
    found = GitHub()
    monkeypatch.setattr(publishing, "_gh", found)
    monkeypatch.setattr(controls.runtime_boundary(), "require_operator", lambda: None)
    return found


@pytest.fixture
def merged(home, github):  # noqa: F811
    run = building.Build(BUILD, APP, 7, "Last row", "claude", phase="ready", pull=PULL)
    run.plan, run.goal, run.became = "2026-12-26-keep-last-row", "Keep it.", "merged"
    run.ended = 1.0  # its pull request may have waited for long
    run.own = {"T2": "open"}
    run.proof = {"left": [], "done": 2, "reviewed": True, "tested": True, "problems": 0}
    run.save()
    (run.folder / "checkout").write_text(str(home / "work/app"))
    (run.folder / "plan.yaml").write_text(yaml.safe_dump(PLANNED))
    steps = {"T1": "Keep the rows", "T2": "The phone shows it"}
    plan_card.keep(run.folder, {**CARD, "steps": steps, "asks": []})
    return run


def now():
    run = planning.load(BUILD)
    assert isinstance(run, building.Build)
    return run


def told():
    run = now()
    return [said for _, said in building.checks(run, plan_card.kept(run.folder) or {})]


def test_nothing_happens_until_the_published_rules_allow_it(github, merged):
    for github.rules in ("", "# Issues\n"):
        assert not following.follow()
    github.fails = ("api",)
    assert not following.follow(), "and no trouble with it is shown"
    assert publishing.status(merged) == publishing.FINISHED
    assert "status:ready-to-review" in github.issue["labels"] and not github.sent
    assert now().after == {} and now().github == {}


def test_a_merged_issue_waits_to_be_checked_and_says_when_it_is_live(github, merged):
    assert following.follow()
    assert github.issue["labels"] == ["bug", "progress", "impact:low", "status:verify"]
    assert now().after["live"] == "" and CARD["live"] in told()
    github.deployed, github.status = ["success"], {"total_count": 2, "state": "pending"}
    following.follow()
    assert "It is not live yet" in told(), "another one is only announced"
    github.deployed, github.status = ["success", "inactive"], {"total_count": 2, "state": "success"}
    assert following.follow()
    assert "It is live" in told() and f"Check it where people use it: {CARD['after']}" in told()
    assert not following.follow(), "nothing is new"
    assert not github.said and github.issue["state"] == "open"


def test_one_that_did_not_go_live_says_so_and_is_looked_at_again(github, merged):
    github.deployed = ["success", "failure"]
    following.follow()
    assert "GitHub says that it did not go live" in told()
    github.deployed = ["success", "success"]
    following.follow()
    assert "It is live" in told()


@pytest.mark.parametrize("own", [{"T2": "open"}, {}])
def test_a_step_that_was_left_open_gets_an_issue_where_the_fix_belongs(github, merged, own):
    merged.own = own  # nothing: nobody ever said whether it was done
    merged.save()
    following.follow()
    following.follow()
    ((repository, issue),) = github.sent
    assert (repository, issue["title"]) == (PHONE, "The phone shows it")
    assert (issue["type"], issue["labels"]) == ("Bug", ["progress"]), "and no status"
    parts = [line for line in issue["body"].splitlines() if line.startswith("## ")]
    assert parts == ["## What", "## Why", "## Done when", "## Next step"]
    body = issue["body"]
    assert f"part of {APP}#7 that its build left over" in body and PULL in body
    assert "- a phone opens the export → it shows 12 rows" in body
    assert "`#3`" in body and "@ana" not in body, "it names and links nobody by itself"
    assert "Left over: The phone shows it. It is in phone#50" in told()


THREE = {
    "number": 3,
    "title": "Rows",
    "body": None,
    "state": "open",
    "created_at": EARLIER,
    "html_url": f"https://github.com/{PHONE}/issues/3",
}


@pytest.mark.parametrize(
    ("there", "covers"),
    [
        ({"title": "The phone shows it", "body": f"See {APP}#7."}, True),
        ({"title": "the phone shows IT"}, True),
        ({"title": "The phone shows it", "body": f"See {APP}#7.", "state": "closed"}, True),
        ({"title": "The phone shows it", "state": "closed"}, False),
        ({"body": f"Unlike {APP}#7, this is about colours."}, False),
    ],
)
def test_one_that_has_an_issue_already_gets_no_second_one(github, merged, there, covers):
    other = {"number": 4, "title": "Rows", "body": f"See {APP}#71.", "html_url": "x"}
    github.others[PHONE] = [{**THREE, **other}, THREE | there]
    following.follow()
    if covers:
        assert not github.sent and now().after["filed"] == {"T2": THREE["html_url"]}
    else:
        ((_, issue),) = github.sent
        assert (
            f"Look at this one first, it may be about the same: {THREE['html_url']}"
            in issue["body"]
        )


@pytest.fixture
def two(merged):
    """Two steps are left over: T2 for the phone, and T3 for wherever `where` says."""

    def give(where="in ../phone"):
        third = {"id": "T3", "owner": where, "delivers": "# The phone prints it.", "paths": []}
        plan = {**PLANNED, "tickets": [*PLANNED["tickets"], third]}
        (merged.folder / "plan.yaml").write_text(yaml.safe_dump(plan))

    give()
    return give


def test_each_of_two_steps_gets_an_issue_of_its_own(github, merged, two):
    following.follow()
    following.follow()
    assert [issue["title"] for _, issue in github.sent] == ["The phone shows it", "Step 3 of #7"]
    assert len(set(now().after["filed"].values())) == 2
    assert "## What\n\nThe phone prints it." in github.sent[1][1]["body"]


def test_a_step_that_cannot_be_filed_stops_nothing_else(github, merged, two, home):  # noqa: F811
    two("in ../app")
    settings = home / "work/plans/.orchestrate/config.yaml"
    settings.write_text(settings.read_text() + "  gone: ../gone\n")
    github.public, github.deployed = {PHONE}, ["success"]
    following.follow()
    assert [where for where, _ in github.sent] == [APP] and now().after["live"] == "yes"
    assert "'The phone shows it' has no issue yet" in now().github["_follow"]


def test_the_paths_of_a_step_name_no_repository(github, merged):
    plan = {**PLANNED, "tickets": [{**LATE, "owner": "Ana", "paths": ["src/phone/a.py"]}]}
    (merged.folder / "plan.yaml").write_text(yaml.safe_dump(plan))
    following.follow()
    assert [where for where, _ in github.sent] == [APP]


def test_an_issue_that_was_closed_early_loses_no_step(github, merged):
    github.issue["state"], github.fails = "closed", ("repos/acme/phone/issues --input",)
    following.follow()
    assert now().after["closed"] and not github.sent
    github.fails = ()
    following.follow()
    assert len(github.sent) == 1 and not following.due()


def later(merged):
    """A newer plan of the same issue, which failed."""
    run = planning.Run("planning-aaaaaaaaaaaa", APP, 7, "Again", "claude", phase="failed")
    run.began = merged.began + 60
    run.save()
    return run


def test_a_build_taken_off_the_screen_says_what_has_no_issue_yet(github, merged):
    github.public = {PHONE}
    following.follow()
    assert "No issue yet for: The phone shows it." in planning.set_aside(BUILD)


@pytest.mark.parametrize("how", ["set aside", "it works"])
def test_what_is_left_over_is_seen_to_after_its_build_left_the_screen(github, merged, how):
    if how == "it works":
        github.public = {PHONE}
        assert "has no issue yet" in following.close(BUILD, "12 rows gave 12.")
        github.public = set()
    else:
        planning.set_aside(BUILD)
    assert now().phase == "set aside" and following.due() and not github.sent
    assert publishing.status(later(merged)) == publishing.PLANNED, (
        "it decides nothing of later work"
    )
    following.follow()
    assert len(github.sent) == 1 and not following.due()
    moved = "status:verify" in github.issue["labels"]
    assert moved == (how == "set aside")


def test_an_old_build_that_was_set_aside_before_stays_as_it_is(github, merged):
    merged.phase = "set aside"
    merged.save()
    assert not following.due() and not following.follow() and not github.sent


def test_no_session_of_an_agent_follows_anything(github, merged, monkeypatch):
    runtime = controls.runtime_boundary()

    def agent():
        raise runtime.ControlError("only the operator")

    monkeypatch.setattr(runtime, "require_operator", agent)
    assert not following.follow() and not github.sent
    assert "status:ready-to-review" in github.issue["labels"]


@pytest.mark.parametrize("state", ["success", "failure", "pending"])
def test_what_another_tool_says_of_the_commit_is_no_deployment(github, merged, state):
    github.status = {"total_count": 1, "state": state}
    following.follow()
    assert now().after["live"] == "" and CARD["live"] in told()


def test_a_label_that_could_not_be_taken_off_is_tried_again(github, merged):
    github.fails = ("DELETE",)
    following.follow()
    assert {"status:verify", "status:ready-to-review"} <= set(github.issue["labels"])
    assert not now().after["moved"]
    github.fails = ()
    following.follow()
    assert "status:ready-to-review" not in github.issue["labels"] and now().after["moved"]


def test_what_never_went_live_is_not_said_to_be_on_its_way(github, merged):
    github.deployed = ["pending"]
    following.follow()
    run = now()
    run.after["merged"] = 1.0
    run.save()
    assert "GitHub never said that it is live" in told()


def test_in_public_an_issue_says_no_more_than_the_pull_request(github, merged):
    github.public = {APP, PHONE}
    following.follow()
    ((_, issue),) = github.sent
    assert "12 rows" not in issue["body"] and merged.plan not in issue["body"]


def test_the_words_of_its_owner_are_posted_once(github, merged):
    github.fails = ("PATCH",)
    for _ in range(2):
        with pytest.raises(publishing.Trouble):
            following.close(BUILD, "12 rows gave 12.")
    github.fails = ()
    following.close(BUILD, "12 rows gave 12.")
    assert len(github.said) == 1 and github.issue["state"] == "closed"


def test_two_screens_do_not_close_it_at_once(github, merged, monkeypatch):
    monkeypatch.setattr(following, "WAIT_SECONDS", 0.3)
    with open(merged.folder / "after.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(building.Refused, match="at work on this issue"):
            following.close(BUILD, "12 rows gave 12.")
    assert not github.said


def test_a_step_that_its_owner_did_is_not_left_over(github, merged):
    merged.own = {"T2": "done"}
    merged.save()
    following.follow()
    assert not github.sent and now().after["moved"]


def test_a_step_of_no_other_repository_stays_with_its_own(github, merged):
    plan = {**PLANNED, "tickets": [{**LATE, "owner": "the owner of app"}]}
    (merged.folder / "plan.yaml").write_text(yaml.safe_dump(plan))
    following.follow()
    ((repository, issue),) = github.sent
    assert repository == APP and "type" not in issue
    assert issue["labels"] == ["bug", "progress"]


def test_a_private_plan_is_never_told_in_a_public_repository(github, merged):
    github.public = {PHONE}
    following.follow()
    assert not github.sent and "is public" in now().github["_follow"]
    github.public = set()
    following.follow()
    assert len(github.sent) == 1 and now().github == {}


def test_two_dispatchers_do_not_file_it_twice(github, merged):
    with open(merged.folder / "after.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert not following.follow()
    assert not github.sent


def test_only_the_words_of_its_owner_close_the_issue(github, merged, monkeypatch):
    runtime = controls.runtime_boundary()

    def agent():
        raise runtime.ControlError("only the operator")

    following.follow()
    monkeypatch.setattr(runtime, "require_operator", agent)
    with pytest.raises(building.Refused, match="only the operator"):
        following.close(BUILD, "It works.")
    monkeypatch.setattr(runtime, "require_operator", lambda: None)
    with pytest.raises(building.Refused, match="say what you saw"):
        following.close(BUILD, "  ")
    assert not github.said and github.issue["state"] == "open"
    following.close(BUILD, "12 rows gave 12.")
    assert github.said == [f"Checked after the merge of {PULL}:\n\n12 rows gave 12.\n"]
    assert (github.issue["state"], github.issue["state_reason"]) == ("closed", "completed")
    assert now().phase == "set aside"


def test_one_that_was_closed_on_github_asks_nothing_more(github, merged):
    github.issue["state"] = "closed"
    following.follow()
    assert now().after["closed"] and "Its issue is closed" in told()
    assert "status:verify" not in github.issue["labels"]


def test_what_is_live_waits_for_its_owner_who_says_what_they_saw(world, monkeypatch):  # noqa: F811
    quiet = shows(world, builds=[built("ready", became="merged", after={"moved": True})])
    assert "Nothing needs you" in seen(quiet) and "merged" in opened(world, quiet, "1 done")
    live = built("ready", became="merged", after={"moved": True, "live": "yes"})
    screen = shows(world, builds=[live])
    assert "Ready for you 1 ◆ app #7" in seen(screen) and "Build · check it live" in seen(screen)
    closed = []
    monkeypatch.setattr(following, "close", lambda *given: closed.append(given) or "closed")
    for said in ("", "12 rows gave 12."):
        monkeypatch.setattr(tui, "ask_saw", lambda _plan, said=said: said)
        screen = shows(world, builds=[live])
        opened(world, screen, "app #7")
        opened(world, screen, "It works")
    assert closed == [(BUILD, "12 rows gave 12.")]
    over = built("ready", became="merged", after={"moved": True, "live": "yes", "closed": True})
    done = shows(world, builds=[over])
    assert "Nothing needs you" in seen(done) and "✓ app #7" in opened(world, done, "1 done")
    assert "It works" not in opened(world, done, "app #7")


def test_the_screen_follows_a_merged_build_now_and_then(world, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(following, "follow", lambda: asked.append(1) and False)
    for due in (False, True):
        shows(world, builds=[built("ready", became="merged")], follows=due)
        assert asked == [1] * due
