"""The explicitly read-only dispatcher command."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path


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
                issues.append({**issue, "repository": repository})
        return issues
    except (ValueError, TypeError) as error:
        raise PreviewError(
            "GitHub returned an invalid issue snapshot — check gh and retry the preview"
        ) from error


def preview(issues: list[dict]) -> dict:
    rows = [
        {
            "repository": issue["repository"],
            "number": issue["number"],
            "step": "triage",
            "reason": "no-status",
        }
        for issue in issues
    ]
    return {"rows": rows, "first_candidate": rows[0] if rows else None}


def render_text(proposal: dict) -> str:
    lines = ["REPOSITORY NUMBER STEP REASON"]
    for row in proposal["rows"]:
        lines.append(f"{row['repository']} #{row['number']} {row['step']} {row['reason']}")
    first = proposal["first_candidate"]
    lines.append(
        f"First candidate: {first['repository']}#{first['number']} {first['step']} {first['reason']}"
        if first is not None
        else "First candidate: none"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-dispatcher", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    once = commands.add_parser(
        "run-once", help="preview issues without changing work", allow_abbrev=False
    )
    once.add_argument("--dry-run", action="store_true", help="required: explicitly preview only")
    once.add_argument("--json", action="store_true", help="print the proposal as JSON")
    args, _ = parser.parse_known_args(argv)
    if not args.dry_run:
        safe = "agent-dispatcher run-once --dry-run" + (" --json" if args.json else "")
        print(
            f"agent-dispatcher: run-once requires --dry-run; execution is not supported — use {safe}",
            file=sys.stderr,
        )
        return 2
    # The safety refusal names the remedy; the full parse still rejects every unknown option.
    parser.parse_args(argv)
    try:
        result = preview(read_snapshot(Path.cwd()))
    except PreviewError as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result) if args.json else render_text(result))
    return 0
