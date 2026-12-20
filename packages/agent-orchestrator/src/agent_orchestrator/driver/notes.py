"""Lead notes saved in the run ledger and delivered by its driver."""

import json
import subprocess
from uuid import uuid4

from .. import contracts, events
from ..invariants import HANDED_IN, SETTLED
from ..invariants import checked_write as ledger
from ..runtime_client import approval_refusal
from ..timeutil import iso as now
from .runtime import runtime_call
from .state import JsonRefusal, Refused, await_lock_path, lock_held, plan_home


def message(args):
    """Save a Lead's note for a ticket's worker, or print an actionable JSON refusal."""
    try:
        return _save(args)
    except Refused as refused:
        raise JsonRefusal(
            refused, error="message refused", way_out="fix the reason and run message again"
        ) from None


def terminal_rows():
    """Read the terminal authority; an unreadable listing is never an empty set of workers."""
    result = subprocess.run(["hc", "ls", "--json"], capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise ValueError(
            "hc ls failed (exit %d): %s"
            % (result.returncode, (result.stderr or result.stdout).strip())
        )
    try:
        value = json.loads(result.stdout)
    except ValueError as error:
        raise ValueError("hc ls printed no JSON: %s" % error) from None
    if not isinstance(value, dict) or not isinstance(value.get("terminals"), list):
        raise ValueError("hc ls must print an object with a terminals array; retry hc ls --json")
    return value["terminals"]


def current_task(data, ticket):
    """The ticket's current attempt, not a released predecessor or its reviewer."""
    tasks = [
        t
        for t in data["tasks"].values()
        if t["packet"].get("unit") == ticket.lower() and t.get("status") != "RELEASED"
    ]
    return tasks[-1] if tasks else None


def _save(args):
    refusal = approval_refusal(verb="message")
    if refusal:
        raise Refused(
            "notes belong to the Lead: " + refusal.split(" — ")[0],
            "ask the Lead to run message for this ticket",
        )
    slug, ledger_path, run_dir = plan_home(args)
    if not ledger_path.is_file():
        raise Refused(
            "%s has no live worker" % args.ticket,
            "launch the run and wait for the ticket's worker before sending a note",
        )
    terminals = terminal_rows()
    unit = args.ticket.lower()
    with ledger(ledger_path) as data:
        task = current_task(data, unit)
        gate = task.get("gate") if task else None
        stage = (
            (task.get("request") or {}).get("from_gate")
            if gate in ("requested", "decided")
            else gate
        )
        # A prompt and an accepted BLOCKED hand-in can both open a `blocked` request.
        if stage in (*HANDED_IN, "cleanup") or (
            gate in ("requested", "decided") and (task.get("request") or {}).get("from_hand_in")
        ):
            raise Refused(
                "%s has handed in and is at %s" % (args.ticket, gate),
                "wait for a fix round before sending guidance to its worker",
            )
        worker = task["packet"].get("worker") if task else None
        address = task.get("address") if task else None
        terminal = next(
            (
                t
                for t in terminals
                if isinstance(t, dict)
                and t.get("name") == worker
                and t.get("state") == "live"
                and address
                and t.get("address") == address
            ),
            None,
        )
        if not task or gate in SETTLED or not task.get("runtime_id") or terminal is None:
            raise Refused(
                "%s has no live worker" % args.ticket,
                "launch or resume the ticket's worker before sending a note",
            )
        if terminal.get("status") == "blocked":
            raise Refused(
                "a dialog is open in terminal %s" % worker,
                "settle the permission dialog in that terminal first, then run message again",
            )
        request_path = (task.get("request") or {}).get("path")
        request = contracts.load(request_path, contracts.validate_request) if request_path else None
        open_request = request_path if request and request["status"] == "open" else None
        note = {
            "id": uuid4().hex,
            "text": args.text,
            "saved_at": now(),
            "worker": worker,
            "sent": None,
        }
        data.setdefault("notes", {}).setdefault(unit, []).append(note)
        run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        events.append(
            run_dir / "events.jsonl", "note", unit=unit, note_id=note["id"], worker=worker
        )
    lock_path = await_lock_path(args)
    driver_running = bool(lock_path and lock_held(lock_path))
    return {
        "driver_running": driver_running,
        "delivery": "the driver delivers it on its next round"
        if driver_running
        else "the next launch delivers it",
        "plan": slug,
        "ticket": args.ticket,
        "worker": worker,
        "note_id": note["id"],
        "request": open_request,
        "reminder": "request %s still needs decide" % open_request if open_request else None,
    }


def _unread_notes(data, ticket):
    """Notes belong to the ticket, so replacing an attempt cannot discard guidance."""
    return [
        note
        for note in data.get("notes", {}).get(ticket, [])
        if not note.get("read") and not note.get("returned")
    ]


def _return_notes(driver, task_id, notes):
    """Resume first: a refused resume must leave the notes owed, not silently consumed."""
    driver.nudge(
        task_id,
        "Read these Lead notes before you hand in again:\n\n"
        + "\n\n".join(note["text"] for note in notes)
        + "\n\nApply the guidance, then hand in again through your agent-runtime `report` call. "
        "If your work already covers it, hand in unchanged. This is not a fix round or a refusal.",
        note_ids={note["id"] for note in notes},
    )


def _book_returned_notes(driver, data, task_id, ids):
    """The resume's assignment binding and its consumed notes must survive a restart together."""
    task = data["tasks"][task_id]
    for note in data.get("notes", {}).get(task["packet"]["unit"], []):
        if note["id"] in ids:
            note["returned"] = {
                "task": task_id,
                "assignment_id": task["assignment_id"],
                "at": now(),
            }
            driver.log(
                "note-returned",
                unit=task["packet"]["unit"],
                note_id=note["id"],
                **note["returned"],
            )


def _progress_count(answer, assignment_id):
    """A bounded status keeps an ordered suffix; omitted reports still occupy earlier positions."""
    if answer.get("state") == "unknown" or "delivery_error" in answer:
        return None
    reports = answer.get("progress") or []
    if any(report.get("assignment_id") != assignment_id for report in reports):
        return None
    omitted = answer.get("progress_omitted", 0)
    if type(omitted) is not int or omitted < 0:
        return None
    return omitted + len(reports)


def _read_notes(driver, assignment_id, answer):
    """A higher committed position proves ordering even when a status window changes size."""
    count = _progress_count(answer, assignment_id)
    reports = answer.get("progress") or []
    if count is None or not reports:
        return
    proof = reports[-1]
    if not proof.get("message_id"):
        return
    with driver.book() as data:
        for notes in data.get("notes", {}).values():
            for note in notes:
                sent = note.get("sent") or {}
                baseline = sent.get("progress_count")
                if sent.get("assignment_id") != assignment_id or baseline is None:
                    continue
                if count > baseline and not note.get("read"):
                    note["read"] = {
                        "assignment_id": assignment_id,
                        "message_id": proof["message_id"],
                    }


def _progress_baseline(driver, target):
    """A failed or ambiguous status cannot prove that a later-observed report followed the send."""
    try:
        answer = runtime_call(driver.lead, "status", {"name": target["worker"]})
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        driver.log("progress-unread", assignment_id=target["assignment_id"], error=str(error)[:500])
        return None
    return _progress_count(answer, target["assignment_id"])


def deliver_notes(driver):
    """Send pending notes with a durable identity; a failed send stays owed for the next round."""
    with driver.book() as data:
        pending = []
        for ticket, notes in data.get("notes", {}).items():
            for note in notes:
                if note.get("sent"):
                    continue
                if not note.get("delivery"):
                    task = current_task(data, ticket)
                    if not task or not task.get("assignment_id"):
                        continue
                    note["delivery"] = {
                        "worker": task["packet"]["worker"],
                        "assignment_id": task["assignment_id"],
                    }
                pending.append((ticket, dict(note)))
    delivered = 0
    for ticket, note in pending:
        target = note["delivery"]
        try:
            runtime_call(
                driver.lead,
                "message",
                {"to": target["worker"], "text": note["text"], "message_id": note["id"]},
            )
        except (ValueError, OSError, subprocess.TimeoutExpired) as error:
            driver.log("note-send-failed", unit=ticket, note_id=note["id"], error=str(error))
            continue
        baseline = _progress_baseline(driver, target)
        with driver.book() as data:
            saved = next(n for n in data["notes"][ticket] if n["id"] == note["id"])
            saved["sent"] = dict(target, at=now(), progress_count=baseline)
            driver.log("note-sent", unit=ticket, note_id=note["id"], **saved["sent"])
        delivered += 1
    return delivered
