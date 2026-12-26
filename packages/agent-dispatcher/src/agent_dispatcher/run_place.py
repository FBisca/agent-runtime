"""Open a place for one run: its folders, a home of its own for its commands, and the sandbox.

The operator's settings (places.py) say what a repository's sandbox opens; this makes it for one run.
Commands get an empty home folder, so that every tool keeps its caches and settings in the run's own
and finds none of the operator's. The sandbox itself is a pinned release that the operator installs
with one command, outside every folder a run can write to.
"""

import ctypes
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import replace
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
CACHES = {".pub-cache": "PUB_CACHE", "mongodb-binaries": "MONGOMS_DOWNLOAD_DIR"}
# What a copied tool needs once, to find that cache where it is now. Flutter would ask the network.
SETTLE = {
    "flutter": "cd packages/flutter_tools && "
    "../../bin/cache/dart-sdk/bin/dart pub get --offline --example"
}
# Flutter also asks the network before each command it runs, for news about its packages. This stands
# before the copied one, and takes them from the cache.
OFFLINE = """#!/bin/sh
flutter="{program}"
case "$1" in
pub)
  case "$2" in
  get | add | remove | upgrade | downgrade) exec "$flutter" "$@" --offline ;;
  esac
  ;;
analyze | build | run | test)
  if [ -f pubspec.yaml ] && ! [ .dart_tool/package_config.json -nt pubspec.yaml ]; then
    "$flutter" pub get --offline || exit
  fi
  command="$1"
  shift
  if [ "$command" = build ]; then
    case "$1" in
    aar | apk | appbundle | bundle | ios | ios-framework | ipa | swift-package | web) ;;
    *) exec "$flutter" build "$@" ;;
    esac
    command="$1"
    shift
    exec "$flutter" build "$command" --no-pub "$@"
  fi
  exec "$flutter" "$command" --no-pub "$@"
  ;;
esac
exec "$flutter" "$@"
"""
# MongoDB makes a socket in this Mac's shared `/tmp` unless it is told not to.
MONGOD = '#!/bin/sh\nexec "{program}" --nounixsocket "$@"\n'
SCRATCH = ("home", "tmp", "copies")
# What the sandbox itself is started with: some programs it starts by name, outside itself.
OUTER = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": "/tmp"}  # its socket needs a short one
ENGINE = "engine"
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


def create(
    name: str,
    step: str,
    repository: str,
    work: list[Path],
    read: Sequence[Path] = (),
    team: bool = True,
    hands_in: Path | None = None,
) -> Path:
    """Open this run's place and return its file. `work` is every folder it may change and start an
    agent in, and `read` what it may read beside the settings' folders. An agent without a `team`
    gets no tools to reach others; what it hands in goes to `hands_in`. A refusal leaves nothing."""
    where = places.place(step, repository)
    if where.kind != "sandbox":
        raise Refused(f"{step} runs in a {where.kind}, which opens no folder of this Mac")
    try:
        from agent_runtime import place  # noqa: F401 - asked here, before anything is made
    except ImportError as error:
        raise Refused(f"the installed runtime has no place for {step}; update it") from error
    if step == "planning":  # a plan is written from text, without the tools that need a copy
        where = replace(where, copies=())
    command = sandbox()
    own = folder(name)
    own.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        own.mkdir(mode=0o700)
    except FileExistsError:
        raise Refused(f"{name} has a place already: {own}") from None
    try:
        return _created(own, where, command, work, read, team, hands_in)
    except BaseException:
        _removed(own)
        raise


def _created(  # noqa: PLR0913 - what `create` was asked for
    own: Path,
    where: places.Place,
    command: list[str],
    work: list[Path],
    read: Sequence[Path],
    team: bool,
    hands_in: Path | None,
) -> Path:
    from agent_runtime import place

    # Short names, side by side: a tool's socket in `tmp` must stay under this Mac's 104 characters.
    home, temporary, copied = (own / name for name in SCRATCH)
    for each in (home, temporary, copied):
        each.mkdir(parents=True, mode=0o700)
    (home / ".gitconfig").write_text(_git_identity(), encoding="utf-8")
    copies = [_copied(each, copied) for each in where.copies]
    engine = _engine(own / ENGINE)
    for each in copies:
        if each.name == "flutter":
            _program(engine / "flutter", OFFLINE.format(program=each / "bin" / "flutter"))
        for server in each.glob("mongod-*") if each.name == "mongodb-binaries" else ():
            real = server.rename(server.with_name(f"real-{server.name}"))
            _program(server, MONGOD.format(program=real))
    programs = [
        engine,
        *(each / "bin" for each in copies if (each / "bin").is_dir()),
        *where.programs,
    ]
    caches = {CACHES[each.name]: str(each) for each in copies if each.name in CACHES}
    for each in work:
        if (each / ".git").is_dir():
            place.quiet(each)
    try:
        file = place.create(
            own / "place",
            sandbox=command,
            work=work,
            scratch=[home, temporary, copied],
            read=[*where.folders, *read, engine, *_python()],
            programs=programs,
            sites=where.sites,
            local_ports=where.local_ports,
            variables={
                "HOME": str(home),
                "TMPDIR": str(temporary),
                "TMPPREFIX": str(temporary / "zsh"),  # where a shell keeps the text of a heredoc
                **VARIABLES,
                **caches,
            },
            team=team,
            hands_in=hands_in,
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
    return run_in(json.loads(file.read_bytes()), command, folder, timeout)


def run_in(said: dict, command: str, folder: Path, timeout: int) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            [*said["sandbox"], "-c", f". '{said['shell']}'\n{command}"],
            cwd=folder,
            env={**said["environment"], **OUTER},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        raise Refused(f"a command took longer than {timeout} seconds: {command[:200]}") from error


def close(run: str) -> None:
    """Drop what only the run needed; its place's settings stay as a record of what was open."""
    for name in (*SCRATCH, ENGINE):
        _removed(folder(run) / name)


def _removed(folder: Path) -> None:
    """Remove a folder of the run's own, also where a tool made parts of it read-only."""

    def opened(remove, path, _error):
        for each in (os.path.dirname(path), path):
            if not os.path.islink(each):
                os.chmod(each, 0o700)
        remove(path) if remove in (os.unlink, os.rmdir) else shutil.rmtree(path)

    if folder.exists():
        try:
            shutil.rmtree(folder, onerror=opened)
        except OSError as error:
            raise Refused(f"{folder} could not be removed: {error}") from error


def _engine(folder: Path) -> Path:
    """A folder with this Dispatcher's own plan checker, so that agents run the same one."""
    folder.mkdir(mode=0o700)
    checker = f'#!/bin/sh\nexec "{sys.executable}" -I -m agent_orchestrator "$@"\n'
    _program(folder / "agent-orchestrator", checker)
    return folder


def _program(file: Path, text: str) -> None:
    file.write_text(text, encoding="utf-8")
    file.chmod(0o700)


def _python() -> list[Path]:
    """What that checker is started from: its environment, its Python, and its source beside them."""
    found = importlib.util.find_spec("agent_orchestrator")
    assert found is not None and found.origin is not None
    return [Path(sys.prefix), Path(sys.base_prefix), Path(found.origin).parents[1]]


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
