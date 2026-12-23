"""The issue queue of this machine's workspace, read from GitHub only when asked."""

import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from agent_orchestrator import config

from .discovery import PreviewError, config_refusal, read, snapshot, workspace_checkouts
from .queue import preview

NO_WORKSPACE = (
    "no workspace lists its repositories — in a plans repository's .orchestrate/config.yaml, "
    "which holds only `repos`, map each code repository's folder name to its path, then run "
    "the command again"
)


def report(cwd: Path) -> dict:
    workspace, refusal = find_workspace(cwd)
    if workspace is None:
        return {"queue": None, "way_out": refusal or NO_WORKSPACE}
    proposal = preview(snapshot(workspace_checkouts(workspace)))
    counts = Counter(row["step"] for row in proposal["rows"])
    return {
        "queue": {
            "workspace": str(workspace),
            "next": proposal["first_candidate"],
            "by_step": dict(sorted(counts.items())),
        },
        "way_out": None,
    }


def find_workspace(cwd: Path) -> tuple[Path | None, str | None]:
    """The first checkout the machine knows whose config maps repositories, and the first config refusal.

    Known means the folder the command runs in, an open terminal's folder, or a folder a run ledger
    names. A folder that is no checkout is skipped; a checkout whose config cannot be read is
    named in the refusal, so the operator can fix it.
    """
    checkouts: list[Path] = []
    folders = [str(cwd), *terminal_folders(), *ledger_folders(Path.home())]
    for folder in folders:
        checkout = checkout_of(folder)
        if checkout is not None and checkout not in checkouts:
            checkouts.append(checkout)
    refusal = None
    for checkout in checkouts:
        try:
            mapped = config.load(checkout).repos
        except (config.ConfigError, OSError) as error:
            refusal = refusal or config_refusal(checkout, error)
            continue
        if mapped:
            return checkout, None
    return None, refusal


def terminal_folders() -> list[str]:
    try:
        rows = json.loads(read(["hc", "ls", "--all", "--json"], Path.home())).get("terminals", [])
    except (PreviewError, ValueError, AttributeError):
        # Terminals are one place to look, not the only one: the ledgers still answer without them.
        return []
    return [row["cwd"] for row in rows if isinstance(row, dict) and isinstance(row.get("cwd"), str)]


def ledger_folders(home: Path) -> Iterator[str]:
    for ledger in sorted((home / ".local" / "state" / "orchestrate").glob("*/*.json")):
        try:
            data = json.loads(ledger.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            continue
        yield from named_paths(data)


def named_paths(node) -> Iterator[str]:
    """The checkout and plan paths a ledger records, at any depth."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("checkout", "plan") and isinstance(value, str):
                yield value
            else:
                yield from named_paths(value)
    elif isinstance(node, list):
        for item in node:
            yield from named_paths(item)


def checkout_of(folder: str) -> Path | None:
    path = Path(folder)
    if not path.is_dir():
        # A plan is named by its file; the folder that holds the file is what git can ask about.
        path = path.parent
    if not path.is_dir():
        return None
    try:
        return Path(read(["git", "rev-parse", "--show-toplevel"], path)).resolve()
    except PreviewError:
        return None
