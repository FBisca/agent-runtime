"""The workspace contract: both members resolve (S1), the runtime stands alone (S5), CI runs the
toolchain (S6).

These checks drive the real boundaries: `uv` resolves and builds the members, a throwaway
environment installs the wheels, and the isolated runtime answers as a CLI and as an MCP server.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import pytest
import yaml
from tools_harness import FAKE, raw

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[1]
RUNTIME_MEMBER = REPO / "packages" / "agent-runtime"
ORCHESTRATOR_MEMBER = REPO / "packages" / "agent-orchestrator"
DISPATCHER_MEMBER = REPO / "packages" / "agent-dispatcher"
WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"


def run(command, **kwargs):
    """Run a command in the repository and return the completed process."""
    return subprocess.run(command, cwd=REPO, capture_output=True, text=True, **kwargs)


def build_wheels(out_dir):
    """Build the wheel of every workspace member into `out_dir`."""
    for member in (RUNTIME_MEMBER, ORCHESTRATOR_MEMBER):
        result = run(["uv", "build", "--wheel", "--out-dir", str(out_dir), str(member)])
        assert result.returncode == 0, f"building {member.name} failed: {result.stderr}"
    return sorted(out_dir.glob("*.whl"))


def manual_session(root):
    """The environment of a Lead's own terminal at `t0`, with a fake hc behind it."""
    (root / "bin").mkdir()
    (root / "log").write_text("")
    replies = {
        "ls": {"out": json.dumps({"terminals": [{"address": "t0", "state": "live"}]})},
        "get:t0": {"out": raw("lead", None)},
        "get:w1": {"out": raw("w1", "t0")},
        "run": {"out": '{"first_message":{"sent":true}}'},
    }
    (root / "replies").write_text(json.dumps(replies))
    hc = root / "bin" / "hc"
    hc.write_text(
        FAKE
        % {
            "python": sys.executable,
            "log": str(root / "log"),
            "replies": str(root / "replies"),
            "overlay": str(root / "overlay"),
        }
    )
    hc.chmod(0o755)
    # Nothing of the session running the tests; the installed MCP entry turns dispatch on.
    return {
        "PATH": f"{root / 'bin'}:/usr/bin:/bin",
        "HOME": str(root / "home"),
        "XDG_STATE_HOME": str(root / "state"),
        "HC_TERMINAL_ID": "t0",
        "CODEX_THREAD_ID": "manual-session",
        "AGENT_RUNTIME_DISPATCH": "1",
    }


def converse(server, env, cwd, requests):
    """Each request's reply from an MCP server whose input stays open until it answers."""
    with subprocess.Popen(
        [str(server)], env=env, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as process:
        assert process.stdin is not None and process.stdout is not None
        replies = []
        for number, (method, params) in enumerate(requests, 1):
            message = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
            replies.append(json.loads(process.stdout.readline())["result"])
    assert process.returncode == 0, f"the MCP server exited {process.returncode}"
    return replies


def wheel_metadata(path, name="METADATA"):
    """Read one metadata file out of a wheel."""
    with zipfile.ZipFile(path) as archive:
        for entry in archive.namelist():
            if entry.endswith(f".dist-info/{name}"):
                return archive.read(entry).decode("utf-8")
    raise AssertionError(f"{path.name} has no {name}")


class WorkspaceTests(unittest.TestCase):
    """The workspace resolves reproducibly."""

    @pytest.mark.spec("Reproducible workspace lock")
    def test_S1_uv_lock_is_current_for_both_members(self):
        result = run(["uv", "lock", "--check"])
        self.assertEqual(result.returncode, 0, f"the lockfile is stale: {result.stderr}")

        lock = (REPO / "uv.lock").read_text(encoding="utf-8")
        for member in ("agent-runtime", "agent-orchestrator"):
            self.assertIn(f'name = "{member}"', lock)

    @pytest.mark.spec("Reproducible workspace lock")
    def test_S1_uv_sync_frozen_installs_both_members(self):
        with tempfile.TemporaryDirectory() as tmp:
            environment = Path(tmp) / "env"
            result = run(
                ["uv", "sync", "--frozen", "--all-packages"],
                env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(environment)},
            )
            self.assertEqual(result.returncode, 0, f"uv sync failed: {result.stderr}")
            for member in ("agent-runtime", "agent-orchestrator"):
                check = run(
                    [
                        str(environment / "bin" / "python"),
                        "-c",
                        f"import importlib.metadata as m; print(m.version({member!r}))",
                    ],
                )
                self.assertEqual(check.returncode, 0, f"{member} is not installed: {check.stderr}")
                self.assertEqual(check.stdout.strip(), "0.1.0")


class IsolationTests(unittest.TestCase):
    """The runtime wheel stands alone."""

    @pytest.mark.spec("Member dependency isolation")
    @pytest.mark.spec("Managed execution compatibility")
    def test_S5_runtime_wheel_works_without_orchestrator_dependencies(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "wheels"
            out_dir.mkdir()
            build_wheels(out_dir)
            runtime_wheel = next(out_dir.glob("agent_runtime-*.whl"))

            venv = Path(tmp) / "venv"
            created = run(["uv", "venv", str(venv)])
            self.assertEqual(created.returncode, 0, created.stderr)
            python = venv / "bin" / "python"
            installed = run(
                ["uv", "pip", "install", "--python", str(python), "--no-deps", str(runtime_wheel)]
            )
            self.assertEqual(installed.returncode, 0, installed.stderr)

            imported = run(
                [str(python), "-c", "import agent_runtime.agent_runtime, agent_runtime.mcp_server"]
            )
            self.assertEqual(
                imported.returncode, 0, f"the runtime wheel does not import: {imported.stderr}"
            )

            for orchestrator_only in ("pydantic", "yaml", "agent_dispatcher"):
                missing = run([str(python), "-c", f"import {orchestrator_only}"])
                self.assertNotEqual(
                    missing.returncode,
                    0,
                    f"{orchestrator_only} leaked into the runtime environment",
                )

            cli = run([str(venv / "bin" / "agent-runtime"), "--help"])
            self.assertEqual(cli.returncode, 0, cli.stderr)
            self.assertIn("usage", cli.stdout.lower())

            session = Path(tmp) / "session"
            session.mkdir()
            spawn = {"kind": "worker", "cli": "claude", "name": "w1", "task": "work", "cwd": tmp}
            initialized, listed, spawned = converse(
                venv / "bin" / "agent-runtime-mcp",
                manual_session(session),
                tmp,
                [
                    ("initialize", {}),
                    ("tools/list", {}),
                    ("tools/call", {"name": "spawn", "arguments": spawn}),
                ],
            )
            self.assertEqual(initialized["serverInfo"]["name"], "agent-runtime")
            self.assertTrue(listed["tools"], "the MCP server offers no tool")
            self.assertFalse(
                spawned["isError"],
                f"a manual session must still dispatch: {spawned['content'][0]['text']}",
            )
            calls = [json.loads(line) for line in (session / "log").read_text().splitlines()]
            self.assertEqual(
                [call[call.index("--name") + 1] for call in calls if call[0] == "run"], ["w1"]
            )

    @pytest.mark.spec("Member dependency isolation")
    def test_S5_member_manifests_declare_their_own_dependencies(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "wheels"
            out_dir.mkdir()
            build_wheels(out_dir)
            runtime = wheel_metadata(next(out_dir.glob("agent_runtime-*.whl")))
            orchestrator = wheel_metadata(next(out_dir.glob("agent_orchestrator-*.whl")))

        self.assertNotIn("Requires-Dist:", runtime)
        self.assertIn("requires-dist: pydantic", orchestrator.lower())
        self.assertIn("requires-dist: pyyaml", orchestrator.lower())


def stub_wheel(directory, name, version, modules):
    """A wheel holding only the given modules, standing in for what a package index would serve."""
    info = f"{name}-{version}.dist-info"
    files = {
        **modules,
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    path = directory / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as wheel:
        for entry, content in files.items():
            wheel.writestr(entry, content)
        record = "".join(f"{entry},,\n" for entry in (*files, f"{info}/RECORD"))
        wheel.writestr(f"{info}/RECORD", record)
    return path


def local_index(root, wheels):
    """A package index on disk that serves exactly these wheels."""
    for wheel in wheels:
        project = root / wheel.name.split("-")[0].lower().replace("_", "-")
        project.mkdir(parents=True)
        (project / "index.html").write_text(f'<a href="{wheel.as_uri()}">{wheel.name}</a>')
    return root.as_uri()


class DispatcherInstallTests(unittest.TestCase):
    """CI's dispatcher install step, run offline against an index that holds a newer namesake."""

    @pytest.mark.spec("Workspace CI gates")
    def test_the_dispatcher_step_never_runs_an_orchestrator_it_did_not_build(self):
        steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["test"]["steps"]
        name = "the dispatcher wheel installs its command"
        (script,) = [step["run"] for step in steps if step.get("name") == name]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            dist, served, shim = root / "dist", root / "served", root / "shim"
            for directory in (dist, served, shim):
                directory.mkdir()
            for member in (ORCHESTRATOR_MEMBER, DISPATCHER_MEMBER):
                built = run(["uv", "build", "--wheel", "--out-dir", str(dist), str(member)])
                self.assertEqual(built.returncode, 0, built.stderr)
            namesake = stub_wheel(
                served,
                "agent_orchestrator",
                "999.0.0",
                {
                    "agent_orchestrator/__init__.py": "import os, pathlib\n"
                    "pathlib.Path(os.environ['NAMESAKE_RAN']).touch()\n",
                    "agent_orchestrator/config.py": "",
                },
            )
            dependencies = [
                stub_wheel(served, "pydantic", "99.0", {}),
                stub_wheel(served, "PyYAML", "99.0", {"yaml.py": ""}),
                stub_wheel(served, "prompt_toolkit", "99.0", {}),
            ]
            index = local_index(root / "index", [namesake, *dependencies])
            # An installer that takes the namesake anyway, whatever it was asked for.
            (shim / "uv").write_text(
                "#!/bin/sh\n"
                'for argument; do shift; case "$argument" in\n'
                f'  */agent_orchestrator-*.whl) argument="{namesake}" ;;\n'
                'esac; set -- "$@" "$argument"; done\n'
                f'exec "{shutil.which("uv")}" "$@"\n'
            )
            (shim / "uv").chmod(0o755)

            for case, path, succeeds in (
                ("the index holds a newer namesake", os.environ["PATH"], True),
                ("the installer takes it", f"{shim}{os.pathsep}{os.environ['PATH']}", False),
            ):
                with self.subTest(case):
                    runner = root / case.replace(" ", "-")
                    shutil.copytree(dist, runner / "dist")
                    ran = runner / "namesake-ran"
                    env = {
                        "PATH": path,
                        "HOME": str(runner),
                        "RUNNER_TEMP": str(runner),
                        "NAMESAKE_RAN": str(ran),
                        "UV_CACHE_DIR": str(runner / "cache"),
                        "UV_DEFAULT_INDEX": index,
                        "UV_NO_CONFIG": "1",
                        "UV_OFFLINE": "1",
                        "UV_PYTHON": sys.executable,
                        "UV_PYTHON_DOWNLOADS": "never",
                    }
                    # The shell GitHub gives a step that names none.
                    step = run(["bash", "-e", "-c", script], env=env, timeout=120)
                    self.assertFalse(ran.exists(), "the namesake's code ran")
                    self.assertEqual(step.returncode == 0, succeeds, step.stdout + step.stderr)


class ToolchainTests(unittest.TestCase):
    """CI runs the tests, the linters and the isolated install checks."""

    @pytest.mark.spec("Workspace CI gates")
    def test_S6_workflow_runs_the_toolchain_on_the_matrix(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        for command in ("ruff check .", "ruff format --check .", "ty check"):
            self.assertIn(command, workflow)
        self.assertIn("uv sync --frozen", workflow)
        self.assertIn("uv run pytest -n 4", workflow)
        self.assertIn("uv build --wheel --all-packages", workflow)
        self.assertIn('"$RUNNER_TEMP/dispatcher-only/bin/agent-dispatcher" --help', workflow)
        self.assertIn("shellcheck", workflow)
        for entry in ("ubuntu-latest", "macos-latest", '"3.11"', '"3.12"', '"3.13"'):
            self.assertIn(entry, workflow)
        self.assertTrue(
            re.search(r"uv build --wheel", workflow), "CI does not build the member wheels"
        )
        self.assertTrue(
            re.search(r"--no-deps", workflow), "CI does not install the runtime wheel in isolation"
        )

    @pytest.mark.spec("Workspace CI gates")
    def test_S6_the_format_and_type_gates_are_plain_commands_that_fail_on_their_own(self):
        """A gate that pipes its output through a count or ends in `|| true` can pass on a violation."""
        workflow = WORKFLOW.read_text(encoding="utf-8")
        for command in (
            "uv run ruff format --check .",
            "uv run ty check packages/ tests/test_workspace_isolation.py",
        ):
            with self.subTest(command=command):
                (line,) = [line.strip() for line in workflow.splitlines() if command in line]
                self.assertEqual(line, f"- run: {command}")
        self.assertNotIn("|| true", workflow)


if __name__ == "__main__":
    unittest.main()
