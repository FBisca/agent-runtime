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

FOLDER, MOST, UNFINISHED = "records", 3, 12
PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
OBEYED = ("agents.md", "claude.md", "skill.md")  # what an agent that works there takes for orders


def read(folder: Path, whole: bool = True) -> dict[str, str]:
    """The texts the planner left beside its plan, by the path each gets. One that cannot be written
    down is refused; without `whole`, for a plan that is not finished, it is left out."""
    top, found = folder / FOLDER, {}
    if top.is_symlink():
        if whole:
            raise Refused(f"{FOLDER} must be a folder of its own, not a link")
        return found
    for at, folders, names in os.walk(top):
        for name in sorted((*names, *(x for x in folders if Path(at, x).is_symlink()))):
            path = Path(at, name).relative_to(top).as_posix()
            try:
                found[path] = _record(Path(at, name), path)
            except Refused:
                if whole:
                    raise
            if len(found) > (MOST if whole else UNFINISHED):
                if whole:
                    raise Refused(
                        f"{FOLDER} holds more than {MOST} files; keep what the plan rests on"
                    )
                return found
    return dict(sorted(found.items()))


def _record(file: Path, path: str) -> str:
    from . import planning

    if not all(map(PART.fullmatch, path.split("/"))) or file.suffix != ".md":
        raise Refused(f"{FOLDER}/{path}: only Markdown with a plain name can be written down")
    if file.name.casefold() in OBEYED:
        raise Refused(f"{FOLDER}/{path}: what agents obey is no record; make it a ticket")
    text = planning._text(file)
    plan_check._require_text(f"{FOLDER}/{path}", text)
    return text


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
