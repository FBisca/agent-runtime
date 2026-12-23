"""What `workbench plans` says about each plan beyond its state: the group it belongs to, when it last moved and what
waits on the person.

Everything here is read-only and prints only kinds, ids and times: an escalation's reason, a report or a message is
never read into an answer (the read-only rule). A plan's `events.jsonl` can be megabytes, so an older plan costs one read of its tail;
only an active plan's log is read whole, once, because `needs_me` needs the last start and the last error. What the
Lead was asked comes from the ledger: a request can close in more ways than the log has rows for."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

TAIL_WINDOW = 64 * 1024


def is_final(state):
    """Whether a plan state ends the plan's story: archived or accepted."""
    return isinstance(state, str) and (state == "ARCHIVED" or state.startswith("ACCEPTED"))


def group_of(state, markdown, ledger_state):
    """`active` or `older`. A plan that loads is by its state; one that does not is by its ledger's state, so an
    archived plan whose folder was deleted stops asking to be fixed. A Markdown plan is never run: older."""
    if markdown:
        return "older"
    if state is None:
        return "older" if is_final(ledger_state) else "active"
    return "older" if is_final(state) else "active"


def ledger_state_of(ledger_path):
    """The plan state a ledger holds, else None (no ledger, or one that cannot be read)."""
    try:
        data = json.loads(Path(ledger_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    moves = data.get("plan") if isinstance(data, dict) else None
    state = moves.get("state") if isinstance(moves, dict) else None
    return state if isinstance(state, str) else None


def parsed(text):
    """The moment an ISO 8601 string names, UTC when it names no zone; None when it is not one."""
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def at_of(line):
    """The `at` of one log line when it is a JSON object with an ISO 8601 `at`, else None (a torn line)."""
    try:
        row = json.loads(line)
    except ValueError:
        return None
    at = row.get("at") if isinstance(row, dict) else None
    return at if isinstance(at, str) and parsed(at) else None


def newest_at(path):
    """The `at` of the last readable line of an event log, read from its tail; None when the log has none."""
    try:
        with open(path, "rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            window = TAIL_WINDOW
            while True:
                start = max(0, size - window)
                stream.seek(start)
                lines = stream.read(size - start).split(b"\n")
                # With bytes before the window, the first line may be cut: it is read in the next, wider window.
                for line in reversed(lines[1:] if start else lines):
                    found = at_of(line)
                    if found:
                        return found
                if not start:
                    return None
                window *= 4
    except OSError:
        return None


def plan_mtime(path):
    try:
        stamp = os.stat(path).st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat()


def last_activity(events_path, plan_path, scanned=None):
    """When the plan last moved: the newest event, else the plan file's mtime, else None."""
    found = scanned["newest"] if scanned else newest_at(events_path) if events_path else None
    return found or plan_mtime(plan_path)


def order_key(entry):
    """Active before older, newest activity first, no activity last; the sort is stable, so ties keep plan order."""
    moment = parsed(entry["last_activity"])
    return (
        entry["group"] != "active",
        moment is None,
        -moment.timestamp() if moment else 0,
    )


def scan(path):
    """What an active plan's event log says, in one pass: the newest `at`, whether the plan was ever driven, the last
    `start`'s pid and whether it finished or logged an error since. None for a log that is not there."""
    found = {"newest": None, "started": False, "pid": None, "finished": False, "error": False}
    try:
        with open(path, "rb") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                kind = row.get("kind")
                if isinstance(row.get("at"), str) and parsed(row["at"]):
                    found["newest"] = row["at"]
                if kind == "start":
                    found.update(started=True, pid=row.get("pid"), finished=False, error=False)
                elif kind == "finish":
                    found["finished"] = True
                elif kind == "error":
                    found["error"] = True
    except OSError:
        return None
    return found


def answered(path):
    """Whether the request file at `path` holds its answer. One that is not on disk yet, or is torn, does not."""
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return False
    return isinstance(document, dict) and document.get("status") not in (None, "open")


def asking_of(data, ids):
    """[{ticket, since}] of the requests a ledger holds open for the Lead, oldest first. An answer counts from the
    moment it is written, before the driver has read it."""
    by_unit = {ticket_id.lower(): ticket_id for ticket_id in ids}
    found = []
    for task in (data.get("tasks") or {}).values():
        if task.get("gate") != "requested" or answered((task.get("request") or {}).get("path")):
            continue
        unit, since = str(task["packet"]["unit"]), (task.get("event") or {}).get("at")
        found.append({"ticket": by_unit.get(unit.lower(), unit), "since": since})
    return sorted(found, key=lambda asked: asked["since"] or "")


def times_of(data):
    """(when a plan's drive was first launched, when the plan was finished), each None until it happened."""
    started = finished = None
    for move in (data.get("plan") or {}).get("history") or []:
        if not parsed(move.get("at")):
            continue
        if move["state"] == "RUNNING":
            started = started or move["at"]
        elif is_final(move["state"]):
            finished = finished or move["at"]
    return started, finished


def alive(pid):
    """Whether a driver's pid is still a process on this machine. What cannot be told (no pid, no permission to
    signal it) counts as alive: `driver_gone` is only said when the system says the process does not exist."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def needs_of(plan, state, tickets, run, asking=()):
    """The `{plan, ticket, kind}` items an active plan holds for the person. `state` is None for a plan that does not
    load; `tickets` are the ledger's rows (id, state); `run` is `scan`'s answer or None; `asking` is `asking_of`'s."""

    def item(ticket, kind):
        return {"plan": plan, "ticket": ticket, "kind": kind}

    if state is None:
        return [item(None, "fix_plan")]
    items = []
    if state == "DRAFT":
        items.append(item(None, "ready_to_approve"))
    for ticket in tickets:
        if ticket["state"] == "needs you":
            items.append(item(ticket["id"], "needs_you"))
    if state == "APPROVED" and not (run and run["started"]):
        items.append(item(None, "ready_to_drive"))
    gone = bool(
        run
        and state == "RUNNING"
        and run["started"]
        and not run["finished"]
        and not alive(run["pid"])
    )
    if gone:
        items.append(item(None, "driver_gone"))
    elif run and run["error"]:
        items.append(item(None, "error"))
    # Only a driver clears an error or takes an answer: with none, they would sit there for good.
    return items + [item(asked["ticket"], "lead_pending") for asked in ([] if gone else asking)]
