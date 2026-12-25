"""Read a complete GitHub issue snapshot before proposing any work."""

import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import yaml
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


def workspace_checkouts(root: Path) -> list[Path]:
    """The current checkout and every checkout its repository map declares."""
    checkout = Path(read(["git", "rev-parse", "--show-toplevel"], root))
    try:
        mapped = config.load(checkout).repos
    except (config.ConfigError, OSError) as error:
        raise PreviewError(config_refusal(checkout, error)) from error
    return [
        checkout,
        *(
            mapped_checkout(name, path, position)
            for position, (name, path) in enumerate(mapped.items(), 1)
        ),
    ]


def read_snapshot(root: Path) -> list[dict]:
    return snapshot(workspace_checkouts(root))


def snapshot(checkouts: list[Path]) -> list[dict]:
    issues = {}
    # map returns in workspace order, so duplicate resolution never depends on network timing.
    with ThreadPoolExecutor(max_workers=4) as pool:
        for rows in pool.map(read_issues, checkouts):
            for issue in rows:
                identity = (issue["repository"].casefold(), issue["number"])
                issues.setdefault(identity, issue)
    return list(issues.values())


def config_refusal(checkout: Path, error: Exception) -> str:
    """Adapt recognized map errors without forwarding YAML diagnostics or changing the reader."""
    fallback = (
        ".orchestrate/config.yaml cannot be read as a repository config — fix the config and retry"
    )
    if not isinstance(error, config.ConfigError):
        return fallback
    prefix = re.escape(str(config.CONFIG_PATH)) + r": "
    message = str(error)
    position = None
    if re.fullmatch(
        prefix
        + r"repos must be a non-empty mapping of folder name to repository path — write repos: \{app: \.\./app\}",
        message,
    ):
        dotted = "repos"
    else:
        match = re.fullmatch(
            prefix + r"(repos\..*)(?: must be a non-empty path — set it to a directory|"
            r"(?P<folder_error>: must be the name of one folder of plans — write the folder's name, with no '/'))",
            message,
            re.DOTALL,
        )
        if match is None:
            return fallback
        dotted = match.group(1)
        position = map_position(
            checkout, dotted, folder_error=match.group("folder_error") is not None
        )
        if position is None:
            return fallback
    return (
        f".orchestrate/config.yaml: {display_map_key(dotted, position)}: invalid repository map — "
        "map one folder name to a non-empty local path and retry"
    )


def map_position(checkout: Path, dotted: str, *, folder_error: bool = False) -> int | None:
    """Reread only for a display locator; config.load alone decides whether a config is accepted."""
    try:
        data = yaml.safe_load((checkout / config.CONFIG_PATH).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return None
    repos = data.get("repos") if isinstance(data, dict) else None
    if isinstance(repos, dict):
        for position, name in enumerate(repos, 1):
            if f"repos.{name}" != dotted:
                continue
            # The error text erases key types; valid strings cannot cause a folder-name error.
            if (
                folder_error
                and isinstance(name, str)
                and name
                and "/" not in name
                and name not in (".", "..")
            ):
                continue
            return position
    return None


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


def repository_identity(checkout: Path) -> str:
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
    return match.group(1)


def read_issues(checkout: Path) -> list[dict]:
    repository = repository_identity(checkout)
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
                    if "created_at" in issue:
                        created_at = datetime.strptime(issue["created_at"], "%Y-%m-%dT%H:%M:%SZ")
                        if created_at.isoformat() + "Z" != issue["created_at"]:
                            raise ValueError("invalid issue timestamp")
                    labels = issue.get("labels", [])
                    if not isinstance(labels, list) or any(
                        not isinstance(label, dict) or not isinstance(label.get("name"), str)
                        for label in labels
                    ):
                        raise ValueError("invalid issue labels")
                    issues.append({**issue, "repository": repository})
        return issues
    except (ValueError, TypeError) as error:
        raise PreviewError(
            "GitHub returned an invalid issue snapshot — check gh and retry the preview"
        ) from error
