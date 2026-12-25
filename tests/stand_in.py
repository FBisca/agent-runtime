"""A stand-in program's own script, run in this process: starting Python costs more than most of them do."""

import builtins
import io
import subprocess
import sys
import traceback
from functools import partial
from types import SimpleNamespace


def ran(script, command):
    """What `subprocess.run(command, capture_output=True)` returns, had `command[0]` been `script`."""
    said, complained, code = io.StringIO(), io.StringIO(), 0
    argv = [str(part) for part in command]
    own = SimpleNamespace(argv=argv, exit=sys.exit, stdout=said, stderr=complained)

    def imported(name, *rest):
        return own if name == "sys" else __import__(name, *rest)

    given = {**vars(builtins), "__import__": imported, "print": partial(print, file=said)}
    try:
        exec(script, {"__name__": "__main__", "__file__": argv[0], "__builtins__": given})
    except SystemExit as ended:
        code = ended.code or 0
        if isinstance(code, str):
            complained.write(code)
            code = 1
    except Exception:  # a program that crashes has failed, and whoever started it goes on
        complained.write(traceback.format_exc())
        code = 1
    out, err = (text.getvalue().encode() for text in (said, complained))
    return subprocess.CompletedProcess(command, code, out, err)
