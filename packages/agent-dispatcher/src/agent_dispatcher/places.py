"""Where each step runs: one file of the operator's, outside every repository.

Triage reads text that anyone may have written, so it runs in its container. Planning and building
need the operator's own flow, tools and checkouts, so they run on this Mac, inside a sandbox that
opens only what this file names. A step whose place is missing or wrong does not start, and no step
moves to another place by itself.
"""

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import triage_routes
from .discovery import PreviewError

MACHINE = "mac"
# The one place each step was built for.
STEPS = {"triage": "container", "planning": "sandbox", "building": "sandbox"}
OPTIONS = ("tools", "folders", "copies", "sites", "local_ports")
# What no setting opens, in the home folder: where programs keep logins, and the agents' own files.
CLOSED = (
    ".agents",
    ".aws",
    ".azure",
    ".claude",
    ".claude.json",
    ".codex",
    ".config",
    ".docker",
    ".gnupg",
    ".kube",
    ".netrc",
    ".npmrc",
    ".pi",
    ".ssh",
    "Library/Application Support",
    "Library/Cookies",
    "Library/Keychains",
)
TOOL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
# A host, or every host under a name of at least two parts.
SITE = re.compile(r"(?:\*\.)?(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}")


class Refused(PreviewError):
    """The step has no usable place; what to change in the file."""


@dataclass(frozen=True)
class Place:
    """Where one step runs and, in a sandbox, what its commands may use beside their work folder."""

    kind: str
    machine: str = MACHINE
    tools: tuple[str, ...] = ()
    folders: tuple[Path, ...] = ()  # to read
    programs: tuple[Path, ...] = ()  # the folders its tools are started from
    copies: tuple[Path, ...] = ()  # each run gets a copy of its own to write to
    sites: tuple[str, ...] = ()
    local_ports: bool = False

    def record(self) -> dict:
        """What a run's record says of where it ran."""
        return {"place": self.kind, "machine": self.machine}


def path() -> Path:
    return triage_routes.defaults_path().with_name("places.yaml")


def place(step: str, repository: str) -> Place:
    """Where this step of this repository runs, or a refusal that says what to change."""
    steps, sandboxes = settings()
    if step not in steps:
        there = "" if path().exists() else "the file is not there yet and "
        raise Refused(
            f"{path()}: {there}{step} has no place yet — add under steps: {step}: sandbox"
        )
    if steps[step].kind != "sandbox":
        return steps[step]
    short = repository.rpartition("/")[2]
    for name in (repository.casefold(), short.casefold()):
        if name in sandboxes:
            return sandboxes[name]
    raise Refused(
        f"{path()}: {short} has no sandbox yet — add {short} under sandbox, with its tools and sites"
    )


def settings() -> tuple[dict[str, Place], dict[str, Place]]:
    """The place of each step that has one, and each repository's sandbox. The whole file is read,
    so that a mistake does not wait for the run that needs it."""
    try:
        said = yaml.safe_load(path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        said = {}
    except (OSError, UnicodeError) as error:
        raise Refused(f"{path()}: it cannot be read") from error
    except (yaml.YAMLError, ValueError, RecursionError) as error:
        raise Refused(f"{path()}: it is no valid YAML") from error
    try:
        said = _table("the file", said, ("steps", "sandbox"))
        steps = {"triage": Place("container")}
        for name, where in _table("steps", said.get("steps", {}), tuple(STEPS)).items():
            steps[name] = _step(name, where)
        sandboxes = {
            str(name).casefold(): _sandbox(f"sandbox: {name}", options)
            for name, options in _table("sandbox", said.get("sandbox", {})).items()
        }
    except Refused as error:
        raise Refused(f"{path()}: {error}") from None
    return steps, sandboxes


def _table(where: str, said, names: tuple[str, ...] = ()) -> dict:
    if not isinstance(said, dict):
        raise Refused(f"{where} must list {', '.join(names) or 'repositories'} by name")
    if names and (unknown := [str(name) for name in said if name not in names]):
        raise Refused(f"{where}: {', '.join(unknown)} is unknown — use {', '.join(names)}")
    return said


def _step(name: str, where) -> Place:
    kind, _, machine = str(where).partition(" on ")
    if kind != STEPS[name]:
        raise Refused(f"steps: {name} runs only in a {STEPS[name]} — write {name}: {STEPS[name]}")
    if (machine or MACHINE) != MACHINE:
        raise Refused(
            f"steps: {name} cannot run on {machine} yet: Dispatcher starts work only on this Mac — "
            f"write {name}: {kind}"
        )
    return Place(kind)


def _sandbox(where: str, said) -> Place:
    options = _table(where, said, OPTIONS)
    for name in OPTIONS[:-1]:
        listed = options.get(name, [])
        if not isinstance(listed, list) or not all(isinstance(value, str) for value in listed):
            raise Refused(f"{where}: {name} must be a list, such as {name}: [one, two]")
    ports = options.get("local_ports", False)
    if not isinstance(ports, bool):
        raise Refused(f"{where}: local_ports must be true or false")
    for site in options.get("sites", []):
        if not SITE.fullmatch(site) or (site.startswith("*.") and site.count(".") < 2):
            raise Refused(f"{where}: sites: {site} is no host name, such as pub.dev or *.pub.dev")
    folders = [_folder(f"{where}: folders", name) for name in options.get("folders", [])]
    programs = []
    for name in options.get("tools", []):
        for program in _tool(f"{where}: tools", name):
            if program.is_relative_to(_home()):  # the rest of this Mac can be read as it is
                folders.append(_own_folder(program))
            programs.append(program.parent)
    outside = [folder for folder in programs if folder.is_relative_to(_home())]
    return Place(
        "sandbox",
        tools=tuple(options.get("tools", [])),
        folders=_whole(folders),
        programs=tuple(dict.fromkeys(outside)),
        copies=tuple(_folder(f"{where}: copies", name) for name in options.get("copies", [])),
        sites=tuple(options.get("sites", [])),
        local_ports=ports,
    )


def _home() -> Path:
    return Path.home().resolve()


def _wide(folder: Path) -> bool:
    """Whether opening this folder would open more than a tool: the home folder, or a login."""

    def plain(path: Path) -> Path:  # this Mac's disk does not tell .SSH from .ssh
        return Path(str(path).casefold())

    asked, home = plain(folder), plain(_home())
    closed = [plain(_home() / name) for name in CLOSED]
    return any(name.is_relative_to(asked) for name in (home, home / ".local", *closed)) or any(
        asked.is_relative_to(name) for name in closed
    )


def _folder(where: str, said: str) -> Path:
    if not said.startswith(("/", "~/")) and said != "~":
        raise Refused(f"{where}: {said} must start with / or ~/")
    folder = Path(said).expanduser().resolve()
    if _wide(folder):
        raise Refused(f"{where}: {said} would open too much — name the one folder the tests need")
    if not folder.is_dir():
        raise Refused(f"{where}: {said} is no folder on this Mac")
    return folder


def _tool(where: str, name: str) -> tuple[Path, ...]:
    """The program as it is started, and the file it leads to where that is another one."""
    found = shutil.which(name) if TOOL.fullmatch(name) else None
    if found and Path(found).resolve().name == "mise" != name:
        # A shim is the version manager itself, which would need its own settings to start the tool.
        asked = [str(Path(found).resolve()), "which", name]
        said = subprocess.run(asked, capture_output=True, text=True, timeout=20)
        found = said.stdout.strip() if said.returncode == 0 else None
    if not found:
        raise Refused(f"{where}: {name} is not installed on this Mac")
    started = Path(found).parent.resolve() / Path(found).name
    led = started.resolve()
    inside = led.is_relative_to(_own_folder(started))
    return (started,) if inside else (started, led)


def _own_folder(program: Path) -> Path:
    """The folder the program was installed in, or its file alone where it shares one with others."""
    installed = next((up.parent for up in program.parents if up.name == "bin"), None)
    return program if installed is None or _wide(installed) else installed


def _whole(folders: list[Path]) -> tuple[Path, ...]:
    """Each folder once, without the ones that lie in another."""
    kept = dict.fromkeys(folders)
    return tuple(
        folder
        for folder in kept
        if not any(folder != other and folder.is_relative_to(other) for other in kept)
    )


def report() -> dict:
    steps, sandboxes = settings()
    return {
        "file": str(path()),
        "steps": {name: steps[name].record() if name in steps else None for name in STEPS},
        "sandbox": {
            name: {
                "folders": [str(folder) for folder in place.folders],
                "copies": [str(folder) for folder in place.copies],
                "sites": list(place.sites),
                "local_ports": place.local_ports,
            }
            for name, place in sandboxes.items()
        },
    }


def render(said: dict) -> str:
    lines = [f"Settings: {said['file']}", ""]
    for name, where in said["steps"].items():
        runs = f"{where['place']} on {where['machine']}" if where else "not set, so it cannot start"
        lines.append(f"{name:<10} {runs}")
    for name, opened in said["sandbox"].items():
        lines += ["", f"{name} in the sandbox"]
        lines.append(f"  Reads         {', '.join(opened['folders']) or 'only its work folder'}")
        if opened["copies"]:
            lines.append(f"  Own copy of   {', '.join(opened['copies'])}")
        lines.append(f"  Sites         {', '.join(opened['sites']) or 'none'}")
        lines.append(f"  Local ports   {'open' if opened['local_ports'] else 'closed'}")
    return "\n".join(lines)
