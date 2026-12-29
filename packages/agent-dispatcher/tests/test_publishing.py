"""A plan and its status on GitHub: one pull request, one label, and no run that waits for either."""

import base64
import json
import signal

import pytest
from agent_dispatcher import (
    building,
    plan_card,
    plan_check,
    plan_concerns,
    planning,
    publishing,
    records,
    team_board,
)
from test_plan_card import CARD
from test_planning import BRIEF, REVIEWED, SLUG, WRITTEN, files, git, home, plan, quick  # noqa: F401

pytestmark = [pytest.mark.spec("Plans and status on GitHub"), pytest.mark.integration]
APP, PLANS = "acme/app", "acme/plans"
STATUSES = ("ready-to-plan", "plan-review", "ready-to-build", "building", "ready-to-review")


class GitHub:
    """As much of GitHub as this program asks for."""

    def __init__(self):
        self.labels = {f"status:{each}" for each in STATUSES} | {"bug"}
        self.issue: dict = {"state": "open", "labels": ["bug", "status:ready-to-plan"]}
        self.private, self.refused = True, ""
        self.heads = {"main": ("c0", {})}
        self.pulls: list[dict] = []
        self.asked: list[tuple[str, ...]] = []

    def __call__(self, *args, given=None):
        self.asked.append(args)
        if self.refused and self.refused in " ".join(args):
            raise publishing.Trouble(f"GitHub refused {self.refused}")
        does = getattr(self, "_".join(args[:2]) if args[0] != "api" else "api")
        return does(*args[1 if args[0] == "api" else 2 :], given=given)

    def label_list(self, *_args, given):
        return json.dumps([{"name": each} for each in self.labels])

    def repo_view(self, name, *_args, given):
        kind = "PRIVATE" if self.private else "PUBLIC"
        branch = {"name": "main"}
        return json.dumps({"nameWithOwner": name, "visibility": kind, "defaultBranchRef": branch})

    def api(self, *args, given):
        where = next(each for each in args if each.startswith("repos/") or each == "graphql")
        if where == "graphql":
            if at := given["variables"].get("at", ""):
                branch, _, path = at.partition(":")
                held = self.heads[branch][1]
                kept = {"text": held[path]} if path in held else None
                return json.dumps({"data": {"repository": {"object": kept}}})
            return self.commit(given["variables"]["input"])
        if "/issues/" in where:
            return self.labelled(args, where, given)
        if "matching-refs" in where:
            found = self.heads.get(where.partition("heads/")[2])
            return json.dumps([{"object": {"sha": found[0]}}] if found else [])
        if where.endswith("/refs"):
            self.heads[given["ref"].removeprefix("refs/heads/")] = self.heads["main"]
        elif "DELETE" in args:
            del self.heads[where.partition("heads/")[2]]
            return ""
        return json.dumps({"object": {"sha": self.heads["main"][0]}})

    def labelled(self, args, where, given):
        if "POST" in args:
            self.issue["labels"] += given["labels"]
        elif "DELETE" in args:
            self.issue["labels"].remove(where.rpartition("/")[2].replace("%3A", ":"))
        named = [{"name": each} for each in self.issue["labels"]]
        return json.dumps({"state": self.issue["state"], "labels": named})

    def commit(self, given):
        assert given["branch"]["repositoryNameWithOwner"] == PLANS
        name, change = given["branch"]["branchName"], given["fileChanges"]
        tip, files = self.heads[name]
        assert given["expectedHeadOid"] == tip
        files = {
            k: v for k, v in files.items() if k not in [x["path"] for x in change["deletions"]]
        }
        for each in change["additions"]:
            files[each["path"]] = base64.b64decode(each["contents"]).decode()
        oid = f"c{len(self.asked)}"
        self.heads[name] = (oid, files)
        return json.dumps({"data": {"createCommitOnBranch": {"commit": {"oid": oid}}}})

    def pr_create(self, *args, given):
        url = f"https://github.com/{PLANS}/pull/{len(self.pulls) + 1}"
        head = args[args.index("--head") + 1]
        title = args[args.index("--title") + 1]
        self.pulls.append(
            {"url": url, "head": head, "state": "OPEN", "title": title, "body": given}
        )
        return f"{url}\n"

    def _of(self, url):
        return next(each for each in self.pulls if each["url"] == url)

    def pr_view(self, url, *_args, given):
        found = self._of(url)
        tip, files = self.heads.get(found["head"], ("gone", {}))
        listed = [{"path": each} for each in files]
        return json.dumps(
            {
                "state": found["state"],
                "headRefName": found["head"],
                "headRefOid": tip,
                "files": listed,
            }
        )

    def pr_edit(self, url, *_args, given):
        self._of(url)["body"] = given
        return ""

    def pr_merge(self, url, *args, given):
        found = self._of(url)
        assert args[-1] == self.heads[found["head"]][0]
        self.heads["main"] = self.heads[found["head"]]
        found["state"] = "MERGED"
        return ""

    def pr_close(self, url, given):
        self._of(url)["state"] = "CLOSED"
        return ""

    @property
    def status(self):
        return [each.removeprefix("status:") for each in self.issue["labels"] if ":" in each]


@pytest.fixture
def github(home, monkeypatch):  # noqa: F811
    """The plans of this Mac's repository are on GitHub, which git reaches in a folder beside it."""
    there = f"https://github.com/{PLANS}"
    git(home / "work/plans", "remote", "set-url", "origin", there)
    rewritten = f'[url "{home}/work/plans.git"]\n\tinsteadOf = {there}\n'
    (home / ".gitconfig").write_text(rewritten)
    found = GitHub()
    monkeypatch.setattr(publishing, "_gh", found)
    monkeypatch.setattr(publishing, "PAUSE_SECONDS", 0)
    return found


def ready(home, name="planning-0123456789ab", slug=SLUG, **over):  # noqa: F811
    run = planning.Run(name, APP, 7, "Last row", "claude", phase="ready", plan=slug, tickets=1)
    for field, value in over.items():
        setattr(run, field, value)
    run.save()
    (run.folder / "checkout").write_text(str(home / "work/app"))
    for each in ("plan.yaml", "brief.md"):
        (run.folder / each).write_text(f"{each} of {name}")
    plan_card.keep(run.folder, plan_card.card(json.dumps(CARD), {"D14"}))
    return run


def test_a_plan_becomes_a_pull_request_and_its_issue_says_that_it_waits(github, plan):  # noqa: F811
    run, _ = plan(WRITTEN, REVIEWED)
    assert (run.phase, run.github) == ("ready", {})
    (pull,) = github.pulls
    assert (run.proposal, pull["state"]) == (pull["url"], "OPEN")
    shown = github.heads[pull["head"]][1][f"app/{SLUG}/brief.md"]
    assert plan_concerns.SECTION.sub("", shown) == BRIEF and "## Open concerns" in shown
    assert "acme/app#7" in pull["body"] and "Nobody asked for the header row." in pull["body"]
    assert github.status == ["plan-review"] and "bug" in github.issue["labels"]


def test_a_plan_sent_back_goes_on_in_the_same_pull_request(github, home):  # noqa: F811
    old = ready(home)
    publishing.publish(old)
    new = ready(home, "planning-ba9876543210", "2026-12-26-other", instead=old.id)
    (new.folder / "before").mkdir()
    said = (
        "# What the owner said of this plan\n\nCount first.\n\n# The reviewer's concerns\n\n- x\n"
    )
    (new.folder / "before/remarks.md").write_text(said)
    publishing.publish(new)
    planning.set_aside(old.id)
    (pull,) = github.pulls
    assert (new.proposal, pull["state"]) == (old.proposal, "OPEN")
    files = github.heads[pull["head"]][1]
    assert set(files) == {f"app/2026-12-26-other/{each}" for each in publishing.FILES}
    assert "> Count first." in pull["body"] and "- x" not in pull["body"]


def test_an_approval_merges_what_the_operator_saw_with_their_answers(github, home):  # noqa: F811
    run = ready(home)
    publishing.publish(run)
    plan_card.pick(run.folder / "answers.json", "D14", 1)
    publishing.approve(run)
    (pull,) = github.pulls
    assert (pull["state"], run.github) == ("MERGED", {})
    assert "Answer: No, leave it out (not in this plan)" in pull["body"]
    assert f"app/{SLUG}/plan.yaml" in github.heads["main"][1] and list(github.heads) == ["main"]
    publishing.approve(run)
    assert run.github == {}, "one that its owner merged on GitHub is approved as well"


def test_a_plan_that_was_never_published_is_published_when_it_is_approved(github, home):  # noqa: F811
    run = ready(home)
    publishing.approve(run)
    assert [each["state"] for each in github.pulls] == ["MERGED"] and not run.github


DECIDED = "decisions/2026-12-25-exports-hold-every-row.md"
YES = "# Exports hold every row\n\n**Why:** people lost what they wrote.\n"


def decides(path=DECIDED, text=YES):
    """The planner's files, with a decision to write down."""
    return {**WRITTEN, "files": {**files(), f"work/plans/app/{SLUG}/records/{path}": text}}


@pytest.mark.spec("A decision written down with its plan")
def test_a_decision_the_plan_rests_on_is_merged_with_it(github, plan):  # noqa: F811
    run, _ = plan(decides(), REVIEWED)
    assert run.phase == "ready", run.note
    (pull,) = github.pulls
    assert github.heads[pull["head"]][1][DECIDED] == YES
    assert "Merging it also writes down: Exports hold every row." in pull["body"]
    (listed,) = planning.listed()
    assert listed["records"] == ["Exports hold every row"]
    assert f"writes down `{DECIDED}`" in planning.brief(run.id) and YES.strip() in planning.brief(
        run.id
    )
    publishing.approve(run)
    assert github.heads["main"][1][DECIDED] == YES and run.github == {}


@pytest.mark.spec("A decision written down with its plan")
@pytest.mark.parametrize(
    ("path", "text", "why"),
    [
        (".github/workflows/x.md", YES, "plain name"),
        ("decisions/run.sh", YES, "only Markdown"),
        ("decisions/AGENTS.md", YES, "agents obey"),
        (".orchestrate/x.md", YES, "plain name"),
        ("decisions/a.md", "token ghp_" + "a" * 36, "may hold a secret"),
    ],
)
def test_nothing_else_is_written_down_with_a_plan(tmp_path, path, text, why):
    folder = tmp_path / SLUG
    (folder / "records" / path).parent.mkdir(parents=True)
    (folder / "records" / path).write_text(text)
    with pytest.raises(plan_check.Refused, match=why):
        records.read(folder)
    assert records.read(folder, whole=False) == {}


@pytest.mark.spec("A decision written down with its plan")
def test_no_link_and_no_heap_of_files_is_written_down(tmp_path):
    folder = tmp_path / "plan"
    (folder / "records").mkdir(parents=True)
    (folder / "records/a.md").symlink_to("/etc/hosts")
    with pytest.raises(plan_check.Refused, match="no plain text"):
        records.read(folder)
    (folder / "records/a.md").unlink()
    (folder / "records/there").symlink_to("/etc")
    with pytest.raises(plan_check.Refused, match="only Markdown"):
        records.read(folder)
    (folder / "records/there").unlink()
    for name in "abcd":
        (folder / f"records/{name}.md").write_text(YES)
    with pytest.raises(plan_check.Refused, match="more than 3"):
        records.read(folder)
    assert len(records.read(folder, whole=False)) == 4, "a draft keeps what is still to be cut"
    (folder / "records/d.md").unlink()
    assert list(records.read(folder)) == ["a.md", "b.md", "c.md"]


@pytest.mark.spec("A decision written down with its plan")
@pytest.mark.parametrize(
    "why", ["gets no pull request", "is public", "is for plans", "exists already"]
)
def test_a_decision_that_cannot_be_merged_goes_back_to_the_planner(github, plan, home, why):  # noqa: F811
    path = "app/other.md" if why == "is for plans" else DECIDED
    if why == "gets no pull request":
        github.labels = {"bug"}
    github.private = why != "is public"
    if why == "exists already":  # on GitHub alone: the planner's own copy proves nothing
        github.heads["main"] = ("c0", {DECIDED: "Another one."})
    run, given = plan(decides(path), {"hands": ("question", {})}, {"mute": 1, "code": 0})
    assert why in given[1][0][-1] and run.phase == "failed"


@pytest.mark.spec("A decision written down with its plan")
def test_a_file_that_came_meanwhile_is_not_replaced(github, home):  # noqa: F811
    run = ready(home)
    records.keep(run.folder, {DECIDED: YES})
    github.heads["main"] = ("c9", {DECIDED: "Another one."})
    publishing.publish(run)
    assert "exists already" in run.github["publish"] and not github.pulls
    publishing.approve(run)
    assert "exists already" in run.github["approve"]
    assert github.heads["main"][1] == {DECIDED: "Another one."}


@pytest.mark.spec("A decision written down with its plan")
def test_a_decision_that_was_merged_can_be_changed_by_the_next_plan(github, home):  # noqa: F811
    run = ready(home)
    records.keep(run.folder, {DECIDED: YES})
    publishing.approve(run)
    new = ready(home, "planning-ba9876543210", instead=run.id)
    records.keep(new.folder / "before", {DECIDED: YES})
    records.keep(new.folder, {DECIDED: "# Only finished rows\n"})
    publishing.approve(new)
    assert not new.github and github.heads["main"][1][DECIDED] == "# Only finished rows\n"


@pytest.mark.spec("A decision written down with its plan")
def test_a_plan_sent_back_takes_the_decision_it_no_longer_makes_along(github, home):  # noqa: F811
    old = ready(home)
    records.keep(old.folder, {DECIDED: YES})
    publishing.publish(old)
    new = ready(home, "planning-ba9876543210", instead=old.id)
    records.keep(new.folder, {"decisions/other.md": YES})
    publishing.publish(new)
    files = github.heads[github.pulls[0]["head"]][1]
    assert (
        "decisions/other.md" in files and DECIDED not in files and f"app/{SLUG}/plan.yaml" in files
    )


def test_what_was_changed_on_github_is_not_merged_unseen(github, home):  # noqa: F811
    run = ready(home)
    publishing.publish(run)
    github.heads[github.pulls[0]["head"]] = ("other", {})
    publishing.approve(run)
    assert github.pulls[0]["state"] == "OPEN" and "was changed on GitHub" in run.github["approve"]
    assert planning.load(run.id).github == run.github


def test_a_plan_set_aside_closes_its_pull_request(github, home):  # noqa: F811
    run = ready(home)
    publishing.publish(run)
    planning.set_aside(run.id)
    assert github.pulls[0]["state"] == "CLOSED" and github.status == ["ready-to-plan"]


@pytest.mark.parametrize(
    ("phase", "status"),
    [
        ("starting", "building"),
        ("building", "building"),
        ("failed", "ready-to-build"),
        ("stopped", "ready-to-build"),
        ("ready", "ready-to-review"),
        ("set aside", "plan-review"),
    ],
)
def test_the_label_says_how_far_the_build_is(github, home, phase, status):  # noqa: F811
    run = ready(home)
    build = building.Build("building-0123456789ab", APP, 7, "Last row", "claude", phase=phase)
    build.of = run.id
    build.save()
    publishing.move(run)
    assert github.status == [status]


@pytest.mark.parametrize(
    "issue",
    [
        {"state": "closed", "labels": ["status:ready-to-plan"]},
        {"state": "open", "labels": ["status:verify"]},
    ],
)
def test_an_issue_that_a_person_moved_on_keeps_its_label(github, home, issue):  # noqa: F811
    github.issue = {**issue, "labels": list(issue["labels"])}
    publishing.move(ready(home))
    assert github.issue == issue


def test_github_never_costs_a_plan(github, plan):  # noqa: F811
    github.refused = "graphql"
    run, _ = plan(WRITTEN, REVIEWED)
    assert (run.phase, run.proposal) == ("ready", "")
    assert "refused graphql" in run.github["publish"], "the label that went well does not hide it"
    assert "refused graphql" in planning.listed()[0]["github"]
    github.refused = "label list"
    planning.set_aside(run.id)
    assert "refused label list" in planning.load(run.id).github["move"]


def test_what_github_refused_is_kept_until_it_goes_well(github, home):  # noqa: F811
    run = ready(home)
    github.refused = "pr create"
    publishing.publish(run)
    assert "refused pr create" in planning.load(run.id).github["publish"] and not run.proposal
    github.refused = ""
    publishing.publish(run)
    assert run.proposal and not planning.load(run.id).github


def test_nothing_is_written_where_it_is_not_wanted(github, home):  # noqa: F811
    run = ready(home)
    github.private = False
    publishing.publish(run)
    assert "is public" in run.github["publish"] and not github.pulls
    github.private, github.labels = True, {"bug"}
    for each in (publishing.publish, publishing.approve, publishing.move):
        each(run)
    assert not github.pulls and github.status == ["ready-to-plan"] and not run.github


def test_an_agents_words_name_nobody_and_close_nothing(github, home):  # noqa: F811
    run = ready(home, title="`fixes #12` GH-13 https://github.com/acme/app/issues/9 @ana")
    said = "fixes #12, GH-13, `acme/app#7 \\#14 https://github.com/acme/app/issues/9; &#x40;ana @ana <img>"
    told = {"tell": "concern", "id": "C1", "agent": "reviewer", "about": "T1"}
    kept = team_board.Board(run.id).tell({**told, "concern": said, "suggestion": "None."})
    assert kept["kept"], kept
    publishing.publish(run)
    body = github.pulls[0]["body"]
    assert (
        "fixes `#12`, `GH-13`, `acme/app#7` \\\\`#14` `https://github.com/acme/app/issues/9`;"
        in body
    )
    assert "&amp;#x40;ana" in body
    assert "@ana" not in body and "<img>" not in body
    title = github.pulls[0]["title"]
    for each in ("#12", "GH-13", "issues/9", "@ana"):
        assert each not in title


@pytest.mark.spec("Concerns settled before the owner reads the plan")
def test_the_pull_request_says_what_became_of_each_concern(github, home):  # noqa: F811
    run = ready(home)
    told = {"tell": "concern", "agent": "reviewer", "about": "S1", "suggestion": "Add it."}
    for name in ("C1", "C2", "C3"):
        team_board.Board(run.id).tell({**told, "id": name, "concern": f"{name} is missing."})
    how = "S3 covers it, as @ana asked."
    came = {"C1": {"settled": True, "how": how, "why": ""}}
    came["C2"] = {"settled": False, "how": "", "why": "It does not."}
    came["C3"] = {"settled": False, "how": "", "why": plan_concerns.NOTE}
    plan_concerns.keep(run.folder, came)
    publishing.publish(run)
    first, second, note = [x for x in github.pulls[0]["body"].splitlines() if "is missing" in x]
    assert "Settled: S3 covers it" in first and "@ana" not in first
    assert second.endswith("**Still open.**") and "Settled" not in second
    assert note.endswith("**A note.**")


def test_a_pull_request_that_somebody_else_committed_to_is_left_to_them(github, home):  # noqa: F811
    old = ready(home)
    publishing.publish(old)
    theirs = github.heads[github.pulls[0]["head"]] = ("theirs", {"roadmap.md": "mine"})
    new = ready(home, "planning-ba9876543210", instead=old.id)
    planning._offered(new)
    publishing.approve(new)
    assert planning.load(old.id).phase == "set aside"
    assert [each["state"] for each in github.pulls] == ["OPEN", "MERGED"]
    assert "roadmap.md" not in github.heads["main"][1]
    assert github.heads[github.pulls[0]["head"]] == theirs


def test_what_github_says_does_not_bring_back_a_run_set_aside_meanwhile(github, home):  # noqa: F811
    run = ready(home)
    planning.set_aside(planning.load(run.id).id)
    github.refused = "pr create"
    publishing.publish(run)
    assert planning.load(run.id).phase == "set aside" and planning.load(run.id).github


def test_a_stop_while_github_is_asked_keeps_the_new_plan(github, home, monkeypatch):  # noqa: F811
    old = ready(home)
    new = ready(home, "planning-ba9876543210", instead=old.id, phase="starting")

    def stopped(_run):
        raise SystemExit(1)

    monkeypatch.setattr(publishing, "withdraw", stopped)
    monkeypatch.setattr(planning.Run, "work", planning._offered)
    before = {each: signal.getsignal(each) for each in (signal.SIGTERM, signal.SIGHUP)}
    try:
        planning.hold(new.id)
    finally:
        for each, handler in before.items():
            signal.signal(each, handler)
    assert [planning.load(each.id).phase for each in (old, new)] == ["set aside", "ready"]


@pytest.mark.parametrize(
    ("phase", "had", "status"),
    [
        ("ready", "ready-to-review", "ready-to-review"),
        ("failed", "ready-to-build", "plan-review"),
        ("failed", "ready-to-review", "ready-to-review"),
        ("failed", "building", "plan-review"),
    ],
    ids=["done", "failed", "a person moved it", "its end was not told"],
)
def test_setting_a_build_aside_moves_only_what_this_program_gave(  # noqa: PLR0913
    github,
    home,  # noqa: F811
    phase,
    had,
    status,
):
    run = ready(home)
    build = building.Build("building-0123456789ab", APP, 7, "Last row", "claude", phase=phase)
    build.of, build.label = run.id, "status:building"
    build.save()
    (build.folder / "checkout").write_text(str(home / "work/app"))
    github.issue["labels"] = [f"status:{had}"]
    planning.set_aside(build.id)
    assert github.status == [status]


def test_an_old_run_set_aside_leaves_a_label_that_a_person_gave(github, home):  # noqa: F811
    run = ready(home, phase="failed")
    github.issue["labels"] = ["status:ready-to-build"]
    planning.set_aside(run.id)
    assert github.status == ["ready-to-build"]


@pytest.mark.parametrize("had", ["building", "ready-to-review"], ids=["ours", "a person's"])
def test_a_build_found_dead_moves_only_the_label_it_gave(github, home, monkeypatch, had):  # noqa: F811
    run = ready(home)
    build = building.Build("building-0123456789ab", APP, 7, "Last row", "claude", phase="building")
    build.of, build.label = run.id, "status:building"
    build.save()
    (build.folder / "checkout").write_text(str(home / "work/app"))
    github.issue["labels"] = [f"status:{had}"]
    monkeypatch.setattr(planning, "OPEN_SECONDS", 0)
    monkeypatch.setattr(planning, "lives", lambda _run: False)
    planning._settled("building")
    assert github.status == ["ready-to-build" if had == "building" else had]


@pytest.mark.parametrize(
    "said",
    ["acme/app/issues/9", "github.com/acme/app/pull/9", "_GH-12_", "gh-12", "acme/app#7", "#3"],
)
def test_no_way_to_name_an_issue_is_live_in_a_title_or_a_text(said):
    run = planning.Run("planning-0123456789ab", APP, 7, f"fixes {said}", "claude")
    assert said.strip("_") not in publishing._title(run)
    assert f"`{said.strip('_')}`" in publishing._inert(f"fixes {said}")
