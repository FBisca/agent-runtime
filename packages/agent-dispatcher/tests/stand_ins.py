"""Stand-ins for what a build reaches outside this Mac, as programs on PATH: GitHub, over a bare
repository beside it, and the runtime with agents that do their ticket at once."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
URL = "https://github.com/acme/app/pull/"


def program(name: str, module: str) -> str:
    return (
        f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(HERE)!r})\n"
        f"import stand_ins\nsys.exit(stand_ins.{module}({name!r}, sys.argv[1:]))\n"
    )


def world() -> Path:
    return Path(os.environ["STAND_INS"])


def read(name: str, default):
    file = world() / name
    return json.loads(file.read_text()) if file.exists() else default


def keep(name: str, value) -> None:
    held = world() / f"{name}.{os.getpid()}"
    held.write_text(json.dumps(value))
    held.replace(world() / name)


def git(folder, *args) -> str:
    named = ("-c", "user.name=x", "-c", "user.email=x@example.com")
    said = subprocess.run(["git", *named, *args], cwd=folder, capture_output=True, text=True)
    if said.returncode:
        raise SystemExit(f"git {args}: {said.stderr}")
    return said.stdout.strip()


def option(argv, name, usual=""):
    return argv[argv.index(name) + 1] if name in argv else usual


def github(_name, argv) -> int:  # noqa: PLR0912 - one branch per command
    origin, pulls = world() / "origin", read("pulls.json", {})
    with open(world() / "gh.log", "a") as log:
        log.write(json.dumps(argv) + "\n")
    what = tuple(argv[:2])
    if what == ("repo", "view"):
        print(json.dumps({"defaultBranchRef": {"name": "main"}}))
        return 0
    if what == ("run", "list"):
        print("[]")
        return 0
    if what == ("pr", "create"):
        number = str(len(pulls) + 1)
        pulls[number] = {
            "url": URL + number,
            "baseRefName": option(argv, "--base"),
            "head": option(argv, "--head"),
            "title": option(argv, "--title"),
            "body": option(argv, "--body"),
            "isDraft": "--draft" in argv,
            "state": "OPEN",
        }
        keep("pulls.json", pulls)
        print(URL + number)
        return 0
    if what == ("pr", "list"):
        same = {"head": option(argv, "--head"), "baseRefName": option(argv, "--base")}
        found = [
            {"url": each["url"]}
            for each in pulls.values()
            if each["state"] == "OPEN" and same.items() <= each.items()
        ]
        print(json.dumps(found))
        return 0
    if what == ("run", "view"):
        print("test_one: expected 3, got 2")
        return 0
    pull = pulls[argv[2].rpartition("/")[2]]
    head = git(origin, "rev-parse", pull["head"])
    if what == ("pr", "view"):
        clean: dict = {"mergeStateStatus": "CLEAN", "mergeable": _fits(pull, head), "files": []}
        clean |= {"headRefName": pull["head"], "isCrossRepository": False}
        if "statusCheckRollup" in option(argv, "--json"):
            clean["statusCheckRollup"] = _tested(head)
        print(json.dumps({"mergeCommit": None, **clean, **pull, "headRefOid": head}))
    elif what == ("pr", "checks"):
        print(json.dumps([{"name": "ci", "bucket": "pass", "link": "", "description": ""}]))
    elif what == ("pr", "ready"):
        pull["isDraft"] = "--undo" in argv
    elif what == ("pr", "edit"):
        pull |= {each: option(argv, f"--{each}", pull[each]) for each in ("title", "body")}
    elif what == ("pr", "merge"):
        assert option(argv, "--match-head-commit") == head and not pull["isDraft"]
        base = pull["baseRefName"]
        tree = git(origin, "merge-tree", "--write-tree", base, head)
        made = git(origin, "commit-tree", tree, "-p", base, "-m", pull["title"])
        git(origin, "update-ref", f"refs/heads/{base}", made)
        pull |= {"state": "MERGED", "mergeCommit": {"oid": made}}
    else:
        raise SystemExit(f"no stand-in for gh {argv}")
    keep("pulls.json", pulls)
    return 0


def _fits(pull, head) -> str:
    tried = ["git", "merge-tree", "--write-tree", pull["baseRefName"], head]
    said = subprocess.run(tried, cwd=world() / "origin", capture_output=True)
    return "CONFLICTING" if said.returncode == 1 else "MERGEABLE"


def _tested(head) -> list[dict]:
    """One test for each commit: it runs at the first look, and fails on as many as the test says."""
    seen = read("tested.json", [])
    if first := head not in seen:
        keep("tested.json", [*seen, head])
    how = "FAILURE" if [*seen, head].index(head) < read("failing.json", 0) else "SUCCESS"
    ended = {} if first else {"conclusion": how}
    link = "https://github.com/acme/app/actions/runs/5/job/6"
    state = "IN_PROGRESS" if first else "COMPLETED"
    return [{"name": "unit", "status": state, "detailsUrl": link, **ended}]


def runtime(_name, argv) -> int:
    if argv[0] == "resolve":
        print(json.dumps({"role": "lead", "caller": {"kind": "lead", "verified": True}}))
        return 0
    tool, given = argv[1], json.loads(option(argv, "--json", "{}"))
    agents = read("agents.json", {})
    with open(world() / "runtime.log", "a") as log:
        log.write(json.dumps([tool, given, os.environ.get("AGENT_RUNTIME_PLACE")]) + "\n")
    said: dict = {}
    if tool in ("spawn", "resume"):
        held = agents.setdefault(given["name"], {"times": 0})
        held |= {k: given[k] for k in ("cwd", "task") if k in given}
        held |= {"times": held["times"] + 1, "open": True}
        said = _named(given["name"], held)
    elif tool == "status":
        said = {"name": given["name"], "state": "idle"}
    elif tool == "receive_events":
        messages = [_done(name, held) for name, held in agents.items() if held["open"]]
        keep("agents.json", agents)
        said = {"reason": "events", "reports": [], "unfinished": [], "messages": messages}
        said["assignments"] = [{**_named(n, h), "state": "complete"} for n, h in agents.items()]
        said["receipt"] = "r"
    keep("agents.json", agents)
    print(json.dumps(said))
    return 0


def _named(name, held) -> dict:
    ids = {"worker_id": f"w-{name}", "assignment_id": f"a{held['times']}-{name}"}
    return {**ids, "name": name, "address": f"t-{name}", "parent": "driver"}


def _done(name, held) -> dict:
    """What the agent hands in: a reviewer passes the work, a worker commits a test per scenario."""
    held["open"] = False
    ids = _named(name, held)
    if name.endswith("-review"):
        said = {"verdict": "pass", "findings": []}
    else:
        said = _built(name, held)
    return {
        "message_id": f"m-{ids['assignment_id']}",
        "team_id": "team",
        "worker_id": ids["worker_id"],
        "assignment_id": ids["assignment_id"],
        "sender": ids["worker_id"],
        "recipient": "lead",
        "kind": "complete",
        "text": json.dumps(said),
    }


def _built(name, held) -> dict:
    found = re.search(r"Read (\S+/(\S+))/(?:task|answer\S*)\.md", held["task"])
    assert found, held["task"]
    unit, folder = f"T{name.rpartition('-t')[2]}", Path(held["cwd"])
    asked = read("tickets.json", {})[unit]
    report = {"contract": 3, "task_id": found[2], "summary": f"{unit} is done", "files": []}
    report |= {"decisions": [], "interfaces": [], "checks": [], "review_rounds": 0}
    report |= {"usage": "unknown", "pr": None}
    if held["times"] in asked.get("blocked", ()):
        head = git(folder, "rev-parse", "HEAD")
        why = {"status": "BLOCKED", "acceptance_met": False, "blocker": "it needs an answer"}
        left = {"covers": {}, "red": {}}
        return {**report, **why, **left, "head": head}
    covers, red = {}, {}
    for scenario in asked["satisfies"]:
        file, test = asked["test"], f"test_{scenario.lower()}"
        (folder / file).parent.mkdir(parents=True, exist_ok=True)
        with open(folder / file, "a") as text:
            text.write(f'def {test}():\n    """{scenario}"""\n')
        covers[scenario] = [f"{file}::{test}"]
        red[scenario] = f"FAILED {file}::{test} - AssertionError: not there yet"
    git(folder, "add", "-A", asked["test"])
    git(folder, "commit", "-q", "-m", f"feat: {unit}")
    report |= {"status": "COMPLETE", "acceptance_met": True, "covers": covers, "red": red}
    return {**report, "head": git(folder, "rev-parse", "HEAD")[: asked.get("cut")]}
