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
    workspace, refusals = find_workspace(cwd)
    if workspace is None:
        return {"queue": None, "way_out": way_out(refusals)}
    from . import interactive_result, issue_list  # which import modules that import this one

    issues = snapshot(workspace_checkouts(workspace))
    proposal = preview(issues, investigated=interactive_result.investigated())
    counts = Counter(row["step"] for row in proposal["rows"])
    triage = next((row for row in proposal["rows"] if row["step"] == "triage"), None)
    return {
        "queue": {
            "workspace": str(workspace),
            "next": proposal["first_candidate"],
            "triage": {k: triage[k] for k in ("repository", "number")} if triage else None,
            "by_step": dict(sorted(counts.items())),
            "paused": [
                {k: row[k] for k in ("repository", "number")}
                for row in proposal["rows"]
                if row["reason"] == "needs-decision"
            ],
            "to_plan": issue_list.to_plan(issues, proposal["rows"]),
        },
        "way_out": None,
    }


def way_out(refusals: list[str]) -> str:
    if not refusals:
        return NO_WORKSPACE
    return (
        f"{NO_WORKSPACE}; checkouts whose config cannot be read, fix each and run the command "
        "again: " + "; ".join(refusals)
    )


def find_workspace(cwd: Path) -> tuple[Path | None, list[str]]:
    """The main checkout of the first known repository whose config maps repositories, and each refusal.

    Known means the folder the command runs in, an open terminal's folder, or a folder a run ledger
    names. Folders are asked of git once each, and the search stops at the first workspace. A folder
    that is no checkout is skipped; a repository whose config cannot be read is named in a refusal.
    """
    refusals: list[str] = []
    folders: set[str] = set()
    repositories: set[Path] = set()
    for folder in candidate_folders(cwd):
        if folder in folders:
            continue
        folders.add(folder)
        repository = repository_of(folder)
        if repository is None or repository in repositories:
            continue
        repositories.add(repository)
        try:
            mapped = config.load(repository).repos
        except (config.ConfigError, OSError) as error:
            refusals.append(f"{repository}: {config_refusal(repository, error)}")
            continue
        if mapped:
            return repository, refusals
    return None, refusals


def candidate_folders(cwd: Path) -> Iterator[str]:
    yield str(cwd)
    yield from terminal_folders()
    yield from ledger_folders(Path.home())


def terminal_folders() -> Iterator[str]:
    try:
        rows = json.loads(read(["hc", "ls", "--all", "--json"], Path.home())).get("terminals", [])
    except (PreviewError, ValueError, AttributeError):
        # Terminals are one place to look, not the only one: the ledgers still answer without them.
        return
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("cwd"), str):
            yield row["cwd"]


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


def repository_of(folder: str) -> Path | None:
    """The main checkout of the repository a folder belongs to, so a worktree maps to its repository."""
    path = Path(folder)
    if not path.is_dir():
        # A plan is named by its file; the folder that holds the file is what git can ask about.
        path = path.parent
    if not path.is_dir():
        return None
    try:
        common = Path(
            read(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], path)
        )
    except PreviewError:
        return None
    # A standard checkout keeps its git directory as <checkout>/.git; other layouts are not workspaces.
    return common.parent.resolve() if common.name == ".git" else None
