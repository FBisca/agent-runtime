"""What became of each concern the reviewer raised about a plan.

The planner settles what needs no choice of the owner before they see the plan, and the reviewer says
whether it did. What is still open goes into the brief, for the agents that build the plan and those
that review the work. The concerns themselves stay on the run's board, as they were raised.
"""

import json
import re
from pathlib import Path

from . import interactive_result, triage_evidence

TITLE = "Open concerns"
SECTION = re.compile(rf"^## {TITLE}[ \t]*\n.*?(?=^#{{1,6}} |^---[ \t]*$|\Z)", re.M | re.S)
LOG = re.compile(r"^#+ Decision log[ \t]*$", re.M)
CHOICE = "It needs the owner's choice."  # why one is open that nobody may settle for them
OPEN = """Another agent raised these about the plan, and they are not settled. If one turns out to be true of the \
work of your ticket, settle it there and say so in your report. If it needs more than your ticket, report \
it and build nothing for it.
"""
ASKED = """The owner was asked about these. A plan that is built as it stands leaves them as they are: build \
nothing for them.
"""


def keep(folder: Path, came: dict[str, dict]) -> None:
    """Keep what became of these: by the concern's number, whether it is `settled`, `how` the planner
    says it did, and `why` the reviewer agrees or does not."""
    interactive_result._note(folder / "concerns.json", came, "what became of the concerns")


def rows(folder: Path, board: dict | None) -> list[dict]:
    """The board's concerns, each with what `came` of it; None for one that nobody tried to settle."""
    try:
        kept = json.loads((folder / "concerns.json").read_bytes())
    except (OSError, ValueError):
        kept = {}
    kept = kept if isinstance(kept, dict) else {}
    found = []
    for row in board["concerns"] if board else ():
        came = kept.get(row["id"])
        whole = isinstance(came, dict) and isinstance(came.get("settled"), bool)
        whole = whole and all(isinstance(came.get(name), str) for name in ("how", "why"))
        found.append({**row, "came": came if whole else None})
    return found


def settled(row: dict) -> bool:
    return bool(row.get("came") and row["came"]["settled"])


def unasked(rows: list[dict], card: dict | None) -> list[dict]:
    """Those that the plan's card does not ask the owner about."""
    asked = {each["id"] for each in card["asks"]} if card else set()
    return [row for row in rows if row["id"] not in asked]


def summary(rows: list[dict]) -> str:
    """What the owner reads of those they are not asked about, once the planner tried; or ""."""
    if not rows or not any(row.get("came") for row in rows):
        return ""
    left, many = sum(1 for row in rows if not settled(row)), len(rows)
    concerns = f"{many} concern{'' if many == 1 else 's'}"
    if not left:
        return f"Another agent raised {concerns}: {'settled' if many == 1 else 'all settled'}."
    open_ = "still open" if many == 1 else f"{left} still open"
    return f"Another agent raised {concerns}: {open_}. The agents that build it are told."


def owners(row: dict, card: dict | None) -> bool:
    """Whether only the owner may settle this one: they were asked, or could not be."""
    return not unasked([row], card) or (row.get("came") or {}).get("why") == CHOICE


def without(brief: str) -> str:
    """The brief as its planner wrote it."""
    return SECTION.sub("", brief)


def in_brief(brief: str, rows: list[dict], card: dict | None) -> str:
    """The brief with what is still open, right before its decisions, which every agent reads."""
    brief, parts = without(brief), []
    left = [row for row in rows if not settled(row)]
    for says, theirs in ((OPEN, False), (ASKED, True)):
        lines = []
        for row in (each for each in left if owners(each, card) is theirs):
            why = "" if theirs else (row.get("came") or {}).get("why", "")
            said = f"{row['concern']} Suggested: {row['suggestion']} {why}".rstrip()
            lines.append(f"- {row['id']}, about {row['about']}: {said}")
        parts += [says, *lines, ""] if lines else []
    if not parts:
        return brief
    section = "\n".join([f"## {TITLE}", *parts, ""])
    at = LOG.search(brief)
    return f"{brief[: at.start()]}{section}{brief[at.start() :]}" if at else f"{brief}\n{section}"


def plain(text) -> str:
    """One sentence an agent said, or "" for what may hold a secret."""
    from .planning import _line

    said = _line(text) if isinstance(text, str) else ""
    return "" if triage_evidence.SENSITIVE_TEXT.search(said) else said
