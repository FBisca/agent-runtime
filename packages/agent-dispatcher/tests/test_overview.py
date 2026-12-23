"""`overview --json` over real repositories, worktrees and ledgers, with `hc` and `gh` faked."""

import json
import os
import subprocess

import pytest
import yaml
from agent_dispatcher import cli, controls
from agent_orchestrator import plan_layout
from agent_orchestrator.driver.state import repo_key

pytestmark = pytest.mark.integration

IDLE = {"mode": "running", "slots_held": 0, "unresolved_operations": []}
PULL = "https://github.com/acme/app/pull/7"
READ_STATUS = controls.request


class Machine:
    """A home of its own: repositories, their run ledgers and the terminals `hc` lists."""

    def __init__(self, root):
        self.root = root
        self.state = root / "home" / ".local" / "state" / "orchestrate"
        self.binaries = root / "bin"
        self.terminals = root / "terminals.json"
        self.github = root / "github-calls"
        self.binaries.mkdir()
        self.program("hc", f'cat "{self.terminals}"')
        self.program("gh", f'echo "$@" >> "{self.github}"; exit 1')
        self.open()

    def program(self, name, body):
        path = self.binaries / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def open(self, *folders, live=()):
        """One live terminal in each folder, plus the live addresses named."""
        rows = [
            {"address": f"dir{number}", "cwd": str(folder), "state": "live", "status": "idle"}
            for number, folder in enumerate(folders)
        ]
        rows += [
            {"address": address, "cwd": str(self.root), "state": "live", "status": "working"}
            for address in live
        ]
        self.terminals.write_text(json.dumps({"terminals": rows}), encoding="utf-8")

    def git(self, repo, *args):
        identity = ["-c", "user.email=t@example.invalid", "-c", "user.name=t"]
        subprocess.run(
            ["git", "-C", str(repo), *identity, *args], check=True, capture_output=True, timeout=10
        )

    def repository(self, name):
        repo = self.root / name
        repo.mkdir(parents=True)
        self.git(repo, "init", "-q")
        self.git(repo, "commit", "-q", "--allow-empty", "-m", "base")
        return repo

    def worktree(self, repo, name):
        path = repo.parent / f"{repo.name}.worktrees" / name
        self.git(repo, "worktree", "add", "-q", "-b", name, str(path))
        return path

    def plan(self, checkout, slug, *, goal="deliver", modified=None):
        """A two-ticket plan in its own folder, which is listed without being committed."""
        path = checkout / "docs" / "plans" / slug / "plan.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        ticket = {"satisfies": ["S1"], "size": "small", "difficulty": "simple"}
        path.write_text(
            yaml.safe_dump(
                {
                    "schema": "plan/2",
                    "slug": slug,
                    "goal": goal,
                    "spec": "docs/specs/demo.md",
                    "requirements": {
                        "added": [
                            {
                                "title": "Demo",
                                "shall": "The demo SHALL deliver.",
                                "scenarios": [{"id": "S1", "when": "a", "then": "b"}],
                            }
                        ]
                    },
                    "tickets": [
                        {**ticket, "id": "T1", "delivers": "first", "paths": ["src/a/"]},
                        {**ticket, "id": "T2", "delivers": "second", "paths": ["src/b/"]},
                    ],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        if modified is not None:
            os.utime(path, (modified, modified))
        return path

    def ledger(self, repo, slug, *, state=None, tasks=None, agents=None, statuses=None, events=()):
        keyed = self.state / repo_key(repo)
        keyed.mkdir(parents=True, exist_ok=True)
        data = {"version": 1, "tasks": tasks or {}, "ticket_status": statuses or {}}
        if state:
            data["plan"] = {"state": state, "history": [{"state": state, "at": "t"}]}
        if agents:
            data["agents"] = agents
        (keyed / f"{slug}.json").write_text(json.dumps(data), encoding="utf-8")
        if events:
            run = keyed / slug
            run.mkdir(exist_ok=True)
            (run / "events.jsonl").write_text(
                "".join(json.dumps(row) + "\n" for row in events), encoding="utf-8"
            )


@pytest.fixture
def machine(tmp_path, monkeypatch):
    built = Machine(tmp_path.resolve())
    monkeypatch.setenv("HOME", str(built.root / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(built.root / "home" / "state"))
    monkeypatch.setenv("PATH", f"{built.binaries}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(controls, "request", lambda _action: IDLE)
    return built


@pytest.fixture
def shown(capsys):
    def run():
        assert cli.main(["overview", "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    return run


def listed(answer):
    return [plan for project in answer["projects"] for plan in project["plans"]]


def contents(root):
    return {
        str(path): path.read_bytes() if path.is_file() else None for path in sorted(root.rglob("*"))
    }


def plans_of(answer):
    """{project name: {slug: plan path}}."""
    return {
        project["name"]: {plan["slug"]: plan["path"] for plan in project["plans"]}
        for project in answer["projects"]
    }


@pytest.mark.spec("Machine overview")
def test_projects_come_from_open_terminals_and_from_run_ledgers(machine, shown):
    open_one = machine.repository("code/opened")
    opened = machine.plan(open_one, "alpha")
    driven_one = machine.repository("code/driven")
    driven = machine.plan(driven_one, "beta")
    # The ticket's worktree is long gone: the ledger still leads to the repository.
    gone = driven_one.parent / "driven.worktrees" / "beta-t1"
    packet = {"unit": "t1", "checkout": str(gone), "plan": str(driven)}
    machine.ledger(driven_one, "beta", state="RUNNING", tasks={"t1": {"packet": packet}})
    machine.open(open_one / "docs", machine.root)

    answer = shown()

    assert answer["schema_version"] == 1
    assert answer["dispatcher"] == IDLE
    assert plans_of(answer) == {
        "opened": {"alpha": str(opened)},
        "driven": {"beta": str(driven)},
    }
    assert {project["repo"] for project in answer["projects"]} == {str(open_one), str(driven_one)}
    assert answer["errors"] == []


@pytest.mark.spec("Machine overview")
def test_a_plan_only_in_a_worktree_is_listed_under_its_repository(machine, shown):
    repo = machine.repository("app")
    planned = machine.plan(machine.worktree(repo, "plan-gamma"), "gamma")
    machine.open(repo)

    assert plans_of(shown()) == {"app": {"gamma": str(planned)}}


@pytest.mark.spec("Machine overview")
def test_a_slug_in_several_checkouts_is_listed_once_from_its_newest_copy(machine, shown):
    repo = machine.repository("app")
    machine.plan(repo, "delta", modified=1_000_000)
    newest = machine.plan(machine.worktree(repo, "plan-delta"), "delta", modified=3_000_000)
    machine.plan(machine.worktree(repo, "delta-t1"), "delta", modified=2_000_000)
    machine.open(repo)

    assert [plan["path"] for plan in listed(shown())] == [str(newest)]


# The panel draws the order it is given, so newest first is decided here.
@pytest.mark.spec("Workbench home")
def test_projects_and_their_plans_come_newest_activity_first(machine, shown):
    idle, busy = machine.repository("aaa"), machine.repository("zzz")
    machine.plan(idle, "early", modified=1_000_000)
    machine.plan(busy, "first", modified=2_000_000)
    machine.plan(busy, "second", modified=3_000_000)
    machine.open(idle, busy)

    answer = shown()

    assert [(p["name"], [plan["slug"] for plan in p["plans"]]) for p in answer["projects"]] == [
        ("zzz", ["second", "first"]),
        ("aaa", ["early"]),
    ]


@pytest.mark.spec("Partial overview")
def test_an_unreadable_checkout_is_named_and_the_rest_is_listed(machine, shown):
    healthy = machine.repository("healthy")
    machine.plan(healthy, "alpha")
    old = machine.repository("old")
    config = machine.worktree(old, "stale") / ".orchestrate" / "config.yaml"
    config.parent.mkdir()
    config.write_text("surprise: true\n", encoding="utf-8")
    machine.open(healthy, old)

    answer = shown()

    assert list(plans_of(answer)) == ["healthy"]
    assert [error["checkout"] for error in answer["errors"]] == [str(config.parents[1])]
    assert "surprise: unknown key" in answer["errors"][0]["reason"]


def known_only_by_ledger(machine, repo, *slugs):
    for slug in slugs:
        machine.plan(repo, slug)
        task = {"packet": {"unit": "t1", "checkout": str(repo)}}
        machine.ledger(repo, slug, state="RUNNING", tasks={"t1": task})
    # Writing the ledger asked git for the repository's identity; a new process has not.
    plan_layout._identity.cache_clear()


@pytest.mark.spec("Partial overview")
def test_git_not_answering_for_a_ledger_repository_leaves_the_others(machine, shown, monkeypatch):
    healthy = machine.repository("healthy")
    machine.plan(healthy, "alpha")
    hung = machine.repository("hung")
    known_only_by_ledger(machine, hung, "beta", "gamma")
    machine.open(healthy)
    run, asked = subprocess.run, []

    def stuck_in_the_hung_one(argv, *args, **kwargs):
        if argv[:3] == ["git", "-C", str(hung)]:
            asked.append(argv)
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", stuck_in_the_hung_one)

    answer = shown()

    assert list(plans_of(answer)) == ["healthy"]
    assert [error["checkout"] for error in answer["errors"]] == [str(hung)]
    assert "timed out" in answer["errors"][0]["reason"]
    # A repository many ledgers name costs one timeout, not one per ledger.
    assert len(asked) == 1


@pytest.mark.spec("Partial overview")
@pytest.mark.parametrize("closed", ["checkout", "state dir"])
def test_a_permission_refusal_on_the_ledger_route_leaves_the_others(machine, shown, closed):
    healthy = machine.repository("healthy")
    machine.plan(healthy, "alpha")
    repo = machine.repository("locked/app")
    known_only_by_ledger(machine, repo, "beta")
    machine.open(healthy)
    locked, named = (repo.parent, repo) if closed == "checkout" else (machine.state, machine.state)
    locked.chmod(0)
    try:
        answer = shown()
    finally:
        locked.chmod(0o755)

    assert list(plans_of(answer)) == ["healthy"]
    assert [error["checkout"] for error in answer["errors"]] == [str(named)]
    assert "Permission denied" in answer["errors"][0]["reason"]


@pytest.mark.spec("Partial overview")
def test_a_repository_without_plans_is_neither_a_project_nor_an_error(machine, shown):
    planned = machine.repository("planned")
    machine.plan(planned, "alpha")
    machine.open(planned, machine.repository("empty"))

    answer = shown()

    assert (list(plans_of(answer)), answer["errors"]) == (["planned"], [])


@pytest.mark.spec("Partial overview")
def test_an_unreadable_dispatcher_status_leaves_the_plans(machine, shown, monkeypatch):
    repo = machine.repository("app")
    machine.plan(repo, "alpha")
    machine.open(repo)

    def refuse(_action):
        raise controls.ControlError("Managed controls require a compatible runtime.")

    monkeypatch.setattr(controls, "request", refuse)

    answer = shown()

    assert list(plans_of(answer)) == ["app"]
    assert answer["dispatcher"] == {
        "error": "Managed controls require a compatible runtime.",
        "way_out": "fix what the error names, then run `agent-dispatcher status`",
    }


@pytest.mark.spec("Partial overview")
def test_an_unreadable_terminal_list_is_an_error_and_claims_nothing_about_slots(
    machine, shown, monkeypatch
):
    repo = machine.repository("app")
    plan = machine.plan(repo, "alpha")
    packet = {"unit": "t1", "checkout": str(repo), "plan": str(plan)}
    machine.ledger(repo, "alpha", state="RUNNING", tasks={"t1": {"packet": packet}})
    machine.program("hc", "echo hc is down >&2; exit 3")
    held = {**IDLE, "unresolved_operations": [{"reservation_id": "r1", "address": "term-1"}]}
    monkeypatch.setattr(controls, "request", lambda _action: held)

    answer = shown()

    assert list(plans_of(answer)) == ["app"]
    assert [error["checkout"] for error in answer["errors"]] == [None]
    assert "hc is down" in answer["errors"][0]["reason"]
    assert answer["needs_you"] == []


def item(kind, plan, *, ticket=None, pr=None, project="app", reservation=None):
    return {
        "kind": kind,
        "project": project,
        "plan": plan,
        "ticket": ticket,
        "pr": pr,
        "reservation_id": reservation,
    }


def started(pid):
    return {"at": "2026-12-01T10:00:00+00:00", "kind": "start", "pid": pid}


@pytest.mark.spec("Overview needs you")
def test_what_is_stuck_needs_you_once_each(machine, shown):
    repo = machine.repository("app")
    for slug in ("merging", "stopped", "asking"):
        machine.plan(repo, slug)
    merge = {"packet": {"unit": "t2"}, "gate": "awaiting-merge", "pr": PULL}
    machine.ledger(
        repo, "merging", state="RUNNING", tasks={"t2": merge}, events=[started(os.getpid())]
    )
    # A process that has been waited for is no longer running.
    finished = subprocess.Popen(["true"])
    finished.wait(timeout=10)
    machine.ledger(repo, "stopped", state="RUNNING", events=[started(finished.pid)])
    # The escalation and the ticket's status ask the same question: one item.
    machine.ledger(
        repo,
        "asking",
        state="RUNNING",
        statuses={"T1": "needs you: which one?"},
        events=[
            started(os.getpid()),
            {"at": "2026-12-01T10:01:00+00:00", "kind": "escalation", "unit": "t1"},
            {"at": "2026-12-01T10:02:00+00:00", "kind": "escalation", "unit": "t2"},
            {"at": "2026-12-01T10:03:00+00:00", "kind": "error", "error": "retried"},
        ],
    )
    broken = repo / "docs" / "plans" / "broken" / "plan.yaml"
    broken.parent.mkdir()
    broken.write_text("schema: plan/2\nslug: broken\n", encoding="utf-8")
    machine.open(repo)

    needs = shown()["needs_you"]

    assert sorted(needs, key=lambda row: (row["plan"], row["ticket"] or "")) == [
        item("needs_you", "asking", ticket="T1"),
        item("lead_pending", "asking", ticket="T2"),
        item("fix_plan", "broken"),
        item("merge", "merging", ticket="T2", pr=PULL),
        item("driver_gone", "stopped"),
    ]


@pytest.mark.spec("Overview needs you")
def test_the_pull_request_that_archives_a_plan_needs_you_until_it_is_archived(machine, shown):
    repo = machine.repository("app")
    waiting = {"packet": {"unit": "archive"}, "gate": "awaiting-merge", "pr": PULL}
    for slug, state, tasks in (
        ("archiving", "ACCEPTED", {"archive": waiting}),
        ("accepted", "ACCEPTED", {}),
        ("archived", "ARCHIVED", {"archive": waiting}),
    ):
        machine.plan(repo, slug)
        machine.ledger(repo, slug, state=state, tasks=tasks)
    machine.open(repo)

    answer = shown()

    assert answer["needs_you"] == [item("merge", "archiving", ticket="archive", pr=PULL)]
    assert [(plan["slug"], plan["awaiting_merge"]) for plan in listed(answer)] == [
        ("archiving", [{"ticket": "archive", "pr": PULL}])
    ]


@pytest.mark.spec("Overview needs you")
def test_a_plan_waiting_for_approval_or_its_first_start_needs_nothing(machine, shown):
    repo = machine.repository("app")
    machine.plan(repo, "draft")
    machine.plan(repo, "approved")
    machine.ledger(repo, "approved", state="APPROVED")
    machine.open(repo)

    answer = shown()

    assert sorted(plan["state"] for plan in listed(answer)) == ["APPROVED", "DRAFT"]
    assert answer["needs_you"] == []


@pytest.mark.spec("Overview needs you")
def test_a_held_slot_with_no_live_terminal_needs_you(machine, shown, monkeypatch):
    holds = [
        {"reservation_id": "r-live", "repository": "acme/app", "address": "term-1"},
        {"reservation_id": "r-gone", "repository": "acme/app", "address": "term-2"},
        {"reservation_id": "r-none", "repository": "acme/app", "address": None},
        {"reservation_id": "r-bare"},
    ]
    monkeypatch.setattr(
        controls, "request", lambda _action: {**IDLE, "unresolved_operations": holds}
    )
    machine.open(live=["term-1"])

    assert shown()["needs_you"] == [
        item("held_slot", None, project="acme/app", reservation="r-gone"),
        item("held_slot", None, project="acme/app", reservation="r-none"),
        item("held_slot", None, project=None, reservation="r-bare"),
    ]


def job(assignment, phase, number=7):
    return {
        "assignment_id": assignment,
        "repository": "acme/app",
        "number": number,
        "route": "claude-code",
        "phase": phase,
    }


@pytest.mark.spec("Herdr triage visibility")
@pytest.mark.spec("Quiet triage notifications")
def test_of_the_triage_jobs_only_an_approval_or_a_blocker_needs_you(machine, shown, monkeypatch):
    jobs = [
        job("prepares", "preparing", 1),
        job("collects", "collecting", 2),
        # An ordinary uncertainty is part of the work, not a question that waits.
        {**job("investigates", "investigating", 3), "open_questions": ["is it a bug?"]},
        job("asks", "approval", 4),
        job("stuck", "blocked", 5),
        job("completes", "completed", 6),
        job("fails", "failed", 7),
        job("cancelled", "cancelled", 8),
        job("unheard", "a-phase-from-later", 9),
    ]
    # None has a terminal: one not yet launched, or one already shut down and not yet released.
    holds = [
        {"reservation_id": f"r-{name}", "assignment_id": name, "repository": "acme/app"}
        for name in (*(each["assignment_id"] for each in jobs), "legacy")
    ]
    status = {**IDLE, "unresolved_operations": holds, "interactive_jobs": jobs}
    monkeypatch.setattr(controls, "request", lambda _action: status)
    machine.open()

    needs = shown()["needs_you"]

    assert needs == [
        item("held_slot", None, project="acme/app", reservation="r-unheard"),
        item("held_slot", None, project="acme/app", reservation="r-legacy"),
        {**item("triage_approval", None, ticket="#4", project="acme/app"), "assignment_id": "asks"},
        {**item("triage_blocked", None, ticket="#5", project="acme/app"), "assignment_id": "stuck"},
    ]


@pytest.mark.spec("Machine overview")
def test_agents_are_marked_live_by_their_exact_address(machine, shown):
    repo = machine.repository("app")
    machine.plan(repo, "alpha")
    machine.ledger(
        repo,
        "alpha",
        state="RUNNING",
        agents={
            "alpha-t1": {"role": "worker", "unit": "t1", "address": "term-1"},
            "alpha-t2": {"role": "worker", "unit": "t2", "address": "term-2"},
        },
    )
    machine.open(repo, live=["term-1"])

    agents = [agent for plan in listed(shown()) for agent in plan["agents"]]

    assert [(a["name"], a["live"], a["status"]) for a in agents] == [
        ("alpha-t1", True, "working"),
        ("alpha-t2", False, None),
    ]


@pytest.mark.spec("Machine overview")
def test_two_repositories_of_one_name_are_told_apart(machine, shown):
    repos = [machine.repository(f"{home}/app") for home in ("work", "play")]
    for repo in repos:
        machine.plan(repo, "alpha")
    machine.open(*repos)

    assert sorted(plans_of(shown())) == ["play/app", "work/app"]


@pytest.mark.spec("Machine overview")
def test_the_overview_writes_nothing_and_makes_no_github_request(machine, shown, monkeypatch):
    repo = machine.repository("app")
    machine.plan(repo, "alpha")
    machine.git(repo, "remote", "add", "origin", "https://github.com/acme/app.git")
    machine.open(repo)
    monkeypatch.setattr(controls, "request", READ_STATUS)
    before = contents(machine.root)

    answer = shown()

    assert contents(machine.root) == before
    assert list(plans_of(answer)) == ["app"]
    assert answer["dispatcher"]["unresolved_operations"] == []
    assert not machine.github.exists()
