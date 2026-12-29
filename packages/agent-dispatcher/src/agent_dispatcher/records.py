"""What the approval of a plan also writes down: new texts for the plans repository, such as the decision
that the plan rests on. They stand in the plan's own pull request, so its owner approves both at once and
no step of the build is left to them for it.

The planner puts each under `records/` in the plan's folder, at the path it gets in that repository.
"""

import os
import re
from pathlib import Path

from . import plan_check, triage_consent
from .plan_check import Refused

FOLDER, MOST = "records", 3
PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
OBEYED = ("agents.md", "claude.md", "skill.md")  # what an agent that works there takes for orders


def read(folder: Path) -> dict[str, str]:
    """The texts the planner left beside its plan, by the path each gets."""
    from . import planning

    found, top = {}, folder / FOLDER
    if top.is_symlink():
        raise Refused(f"{FOLDER} must be a folder of its own, not a link")
    for at, folders, names in os.walk(top):
        for name in (*names, *(each for each in folders if Path(at, each).is_symlink())):
            file = Path(at, name)
            path = file.relative_to(top).as_posix()
            parts = path.split("/")
            if not all(map(PART.fullmatch, parts)) or not name.endswith(".md"):
                raise Refused(
                    f"{FOLDER}/{path}: only Markdown with a plain name can be written down"
                )
            if name.casefold() in OBEYED:
                raise Refused(f"{FOLDER}/{path}: what agents obey is no record; make it a ticket")
            if len(found) == MOST:
                raise Refused(f"{FOLDER} holds more than {MOST} files; keep what the plan rests on")
            found[path] = planning._text(file)
            plan_check._require_text(f"{FOLDER}/{path}", found[path])
    return dict(sorted(found.items()))


def fit(found: dict[str, str], top: Path, plans: Path) -> None:
    """Refuse what the plans repository at `top` has already, or keeps for plans."""
    for path in found:
        if (top / path).resolve().is_relative_to(plans.resolve()):
            raise Refused(
                f"{FOLDER}/{path}: that folder is for plans; choose where decisions stand"
            )
        if (top / path).exists():
            raise Refused(
                f"{FOLDER}/{path}: it exists already; only a new file can be written down"
            )


def keep(folder: Path, found: dict[str, str]) -> None:
    """Put these in this folder in place of what an earlier version of the plan had there."""
    from . import run_place

    run_place._removed(folder / FOLDER)
    for path, text in found.items():
        file = folder / FOLDER / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")


def kept(folder: Path) -> dict[str, str]:
    """What `keep` left there."""
    top = folder / FOLDER
    files = sorted(each for each in top.rglob("*.md") if each.is_file())
    return {each.relative_to(top).as_posix(): each.read_text(encoding="utf-8") for each in files}


def titles(folder: Path) -> list[str]:
    """What each is called, for the owner to know what else they approve."""
    found = []
    for path, text in kept(folder).items():
        heads = (line.lstrip("# ") for line in text.splitlines() if line.startswith("# "))
        found.append(triage_consent.inert(next(heads, "") or path))
    return found
