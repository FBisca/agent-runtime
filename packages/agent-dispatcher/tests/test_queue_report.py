"""The issue queue command: this machine's workspace next issue and its count per step, read only on request."""

import json
import subprocess
from types import SimpleNamespace

import pytest
from agent_dispatcher import cli, interactive_result, planning

pytestmark = pytest.mark.unit

REMOTES = {
    "plans": "https://github.com/acme/plans.git",
    "app": "https://github.com/acme/app.git",
    "lib": "git@github.com:acme/lib.git",
}
GIT_ROOT = ["git", "rev-parse", "--show-toplevel"]


def issue(number, *labels, title="private issue title", created_at="2026-01-01T00:00:00Z"):
    return {
        "number": number,
        "title": title,
        "created_at": created_at,
        "labels": [{"name": label} for label in labels],
    }


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """What the machine knows: a fresh HOME with no ledgers, and the open terminals a test adds."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return SimpleNamespace(home=home, terminals=[])


@pytest.fixture
def github(monkeypatch, machine):
    """Git, gh and hc answers. A worktree maps to its repository's main checkout, as git reports it."""
    issues = {}
    calls = []
    worktrees = {}  # a linked worktree's resolved path -> its main checkout's resolved path

    def owner(cwd):
        return worktrees.get(cwd, cwd)

    def run(command, **kwargs):
        calls.append((command, kwargs["cwd"]))
        cwd = kwargs["cwd"].resolve()
        if command == GIT_ROOT:
            if cwd.name not in REMOTES and cwd not in worktrees:
                return SimpleNamespace(returncode=128, stdout=b"", stderr=b"not a git repository")
            output = str(cwd)
        elif command == ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"]:
            main = owner(cwd)
            if main.name not in REMOTES:
                return SimpleNamespace(returncode=128, stdout=b"", stderr=b"not a git repository")
            output = str(main / ".git")
        elif command == ["git", "remote", "get-url", "origin"]:
            output = REMOTES[owner(cwd).name]
        elif command == ["hc", "ls", "--all", "--json"]:
            output = json.dumps({"terminals": machine.terminals})
        elif command[0:4] == ["gh", "api", "--method", "GET"]:
            output = json.dumps([issues[owner(cwd).name]])
        else:
            pytest.fail(f"unexpected external request: {command}")
        return SimpleNamespace(returncode=0, stdout=output.encode("utf-8"), stderr=b"")

    monkeypatch.setattr(subprocess, "run", run)
    return issues, calls, worktrees


def workspace(tmp_path, config):
    """A plans checkout at tmp_path/plans with the given config, beside the code checkouts."""
    for name in REMOTES:
        if name != "plans":
            (tmp_path / name).mkdir()
    root = tmp_path / "plans"
    root.mkdir()
    if config is not None:
        (root / ".orchestrate").mkdir()
        (root / ".orchestrate" / "config.yaml").write_text(config, encoding="utf-8")
    return root


def worktree_of(tmp_path, root, worktrees, name="feature"):
    """A linked worktree of the plans checkout, beside it as git places it."""
    folder = tmp_path / "plans.worktrees" / name
    folder.mkdir(parents=True)
    # A worktree holds the committed config too: the same file, read from the worktree's own root.
    (folder / ".orchestrate").mkdir()
    (folder / ".orchestrate" / "config.yaml").write_text(
        (root / ".orchestrate" / "config.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    worktrees[folder.resolve()] = root.resolve()
    return folder


def elsewhere(tmp_path):
    """A directory outside every checkout, where the command is run from."""
    folder = tmp_path / "elsewhere"
    folder.mkdir()
    return folder


def ledger(machine, *checkouts):
    """A run ledger in the orchestrator's state folder that names each checkout as a task's checkout."""
    folder = machine.home / ".local" / "state" / "orchestrate" / "agent-runtime-0123456789ab"
    folder.mkdir(parents=True)
    tasks = {
        f"t{number}": {"packet": {"checkout": str(path)}}
        for number, path in enumerate(checkouts, 1)
    }
    (folder / "dispatcher-panel.json").write_text(
        json.dumps({"version": 1, "kind": "agent-orchestrator/ledger", "tasks": tasks}),
        encoding="utf-8",
    )


def queue(monkeypatch, cwd, capsys):
    monkeypatch.chdir(cwd)
    assert cli.main(["queue", "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def rev_parse_calls(calls, cwd):
    return [
        call
        for call in calls
        if call[0][:2] == ["git", "rev-parse"] and call[1].resolve() == cwd.resolve()
    ]


@pytest.mark.spec("One issue triage selection")
def test_the_queue_passes_over_an_issue_already_investigated(
    machine, github, monkeypatch, tmp_path, capsys
):
    issues, _, _ = github
    root = workspace(tmp_path, "repos: {app: ../app}\n")
    old = "2026-01-01T00:00:00Z"
    issues.update(plans=[], app=[{**issue(number), "updated_at": old} for number in (7, 8, 10)])
    monkeypatch.setattr(interactive_result, "investigated", lambda: {("acme/app", 7): old})

    found = queue(monkeypatch, root, capsys)["queue"]

    assert found["triage"] == {"repository": "acme/app", "number": 8}
    assert found["by_step"] == {"triage": 2, "waiting": 1}
    assert found["paused"] == []
    # The command that picks one by itself agrees.
    assert cli.selection(root) == ("acme/app", 8)
    assert cli.main(["run-once", "--dry-run", "--step", "triage", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["first_candidate"]["number"] == 8
    # The operator may name the one it passed over, and no other.
    named = [cli.selection(root, f"acme/app#{number}") for number in (7, 8, 9, 10)]
    assert named == [("acme/app", 7), ("acme/app", 8), None, None]
    # Also once somebody commented on it, while an older issue is still the next one.
    issues["app"][2]["updated_at"] = "2026-01-02T00:00:00Z"
    monkeypatch.setattr(interactive_result, "investigated", lambda: {("acme/app", 10): old})
    assert cli.selection(root) == ("acme/app", 7)
    assert cli.selection(root, "acme/app#10") == ("acme/app", 10)
    issues["app"][1]["labels"] = [{"name": "needs-decision"}]
    paused = queue(monkeypatch, root, capsys)["queue"]["paused"]
    assert paused == [{"repository": "acme/app", "number": 8}], "it waits for the operator"
    issues["app"][2]["labels"] = [{"name": "status:verify"}]
    assert cli.selection(root, "acme/app#10") is None


@pytest.mark.spec("Triaged issues in line for a plan")
def test_the_triaged_issues_wait_in_line_for_a_plan(machine, github, monkeypatch, tmp_path, capsys):
    issues, _, _ = github
    root = workspace(tmp_path, "repos: {app: ../app, lib: ../lib}\n")

    def ready(number, effort="", status="status:ready-to-plan"):
        fields = [{"issue_field_name": "Effort", "single_select_option": {"name": effort}}]
        return {**issue(number, status), "issue_field_values": fields if effort else []}

    issues.update(
        plans=[],
        lib=[ready(9)],
        app=[
            ready(1),
            ready(2, "High"),
            ready(3, "Low"),
            ready(4, "Low", "status:ready-to-build"),
            ready(5, "Low", "status:ready-to-build"),
            ready(6, "Low", "status:verify"),
        ],
    )
    monkeypatch.setattr(interactive_result, "investigated", dict)
    offered = {"acme/app": ["claude-code"], "acme/lib": []}
    monkeypatch.setattr(planning, "offered", offered.__getitem__)
    whole = planning.Run("planning-0123456789ab", "acme/app", 5, "Five", "claude", phase="ready")
    monkeypatch.setattr(planning, "runs", lambda: [whole])
    found = queue(monkeypatch, root, capsys)["queue"]["to_plan"]
    # The least effort first, then the oldest. 5 has a plan, and lib has no place to write one.
    assert [each["number"] for each in found] == [3, 4, 2, 1]
    assert found[0] == {**found[0], "repository": "acme/app", "effort": "Low"}


def expected_queue(root):
    return {
        "queue": {
            "workspace": str(root.resolve()),
            "next": {
                "repository": "acme/app",
                "number": 2,
                "step": "release-verification",
                "reason": "verify",
            },
            "triage": {"repository": "acme/app", "number": 1},
            "by_step": {
                "triage": 1,
                "release-verification": 1,
                "planning": 1,
                "waiting": 1,
            },
            "paused": [],
            "to_plan": [],
        },
        "way_out": None,
    }


def fill_issues(issues):
    issues["plans"] = []
    issues["app"] = [issue(1), issue(2, "status:verify", title="never printed")]
    issues["lib"] = [
        issue(3, "status:ready-to-plan"),
        issue(4, "status:building"),
    ]


@pytest.mark.spec("Issue queue on request")
@pytest.mark.parametrize("source", ["the checkout it runs in", "an open terminal", "a run ledger"])
def test_a_workspace_known_to_the_machine_prints_its_next_issue_and_counts(
    github, machine, tmp_path, monkeypatch, capsys, source
):
    issues, calls, _ = github
    fill_issues(issues)
    root = workspace(
        tmp_path,
        f"repos:\n  app: {tmp_path / 'app'}\n  lib: {tmp_path / 'lib'}\n",
    )
    run_from = root
    if source == "an open terminal":
        machine.terminals.append({"cwd": str(root)})
        run_from = elsewhere(tmp_path)
    elif source == "a run ledger":
        ledger(machine, root)
        run_from = elsewhere(tmp_path)

    result = queue(monkeypatch, run_from, capsys)

    assert result == expected_queue(root)
    assert "never printed" not in json.dumps(result)
    assert any(command[0:3] == ["gh", "api", "--method"] for command, _ in calls)


@pytest.mark.spec("Issue queue on request")
@pytest.mark.parametrize("source", ["the worktree it runs in", "a run ledger naming the worktree"])
def test_a_workspace_known_only_through_a_worktree_reads_its_relative_repositories(
    github, machine, tmp_path, monkeypatch, capsys, source
):
    issues, _, worktrees = github
    fill_issues(issues)
    # The map's relative entries resolve against the main checkout; from the worktree they would not.
    root = workspace(tmp_path, "repos:\n  app: ../app\n  lib: ../lib\n")
    worktree = worktree_of(tmp_path, root, worktrees)
    run_from = worktree
    if source == "a run ledger naming the worktree":
        ledger(machine, worktree)
        run_from = elsewhere(tmp_path)

    result = queue(monkeypatch, run_from, capsys)

    assert result == expected_queue(root)


@pytest.mark.spec("Issue queue on request")
@pytest.mark.parametrize(
    "config",
    [None, "plans:\n  dir: docs/plans\n"],
    ids=["no config", "config without repos"],
)
def test_no_workspace_listing_its_repositories_prints_a_null_queue_with_its_way_out(
    github, tmp_path, monkeypatch, capsys, config
):
    issues, calls, _ = github
    issues["plans"] = [issue(1)]
    root = workspace(tmp_path, config)

    result = queue(monkeypatch, root, capsys)

    assert result["queue"] is None
    # The way out names the config that may hold the map: a plans repository's, which holds only repos.
    assert "holds only `repos`" in result["way_out"]
    assert not any(command[0:3] == ["gh", "api", "--method"] for command, _ in calls)


@pytest.mark.spec("Issue queue on request")
def test_a_known_checkout_with_an_unreadable_config_is_named_and_the_way_out_stays(
    github, machine, tmp_path, monkeypatch, capsys
):
    issues, calls, _ = github
    issues["plans"] = [issue(1)]
    root = workspace(
        tmp_path,
        f"repos:\n  app: {tmp_path / 'app'}\nplans:\n  dir: docs/plans\n",
    )
    ledger(machine, root)

    result = queue(monkeypatch, elsewhere(tmp_path), capsys)

    assert result["queue"] is None
    assert str(root.resolve()) in result["way_out"]
    assert "holds only `repos`" in result["way_out"]
    assert not any(command[0:3] == ["gh", "api", "--method"] for command, _ in calls)


@pytest.mark.spec("Issue queue on request")
def test_a_checkout_known_many_times_is_asked_of_git_at_most_twice(
    github, machine, tmp_path, monkeypatch, capsys
):
    issues, calls, _ = github
    fill_issues(issues)
    root = workspace(tmp_path, f"repos:\n  app: {tmp_path / 'app'}\n  lib: {tmp_path / 'lib'}\n")
    ledger(machine, *([root] * 20))

    result = queue(monkeypatch, elsewhere(tmp_path), capsys)

    assert result == expected_queue(root)
    # Once to find the repository it belongs to, and once to read that workspace's checkouts.
    assert len(rev_parse_calls(calls, root)) <= 2


@pytest.mark.spec("Issue queue on request")
def test_the_search_stops_at_the_checkout_it_runs_in(
    github, machine, tmp_path, monkeypatch, capsys
):
    issues, calls, _ = github
    fill_issues(issues)
    root = workspace(tmp_path, f"repos:\n  app: {tmp_path / 'app'}\n  lib: {tmp_path / 'lib'}\n")
    outside = elsewhere(tmp_path)
    machine.terminals.append({"cwd": str(outside)})
    ledger(machine, outside)

    result = queue(monkeypatch, root, capsys)

    assert result == expected_queue(root)
    assert not any(command[0] == "hc" for command, _ in calls)


@pytest.mark.spec("Issue queue on request")
def test_a_refusal_names_each_unreadable_checkout_and_keeps_the_way_out(
    github, machine, tmp_path, monkeypatch, capsys
):
    issues, _, _ = github
    issues["plans"] = [issue(1)]
    broken = workspace(
        tmp_path,
        f"repos:\n  app: {tmp_path / 'app'}\nplans:\n  dir: docs/plans\n",
    )
    other = tmp_path / "lib"
    other.mkdir(exist_ok=True)
    (other / ".orchestrate").mkdir()
    (other / ".orchestrate" / "config.yaml").write_text("rulebook: docs/rulebook.md\nrepos: {}\n")
    ledger(machine, broken, other)

    result = queue(monkeypatch, elsewhere(tmp_path), capsys)

    assert result["queue"] is None
    assert str(broken.resolve()) in result["way_out"]
    assert str(other.resolve()) in result["way_out"]
    assert "holds only `repos`" in result["way_out"]
