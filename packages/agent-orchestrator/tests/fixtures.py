"""Shared fixtures for the driver tests: a fake agent-runtime, a temp git repo with an origin, a temp plan.

The fakes are modules (`fake_runtime`, `fake_gh`): the driver asks the runtime and `gh` through seams, so a test run answers them in process and starts no process per call. The fixture also puts thin
wrappers for the same modules on PATH, for a driver run outside the tests.
"""

import copy
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest import mock

import fake_gh
import fake_runtime
import yaml

MEMBER = Path(__file__).resolve().parents[1]
REPO = Path(__file__).resolve().parents[3]
DRIVER = [sys.executable, "-B", "-m", "agent_orchestrator"]
TESTS = Path(__file__).resolve().parent
UV_CACHE = str(Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "uv")
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))  # the fakes are imported by name


def wrapper(module):
    """The executable the fixture puts on PATH: a fake module run as a program."""
    return (
        "#!/usr/bin/env python3\n"
        '"""The fake %s: the module the tests answer in process, as a program."""\n'
        "import sys\n"
        "sys.path.insert(0, %r)\n"
        "import %s\n"
        "sys.exit(%s.main(sys.argv[1:]))\n" % (module, str(TESTS), module, module)
    )


SCENARIOS = ("S1", "S2", "S3")
ROWS = {
    "T1": dict(
        delivers="first", satisfies=["S1"], paths=["src/a/"], size="small", difficulty="simple"
    ),
    "T2": dict(
        delivers="second",
        satisfies=["S2"],
        paths=["src/b/"],
        size="regular",
        difficulty="complex",
        blocked_by=["T1"],
    ),
    "T3": dict(
        delivers="third", satisfies=["S3"], paths=["src/c/"], size="regular", difficulty="simple"
    ),
    "T4": dict(delivers="sign-off", satisfies=["S1"], paths=["docs/"], owner="Felippe"),
    "T5": dict(
        delivers="fifth", satisfies=["S1"], paths=["src/e/"], size="small", difficulty="complex"
    ),
}


# ---- the real shapes of `wait` (agent-runtime server/dispatch_wait.py, dispatch_store.py) ---------------------------
# A result is {reason, messages, assignments, unfinished: [assignment_id], receipt, more}. An assignment entry is
# {assignment_id, worker_id, state: working|complete|blocked|decision|failed, name}, plus `runtime_state`
# (idle|done|unreported|error|...) when `wait` observed the terminal. A message envelope has no name: {message_id,
# team_id, worker_id, assignment_id, sender, recipient, kind: progress|complete|blocked|decision|failed, text}.

MESSAGES = iter(range(1, 10**6))
TURN_ENDED = ("idle", "done")
NEEDS_PERSON = ("unreported", "error")


def spawn_id(name, nth=1):
    """The assignment id the fake runtime gives the nth spawn of `name`."""
    return "a-" + name + ("" if nth == 1 else "-%d" % nth)


def resume_id(name, nth=1):
    """The assignment id the fake runtime gives the nth resume of `name`."""
    return "r%d-%s" % (nth, name)


def assignment(name, state="working", runtime_state=None, id=None):
    entry = {
        "assignment_id": id or spawn_id(name),
        "worker_id": "w-" + name,
        "state": state,
        "name": name,
    }
    if runtime_state:
        entry["runtime_state"] = runtime_state
    return entry


def envelope(assignment_entry, kind, text=None):
    return {
        "message_id": "m%d" % next(MESSAGES),
        "team_id": "team",
        "worker_id": assignment_entry["worker_id"],
        "assignment_id": assignment_entry["assignment_id"],
        "sender": assignment_entry["worker_id"],
        "recipient": "lead",
        "kind": kind,
        "text": text or "%s - see run directory" % kind.upper(),
    }


def wait_result(assignments=(), messages=(), write=(), replace=(), run=(), reason=None):
    """What `wait(all)` answers, with `reason` derived the way the runtime does unless given."""
    assignments = [dict(a) for a in assignments]
    unfinished = [a["assignment_id"] for a in assignments if a["state"] != "complete"]
    states = {a["state"] for a in assignments}
    ended = any(
        a["state"] == "working" and a.get("runtime_state") in TURN_ENDED + NEEDS_PERSON
        for a in assignments
    )
    if reason is None:
        if not assignments:
            reason = "messages" if messages else "empty"
        elif "failed" in states:
            reason = "failed"
        elif ended or states & {"blocked", "decision"}:
            reason = "attention"
        elif not unfinished:
            reason = "completed"
        else:
            reason = "messages" if messages else "timeout"
    step = {
        "reason": reason,
        "messages": list(messages),
        "assignments": assignments,
        "unfinished": unfinished,
        "receipt": "r%d" % next(MESSAGES),
        "more": False,
    }
    if write:
        step["write"] = [list(w) for w in write]
    if replace:
        step["replace"] = [list(r) for r in replace]
    if run:
        step["run"] = [list(r) for r in run]
    return step


def report_wait(name, kind="complete", text=None, id=None, **extra):
    """An agent reports `kind`: its assignment takes the matching state and the envelope names it by id."""
    entry = assignment(
        name, kind if kind in ("complete", "blocked", "decision", "failed") else "working", id=id
    )
    return wait_result([entry], [envelope(entry, kind, text)], **extra)


def red_of(covers):
    """The `red` a contract 3 report carries for `covers`: each scenario's first node, seen failing before the fix."""
    return {
        scenario: "FAILED %s - AssertionError: the behaviour is not there yet" % nodes[0]
        for scenario, nodes in (covers or {}).items()
        if nodes
    }


def plan_data(rows=("T1", "T2", "T3", "T4", "T5")):
    """The fixture plan as a plan/2 mapping: the rows' tickets and one added requirement of three scenarios."""
    return {
        "schema": "plan/2",
        "slug": "demo",
        "goal": "deliver",
        "spec": "docs/specs/demo.md",
        "requirements": {"added": [requirement("Demo", *SCENARIOS)]},
        "tickets": [dict(id=name, **ROWS[name]) for name in rows],
    }


def requirement(title, *ids):
    """An added requirement whose scenarios are `ids`, each WHEN a THEN b."""
    return {
        "title": title,
        "shall": "The demo SHALL deliver.",
        "scenarios": [dict(id=sid, when="a", then="b") for sid in ids],
    }


def added(scenarios, title="Demo"):
    """`requirements` adding `scenarios`, three to a requirement: Demo, Demo 2, ..."""
    return {
        "added": [
            {
                "title": title if i == 0 else "%s %d" % (title, i // 3 + 1),
                "shall": "The demo SHALL deliver.",
                "scenarios": list(scenarios[i : i + 3]),
            }
            for i in range(0, len(scenarios), 3)
        ]
    }


def scenarios_of(data):
    """The scenario mappings of a plan/2 mapping, for a test that edits one in place."""
    return [s for r in data["requirements"]["added"] for s in r["scenarios"]]


def add_scenario(data, row):
    """`data` with one more added requirement holding the scenario `row`."""
    data["requirements"]["added"].append(
        {
            "title": "Also %s" % row["id"],
            "shall": "The demo SHALL also deliver.",
            "scenarios": [row],
        }
    )


def keep_scenarios(data, wanted):
    """`data` with only the scenarios in `wanted`, and no requirement left empty."""
    for r in data["requirements"]["added"]:
        r["scenarios"] = [s for s in r["scenarios"] if s["id"] in wanted]
    data["requirements"]["added"] = [r for r in data["requirements"]["added"] if r["scenarios"]]


TEMPLATE = None


def template_repo():
    """A bare origin and a repo with one commit, built once for the whole suite.

    Every test copies it instead of running git seven times: the setup was a quarter of a test's time."""
    global TEMPLATE
    if TEMPLATE is None:
        TEMPLATE = tempfile.TemporaryDirectory()
        root = Path(TEMPLATE.name)
        origin = root / "origin.git"
        repo = root / "repo"
        subprocess.run(
            ["git", "init", "-q", "--bare", "-b", "main", str(origin)],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True
        )
        subprocess.run(
            ["git", "-C", str(repo), "remote", "add", "origin", str(origin)],
            check=True,
            capture_output=True,
        )
        # No detached auto-maintenance: a push or commit would start one that writes `objects/maintenance.lock`
        # while the template, or a world built from it, is being copied. Every copy inherits this config.
        for where, key, value in (
            (origin, "receive.autogc", "false"),
            (origin, "maintenance.auto", "false"),
            (origin, "gc.auto", "0"),
            (repo, "maintenance.auto", "false"),
            (repo, "gc.auto", "0"),
        ):
            subprocess.run(
                ["git", "-C", str(where), "config", key, value], check=True, capture_output=True
            )
        (repo / "README.md").write_text("fixture\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.name=T",
                "-c",
                "user.email=t@example.invalid",
                "commit",
                "-q",
                "-m",
                "fixture",
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(repo), "push", "-q", "origin", "main"],
            check=True,
            capture_output=True,
        )
    return Path(TEMPLATE.name)


if (
    TYPE_CHECKING
):  # the mixin is mixed into a `unittest.TestCase`; the base is for the type checker only
    _Case = unittest.TestCase
else:
    _Case = object


class ClassWorld:
    """The directory one test class runs in: built and approved by its first test, restored for every later one.

    A plan's approval names the repository's git dir and the state it wrote, so a copy of an approved world at another
    path is no longer approved. Every test of the class therefore runs at the same path, and a test starts from a copy
    of the world as the first test found it, approved. Both the approval and PATH (which holds the fakes' directory)
    stay put across the class."""

    base: str  # set by the first test, once its world is built
    plan: Path

    def __init__(self):
        self.scratch = tempfile.TemporaryDirectory()
        base = Path(self.scratch.name).resolve()
        self.root = base / "world"
        self.pristine = base / "pristine"
        self.ready = False

    def enter(self, build):
        """Leave `root` as a fresh test finds it: `build` runs for the first test, a copy of its result after."""
        if self.root.exists():
            shutil.rmtree(self.root)
        if self.ready:
            shutil.copytree(self.pristine, self.root, symlinks=True)
            return
        self.root.mkdir()
        build()
        shutil.copytree(self.root, self.pristine, symlinks=True)
        self.ready = True


WORLDS: dict[type, ClassWorld] = {}


class RunFixture(_Case):  # noqa: PLR0904
    """Mixin for TestCase classes: temp repo with an origin, a plan, a fake agent-runtime on PATH.

    The world is built, and its plan approved, once per test class (`ClassWorld`)."""

    def setUp(self):
        cls = type(self)
        if cls not in WORLDS:
            WORLDS[cls] = world = ClassWorld()

            def close():
                WORLDS.pop(cls, None)
                world.scratch.cleanup()

            self.addClassCleanup(close)
        world = WORLDS[cls]
        # `Driver.settle` in a test: each pause is recorded with what `at_settle` saw then, never slept.
        self.pauses, self.at_settle = [], lambda: None
        self.root = world.root
        self.origin = self.root / "origin.git"
        self.repo = self.root / "repo"
        self.state_dir = self.root / "state"
        self.home = self.root / "fake"
        # The table no run reads now; a test puts it where a run must not look.
        self.models = self.root / "CLAUDE.md"
        # What a run is routed by: one typed route file per backend, named as the user's profiles are.
        self.route_files = {
            backend: self.root / "routes" / name
            for backend, name in (
                ("claude", "routes.json"),
                ("codex", "routes-codex.json"),
                ("pi", "routes-pi.json"),
            )
        }
        self.route_file = self.route_files["claude"]
        first = not world.ready
        world.enter(self.build_world)
        if first:
            world.base = self.git(self.repo, "rev-parse", "HEAD")
            world.plan = self.plan
        self.base = world.base
        self.plan = world.plan

    def build_world(self):
        """The repo with its origin, the fakes' state and the route files, and the plan approved: the first test's
        setUp, whose result every later test of the class starts from."""
        template = template_repo()
        shutil.copytree(template / "origin.git", self.origin)
        shutil.copytree(template / "repo", self.repo)
        self.git(self.repo, "remote", "set-url", "origin", str(self.origin))
        self.home.mkdir()
        fake = self.home / "agent-runtime"
        fake.write_text(wrapper("fake_runtime"), encoding="utf-8")
        fake.chmod(0o755)
        for name, module in (("gh", "fake_gh"),):
            tool = self.home / name
            tool.write_text(wrapper(module), encoding="utf-8")
            tool.chmod(0o755)
        self.checks(["green"])
        self.prs(["MERGED"])
        self.refuse([])
        self.waits([])
        self.states({})
        self.models.write_text(
            "## Model classes\n\n| Class | Claude | Codex |\n|---|---|---|\n"
            '| small | `model: "haiku"` | `gpt-s` |\n| medium | `model: "sonnet"` | `gpt-m` |\n'
            '| large | `model: "opus"` | `gpt-l` |\n',
            encoding="utf-8",
        )
        for backend, models in (
            ("claude", ("haiku", "sonnet", "opus")),
            ("codex", ("gpt-s", "gpt-m", "gpt-l")),
            ("pi", ("minimax/MiniMax-M3.1-Flash",) * 3),
        ):
            path = self.route_files[backend]
            path.parent.mkdir(exist_ok=True)
            path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "routes": [
                            {"class": klass, "backend": backend, "model": model}
                            for klass, model in zip(("small", "medium", "large"), models)
                        ],
                    }
                ),
                encoding="utf-8",
            )
        self.set_plan()

    def set_plan(self, rows=("T1", "T2", "T3", "T4", "T5"), **kwargs):
        """The plan this test runs: the fixture rows, approved. Called again, it replaces the plan and its approval."""
        self.plan = self.approved_yaml_plan(rows, **kwargs)
        return self.plan

    def git(self, cwd, *args):
        # A CI runner has no git identity: every commit a test makes names its own.
        result = subprocess.run(
            [
                "git",
                "-C",
                str(cwd),
                "-c",
                "user.name=T",
                "-c",
                "user.email=t@example.invalid",
                *args,
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def refuse(self, names):
        (self.home / "refuse.json").write_text(json.dumps(names), encoding="utf-8")

    GREEN = [
        {"name": "unit", "bucket": "pass", "link": "https://github.com/o/r/actions/runs/55/job/8"}
    ]

    def check_rows(self, answers):
        """The `gh pr checks` answers for "green", "pending", "none" (no checks reported yet), "fail" or
        ("fail", <check name>)."""
        rows = []
        for answer in answers:
            kind, *names = answer if isinstance(answer, tuple) else (answer, "unit tests")
            fails = [
                {
                    "name": name,
                    "bucket": "fail",
                    "link": "https://github.com/o/r/actions/runs/77/job/9",
                    "description": "boom",
                }
                for name in names
            ]
            rows.append(
                {
                    "green": [0, json.dumps(self.GREEN), ""],
                    "pending": [8, json.dumps([dict(self.GREEN[0], bucket="pending")]), ""],
                    "none": [1, "", "no checks reported on the 'feat/demo-t1' branch"],
                    "fail": [1, json.dumps(fails + [self.GREEN[0]]), ""],
                }[kind]
            )
        return rows

    def checks(self, answers, pr=None, ready=False):
        """What `gh pr checks` answers on its next calls (the last repeats); the answers are those of `check_rows`.
        With `pr` (a number) only that PR is answered this way; with `ready`, only a PR that is ready (not a draft)."""
        rows = self.check_rows(answers)
        name = (
            "checks-ready.json" if ready else "checks.json" if pr is None else "checks-%s.json" % pr
        )
        (self.home / name).write_text(json.dumps(rows), encoding="utf-8")

    def checks_after_fix(self, answers):
        """The checks once the worker has been resumed for a fix round: a fix pushed after a failure turns them green."""
        (self.home / "checks-fixed.json").write_text(
            json.dumps(self.check_rows(answers)), encoding="utf-8"
        )

    def prs(self, states):
        """The PR's states once `gh pr ready` has run: names or objects (mergeStateStatus ...); the last repeats."""
        (self.home / "prs.json").write_text(json.dumps(states), encoding="utf-8")

    def drafts(self, states):
        """The PR's states while it is a draft (OPEN when unscripted); the last repeats."""
        (self.home / "view-draft.json").write_text(json.dumps(states), encoding="utf-8")

    def undos(self, answers):
        """What `gh pr ready --undo` answers: [exit code, stderr] per call (the last repeats)."""
        (self.home / "undo.json").write_text(json.dumps(answers), encoding="utf-8")

    def early(self, states):
        """PR states `gh pr view` answers before and regardless of `gh pr ready` (a merge by hand)."""
        (self.home / "view-early.json").write_text(json.dumps(states), encoding="utf-8")

    def updates(self, answers):
        """What `gh pr update-branch` answers: [exit code, stderr] per call (the last repeats)."""
        (self.home / "update.json").write_text(json.dumps(answers), encoding="utf-8")

    def born_ready(self, number=7):
        """The PR is not a draft when the worker opens it."""
        (self.home / ("ready-%s.flag" % number)).write_text("1", encoding="utf-8")

    def gh_log(self):
        path = self.home / "gh.log"
        return (
            [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            if path.exists()
            else []
        )

    def gh_calls(self, *prefix):
        """The argv of every logged gh call that starts with `prefix`."""
        return [c["argv"] for c in self.gh_log() if c["argv"][: len(prefix)] == list(prefix)]

    def checks_log(self):
        """The pull requests whose checks were polled, in order."""
        return [argv[2] for argv in self.gh_calls("pr", "checks")]

    def states(self, mapping):
        (self.home / "states.json").write_text(json.dumps(mapping), encoding="utf-8")

    def gone(self, name, state="exited"):
        """`name` has no live terminal when the run starts, and is live again once the driver spawns it."""
        self.states({name: state})
        (self.home / "stopped.json").write_text(json.dumps([name]), encoding="utf-8")

    def goes(self, name, state="exited"):
        """The `write` entries of a wait step during which `name` is lost (see `gone`)."""
        return [
            [str(self.home / "states.json"), json.dumps({name: state})],
            [str(self.home / "stopped.json"), json.dumps([name])],
        ]

    def waits(self, steps):
        (self.home / "waits.json").write_text(json.dumps(steps), encoding="utf-8")

    def calls(self, tool=None):
        path = self.home / "calls.jsonl"
        rows = (
            [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            if path.exists()
            else []
        )
        return [r for r in rows if tool in (None, r["tool"])]

    def env(self):
        """The environment of a subprocess the test starts: a home of its own, so a command that falls back to the
        default state dir (`~/.local/state/orchestrate`) never writes into the real one (yaml-eec D27); the real uv
        cache, so a command's `uv run` does not rebuild from nothing."""
        return dict(
            os.environ,
            HOME=str(self.root / "home"),
            UV_CACHE_DIR=os.environ.get("UV_CACHE_DIR") or UV_CACHE,
            PATH=str(self.home) + os.pathsep + os.environ["PATH"],
            PYTHONPATH=str(TESTS) + os.pathsep + os.environ.get("PYTHONPATH", ""),
            FAKE_RUNTIME_HOME=str(self.home),
            FAKE_PLAN=str(self.state_dir / "demo.json"),
            FAKE_CHECKOUT=str(self.root / "repo.worktrees" / "demo-t1"),
            FAKE_EVENTS=str(self.run_dir_of() / "events.jsonl"),
        )

    def runtime_process(self, argv, timeout=None):
        """The fake runtime's answer, in process: a driver run starts no process per call.

        A lookup of an operation id answers `absent`: the fake keeps no operation keys, so a restart that asks acts
        again as it did before it keyed its sends. A test of the keys scripts the answer itself."""
        if argv[2:3] == ["operation"]:
            key = json.loads(argv[argv.index("--json") + 1]).get("operation_id")
            answer = {"operation_id": key, "state": "absent", "assignment_id": None}
            return fake_runtime.Completed(argv, 0, json.dumps(answer), "")
        return fake_runtime.process(
            argv[1:], timeout=timeout
        )  # the fake reads the argv without the program name

    def gh_process(self, argv, timeout=None, cwd=None):
        """The fake `gh`'s answer, in process."""
        return fake_gh.process(argv, timeout=timeout)  # the fake has no working directory

    def repeated(self, step, times=3):
        """The same agent reporting again, `times` times, each under the assignment the previous warning resumed.

        A report is read after a bounded grace asks the sender before the Lead, so a bad payload is read twice; the agent it warns comes back as a new
        assignment, and a report under the old one would land on no gate at all.
        """
        steps = []
        for nth in range(1, times + 1):
            copy_of = copy.deepcopy(step)
            if nth > 1:
                for entry in copy_of.get("assignments") or []:
                    name = entry.get("worker_id", "")[2:]
                    entry["assignment_id"] = resume_id(name, nth - 1)
                for message in (
                    copy_of.get("messages") or []
                ):  # the envelope names the assignment too
                    name = message.get("worker_id", "")[2:]
                    message["assignment_id"] = resume_id(name, nth - 1)
            steps.append(copy_of)
        return steps

    def in_process(self, spec, argv, timeout=60):
        """The script run in this process, with the fakes answering in process.

        The run happens in a thread so a driver that never ends fails the test instead of hanging the suite."""
        out, err = io.StringIO(), io.StringIO()
        codes, errors = [], []
        # The fake answers the seam where the process is started, which is `driver.runtime`: the
        # package re-exports `runtime_process` for callers, but a patch on the facade would leave
        # `runtime_call` starting a real `agent-runtime`.
        from agent_orchestrator.driver import runtime as driver_runtime

        def work():
            try:
                with (
                    mock.patch.dict(os.environ, self.env()),
                    redirect_stdout(out),
                    redirect_stderr(err),
                    mock.patch.object(driver_runtime, "runtime_process", self.runtime_process),
                    mock.patch.object(spec, "gh_process", self.gh_process),
                    mock.patch.object(
                        spec.Driver,
                        "settle",
                        lambda _driver, seconds: self.pauses.append((seconds, self.at_settle())),
                    ),
                ):
                    codes.append(spec.run_cli(argv))
            except (
                SystemExit
            ) as exit:  # argparse's refusal: the exit code a process would have returned
                codes.append(
                    exit.code if isinstance(exit.code, int) else int(exit.code is not None)
                )
            except (
                BaseException
            ) as error:  # the run's own failure belongs to the test that asked for it
                errors.append(error)

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        thread.join(timeout)
        if errors:
            raise errors[0]
        if thread.is_alive():
            raise AssertionError(
                "the driver did not finish in %ss: a fake that never answers" % timeout
            )
        return subprocess.CompletedProcess(
            argv, codes[0] if codes else 1, out.getvalue(), err.getvalue()
        )

    def cli(self, *args, timeout=60):
        """A subcommand of the script, as the Lead would run it, in this process; the caller checks the exit code.

        A test of the process boundary itself starts `DRIVER` on its own."""
        return self.in_process(load_script(), list(args), timeout=timeout)

    def decide_argv(self, unit, action, reason="because", answer=None):
        return [
            *DRIVER,
            "decide",
            str(self.plan),
            unit,
            action,
            "--reason",
            reason,
            "--state-dir",
            str(self.state_dir),
            *(["--answer", answer] if answer else []),
        ]

    def decide_step(self, unit, action, reason="because", answer=None, **extra):
        """A wait step during which the Lead runs `decide`: the fake runtime runs it when the driver calls wait."""
        return wait_result(run=[self.decide_argv(unit, action, reason, answer)], **extra)

    def wakes(self):
        path = self.run_dir_of() / "wakes.jsonl"
        rows = (
            [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            if path.exists()
            else []
        )
        return rows

    def wake_lines(self, kind=None):
        return [w["text"] for w in self.wakes() if kind in (None, w["kind"])]

    # A YAML plan's ledger and run directory sit under `<state>/<repo-key>/`. Tests written before the key look for
    # `<state>/demo` and `<state>/demo.json`, so the key directory is by default an alias of the state directory
    # itself: both spellings name the same files. A test of the layout turns the alias off.
    alias_repo_key = True

    def alias_state(self, plan):
        if not self.alias_repo_key or not str(plan).endswith(".plan.yaml"):
            return
        self.state_dir.mkdir(parents=True, exist_ok=True)
        alias = self.state_dir / load_script().repo_key(self.repo)
        if not alias.is_symlink():
            alias.symlink_to(".")

    def approved_yaml_plan(
        self, rows=("T1",), repo=None, name="demo.plan.yaml", mutate=None, state_dir=None
    ):
        """The fixture rows as an approved plan/2 YAML file in `repo`; its path. `mutate` edits the mapping first."""
        repo = repo or self.repo
        path = repo / "docs" / "plans" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = plan_data(rows)
        if mutate:
            mutate(data)
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        out = io.StringIO()
        spec = load_script()
        with (
            mock.patch.object(spec, "resolve_runtime", return_value={"role": "lead"}),
            mock.patch.dict(
                os.environ, {"XDG_STATE_HOME": str(self.root / "xdg"), "HC_TERMINAL_ID": "lead"}
            ),
            redirect_stdout(out),
            redirect_stderr(out),
        ):
            code = spec.run_cli(
                [
                    "plan",
                    "approve",
                    str(path),
                    "--repo",
                    str(repo),
                    "--state-dir",
                    str(state_dir or self.state_dir),
                ]
            )
        self.assertEqual(code, 0, out.getvalue())
        return path

    def routing_args(self, extra=(), routed=True):
        """The route file a run names when the test names none: the one for its `--cli`, a claude file otherwise.
        A test of the files a run finds on its own passes `routed=False`."""
        if not routed or "--routes-file" in extra:
            return []
        backend = extra[extra.index("--cli") + 1] if "--cli" in extra else "claude"
        return ["--routes-file", str(self.route_files[backend])]

    def driver_args(self, *extra, plan=None, routed=True):
        """Arguments for a driver run, in process or in a subprocess."""
        return [
            "run",
            str(plan or self.plan),
            "--state-dir",
            str(self.state_dir),
            *self.routing_args(extra, routed),
            "--wait-seconds",
            "1",
            "--idle-interval",
            "0",
            "--settle-seconds",
            "0",
            *extra,
        ]

    def run_driver(self, *extra, plan=None, expect=0, routed=True):
        """The driver run in this process: the fakes answer in process, so the run starts no process of its own."""
        spec = load_script()
        self.alias_state(plan or self.plan)
        result = self.in_process(spec, self.driver_args(*extra, plan=plan, routed=routed))
        self.assertEqual(result.returncode, expect, result.stderr)
        return result

    def ledger(self):
        return json.loads((self.state_dir / "demo.json").read_text(encoding="utf-8"))

    def run_dir_of(self, slug="demo"):
        """The run directory the driver names: under the repository's key in the state directory."""
        return self.state_dir / load_script().repo_key(self.repo) / slug

    def seed_status(self, **statuses):
        """A ledger that already says `T1="IN PROGRESS"`, as an earlier run left it."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "demo.json").write_text(
            json.dumps({"version": 1, "tasks": {}, "ticket_status": statuses}), encoding="utf-8"
        )

    def reset_status(self, old, new):
        """What a person does by hand: every ticket Status that starts with `old` becomes `new`."""
        for ticket, status in dict(self.ledger().get("ticket_status") or {}).items():
            if status.startswith(old):
                self.set_ticket_status(ticket, new)

    def lead_sets(self, **statuses):
        """A wait step during which the Lead writes ticket Statuses into the ledger: `T1="TO-DO"`."""
        script = (
            "import json,sys\n"
            "p=sys.argv[1]; d=json.load(open(p)); d.setdefault('ticket_status',{}).update(json.loads(sys.argv[2]))\n"
            "open(p,'w').write(json.dumps(d))"
        )
        return wait_result(
            run=[
                [
                    sys.executable,
                    "-c",
                    script,
                    str(self.state_dir / "demo.json"),
                    json.dumps(statuses),
                ]
            ],
            write=[[str(self.home / "refuse.json"), "[]"]],
        )

    def ticket_status(self, ticket="T1"):
        """A ticket's Status as the ledger holds it: the ledger owns status, the plan file never carries it."""
        return (self.ledger().get("ticket_status") or {}).get(ticket, "TO-DO")

    def set_ticket_status(self, ticket, status):
        """What a person does by hand between two runs: write a ticket's Status into the ledger."""
        path = self.state_dir / "demo.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data.setdefault("ticket_status", {})[ticket] = status
        path.write_text(json.dumps(data), encoding="utf-8")

    def run_events(self, *kinds):
        """The run's events.jsonl as dicts, optionally only the given kinds."""
        path = self.run_dir_of() / "events.jsonl"
        rows = (
            [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            if path.exists()
            else []
        )
        return [r for r in rows if not kinds or r["kind"] in kinds]

    # The name the plan-level tests read the run's events by. An assignment, not a method: the workbench acceptance
    # suite gives `events` another meaning of its own.
    events: Any = run_events

    def assert_intents_precede_spawns(self):
        """D11: every spawn call went through ensure_agent, so its intent was already in events.jsonl."""
        spawns = self.calls("spawn")
        self.assertTrue(spawns)
        for call in spawns:
            logged = [json.loads(line) for line in call["events"]]
            self.assertIn(
                call["args"]["name"],
                [e.get("name") for e in logged if e["kind"] == "intent"],
                "no intent event before the spawn of %s" % call["args"]["name"],
            )


def load_script():
    """The engine's driver module, as the Lead's process sees it."""
    from agent_orchestrator import driver

    return driver


@contextmanager
def recorded_idles(spec):
    """Replace `Driver.idle` with a recorder of its interval. Patching `time.sleep` itself would also hit
    `subprocess` (its timeout loop sleeps ~1 ms), which makes the count and the interval flaky."""
    intervals = []
    with mock.patch.object(
        spec.Driver, "idle", lambda driver: intervals.append(driver.args.idle_interval)
    ):
        yield intervals
