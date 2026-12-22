"""The agent-runtime CLI tests' shared paths and markers; pytest does not collect this module."""

import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "server" / "agent_runtime.py"
BIN = SCRIPT


def cli_with_process_table(executable, *args, ps=None, python=sys.executable):
    """Run an entry point with explicit test-only process evidence, never a production env switch.

    `python` is the interpreter of the environment that installed `executable`."""
    setup = (
        "runtime.ps_entry = lambda _pid: (1, '/bin/sh')"
        if ps is None
        else f"runtime.PS_EXECUTABLE = {str(ps)!r}"
    )
    bootstrap = (
        "import runpy, sys\nfrom agent_runtime import agent_runtime as runtime\n"
        + setup
        + "\nscript = sys.argv.pop(1)\nsys.argv[0] = script\n"
        "runpy.run_path(script, run_name='__main__')\n"
    )
    return [str(python), "-B", "-c", bootstrap, str(executable), *args]


# A generation whose process is gone: no process carries that pid, so the row is provably dead.
DEAD_GENERATION = "999999999:Wed Nov  4 10:00:00 2026"
