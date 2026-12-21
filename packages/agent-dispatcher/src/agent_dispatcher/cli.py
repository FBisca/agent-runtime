"""The explicitly read-only dispatcher command."""

import argparse
import json
import subprocess as subprocess
import sys
from pathlib import Path

from .discovery import PreviewError, read_snapshot
from .discovery import read as read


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
