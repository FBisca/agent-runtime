"""Read-only issue previews and local operator controls; never launch work."""

import argparse
import json
import subprocess as subprocess
import sys
from pathlib import Path

from . import controls, monitor, quota
from .discovery import PreviewError, read_snapshot
from .discovery import read as read
from .queue import preview as preview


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


def quota_command(args: argparse.Namespace) -> int:
    try:
        if args.quota_command == "configure":
            result = quota.configure(args.file)
            print(json.dumps(result) if args.json else controls.render_text(result))
            return 0
        failed = False
        for result in quota.refresh(args.provider):
            print(
                json.dumps(result)
                if args.json
                else f"{result['route']}: {result['attempt_reason']} (evidence: {result['reason']})",
                flush=True,
            )
            if not args.json and result["attempt_reason"] != "ok":
                print(result["remedy"], flush=True)
            failed = failed or result["attempt_reason"] != "ok"
        return 2 if failed else 0
    except controls.ControlError as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-dispatcher", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    once = commands.add_parser(
        "run-once", help="preview issues without changing work", allow_abbrev=False
    )
    once.add_argument("--dry-run", action="store_true", help="required: explicitly preview only")
    once.add_argument("--step", choices=("triage",), help="select only a candidate for this step")
    once.add_argument("--json", action="store_true", help="print the proposal as JSON")
    for action in ("status", "pause", "drain", "resume"):
        control = commands.add_parser(action, help=f"{action} local automation", allow_abbrev=False)
        control.add_argument("--json", action="store_true", help="print status as JSON")
    for action in ("start", "stop"):
        commands.add_parser(
            action, help=f"{action} background quota refresh only (macOS)", allow_abbrev=False
        )
    quota_parser = commands.add_parser(
        "quota", help="configure or refresh local observations", allow_abbrev=False
    )
    quota_commands = quota_parser.add_subparsers(dest="quota_command", required=True)
    configure = quota_commands.add_parser("configure", allow_abbrev=False)
    configure.add_argument(
        "--file", required=True, type=Path, help="absolute local operator JSON policy"
    )
    configure.add_argument("--json", action="store_true")
    refresh = quota_commands.add_parser("refresh", allow_abbrev=False)
    refresh.add_argument("--provider", required=True, choices=("claude-code", "pi-openai", "all"))
    refresh.add_argument("--json", action="store_true")
    args, _ = parser.parse_known_args(argv)
    if args.command == "quota":
        parser.parse_args(argv)
        return quota_command(args)
    if args.command != "run-once":
        parser.parse_args(argv)
        try:
            if args.command in ("start", "stop"):
                print(monitor.change(args.command))
                return 0
            result = controls.request(args.command)
        except controls.ControlError as error:
            print(f"agent-dispatcher: {error}", file=sys.stderr)
            return 2
        print(json.dumps(result) if args.json else controls.render_text(result))
        if args.command == "status" and not args.json and sys.platform == "darwin":
            print(f"Quota monitor: {monitor.status()}")
        return 0
    if not args.dry_run:
        safe = "agent-dispatcher run-once --dry-run"
        safe += (f" --step {args.step}" if args.step else "") + (" --json" if args.json else "")
        print(
            f"agent-dispatcher: run-once requires --dry-run; execution is not supported — use {safe}",
            file=sys.stderr,
        )
        return 2
    # The safety refusal names the remedy; the full parse still rejects every unknown option.
    parser.parse_args(argv)
    try:
        result = preview(read_snapshot(Path.cwd()), args.step)
    except PreviewError as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result) if args.json else render_text(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
