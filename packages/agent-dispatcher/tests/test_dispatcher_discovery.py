"""Complete discovery through the installed CLI, with synthetic git and GitHub boundaries."""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from agent_dispatcher import discovery

pytestmark = pytest.mark.integration

FAKE_READ = """
import json
import os
import sys
from pathlib import Path

state = json.loads(Path(os.environ["DISCOVERY_STATE"]).read_text())
tool = Path(sys.argv[0]).name
args = sys.argv[1:]
cwd = Path.cwd()
with open(os.environ["DISCOVERY_REQUESTS"], "a") as log:
    log.write(json.dumps([tool, *args]) + "\\n")
if tool == "git" and args == ["rev-parse", "--show-toplevel"]:
    top = state["tops"].get(str(cwd), str(cwd))
    if top is None:
        sys.exit("not a repository")
    print(top)
elif tool == "git" and args == ["remote", "get-url", "origin"]:
    print("https://github.com/acme/" + cwd.name + ".git")
elif tool == "gh" and args == [
    "api", "--method", "GET", "--hostname", "github.com", "--paginate", "--slurp",
    "repos/acme/" + cwd.name + "/issues?state=open&per_page=100",
]:
    repository = "acme/" + cwd.name
    failure = state["failures"].get(repository)
    if failure:
        print(failure["stdout"])
        print(failure["stderr"], file=sys.stderr)
        sys.exit(failure["returncode"])
    print(json.dumps(state["pages"].get(repository, [])))
else:
    sys.exit("unexpected external request")
"""


@pytest.fixture
def workspace(tmp_path):
    plans, app, other = (tmp_path / name for name in ("plans", "app", "other"))
    for checkout in (plans, app, other):
        checkout.mkdir()
    (plans / ".orchestrate").mkdir()
    (plans / ".orchestrate/config.yaml").write_text(
        "repos:\n  app: ../app\n  other: ../other\n", encoding="utf-8"
    )
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for tool in ("git", "gh"):
        executable = binaries / tool
        executable.write_text(f"#!{sys.executable}\n" + FAKE_READ, encoding="utf-8")
        executable.chmod(0o755)
    state = tmp_path / "state.json"
    requests = tmp_path / "requests.jsonl"
    pages = {
        "acme/plans": [[{"number": 1}]],
        "acme/app": [[{"number": 7}]],
        "acme/other": [[{"number": 7}]],
    }
    failures, tops = {}, {}
    env = {
        **os.environ,
        "PATH": str(binaries),
        "DISCOVERY_STATE": str(state),
        "DISCOVERY_REQUESTS": str(requests),
    }
    command = Path(sys.executable).parent / "agent-dispatcher"

    def invoke(*options):
        state.write_text(
            json.dumps(
                {
                    "pages": pages,
                    "failures": failures,
                    "tops": {
                        str(path): str(top) if top is not None else None
                        for path, top in tops.items()
                    },
                }
            ),
            encoding="utf-8",
        )
        return subprocess.run(
            [str(command), "run-once", "--dry-run", *options, "--json"],
            cwd=plans,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    return SimpleNamespace(
        plans=plans,
        app=app,
        other=other,
        pages=pages,
        failures=failures,
        requests=requests,
        tops=tops,
        invoke=invoke,
    )


@pytest.mark.spec("Complete workspace snapshot")
def test_a_slow_repository_does_not_hold_up_the_others(monkeypatch):
    other_read = threading.Event()

    def read(directory):
        if directory.name == "slow":
            assert other_read.wait(2), "the second repository waited for the first"
        else:
            other_read.set()
        return [{"repository": directory.name, "number": 7}]

    monkeypatch.setattr(discovery, "read_issues", read)
    rows = discovery.snapshot([Path("slow"), Path("fast")])
    assert [row["repository"] for row in rows] == ["slow", "fast"]


@pytest.mark.spec("Complete workspace snapshot")
@pytest.mark.spec("Reproducible queue order")
@pytest.mark.parametrize("mapped_path", ["app", "app/nested", "app/tracked.txt"])
def test_preview_keeps_repository_qualified_identities(workspace, mapped_path):
    (workspace.app / "nested").mkdir()
    (workspace.app / "tracked.txt").write_text("tracked", encoding="utf-8")
    workspace.tops[workspace.app / "nested"] = workspace.app
    (workspace.plans / ".orchestrate/config.yaml").write_text(
        f"repos:\n  application: ../{mapped_path}\n  other: ../other\n", encoding="utf-8"
    )
    result = workspace.invoke()
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    rows = json.loads(result.stdout)["rows"]
    assert [(row["repository"], row["number"]) for row in rows] == [
        ("acme/app", 7),
        ("acme/other", 7),
        ("acme/plans", 1),
    ]


@pytest.mark.spec("Complete workspace snapshot")
@pytest.mark.spec("Reproducible queue order")
def test_preview_deduplicates_pages_and_excludes_pull_requests(workspace):
    workspace.pages["acme/app"] = [
        [{"number": 7}],
        [{"number": 7}, {"number": 8}, {"number": 9, "pull_request": {}}],
    ]
    result = workspace.invoke()
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert [(row["repository"], row["number"]) for row in json.loads(result.stdout)["rows"]] == [
        ("acme/app", 7),
        ("acme/app", 8),
        ("acme/other", 7),
        ("acme/plans", 1),
    ]


@pytest.mark.spec("Complete workspace snapshot")
@pytest.mark.parametrize("location", ["missing", "app*", "file", "not-a-repository"])
def test_unresolved_map_entry_refuses_with_a_remedy(workspace, location):
    (workspace.app / "nested").mkdir()
    (workspace.plans.parent / "app-second").mkdir()
    nonrepo = workspace.plans.parent / "not-a-repository"
    nonrepo.mkdir()
    (workspace.plans.parent / "file").write_text("not a checkout", encoding="utf-8")
    workspace.tops[workspace.plans.parent] = None
    workspace.tops[nonrepo] = None
    (workspace.plans / ".orchestrate/config.yaml").write_text(
        f"repos:\n  application: ../{location}\n", encoding="utf-8"
    )
    result = workspace.invoke()
    assert result.returncode == 2, "an unresolved repository map must refuse the entire preview"
    assert result.stdout == ""
    assert "repos.application" in result.stderr
    assert "configured path" in result.stderr
    assert "one checkout root" in result.stderr


@pytest.mark.spec("Complete workspace snapshot")
@pytest.mark.parametrize("names", [("@web", "@api"), ("web:ui", "api:server")], ids=["at", "colon"])
@pytest.mark.parametrize("failure", ["missing-checkout", "malformed-path"])
def test_redacted_map_refusals_identify_the_distinct_offending_entries(workspace, names, failure):
    credential = "SYNTHETIC-MAP-CREDENTIAL-DO-NOT-DISCLOSE"
    clone = f"https://user:{credential}@github.com/acme/app.git"
    invalid = clone if failure == "missing-checkout" else {"url": clone}
    errors = []
    for index in (0, 1):
        repos = {names[0]: "../app", names[1]: "../other"}
        repos[names[index]] = invalid
        (workspace.plans / ".orchestrate/config.yaml").write_text(
            json.dumps({"repos": repos}), encoding="utf-8"
        )
        result = workspace.invoke()
        assert result.returncode == 2
        assert result.stdout == ""
        assert credential not in result.stderr
        assert "retry" in result.stderr
        errors.append(result.stderr)
    assert errors[0] != errors[1], "redaction must not collapse distinct offending entries"
    for index, error in enumerate(errors):
        assert f"repos.{names[index]}" in error or f"map entry {index + 1}" in error


@pytest.mark.spec("Complete workspace snapshot")
@pytest.mark.spec("A plans repository's config declares its repositories")
@pytest.mark.parametrize(
    "repos, dotted, position",
    [
        ({"application": ""}, "repos.application", 1),
        ({"application": []}, "repos.application", 1),
        ([], "repos", None),
        ({"bad/name": "../app"}, "repos.bad/name", 1),
        ({"": "../app"}, "repos.", 1),
        ({"3": "../app", 3: "../other"}, "repos.3", 2),
        ({3: "../other", "3": "../app"}, "repos.3", 1),
    ],
    ids=[
        "empty-path",
        "non-string-path",
        "non-mapping",
        "invalid-folder",
        "empty-folder",
        "numeric-key-second",
        "numeric-key-first",
    ],
)
def test_malformed_map_identifies_the_entry_and_correction(workspace, repos, dotted, position):
    (workspace.plans / ".orchestrate/config.yaml").write_text(
        yaml.safe_dump({"repos": repos}, sort_keys=False), encoding="utf-8"
    )
    result = workspace.invoke()
    assert result.returncode == 2
    assert result.stdout == ""
    assert dotted in result.stderr, "the config refusal must identify the offending map entry"
    if position is not None:
        assert f"map entry {position}" in result.stderr
    assert "non-empty local path" in result.stderr
    assert "one folder name" in result.stderr
    assert "retry" in result.stderr


@pytest.mark.spec("Complete workspace snapshot")
@pytest.mark.spec("Incomplete discovery is not an empty queue")
@pytest.mark.parametrize("source", ["path", "folder-name", "yaml-syntax"])
def test_repository_map_refusals_never_disclose_credentials(workspace, source):
    credential = "SYNTHETIC-MAP-CREDENTIAL-DO-NOT-DISCLOSE"
    clone = f"https://user:{credential}@github.com/acme/app.git"
    content = {
        "path": json.dumps({"repos": {"application": clone}}),
        "folder-name": json.dumps({"repos": {"other": "../other", clone: "../app"}}),
        "yaml-syntax": f"repos:\n  application: [{clone}\n",
    }[source]
    (workspace.plans / ".orchestrate/config.yaml").write_text(content, encoding="utf-8")
    result = workspace.invoke()
    assert result.returncode == 2
    assert result.stdout == ""
    assert credential not in result.stderr, "repository-map refusals must not echo credentials"
    if source == "path":
        assert "repos.application" in result.stderr
    elif source == "folder-name":
        assert "map entry 2" in result.stderr
    assert "retry" in result.stderr


@pytest.mark.spec("Incomplete discovery is not an empty queue")
@pytest.mark.spec("One issue triage selection")
@pytest.mark.parametrize("selection", [[], ["--step", "triage"]], ids=["general", "triage"])
def test_a_last_page_failure_withholds_the_entire_preview(workspace, selection):
    workspace.failures["acme/other"] = {
        "stdout": json.dumps([[{"number": 7}]]),
        "stderr": "last page failed: service unavailable",
        "returncode": 1,
    }
    result = workspace.invoke(*selection)
    assert result.returncode == 2, "incomplete discovery must fail, not propose a partial queue"
    assert result.stdout == ""
    assert "gh read failed" in result.stderr
    assert "retry" in result.stderr
    requests = [json.loads(line) for line in workspace.requests.read_text().splitlines()]
    assert sorted(request[-1] for request in requests if request[0] == "gh") == [
        "repos/acme/app/issues?state=open&per_page=100",
        "repos/acme/other/issues?state=open&per_page=100",
        "repos/acme/plans/issues?state=open&per_page=100",
    ]


@pytest.mark.spec("Incomplete discovery is not an empty queue")
def test_github_failure_diagnostics_never_disclose_credentials(workspace):
    credential = "ghp_SYNTHETIC-CREDENTIAL-DO-NOT-DISCLOSE"
    workspace.failures["acme/plans"] = {
        "stdout": credential,
        "stderr": f"authentication failed: Authorization: Bearer {credential}",
        "returncode": 1,
    }
    result = workspace.invoke()
    assert result.returncode == 2
    assert result.stdout == ""
    assert credential not in result.stderr, "raw GitHub diagnostics must never reach stderr"
    assert "gh read failed" in result.stderr
    assert "authentication" in result.stderr
    assert "retry" in result.stderr
