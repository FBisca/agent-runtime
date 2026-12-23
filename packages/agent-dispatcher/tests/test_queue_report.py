"""The issue queue command: one workspace's next issue and its count per step, read only on request."""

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
def github(monkeypatch, tmp_path):
    """Git and gh answers for each checkout directory, by the directory's name; gh calls are recorded."""
    issues = {}
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        cwd = kwargs["cwd"]
        if command == ["git", "rev-parse", "--show-toplevel"]:
            output = str(cwd)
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
    """A plans checkout at tmp_path/plans with the given config, beside two code checkouts."""
    for name in REMOTES:
        (tmp_path / name).mkdir()
    root = tmp_path / "plans"
    if config is not None:
        (root / ".orchestrate").mkdir()
        (root / ".orchestrate" / "config.yaml").write_text(config, encoding="utf-8")
    return root


def queue(monkeypatch, root, capsys):
    monkeypatch.chdir(root)
    assert cli.main(["queue", "--json"]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.spec("Issue queue on request")
def test_a_workspace_that_lists_its_repositories_prints_its_next_issue_and_counts(
    github, tmp_path, monkeypatch, capsys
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

    result = queue(monkeypatch, root, capsys)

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
    assert isinstance(result["way_out"], str) and "repos" in result["way_out"]
    assert not any(command[0:3] == ["gh", "api", "--method"] for command in calls)
