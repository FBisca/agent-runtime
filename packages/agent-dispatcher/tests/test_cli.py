"""The installed preview command, with synthetic read-only GitHub and git boundaries."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from agent_runtime_harness import cli_with_process_table

pytestmark = pytest.mark.integration


@pytest.fixture
def workspace(tmp_path):
    repo = tmp_path / "checkout\r"
    repo.mkdir()
    (tmp_path / "checkout").mkdir()
    (repo / "tracked.txt").write_text("unchanged\n", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    binaries = tmp_path / "bin"
    binaries.mkdir()
    requests = tmp_path / "requests.jsonl"
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text("[]", encoding="utf-8")
    fake = f"""#!{sys.executable}
import json
import os
import sys
from pathlib import Path

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ["REQUESTS"], "a", encoding="utf-8") as log:
    log.write(json.dumps([tool, *args]) + "\\n")
if tool == "git" and args == ["rev-parse", "--show-toplevel"]:
    print(os.environ["CHECKOUT"])
elif tool == "git" and args == ["remote", "get-url", "origin"]:
    print(
        "git@github.com:acme/app.git"
        if Path.cwd() == Path(os.environ["CHECKOUT"])
        else "git@github.com:acme/sibling.git"
    )
elif tool == "gh" and args == [
    "api", "--method", "GET", "--hostname", "github.com", "--paginate", "--slurp",
    "repos/acme/app/issues?state=open&per_page=100",
]:
    print(json.dumps([json.loads(Path(os.environ["SNAPSHOT"]).read_text())]))
elif tool == "gh" and args == [
    "api", "--method", "GET", "--hostname", "github.com", "--paginate", "--slurp",
    "repos/acme/sibling/issues?state=open&per_page=100",
]:
    print(json.dumps([[{{"number": 99}}]]))
else:
    sys.exit("unexpected external request")
"""
    for name in ("git", "gh", "agent-runtime", "agent-orchestrator", "claude", "pi", "codex"):
        executable = binaries / name
        executable.write_text(fake, encoding="utf-8")
        executable.chmod(0o755)
    env = {
        **os.environ,
        "PATH": str(binaries),
        "HOME": str(home),
        "XDG_STATE_HOME": str(home / "state"),
        "XDG_CONFIG_HOME": str(home / "config"),
        "CHECKOUT": str(repo),
        "REQUESTS": str(requests),
        "SNAPSHOT": str(snapshot),
    }
    executable = Path(sys.executable).parent / "agent-dispatcher"

    def invoke(issues, *options, command="run-once"):
        snapshot.write_text(json.dumps(issues), encoding="utf-8")
        argv = (
            [str(executable), command, *options]
            if command == "run-once"
            else cli_with_process_table(executable, command, *options)
        )
        result = subprocess.run(
            argv,
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return result

    return repo, home, requests, invoke


@pytest.mark.spec("Read-only issue preview")
def test_installed_preview_of_an_empty_repository_has_no_candidate(workspace):
    _, _, _, invoke = workspace
    result = invoke([], "--dry-run", "--json")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert json.loads(result.stdout) == {"rows": [], "first_candidate": None}


@pytest.mark.spec("Read-only issue preview")
@pytest.mark.spec("Preview separation")
def test_installed_command_refuses_execution_before_external_reads(workspace):
    _, _, requests, invoke = workspace
    resumed = invoke([], "--json", command="resume")
    assert resumed.returncode == 0, resumed.stderr
    assert json.loads(resumed.stdout)["operator_intent"] == "running"
    requests.unlink(missing_ok=True)
    result = invoke([], "--json")
    assert result.returncode == 2
    assert result.stdout == ""
    assert "agent-dispatcher run-once --dry-run --json" in result.stderr
    assert not requests.exists(), "unsafe invocation made an external request"


def tree(root):
    return {
        str(path.relative_to(root)): path.read_bytes() if path.is_file() else None
        for path in root.rglob("*")
    }


@pytest.mark.spec("Read-only issue preview")
@pytest.mark.spec("Reproducible queue order")
@pytest.mark.spec("Backlog is spare work")
@pytest.mark.spec("Preview separation")
@pytest.mark.parametrize("pool_state", ["untouched", "paused"])
def test_a_candidate_preview_only_reads_repositories_and_github(workspace, pool_state):
    repo, home, requests, invoke = workspace
    if pool_state == "paused":
        paused = invoke([], "--json", command="pause")
        assert paused.returncode == 0, paused.stderr
        assert json.loads(paused.stdout)["operator_intent"] == "paused"
        requests.unlink(missing_ok=True)
    before = tree(repo), tree(home)
    result = invoke(
        [
            {"number": 7, "created_at": "2026-01-02T00:00:00Z"},
            {
                "number": 8,
                "created_at": "2026-01-03T00:00:00Z",
                "labels": [{"name": "status:verify"}],
            },
            {
                "number": 6,
                "created_at": "2026-01-01T00:00:00Z",
                "labels": [{"name": "status:backlog"}, {"name": "bug"}],
            },
        ],
        "--dry-run",
        "--json",
    )
    assert result.returncode == 0, result.stderr
    candidate = {
        "repository": "acme/app",
        "number": 8,
        "step": "release-verification",
        "reason": "verify",
    }
    assert json.loads(result.stdout) == {
        "rows": [
            {
                "repository": "acme/app",
                "number": 6,
                "step": "backlog-reassessment",
                "reason": "backlog",
            },
            {"repository": "acme/app", "number": 7, "step": "triage", "reason": "no-status"},
            candidate,
        ],
        "first_candidate": candidate,
    }
    assert (tree(repo), tree(home)) == before
    assert [json.loads(line) for line in requests.read_text().splitlines()] == [
        ["git", "rev-parse", "--show-toplevel"],
        ["git", "remote", "get-url", "origin"],
        [
            "gh",
            "api",
            "--method",
            "GET",
            "--hostname",
            "github.com",
            "--paginate",
            "--slurp",
            "repos/acme/app/issues?state=open&per_page=100",
        ],
    ]
