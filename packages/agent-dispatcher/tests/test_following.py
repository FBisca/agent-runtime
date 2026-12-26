"""What Dispatcher does for an issue once its owner merged what was built for it."""

import fcntl
import json

import pytest
import yaml
from agent_dispatcher import building, controls, following, plan_card, planning, publishing, tui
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

    def __call__(self, *args, given=None):
        if args[0] == "repo":
            kind = "PUBLIC" if args[2] in self.public else "PRIVATE"
            branch = {"name": "main"}
            return json.dumps(
                {"visibility": kind, "nameWithOwner": args[2], "defaultBranchRef": branch}
            )
        if args[0] == "label":
            names = ("bug", "progress", publishing.REVIEW, publishing.AFTER)
            return json.dumps([{"name": each} for each in names])
        if args[0] == "pr":
            return json.dumps(
                {"mergeCommit": {"oid": "abc"}, "mergedAt": "2026-12-26T14:07:49+00:00"}
            )
        where = next(each for each in args if each.startswith(("repos/", "search/")))
        if given is not None or "DELETE" in args:
            return self.changed(where, given)
        if where.startswith("search/"):
            return json.dumps({"items": []})
        if where.endswith(following.RULES):
            if not self.rules:
                raise publishing.Trouble("GitHub refused api: Not Found (HTTP 404)")
            return self.rules
        if "/deployments?" in where:
            return json.dumps([{"id": at} for at in range(len(self.deployed))])
        if "/deployments/" in where:
            return json.dumps([{"state": self.deployed[int(where.split("/")[4])]}])
        if where.endswith("/status"):
            return json.dumps(self.status)
        if where == f"repos/{APP}/issues/7":
            named = [{"name": each} for each in self.issue["labels"]]
            return json.dumps({**self.issue, "labels": named})
        repository = "/".join(where.partition("?")[0].split("/")[1:3])
        if "/issues?" in where:
            return json.dumps(self.others[repository])
        kind = "Organization" if repository == PHONE else "User"
        return json.dumps({"owner": {"type": kind}})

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
            made = {"number": 50, "html_url": f"https://github.com/{repository}/issues/50"}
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
    return found


@pytest.fixture
def merged(home, github):  # noqa: F811
    run = building.Build(BUILD, APP, 7, "Last row", "claude", phase="ready", pull=PULL)
    run.plan, run.goal, run.became = "2026-12-26-keep-last-row", "Keep it.", "merged"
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


@pytest.mark.parametrize("there", [{"body": f"See {APP}#7."}, {"title": "the phone shows IT"}])
def test_one_that_has_an_issue_already_gets_no_second_one(github, merged, there):
    other = {"number": 4, "title": "Rows", "body": f"See {APP}#71.", "html_url": "x"}
    url = f"https://github.com/{PHONE}/issues/3"
    github.others[PHONE] = [
        other,
        {"number": 3, "title": "Rows", "body": None, "html_url": url} | there,
    ]
    following.follow()
    assert not github.sent and now().after["filed"] == {"T2": url}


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
    assert "merged" in seen(quiet) and "Needs you" not in seen(quiet)
    live = built("ready", became="merged", after={"moved": True, "live": "yes"})
    screen = shows(world, builds=[live])
    assert seen(screen).count("check it") == 2 and "Needs you" in seen(screen)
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
    assert "done" in seen(done) and "Needs you" not in seen(done)
    assert "It works" not in opened(world, done, "app #7")


def test_the_screen_follows_a_merged_build_now_and_then(world, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(following, "follow", lambda: asked.append(1) and False)
    shows(world, builds=[built("ready")])
    assert not asked
    shows(world, builds=[built("ready", became="merged")])
    assert asked == [1]
