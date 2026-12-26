"""Tell Claude that the copies a run made for itself are trusted.

Claude asks a person once for each repository, also for a copy, and an agent that opens there waits at
that question for good. The owner approved the run and the run made the copy, so it answers for its own
copies and for no other folder. Claude keeps the answer in the file this writes, by the folder of the
main checkout, and it holds for every worktree of it:
https://code.claude.com/docs/en/permissions#what-runs-before-you-trust-a-folder
"""

import contextlib
import json
import os
import tempfile
import time
from collections.abc import Generator
from pathlib import Path

from .places import Refused

ACCEPTED = "hasTrustDialogAccepted"
# Claude's own lock on that file is a folder beside it, which its holder touches while it writes.
STALE_SECONDS = 10
WAIT_SECONDS = 15


def trust(*folders: Path) -> None:
    file = _file()
    if not file.exists():  # Claude was never set up here, and says so itself
        return
    with _locked(file):
        try:
            said = json.loads(file.read_bytes())
            projects = said.setdefault("projects", {})
            new = [str(f) for f in folders if not projects.get(str(f), {}).get(ACCEPTED)]
            for each in new:
                projects.setdefault(each, {})[ACCEPTED] = True
        except (OSError, ValueError, AttributeError) as error:
            raise Refused(f"{file} cannot be read, so Claude would ask about the copy") from error
        if new:
            _write(file, said)


def _file() -> Path:
    own = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(own or Path.home(), ".claude.json").resolve()


@contextlib.contextmanager
def _locked(file: Path) -> Generator[None]:
    lock, until = Path(f"{file}.lock"), time.monotonic() + WAIT_SECONDS
    while True:
        try:
            lock.mkdir()
            break
        except FileExistsError:
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > STALE_SECONDS:
                    lock.rmdir()
                    continue
            if time.monotonic() > until:
                raise Refused(f"{file} is in use; try again") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock.rmdir()


def _write(file: Path, said: dict) -> None:
    """In one step, so that a Claude that reads it meanwhile finds it whole."""
    descriptor, name = tempfile.mkstemp(dir=file.parent, prefix=f"{file.name}.dispatcher-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(said, stream, indent=2)  # escaped: half an emoji cannot be written as it is
        os.chmod(name, file.stat().st_mode & 0o777)
        os.replace(name, file)
    except BaseException:
        os.unlink(name)
        raise
