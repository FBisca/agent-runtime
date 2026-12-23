"""The issue queue command: this machine's workspace next issue and its count per step, read only on request."""

import json
import subprocess
from types import SimpleNamespace

import pytest
from agent_dispatcher import cli

pytestmark = pytest.mark.unit

REMOTES = {
    "plans": "https://github.com/acme/plans.git",
    "app": "https://github.com/acme/app.git",
    "lib": "git@github.com:acme/lib.git",
}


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
    """Git, gh and hc answers by directory name; a directory whose name is no repository is not a checkout."""
    issues = {}
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        cwd = kwargs["cwd"]
        if command == ["git", "rev-parse", "--show-toplevel"]:
            if cwd.name not in REMOTES:
                return SimpleNamespace(returncode=128, stdout=b"", stderr=b"not a git repository")
            output = str(cwd.resolve())
        elif command == ["hc", "ls", "--all", "--json"]:
            output = json.dumps({"terminals": machine.terminals})
        elif command == ["git", "remote", "get-url", "origin"]:
            output = REMOTES[cwd.name]
        elif command[0:4] == ["gh", "api", "--method", "GET"]:
            output = json.dumps([issues[cwd.name]])
        else:
            pytest.fail(f"unexpected external request: {command}")
        return SimpleNamespace(returncode=0, stdout=output.encode("utf-8"), stderr=b"")

    monkeypatch.setattr(subprocess, "run", run)
    return issues, calls


def workspace(tmp_path, config):
    """A plans checkout at tmp_path/plans with the given config, beside the code checkouts."""
    for name in REMOTES:
        (tmp_path / name).mkdir()
    root = tmp_path / "plans"
    if config is not None:
        (root / ".orchestrate").mkdir()
        (root / ".orchestrate" / "config.yaml").write_text(config, encoding="utf-8")
    return root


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


@pytest.mark.spec("Issue queue on request")
@pytest.mark.parametrize("source", ["the checkout it runs in", "an open terminal", "a run ledger"])
def test_a_workspace_known_to_the_machine_prints_its_next_issue_and_counts(
    github, machine, tmp_path, monkeypatch, capsys, source
):
    issues, calls = github
    issues["plans"] = []
    issues["app"] = [issue(1), issue(2, "status:verify", title="never printed")]
    issues["lib"] = [
        issue(3, "status:ready-to-plan"),
        issue(4, "status:building"),
    ]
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

    assert result == {
        "queue": {
            "workspace": str(root.resolve()),
            "next": {
                "repository": "acme/app",
                "number": 2,
                "step": "release-verification",
                "reason": "verify",
            },
            "by_step": {
                "triage": 1,
                "release-verification": 1,
                "planning": 1,
                "waiting": 1,
            },
        },
        "way_out": None,
    }
    assert "never printed" not in json.dumps(result)
    assert any(command[0:3] == ["gh", "api", "--method"] for command in calls)


@pytest.mark.spec("Issue queue on request")
@pytest.mark.parametrize(
    "config",
    [None, "plans:\n  dir: docs/plans\n"],
    ids=["no config", "config without repos"],
)
def test_no_workspace_listing_its_repositories_prints_a_null_queue_with_its_way_out(
    github, tmp_path, monkeypatch, capsys, config
):
    issues, calls = github
    issues["plans"] = [issue(1)]
    root = workspace(tmp_path, config)

    result = queue(monkeypatch, root, capsys)

    assert result["queue"] is None
    # The way out names the config that may hold the map: a plans repository's, which holds only repos.
    assert "holds only `repos`" in result["way_out"]
    assert not any(command[0:3] == ["gh", "api", "--method"] for command in calls)


@pytest.mark.spec("Issue queue on request")
def test_a_known_checkout_with_an_unreadable_config_prints_a_null_queue_naming_it(
    github, machine, tmp_path, monkeypatch, capsys
):
    issues, calls = github
    issues["plans"] = [issue(1)]
    root = workspace(
        tmp_path,
        f"repos:\n  app: {tmp_path / 'app'}\nplans:\n  dir: docs/plans\n",
    )
    ledger(machine, root)

    result = queue(monkeypatch, elsewhere(tmp_path), capsys)

    assert result["queue"] is None
    assert ".orchestrate/config.yaml" in result["way_out"]
    assert not any(command[0:3] == ["gh", "api", "--method"] for command in calls)
