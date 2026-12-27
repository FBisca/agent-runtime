"""The installed preview command, with synthetic read-only GitHub and git boundaries."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_dispatcher import discovery
from agent_runtime_harness import cli_with_process_table
from stand_in import ran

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


@pytest.mark.spec("Triage route selection")
def test_the_installed_route_preview_without_quota_evidence_starts_nothing(workspace):
    repo, home, requests, invoke = workspace
    before = tree(repo), tree(home)
    result = invoke([], "--json", command="triage-route")
    assert result.returncode == 2, result.stdout
    assert result.stdout == ""
    assert "no eligible regular triage route" in result.stderr
    assert "claude-code: no-sampling-mapping" in result.stderr
    assert "pi-openai: no-sampling-mapping" in result.stderr
    assert not requests.exists(), "no client, git or GitHub command may run"
    assert (tree(repo), tree(home)) == before


@pytest.mark.spec("Inactive live triage boundary")
@pytest.mark.parametrize(
    "options,refusal",
    [
        ((), "starts only with --investigate"),
        (
            ("--route", "pi-openai/openai-codex/gpt-6.1-sol@high"),
            "starts only with --investigate",
        ),
        (("--difficulty", "simple"), "starts only with --investigate"),
        (("--investigate",), "no eligible regular triage route"),
        (("--schedule", "daily"), "unrecognized arguments: --schedule"),
        (("--publish",), "unrecognized arguments: --publish"),
        (("--comment",), "unrecognized arguments: --comment"),
        (("--yes",), "unrecognized arguments: --yes"),
    ],
    ids=["bare", "route", "difficulty", "unmapped", "schedule", "publish", "comment", "yes-flag"],
)
def test_the_installed_interactive_command_launches_and_schedules_nothing_private(
    workspace, options, refusal
):
    repo, home, requests, invoke = workspace
    # What a caller can set or substitute: variables, and every tool the command could reach.
    (home / "config").mkdir()
    before = tree(repo), tree(home)
    result = invoke([], *options, command="triage-interactive")

    assert result.returncode == 2, result.stdout
    assert result.stdout == ""
    assert refusal in result.stderr, result.stderr
    assert not requests.exists(), "no client, git, GitHub or scheduler command may run"
    assert (tree(repo), tree(home)) == before, "no claim, permission, result or job is written"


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


# Assembled, so that no scanner takes this file for one that holds a credential.
TOKEN = "ghp_" + "a1" * 18
ISSUE = "repos/acme/app/issues/7"
HEAD = "repos/acme/app/commits/HEAD?per_page=1"
SEARCH = "repos/acme/app/issues?state=all&sort=created&direction=desc&per_page=100"
LISTED = (
    "issue list --repo github.com/acme/app --state all --limit 1000 "
    "--json number,title,state,body,url"
)


@pytest.fixture
def investigation(tmp_path, monkeypatch):
    """A real checkout and git; only GitHub is a fake, which can change its answer between reads.

    A read of this process is answered here; the installed command starts the fake as a program."""
    git = shutil.which("git")
    assert git, "this test needs git on PATH"
    repo, home, binaries = tmp_path / "app", tmp_path / "home", tmp_path / "bin"
    for directory in (repo / "src", home, binaries):
        directory.mkdir(parents=True)
    env = {
        **os.environ,
        "PATH": str(binaries),
        "HOME": str(home),
        "XDG_STATE_HOME": str(home / "state"),
        "XDG_CONFIG_HOME": str(home / "config"),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "ANSWERS": str(tmp_path / "answers.json"),
        "REQUESTS": str(tmp_path / "requests.jsonl"),
    }
    (binaries / "git").symlink_to(git)
    gh = binaries / "gh"
    gh.write_text(
        f"""#!{sys.executable}
import json, os, sys
from pathlib import Path

endpoint = sys.argv[-1]
# Anything but a read is logged whole, so that a write could not pass for one.
read = ["api", "--method", "GET", "--hostname", "github.com"]
if sys.argv[1:-1] not in (read, [*read, "--paginate", "--slurp"]):
    endpoint = " ".join(sys.argv[1:])
log = Path(os.environ["REQUESTS"])
seen = log.read_text().splitlines() if log.exists() else []
log.write_text("\\n".join([*seen, endpoint]) + "\\n")
answers = json.loads(Path(os.environ["ANSWERS"]).read_text())
if endpoint not in answers and endpoint.endswith("&page=2"):
    print("[]")
    raise SystemExit
given = answers[endpoint]
answer = given[min(seen.count(endpoint), len(given) - 1)]
if answer is None:
    sys.exit("PRIVATE-DIAGNOSTIC {TOKEN}")
print(json.dumps(answer))
""",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    script = compile(gh.read_text(encoding="utf-8"), "gh", "exec")

    def started(command, **options):
        if command[0] == "gh" and shutil.which("gh") == str(gh):
            return ran(script, command)
        return subprocess.run(command, **options)

    own = SimpleNamespace(run=started, TimeoutExpired=subprocess.TimeoutExpired)
    monkeypatch.setattr(discovery, "subprocess", own)

    def run(*args):
        command = [git, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
        result = subprocess.run(
            command, cwd=repo, env=env, check=True, capture_output=True, text=True, timeout=10
        )
        return result.stdout.strip()

    (repo / "src/export.py").write_text(
        "# PRIVATE-SOURCE\ndef drop_last_row(rows):\n    return rows[:-1]\n", encoding="utf-8"
    )
    (repo / "src/fixture.py").write_text(
        f"drop_last_row = 'PRIVATE-SOURCE {TOKEN}'\n", encoding="utf-8"
    )
    run("init", "-q", "-b", "main")
    run("remote", "add", "origin", "https://github.com/acme/app.git")
    run("add", "-A")
    run("commit", "-qm", "published")
    revision = run("rev-parse", "HEAD")

    selected = {
        "number": 7,
        "title": "Export drops the last row",
        "body": f"PRIVATE-BODY calls `drop_last_row` with {TOKEN}",
        "state": "open",
        "repository_url": "https://api.github.com/repos/acme/app",
    }
    answers = {
        "repos/acme/app/issues?state=open&per_page=100": [
            [
                [
                    {"number": 9, "created_at": "2026-01-02T00:00:00Z"},
                    {"number": 7, "created_at": "2026-01-01T00:00:00Z"},
                ]
            ]
        ],
        ISSUE: [selected],
        f"{ISSUE}/comments?per_page=100&page=1": [[{"body": "PRIVATE-COMMENT"}]],
        f"{SEARCH}&page=1": [
            [
                {
                    "number": 3,
                    "title": "export drops the LAST row!",
                    "state": "closed",
                    "repository_url": "https://api.github.com/repos/acme/app",
                }
            ]
        ],
        f"{SEARCH}&page=2": [None],
        LISTED: [
            [
                {
                    "number": 3,
                    "title": "export drops the LAST row!",
                    "body": "Seen before.",
                    "state": "CLOSED",
                    "url": "https://github.com/acme/app/issues/3",
                }
            ]
        ],
        HEAD: [
            {
                "sha": revision,
                "url": f"https://api.github.com/repos/acme/app/commits/{revision}",
            }
        ],
    }

    def publish():
        Path(env["ANSWERS"]).write_text(json.dumps(answers), encoding="utf-8")

    def invoke(*options):
        publish()
        executable = Path(sys.executable).parent / "agent-dispatcher"
        return subprocess.run(
            [str(executable), "triage-one", "--evidence-only", *options],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def requests():
        return Path(env["REQUESTS"]).read_text().splitlines()

    return SimpleNamespace(
        repo=repo,
        home=home,
        revision=revision,
        selected=selected,
        answers=answers,
        env=env,
        publish=publish,
        invoke=invoke,
        requests=requests,
    )


@pytest.mark.spec("Private triage report")
def test_the_evidence_report_holds_references_and_coverage_but_no_contents(investigation):
    before = tree(investigation.repo), tree(investigation.home)
    result = investigation.invoke("--json")
    assert result.returncode == 0, result.stderr
    gap = {"repository": "acme/app"}
    assert json.loads(result.stdout) == {
        "candidate": {"repository": "acme/app", "number": 7},
        "thread": "withheld",
        "duplicates": [
            {"repository": "acme/app", "number": 3, "state": "closed", "reason": "same-title"}
        ],
        "no_duplicate_found": False,
        "code": [
            {
                "repository": "acme/app",
                "revision": investigation.revision,
                "path": "src/export.py",
                "first_line": 1,
                "last_line": 3,
            }
        ],
        "gaps": [
            {"source": "thread", **gap, "reason": "sensitive-content"},
            {"source": "duplicates", **gap, "reason": "read-failed"},
            {"source": "code", **gap, "reason": "source-omitted"},
        ],
        "complete": False,
    }
    text = investigation.invoke()
    assert text.returncode == 0, text.stderr
    assert text.stdout.splitlines() == [
        "Candidate: acme/app#7",
        "Thread: withheld",
        "Possible duplicate: acme/app#3 closed same-title",
        f"Code: acme/app@{investigation.revision} src/export.py:1-3",
        "Coverage: incomplete",
        "Gap: thread acme/app sensitive-content",
        "Gap: duplicates acme/app read-failed",
        "Gap: code acme/app source-omitted",
    ]
    for output in (result.stdout, result.stderr, text.stdout, text.stderr):
        assert "PRIVATE" not in output and TOKEN not in output
    assert (tree(investigation.repo), tree(investigation.home)) == before, "nothing is persisted"


@pytest.mark.spec("Private triage report")
@pytest.mark.parametrize("change", ["issue-closed", "default-branch-moved"])
def test_stale_evidence_is_discarded_without_selecting_a_replacement(investigation, change):
    if change == "issue-closed":
        investigation.answers[ISSUE] = [
            investigation.selected,
            {**investigation.selected, "state": "closed"},
        ]
    else:
        moved = "2" * 40
        investigation.answers[HEAD].append(
            {"sha": moved, "url": f"https://api.github.com/repos/acme/app/commits/{moved}"}
        )
    result = investigation.invoke("--json")
    assert result.returncode == 2, result.stdout
    assert result.stdout == ""
    assert "investigation is discarded" in result.stderr
    assert "PRIVATE" not in result.stderr and TOKEN not in result.stderr
    requests = investigation.requests()
    assert requests.count("repos/acme/app/issues?state=open&per_page=100") == 1
    assert not any("issues/9" in request for request in requests)
