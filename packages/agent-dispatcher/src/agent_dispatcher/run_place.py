"""Open a place for one run: its folders, a home of its own for its commands, and the sandbox.

The operator's settings (places.py) say what a repository's sandbox opens; this makes it for one run.
Commands get an empty home folder, so that every tool keeps its caches and settings in the run's own
and finds none of the operator's. The sandbox itself is a pinned release that the operator installs
with one command, outside every folder a run can write to.
"""

import ctypes
import json
import os
import re
import shutil
import subprocess
from importlib import resources
from pathlib import Path

from . import places
from .places import Refused

RELEASE = "0.0.84"
CLI = Path("node_modules/@anthropic-ai/sandbox-runtime/dist/cli.js")
FILES = ("package.json", "package-lock.json")
PREPARE = "agent-dispatcher places --prepare"
# Nobody is there to answer a prompt, and Node takes the sandbox's way out only when told to.
VARIABLES = {"CI": "true", "NODE_USE_ENV_PROXY": "1", "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0"}
# Where a tool finds the run's copy of what it downloaded before. Dart cannot check a site's
# certificate in the sandbox: that takes a service of this Mac through which data could leave.
CACHES = {".pub-cache": "PUB_CACHE"}
# What a copied tool needs once, to find that cache where it is now. Flutter would ask the network.
SETTLE = {
    "flutter": "cd packages/flutter_tools && "
    "../../bin/cache/dart-sdk/bin/dart pub get --offline --example"
}
SCRATCH = ("home", "tmp", "copies")
RUN = re.compile(r"[a-z0-9][a-z0-9-]{0,80}")


def _root(variable: str, usual: str) -> Path:
    root = Path(os.environ.get(variable) or Path.home() / usual)
    if not root.is_absolute():
        raise Refused(f"{variable} must be an absolute path")
    return root / "agent-dispatcher"


def _node() -> Path:
    """The Node that runs the sandbox: the operator's own, wherever the version manager keeps it."""
    return places._tool("the sandbox", "node")[-1]


def installed() -> Path:
    return _root("XDG_DATA_HOME", ".local/share") / "sandbox" / RELEASE


def sandbox() -> list[str]:
    """The command that runs another one in the sandbox, or how to install it."""
    folder = installed()
    try:
        found = json.loads((folder / CLI).parents[1].joinpath("package.json").read_bytes())[
            "version"
        ]
    except (OSError, ValueError, KeyError):
        found = None
    if found != RELEASE:
        raise Refused(f"the sandbox is not installed — run: {PREPARE}")
    return [str(_node()), str(folder / CLI)]


def prepare() -> Path:
    """Install the sandbox's pinned release, each file checked against the hash in the lock file."""
    folder = installed()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in FILES:
        pinned = resources.files("agent_dispatcher").joinpath("sandbox", name).read_bytes()
        (folder / name).write_bytes(pinned)
    npm = places._tool("the sandbox", "npm")[0]
    said = subprocess.run(
        [str(npm), "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
        cwd=folder,
        env={**os.environ, "PATH": f"{_node().parent}{os.pathsep}{os.environ.get('PATH', '')}"},
        capture_output=True,
        text=True,
        timeout=300,
    )
    if said.returncode:
        raise Refused(f"the sandbox could not be installed: {said.stderr.strip()[-300:]}")
    sandbox()
    return folder


def folder(run: str) -> Path:
    if not RUN.fullmatch(run):
        raise Refused(f"{run!r} is no run's name")
    return _root("XDG_STATE_HOME", ".local/state") / "places" / run


def create(name: str, step: str, repository: str, work: list[Path]) -> Path:
    """Open this run's place and return its file. `work` is every folder it may change."""
    where = places.place(step, repository)
    if where.kind != "sandbox":
        raise Refused(f"{step} runs in a {where.kind}, which opens no folder of this Mac")
    try:
        from agent_runtime import place
    except ImportError as error:
        raise Refused(f"the installed runtime has no place for {step}; update it") from error
    command = sandbox()
    own = folder(name)
    if own.exists():
        raise Refused(f"{name} has a place already: {own}")
    # Short names, side by side: a tool's socket in `tmp` must stay under this Mac's 104 characters.
    home, temporary, copied = (own / name for name in SCRATCH)
    for each in (home, temporary, copied):
        each.mkdir(parents=True, mode=0o700)
    (home / ".gitconfig").write_text(_git_identity(), encoding="utf-8")
    copies = [_copied(source, copied) for source in where.copies]
    programs = [*(each / "bin" for each in copies if (each / "bin").is_dir()), *where.programs]
    caches = {CACHES[each.name]: str(each) for each in copies if each.name in CACHES}
    try:
        file = place.create(
            own / "place",
            sandbox=command,
            work=work,
            scratch=[home, temporary, copied],
            read=where.folders,
            programs=programs,
            sites=where.sites,
            local_ports=where.local_ports,
            variables={"HOME": str(home), "TMPDIR": str(temporary), **VARIABLES, **caches},
        )
    except place.PlaceError as error:
        raise Refused(str(error)) from error
    for copy in copies:
        if caches and copy.name in SETTLE:
            said = run(file, SETTLE[copy.name], copy)
            if said.returncode:
                raise Refused(f"copies: {copy.name} does not start: {said.stdout.strip()[-300:]}")
    return file


def run(file: Path, command: str, folder: Path, timeout: int = 120) -> subprocess.CompletedProcess:
    """Run one command of Dispatcher's own in a run's place, as its agents' commands run."""
    said = json.loads(file.read_bytes())
    return subprocess.run(
        [*said["sandbox"], "-c", f". '{said['shell']}'\n{command}"],
        cwd=folder,
        env={**said["environment"], "TMPDIR": "/tmp"},  # the sandbox's own socket: a short path
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
    )


def close(run: str) -> None:
    """Drop what only the run needed; its place's settings stay as a record of what was open."""
    for name in SCRATCH:
        shutil.rmtree(folder(run) / name, ignore_errors=True)


def _git_identity() -> str:
    """The operator's name for commits, and nothing else of their Git settings."""
    lines = ["[user]"]
    for name in ("name", "email"):
        asked = ["git", "config", "--global", f"user.{name}"]
        said = subprocess.run(asked, capture_output=True, text=True, timeout=20).stdout.strip()
        if said:
            lines.append(f"\t{name} = {json.dumps(said, ensure_ascii=False)}")
    return "\n".join([*lines, ""])


def _copied(source: Path, into: Path) -> Path:
    """A copy the run may write to. On this Mac's disk it takes no space until something changes."""
    copy = into / source.name
    if copy.exists():
        raise Refused(f"copies: two folders are named {source.name} — a run can copy only one")
    clone = getattr(ctypes.CDLL(None), "clonefile", None)
    if clone and clone(os.fsencode(source), os.fsencode(copy), 0) == 0:
        return copy
    try:  # another disk, or another system: file by file
        shutil.copytree(source, copy, symlinks=True)
    except (OSError, shutil.Error) as error:
        raise Refused(f"copies: {source} could not be copied") from error
    return copy
