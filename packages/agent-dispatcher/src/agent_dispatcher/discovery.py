"""Read a complete GitHub issue snapshot before proposing any work."""

import json
import os
import re
import subprocess
from pathlib import Path

from agent_orchestrator import config


class PreviewError(ValueError):
    """A read failed; a partial snapshot must never become a proposal."""


def read(command: list[str], cwd: Path) -> str:
    try:
        # Universal-newline decoding would erase a checkout's trailing carriage return.
        result = subprocess.run(command, cwd=cwd, capture_output=True, text=False, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PreviewError(
            f"{command[0]} read unavailable — check the installed CLI and retry the preview"
        ) from error
    if result.returncode:
        raise PreviewError(
            f"{command[0]} read failed — check repository access and authentication, then retry"
        )
    return os.fsdecode(result.stdout.removesuffix(b"\n"))


def read_snapshot(root: Path) -> list[dict]:
    checkout = Path(read(["git", "rev-parse", "--show-toplevel"], root))
    try:
        mapped = config.load(checkout).repos
    except (config.ConfigError, OSError) as error:
        dotted = error.dotted if isinstance(error, config.ConfigError) else None
        position = error.position if isinstance(error, config.ConfigError) else None
        if dotted == "repos" or (dotted is not None and dotted.startswith("repos.")):
            raise PreviewError(
                f".orchestrate/config.yaml: {display_map_key(dotted, position)}: invalid repository map — "
                "map one folder name to a non-empty local path and retry"
            ) from error
        raise PreviewError(
            ".orchestrate/config.yaml cannot be read as a repository config — fix the config and retry"
        ) from error
    directories = [
        checkout,
        *(
            mapped_checkout(name, path, position)
            for position, (name, path) in enumerate(mapped.items(), 1)
        ),
    ]
    issues = {}
    for directory in directories:
        for issue in read_issues(directory):
            identity = (issue["repository"].casefold(), issue["number"])
            issues.setdefault(identity, issue)
    return list(issues.values())


def display_map_key(dotted: str, position: int | None = None) -> str:
    node, separator, name = dotted.partition(".")
    # URL-like keys can carry credentials too; paths and raw config values are never diagnostics.
    if ":" in name or "@" in name:
        name = "<redacted>"
    locator = f" (map entry {position})" if position is not None else ""
    return json.dumps(node + separator + name) + locator


def mapped_checkout(name: str, target: Path, position: int | None = None) -> Path:
    remedy = (
        f".orchestrate/config.yaml: {display_map_key(f'repos.{name}', position)}: configured path does not resolve to "
        "one checkout root — set this map entry to an existing path inside one Git checkout and retry"
    )
    try:
        if not target.exists():
            raise PreviewError(remedy)
        resolved = target.resolve()
        directory = resolved if resolved.is_dir() else resolved.parent
        return Path(read(["git", "rev-parse", "--show-toplevel"], directory)).resolve()
    except (OSError, RuntimeError, PreviewError) as error:
        raise PreviewError(remedy) from error


def read_issues(checkout: Path) -> list[dict]:
    remote = read(["git", "remote", "get-url", "origin"], checkout)
    match = re.fullmatch(
        r"(?:git@github\.com:|https://github\.com/|ssh://git@github\.com/)"
        r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?",
        remote,
    )
    if match is None:
        raise PreviewError(
            "origin is not a GitHub repository — configure origin with its GitHub clone URL"
        )
    repository = match.group(1)
    raw = read(
        [
            "gh",
            "api",
            "--method",
            "GET",
            "--hostname",
            "github.com",
            "--paginate",
            "--slurp",
            f"repos/{repository}/issues?state=open&per_page=100",
        ],
        checkout,
    )
    try:
        pages = json.loads(raw)
        if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
            raise ValueError("invalid pages")
        issues = []
        for page in pages:
            for issue in page:
                if (
                    not isinstance(issue, dict)
                    or type(issue.get("number")) is not int
                    or issue["number"] <= 0
                ):
                    raise ValueError("invalid issue identity")
                if "pull_request" not in issue:
                    issues.append({**issue, "repository": repository})
        return issues
    except (ValueError, TypeError) as error:
        raise PreviewError(
            "GitHub returned an invalid issue snapshot — check gh and retry the preview"
        ) from error
