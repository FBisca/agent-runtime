#!/usr/bin/env python3
"""Claude and Codex SessionStart (compact/clear) and UserPromptSubmit hook: remind a lead of unseen runtime work."""

import json
import os
import sqlite3
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

CONTEXT_SOURCES = ("compact", "clear")
EVENTS = ("SessionStart", "UserPromptSubmit")


def sub_lead_line(who, hook_lib):
    """The line a sub-Lead carries in every context, or None when this terminal is not a live sub-Lead.

    The edge is read by terminal address, not by team: a sub-Lead's first prompt comes before its first
    runtime call, so its team may not exist yet. An edge that a team of an earlier generation claimed
    belongs to a reused terminal, not to this session, so it is skipped as the server skips it."""
    scope, address, generation = who
    try:
        db = hook_lib.open_readonly()
    except sqlite3.Error:
        return None
    try:
        row = db.execute(
            "SELECT s.name, t.lead FROM sub_leads s JOIN teams t ON t.id=s.starter "
            "WHERE s.scope=? AND s.address=? AND s.active=1 "
            "AND (s.team IS NULL OR s.team=(SELECT id FROM teams WHERE scope=? AND lead=? AND generation=?)) "
            "ORDER BY s.rowid DESC LIMIT 1",
            (scope, address, scope, address, generation),
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    if not row:
        return None
    return (
        "agent-runtime: you are sub-Lead %s, started by Lead %s. Act on your own; "
        "send a decision you cannot settle alone with message to=lead." % (row["name"], row["lead"])
    )


def reminder(payload, hook_lib, who):
    """The one context line, or None."""
    event = payload.get("hook_event_name")
    if event == "SessionStart" and payload.get("source") not in CONTEXT_SOURCES:
        return None
    if event not in ("SessionStart", "UserPromptSubmit"):
        return None
    found = hook_lib.lead_check(who=who)[1] if who else None
    if not found:
        return None
    cleanup = hook_lib.rhythm.cleanup_refusal(found)
    if cleanup and found["undelivered"] == 0:
        return cleanup
    if found["undelivered"] > 0 or (found["working"] > 0 and not found["seen"]):
        return "agent-runtime: %d unfinished, %d undelivered — call receive_events" % (
            found["unfinished"],
            found["undelivered"],
        )
    if found["seen"] and found["attention"] > 0:
        return "agent-runtime: %d workers need you — check status" % found["attention"]
    return None


def main():
    import hook_lib  # inside the fail-open path: an import error must not fail the host

    payload = hook_lib.read_payload()
    who = hook_lib.identity() if payload else None  # computed once
    if who and payload.get("hook_event_name") == "UserPromptSubmit":
        try:  # a new work period, even when there is nothing to remind about; failure stays silent
            hook_lib.reset_budget(os.environ, who)
        except Exception:
            pass
    lines = []
    if payload and who and payload.get("hook_event_name") in EVENTS:
        sub = sub_lead_line(
            who, hook_lib
        )  # a sub-Lead is told its starter whether or not work waits
        if sub:
            lines.append(sub)
    line = reminder(payload, hook_lib, who) if payload else None
    if line:
        lines.append(line)
    if lines:
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": payload["hook_event_name"],
                        "additionalContext": "\n".join(lines),
                    }
                }
            )
        )


if __name__ == "__main__":
    try:
        import hook_lib

        hook_lib.fail_open(main)
    except Exception:  # an import error also prints nothing
        pass
    sys.exit(0)
