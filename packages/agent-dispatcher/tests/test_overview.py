"""`overview --json` over real repositories, worktrees and ledgers, with `hc` and `gh` faked."""

import json
import os
import subprocess
from datetime import datetime, timedelta, timezone

import pytest
import yaml
from agent_dispatcher import building, cli, controls, interactive_result, overview, triage_terminal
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

    def open(self, *folders, live=(), resting=()):
        """One live terminal in each folder, plus the live addresses named: at work, or `resting`."""
        rows = [
            {"address": f"dir{number}", "cwd": str(folder), "state": "live", "status": "idle"}
            for number, folder in enumerate(folders)
        ]
        rows += [
            {"address": address, "cwd": str(self.root), "state": "live", "status": status}
            for status, addresses in (("working", live), ("done", resting))
            for address in addresses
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

    def amend(self, repo, slug, **fields):
        """Sets fields of a ledger already written: who leads the drive, or the plan's moves."""
        path = self.state / repo_key(repo) / f"{slug}.json"
        data = {**json.loads(path.read_text(encoding="utf-8")), **fields}
        path.write_text(json.dumps(data), encoding="utf-8")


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
    active = {**job("running", "investigating"), "address": "term-1", "held": 1}
    held = {
        **IDLE,
        "unresolved_operations": [{"reservation_id": "r1", "address": "term-1"}],
        "interactive_jobs": [active],
    }
    monkeypatch.setattr(controls, "request", lambda _action: held)

    answer = shown()

    assert list(plans_of(answer)) == ["app"]
    assert [error["checkout"] for error in answer["errors"]] == [None]
    assert "hc is down" in answer["errors"][0]["reason"]
    (shown_job,) = answer["dispatcher"]["interactive_jobs"]
    assert shown_job["phase"] == "investigating" and shown_job["address"] is None
    assert answer["needs_you"] == []


def ago(seconds):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def bare(needs):
    """What is stuck, without how loudly each asks, which `test_attention` covers."""
    rating = ("level", "word", "says", "run", "event")
    return [{key: each[key] for key in each if key not in rating} for each in needs]


def item(kind, plan, *, ticket=None, since=None, project="app", reservation=None):
    return {
        "kind": kind,
        "project": project,
        "plan": plan,
        "ticket": ticket,
        "since": since,
        "reservation_id": reservation,
    }


def started(pid):
    return {"at": "2026-12-01T10:00:00+00:00", "kind": "start", "pid": pid}


def asking(since, unit="t2"):
    """A task whose request nobody has answered."""
    return {
        "packet": {"unit": unit},
        "gate": "requested",
        "event": {"at": since, "kind": "blocked", "reason": "which one?"},
        "request": {"path": "/nonexistent", "kind": "blocked"},
    }


@pytest.fixture
def dead():
    """The pid of a process that has been waited for, so it is no longer running."""
    finished = subprocess.Popen(["true"])
    finished.wait(timeout=10)
    return finished.pid


@pytest.mark.spec("Overview needs you")
@pytest.mark.spec("Overview lead")
@pytest.mark.parametrize(
    ("waited", "terminals", "state", "needed"),
    [
        (600, {"live": ["lead"]}, "working", False),
        (30, {"resting": ["lead"]}, "idle", False),
        (30, {}, "gone", False),
        (600, {"resting": ["lead"]}, "stopped", True),
        (600, {}, "gone", True),
    ],
)
def test_a_decision_or_a_stopped_driver_needs_you_once_the_lead_stopped_acting(
    machine, shown, dead, waited, terminals, state, needed
):
    repo = machine.repository("app")
    since = ago(waited)
    for slug, pid, tasks in (("asking", os.getpid(), {"t2": asking(since)}), ("stopped", dead, {})):
        machine.plan(repo, slug)
        event = {"at": since, "kind": "start", "pid": pid}
        machine.ledger(repo, slug, state="RUNNING", tasks=tasks, events=[event])
        machine.amend(repo, slug, lead_terminal="lead")
    machine.open(repo, **terminals)

    answer = shown()

    expected = [
        item("driver_gone", "stopped", since=since),
        item("lead_pending", "asking", ticket="T2", since=since),
    ]
    needs = sorted(bare(answer["needs_you"]), key=lambda row: row["kind"])
    assert needs == (expected if needed else [])
    leads = [plan["lead"] for plan in listed(answer)]
    assert leads == [{"address": "lead", "state": state}] * 2


@pytest.mark.spec("Overview needs you")
@pytest.mark.parametrize(
    ("first", "terminals", "state", "asked"),
    [
        ("COMPLETE", {"resting": ["lead"]}, "idle", "merges_left"),
        ("COMPLETE", {}, "gone", "merges_left"),
        ("COMPLETE", {"live": ["lead"]}, "working", None),
        ("TO-DO", {"resting": ["lead"]}, "stopped", "driver_gone"),
    ],
)
def test_a_stopped_driver_is_no_trouble_once_only_merges_are_left(
    machine, shown, dead, first, terminals, state, asked
):
    repo = machine.repository("app")
    machine.plan(repo, "alpha")
    since = ago(600)
    machine.ledger(
        repo,
        "alpha",
        state="RUNNING",
        statuses={"T1": first, "T2": "IN PROGRESS · awaiting merge"},
        tasks={"t2": {"packet": {"unit": "t2"}, "gate": "awaiting-merge", "pr": PULL}},
        events=[{"at": since, "kind": "start", "pid": dead}],
    )
    machine.amend(repo, "alpha", lead_terminal="lead")
    machine.open(repo, **terminals)

    answer = shown()

    assert bare(answer["needs_you"]) == ([item(asked, "alpha", since=since)] if asked else [])
    levels = {"merges_left": "high", "driver_gone": "urgent"}
    assert [each["level"] for each in answer["needs_you"]] == ([levels[asked]] if asked else [])
    assert listed(answer)[0]["lead"]["state"] == state


@pytest.mark.spec("Overview needs you")
@pytest.mark.parametrize(
    ("other", "gate", "terminals", "needed"),
    [
        ("IN PROGRESS", None, {"resting": ["lead"]}, False),
        ("IN PROGRESS", None, {}, False),
        ("TO-DO", None, {"live": ["lead"]}, False),
        ("TO-DO", None, {"resting": ["lead"]}, True),
        ("TO-DO", None, {}, True),
        ("IN PROGRESS · awaiting merge", "awaiting-merge", {"resting": ["lead"]}, True),
        ("IN PROGRESS · decision pending", "requested", {"resting": ["lead"]}, True),
    ],
)
def test_the_operators_own_step_needs_you_once_no_other_ticket_gets_on(
    machine, shown, other, gate, terminals, needed
):
    repo = machine.repository("app")
    machine.plan(repo, "alpha")
    machine.ledger(
        repo,
        "alpha",
        state="RUNNING",
        statuses={"T1": "needs you: send the examples", "T2": other},
        # A question this young is still the lead's own.
        tasks={"t2": {**asking(ago(30)), "gate": gate, "pr": PULL}} if gate else {},
        # A driver logs while it waits, so the newest entry never says that a plan stands still.
        events=[started(os.getpid()), {"at": ago(5), "kind": "idle", "interval": 30}],
    )
    machine.amend(repo, "alpha", lead_terminal="lead")
    machine.open(repo, **terminals)

    assert bare(shown()["needs_you"]) == (
        [item("needs_you", "alpha", ticket="T1")] if needed else []
    )


@pytest.mark.spec("Overview needs you")
def test_a_step_of_the_operators_with_a_question_open_is_one_item(machine, shown):
    repo = machine.repository("app")
    machine.plan(repo, "alpha")
    since = ago(600)
    machine.ledger(
        repo,
        "alpha",
        state="RUNNING",
        statuses={"T1": "needs you: which one?"},
        tasks={"t1": asking(since, "t1")},
        events=[started(os.getpid())],
    )
    machine.open(repo)

    assert bare(shown()["needs_you"]) == [item("needs_you", "alpha", ticket="T1", since=since)]


@pytest.mark.spec("Overview needs you")
def test_a_merge_and_a_broken_file_are_said_by_their_plan_and_need_nothing(machine, shown):
    repo = machine.repository("app")
    waiting = {"gate": "awaiting-merge", "pr": PULL}
    for slug, state, unit in (
        ("merging", "RUNNING", "t2"),
        ("archiving", "ACCEPTED", "archive"),
        ("archived", "ARCHIVED", "archive"),
    ):
        machine.plan(repo, slug)
        machine.ledger(repo, slug, state=state, tasks={unit: {**waiting, "packet": {"unit": unit}}})
    broken = repo / "docs" / "plans" / "broken" / "plan.yaml"
    broken.parent.mkdir()
    broken.write_text("schema: plan/2\nslug: broken\n", encoding="utf-8")
    machine.open(repo)

    answer = shown()

    assert answer["needs_you"] == []
    plans = {plan["slug"]: plan for plan in listed(answer)}
    assert {slug: plan["awaiting_merge"] for slug, plan in plans.items()} == {
        "merging": [{"ticket": "T2", "pr": PULL}],
        "archiving": [{"ticket": "archive", "pr": PULL}],
        "broken": [],
    }
    assert plans["broken"]["error"]["kind"] == "invalid_plan"


@pytest.mark.spec("Overview lead")
def test_no_state_is_claimed_for_a_lead_nobody_can_tell(machine, shown):
    repo = machine.repository("app")
    since = ago(600)
    packet = {"unit": "t2", "checkout": str(repo), "plan": "/none"}
    waiting = {"t2": {**asking(since), "packet": packet}}
    for slug, lead in (("led", "lead"), ("unled", None)):
        machine.plan(repo, slug)
        machine.ledger(repo, slug, state="RUNNING", tasks=waiting, events=[started(os.getpid())])
        machine.amend(repo, slug, lead_terminal=lead)
    machine.program("hc", "exit 3")

    answer = shown()

    leads = {plan["slug"]: plan["lead"] for plan in listed(answer)}
    assert leads == {"led": {"address": "lead", "state": None}, "unled": None}
    # A question that may be missed is worse than one shown too often.
    assert sorted(need["plan"] for need in answer["needs_you"]) == ["led", "unled"]


@pytest.mark.spec("Plan running line")
def test_a_plan_whose_archive_waits_says_when_it_started_and_finished(machine, shown):
    repo = machine.repository("app")
    machine.plan(repo, "alpha")
    begun, done = ago(900), ago(300)
    waiting = {"packet": {"unit": "archive"}, "gate": "awaiting-merge", "pr": PULL}
    machine.ledger(repo, "alpha", state="ACCEPTED", tasks={"archive": waiting})
    moves = [{"state": "RUNNING", "at": begun}, {"state": "ACCEPTED", "at": done}]
    machine.amend(repo, "alpha", plan={"state": "ACCEPTED", "history": moves})
    machine.open(repo)

    [plan] = listed(shown())

    assert (plan["started_at"], plan["finished_at"]) == (begun, done)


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


@pytest.mark.spec("Machine overview")
@pytest.mark.parametrize(
    ("phase", "became", "listed_too"),
    [
        ("ready", "", False),
        ("set aside", "merged", False),
        ("set aside", "closed", True),
        ("set aside", "", True),
    ],
)
def test_a_plan_that_dispatcher_built_is_not_listed_as_one_to_approve(
    machine, shown, phase, became, listed_too
):
    repo = machine.repository("app")
    machine.plan(repo, "2026-12-26-keep-last-row")
    machine.plan(repo, "other")
    machine.plan(
        machine.worktree(repo, "elsewhere"), "2026-12-26-keep-last-row", modified=3_000_000
    )
    machine.open(repo)
    run = building.Build("building-0123456789ab", "acme/app", 7, "x", "claude", phase=phase)
    run.plan, run.became = "2026-12-26-keep-last-row", became
    run.save()
    (run.folder / "checkout").write_text(str(repo))

    slugs = {plan["slug"] for plan in listed(shown())}

    assert slugs == ({"other", run.plan} if listed_too else {"other"})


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

    assert bare(shown()["needs_you"]) == [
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
def test_a_lost_supervisor_never_looks_like_work_or_a_pending_decision():
    lost = {**job("gone", "approval"), "address": "t99", "request": "123abc", "held": 1}
    (shown,) = overview.with_children({"interactive_jobs": [lost]}, [])["interactive_jobs"]
    assert shown["phase"] == "blocked" and shown["held"] and not shown.get("request")


@pytest.mark.spec("Triage runs")
def test_only_a_run_that_is_over_names_the_terminal_it_had():
    jobs = [{**job(phase, phase), "address": "t9"} for phase in ("investigating", "failed")]
    found = overview.with_children({"interactive_jobs": jobs}, None)["interactive_jobs"]
    assert [(each["address"], each["ran_at"]) for each in found] == [(None, None), (None, "t9")]


@pytest.mark.spec("Triage runs")
def test_a_run_opened_under_an_earlier_name_is_still_found_by_it(monkeypatch):
    named = {"address": "t9", "child": "claude-app-7-0a1b2c"}
    rows = [{"address": "t9", "name": "claude-app-7-0a1b2c"}]
    jobs = [{**job(phase, phase), **named} for phase in ("investigating", "completed")]
    live, over = overview.with_children({"interactive_jobs": jobs}, rows)["interactive_jobs"]
    assert (live["address"], live["child"]) == ("t9", "claude-app-7-0a1b2c")
    monkeypatch.setattr(overview, "terminal_at", lambda _address: rows[0])
    assert overview.its_terminal(over) == rows[0]


@pytest.mark.spec("Triage runs")
def test_a_run_that_is_over_says_when_from_its_own_terminal_alone(machine, shown, monkeypatch):
    phases = {"over": "failed", "closing": "failed", "replaced": "completed", "running": "approval"}
    jobs = [{**job(each, phase), "address": each} for each, phase in phases.items()]
    names = {each["assignment_id"]: triage_terminal.child_name(each) for each in jobs}
    times = {"created_ms": 1_000_000, "finished_ms": 1_240_000}
    kept = {
        "over": {"name": names["over"], **times},
        "closing": {"name": names["closing"], **times, "finished_ms": None},
        "replaced": {"name": "someone-else", **times},
        "running": {"name": names["running"], **times},
    }
    for address, listed in kept.items():
        (machine.root / address).write_text(json.dumps(listed), encoding="utf-8")
    listing = f'cat "{machine.terminals}"'
    machine.program("hc", f'[ "$1" = get ] && exec cat "{machine.root}/$2"; {listing}')
    monkeypatch.setattr(controls, "request", lambda _action: {**IDLE, "interactive_jobs": jobs})

    def times(answer):
        return {
            each["assignment_id"]: (each["began_at"], each["ended_at"])
            for each in answer["dispatcher"]["interactive_jobs"]
        }

    before, unknown, known = shown(), (None, None), (1000, 1240)
    found = {"over": known, "closing": unknown, "replaced": unknown, "running": unknown}
    assert times(before) == found

    # Read alone, every few seconds, the runs keep their times: only one that just ended is asked for.
    asked, at = [], overview.terminal_at
    monkeypatch.setattr(overview, "terminal_at", lambda each: asked.append(each) or at(each))
    jobs[-1]["phase"] = "completed"
    now = overview.runs_now(before)
    assert times(now) == {**found, "running": known}
    overview.runs_now(now)
    assert asked == ["running"]


@pytest.mark.spec("Herdr triage visibility")
def test_a_job_keeps_its_address_only_while_hc_lists_its_own_child_there(
    machine, shown, monkeypatch
):
    def at(assignment, address, phase="investigating"):
        return {**job(assignment, phase), "address": address}

    jobs = [
        at("own", "t9"),
        at("replaced", "t8"),  # another child now holds the address
        at("gone", "t7"),
        at("ended", "t6", "completed"),  # its own child, after the job ended
        at("unlaunched", None),
    ]
    names = {each["assignment_id"]: triage_terminal.child_name(each) for each in jobs}
    # The names alone lead nowhere: an unlaunched job's is live, at an address it never had.
    listed = [
        ("t9", names["own"]),
        ("t8", "someone-else"),
        ("t6", names["ended"]),
        ("t5", names["unlaunched"]),
    ]
    rows = [
        {"address": address, "name": name, "cwd": str(machine.root), "state": "live"}
        for address, name in listed
    ]
    machine.terminals.write_text(json.dumps({"terminals": rows}), encoding="utf-8")
    holds = [
        {
            "reservation_id": "r-legacy",
            "assignment_id": "legacy",
            "repository": "acme/app",
            "address": None,
        }
    ]
    status = {**IDLE, "unresolved_operations": holds, "interactive_jobs": jobs}
    monkeypatch.setattr(controls, "request", lambda _action: status)

    answer = shown()

    found = {
        each["assignment_id"]: (each["address"], each.get("child"))
        for each in answer["dispatcher"]["interactive_jobs"]
    }
    nowhere = (None, None)
    assert found == {
        "own": ("t9", names["own"]),
        "replaced": nowhere,
        "gone": nowhere,
        "ended": nowhere,
        "unlaunched": nowhere,
    }
    # A legacy hold has no address, and is still the operator's to reconcile.
    assert bare(answer["needs_you"]) == [
        item("held_slot", None, project="acme/app", reservation="r-legacy")
    ]


@pytest.mark.spec("Interactive assignment settlement")
def test_only_the_slot_of_a_run_whose_terminal_is_gone_is_freed_and_only_on_proof(
    machine, monkeypatch
):
    jobs = [
        {**job("lives", "investigating", 1), "address": "t1", "held": True},
        {**job("dead", "investigating", 2), "address": "t2", "held": True},
        {**job("unproven", "blocked", 3), "address": "t3", "held": True},
        {**job("starts", "preparing", 4), "address": None, "held": True},
        {**job("ended", "completed", 5), "address": "t5", "held": False},
    ]
    names = [each["assignment_id"] for each in jobs]
    holds = [{"reservation_id": f"r-{name}", "assignment_id": name} for name in names]
    status = {**IDLE, "unresolved_operations": holds, "interactive_jobs": jobs}
    monkeypatch.setattr(controls, "request", lambda _action: status)
    row = {"address": "t1", "name": triage_terminal.child_name(jobs[0]), "state": "live"}
    machine.terminals.write_text(json.dumps({"terminals": [row]}), encoding="utf-8")
    asked = []

    def reconcile(reservation):
        asked.append(reservation)
        if reservation == "r-unproven":
            raise controls.ControlError("nothing shows that it ended")
        return {"released": True, "container": "triage-x"}

    monkeypatch.setattr(controls, "reconcile", reconcile)
    assert overview.free_dead() == ["triage-x"]
    assert asked == ["r-dead", "r-unproven"]
    status["unresolved_operations"] = holds[2:3]
    assert overview.free_dead() is None, "that one stays the operator's"
    status["unresolved_operations"] = holds
    monkeypatch.setattr(
        controls, "reconcile", lambda _hold: {"released": False, "container": "triage-x"}
    )
    assert overview.free_dead() is None, "it was free already"
    monkeypatch.setattr(controls, "reconcile", reconcile)

    order = []
    monkeypatch.setattr(overview, "dispatcher_status", lambda: order.append("status") or status)
    monkeypatch.setattr(overview, "live_terminals", lambda: order.append("terminals") or [row])
    overview.free_dead()
    assert order == ["status", "terminals"], "one that starts in between never seems gone"

    def unknown():
        raise ValueError("hc did not answer")

    asked.clear()
    monkeypatch.setattr(overview, "live_terminals", unknown)
    assert overview.free_dead() is None and not asked


@pytest.mark.spec("Herdr triage visibility")
@pytest.mark.spec("Quiet triage notifications")
@pytest.mark.spec("Interactive assignment settlement")
def test_of_the_triage_jobs_an_approval_a_blocker_and_a_failure_need_you(
    machine, shown, monkeypatch
):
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
    # None has a terminal. A job has an outcome only once its supervisor has settled, so a slot
    # still held then is one whose shutdown is unproven.
    holds = [
        {"reservation_id": f"r-{name}", "assignment_id": name, "repository": "acme/app"}
        for name in (*(each["assignment_id"] for each in jobs), "legacy")
    ]
    status = {**IDLE, "unresolved_operations": holds, "interactive_jobs": jobs}
    monkeypatch.setattr(controls, "request", lambda _action: status)
    machine.open()

    needs = bare(shown()["needs_you"])

    assert needs == [
        item("held_slot", None, project="acme/app", reservation="r-completes"),
        item("held_slot", None, project="acme/app", reservation="r-fails"),
        item("held_slot", None, project="acme/app", reservation="r-cancelled"),
        item("held_slot", None, project="acme/app", reservation="r-unheard"),
        item("held_slot", None, project="acme/app", reservation="r-legacy"),
        {**item("triage_approval", None, ticket="#4", project="acme/app"), "assignment_id": "asks"},
        {**item("triage_blocked", None, ticket="#5", project="acme/app"), "assignment_id": "stuck"},
        {**item("run_failed", None, ticket="#7", project="acme/app"), "assignment_id": "fails"},
    ]


@pytest.mark.spec("Issue update after triage")
def test_a_published_question_still_needs_an_answer_but_not_another_write():
    posted = {
        **job("new", "completed", 7),
        "update": {"state": "updated", "added": ["needs-decision"]},
        "result": True,
        "asks": True,
    }
    assert not overview.is_held(posted), "a legacy manual Apply already settled it"
    posted["update"] = {**posted["update"], "pending_decision": True}
    assert overview.is_held(posted)
    assert overview.is_held({**posted, "answered": True}), "answer kept but no newer result"
    assert not overview.is_held({**posted, "update": {"state": "updated", "added": []}})


@pytest.mark.spec("Issue update after triage")
def test_a_proposal_held_for_the_operator_is_a_need_until_it_is_settled(
    machine, shown, monkeypatch
):
    noted = {
        "new": {"state": "held", "reason": "it needs your decision"},
        "old": {"state": "held", "reason": "the issue changed"},  # a later run of the same issue
        "done": {"state": "updated", "reason": ""},
        "part": {"state": "failed", "reason": "offline"},
        "cut": {"state": "unknown", "reason": "offline"},
        "now": {"state": "held", "reason": "the run ended"},  # its run is still going
        "before": None,  # kept by a build that updated nothing
    }
    jobs = [job("new", "completed", 7), job("old", "completed", 7), job("done", "completed", 8)]
    jobs += [job("part", "failed", 9), job("cut", "cancelled", 11)]
    jobs += [job("now", "investigating", 12), job("before", "completed", 10)]
    status = {**IDLE, "interactive_jobs": [{**each, "result": 1} for each in jobs]}
    monkeypatch.setattr(controls, "request", lambda _action: status)
    monkeypatch.setattr(interactive_result, "update_of", noted.get)
    machine.open()

    answer = shown()

    asked = [("triage_held", name) for name in ("new", "part", "cut")]
    assert [(each["kind"], each["assignment_id"]) for each in answer["needs_you"]] == asked
    # Reading the runs alone neither lists one twice nor keeps one that was settled.
    again = overview.runs_now(answer)["needs_you"]
    assert [(each["kind"], each["assignment_id"]) for each in again] == asked
    noted["new"] = {"state": "left", "reason": ""}
    assert [each["assignment_id"] for each in overview.runs_now(answer)["needs_you"]] == [
        "part",
        "cut",
    ]
    noted["new"] = {"state": "held", "reason": "it needs your decision"}
    assert [each["update"] for each in answer["dispatcher"]["interactive_jobs"]] == list(
        noted.values()
    )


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
def test_the_runs_are_read_anew_without_reading_any_project(machine, shown, monkeypatch):
    repo = machine.repository("app")
    machine.plan(repo, "alpha")
    machine.open(repo)
    held = {"reservation_id": "r", "assignment_id": "x", "repository": "acme/app", "address": None}
    asks = {**IDLE, "interactive_jobs": [job("a", "approval")], "unresolved_operations": [held]}
    ended = {**IDLE, "interactive_jobs": [job("a", "completed"), job("b", "blocked", 8)]}
    monkeypatch.setattr(controls, "request", lambda _action: asks)
    before = shown()
    # What a plan needs is not the runs', and stays as it was read.
    before["needs_you"].insert(0, item("needs_you", "alpha", ticket="t1"))
    monkeypatch.setattr(controls, "request", lambda _action: ended)
    monkeypatch.setattr(overview, "checkouts_of", lambda folder: pytest.fail("read a project"))

    now = overview.runs_now(before)

    assert [each["phase"] for each in now["dispatcher"]["interactive_jobs"]] == [
        "completed",
        "blocked",
    ]
    assert [each["kind"] for each in now["needs_you"]] == ["needs_you", "triage_blocked"]
    assert now["projects"] == before["projects"] and now["errors"] == before["errors"]


@pytest.mark.spec("Machine overview")
def test_the_runs_read_alone_say_whether_the_terminals_could_be_listed(monkeypatch, tmp_path):
    """Without a listing no run is called lost and no slot abandoned, as in the whole overview."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))  # not the plans of whoever runs this
    run = {**job("a", "investigating"), "address": "t9", "held": True, "child": "x"}
    held = {"reservation_id": "r", "assignment_id": "x", "repository": "acme/app", "address": None}
    status = {**IDLE, "interactive_jobs": [run], "unresolved_operations": [held]}
    monkeypatch.setattr(controls, "request", lambda _action: status)
    other = {"checkout": "/work/app", "reason": "unreadable"}
    last = {"dispatcher": status, "needs_you": [], "projects": [], "errors": [other]}

    def refuse():
        raise ValueError("the terminals cannot be listed")

    for listing in (refuse, lambda: [{"state": "live"}]):  # refused, or a row that names no address
        monkeypatch.setattr(overview, "live_terminals", listing)
        blind = overview.runs_now(last)
        assert [each["phase"] for each in blind["dispatcher"]["interactive_jobs"]] == [
            "investigating"
        ]
        assert blind["needs_you"] == []
        assert blind["errors"][0] == other and len(blind["errors"]) == 2

    monkeypatch.setattr(overview, "live_terminals", lambda: [])
    seen = overview.runs_now(blind)
    assert seen["errors"] == [other]
    assert [each["kind"] for each in seen["needs_you"]] == ["held_slot", "triage_blocked"]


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
