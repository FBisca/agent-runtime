"""The Lead's request, the worker's report and the decision that answers it.

A unit's life with a person is three records: a `request.json` the driver writes once, the report a
worker sends back, and a decision the Lead writes naming an action. This module keeps the three of
them - the one wake per escalation, the payload a report is read from, the answer a decision leaves
alone and the attempt ids it may name - so the refusal a bad request gets and the refusal a foreign
answer gets are read in one place rather than six thousand lines apart.

It lives beside `__init__.py` rather than in it because no module of the package may pass a thousand
lines and no class twenty-five public methods.
"""

import fcntl
import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .. import contracts, narrate
from .. import ledger as ledgers
from ..invariants import next_path
from ..timeutil import iso as now
from . import permissions
from .book import ARCHIVE, checkpoint
from .handoff import read_hand_in, read_verdict
from .notes import _book_returned_notes, _return_notes, _unread_notes
from .records import unit_task_md
from .report import cell
from .state import JsonRefusal, Refused, numbered, write_atomic
from .watch import (
    PAYLOAD_WARNINGS,
    archive_retry_allowed,
    archive_retry_refusal,
    plan_state_of,
)


def _engine():
    """The package this module is split from, asked when a report's run directory is located.

    A test answers `plan_home` by patching `driver.plan_home`; a name bound here
    at import time would resolve the real plan and ignore the seam.
    """
    return sys.modules[__name__.rpartition(".")[0]]


class Unreadable(ValueError):
    """`status` could not say whether an agent is gone."""


class IntentUnsettled(ValueError):
    """A spawn or resume the driver will not send on its own: it may or may not have reached the runtime, or the
    runtime cannot key it. `operations` are the intents that stay open until the Lead decides."""

    def __init__(self, message, operations=()):
        super().__init__(message)
        self.operations = list(operations)


ARCHIVE_MENU = ("retry", "skip")  # the archive has no worker to fix, answer or replace


ARCHIVE_REBUILDS = 2


@contextmanager
def _unit_lock(unit_dir):
    """The unit's decision lock: `decide` writes its request under it, and so does every driver write to that file, so
    none writes back a copy another has already answered. Never take it twice on one stack: flock belongs to the open
    file description, so the second take blocks against the first in the same process for ever. A writer that is
    called under it is split into an unlocked body (`_write_request_file`, `_close_request`, `_list_held`) and a
    wrapper that takes the lock."""
    unit_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(unit_dir / ".decide.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield lock


def readable_request(path):
    """The request on disk, or None when it is missing or does not validate: the driver owns the file, so either way
    it writes the file again rather than leave the unit waiting on a decision no `decide` can record."""
    try:
        return contracts.load(path, contracts.validate_request)
    except (OSError, contracts.ContractError):
        return None


def _request_number(request_path):
    """The number a request file carries: `request.json` is #1, `request.2.json` is #2."""
    digits = Path(request_path or "").stem.removeprefix("request").removeprefix(".")
    return int(digits) if digits.isdigit() else 1


def _held_text(unit, kind, number, text):
    """What the Lead is told the moment a worker's message is held behind an open request."""
    return "%s sent %s while request #%d is open: %s" % (unit, kind, number, text)


def decision_version(path):
    """The contract version a decision file names, or None when it names none or cannot be read."""
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value.get("contract") if isinstance(value, dict) else None


def unreadable_decision(path, error):
    """Why the driver cannot read a decision. A decision in a contract version this driver does not read names the
    reason and the way out: the Lead is asked again, and the restart on the current code is the way out. Any other
    break keeps the raw error."""
    version = decision_version(path)
    if version is not None and version not in contracts.LEAD_SUPPORTED:
        return (
            "the decision is contract %s, which this driver does not read; restart the driver on the current code"
            % version
        )
    return str(error)


FAILURE_LINE = re.compile(r"^(FAILED |ERROR |E\s+\S)|Error\b")


def failure_line(text):
    """The log line that names the failure, so a one-line reason is not just a header: pytest's last
    FAILED/ERROR summary, else its last `E` line, else the last line mentioning an Error."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for prefix in ("FAILED ", "ERROR "):
        found = [line for line in lines if line.startswith(prefix)]
        if found:
            return found[-1]
    found = [line for line in lines if FAILURE_LINE.search(line)]
    return found[-1] if found else ""


ATTEMPT_LETTERS = "rdopa"


def attempt_pattern(unit):
    """The regex of one attempt id of `unit` in free text: the unit's own id, or the unit, a round letter and a
    number. Neither a longer word (`t1apple`) nor a worker name (`demo-t1`) matches."""
    return r"(?<![\w-])%s(?:[%s]\d+)?(?!\w)" % (re.escape(unit), ATTEMPT_LETTERS)


def foreign_attempt(text, unit, expected):
    """The first attempt id of `unit` that `text` names and that is not `expected`, else None, in any case: a worker
    that writes `T1R2` has named the same attempt as `t1r2`."""
    return next(
        (
            m
            for m in re.findall(attempt_pattern(unit), text, re.IGNORECASE)
            if m.lower() != expected.lower()
        ),
        None,
    )


DECISION_KEYS = {"action", "reason", "answer", "contract", "request"}


def read_decision(source):
    """The decision object `decide --json <file|->` was handed: refused, naming what is wrong with it, when it cannot
    be read or is not the object a decision is. The `contract` it names is read with the rest: the request it answers
    decides which version is the right one."""
    try:
        raw = (
            sys.stdin.read(contracts.LIMIT + 1)
            if source == "-"
            else Path(source).read_text(encoding="utf-8")
        )
    except OSError as error:
        raise Refused(
            "cannot read the decision from %s (%s)" % (source, error.strerror or error),
            "give --json a readable file, or - to read the decision from stdin",
        ) from None
    shape = 'a JSON object {"action": ..., "reason": ..., "answer": ...}, `answer` for the answer action only'
    try:
        value = json.loads(raw)
    except ValueError as error:
        raise Refused(
            "the decision is not valid JSON (%s)" % contracts.json_error(error), "write " + shape
        ) from None
    if not isinstance(value, dict):
        raise Refused("the decision is not a JSON object", "write " + shape)
    unknown = sorted(set(value) - DECISION_KEYS)
    if unknown:
        raise Refused("the decision has unknown fields: %s" % ", ".join(unknown), "write " + shape)
    for key, what, number in (
        ("contract", "a version", "the request's contract version"),
        ("request", "a number", "the request you read (request.json is 1)"),
    ):
        named = value.get(key)
        if named is not None and (not isinstance(named, int) or isinstance(named, bool)):
            raise Refused(
                "the decision's %s is not %s" % (key, what),
                "write `%s` as the number of %s, or leave it out" % (key, number),
            )
    for key in ("action", "reason", "answer"):
        if value.get(key) is not None and not isinstance(value[key], str):
            raise Refused("the decision's %s is not a string" % key, "write " + shape)
    return value


def decide(args):
    """`decide <plan> <unit> <action> --reason R [--answer A]` or `decide <plan> <unit> --json <file|->`: answer the
    unit's open request. The decision file is written and validated first; only then is the request marked resolved, so
    the driver never sees a resolved request without its decision. The JSON form writes what the flag form writes, and
    its refusals are JSON (`JsonRefusal`)."""
    source = getattr(args, "json", None)
    try:
        return decided(args, source)
    except Refused as refused:
        if source:
            raise JsonRefusal(refused) from None
        raise


def _decision_fields(args, source):
    """(action, reason, answer, named contract, named request) of a Lead's decision, refused when it names too
    little."""
    if not source:
        action, reason, answer = args.action, args.reason, args.answer
        if not action or not reason:
            raise Refused(
                "the decision needs an action and a --reason",
                "run `decide <plan> <unit> <action> --reason <why>`, or `decide <plan> <unit> --json <file|->`",
            )
        return action, reason, answer, None, getattr(args, "request", None)
    if args.action or args.reason or args.answer or getattr(args, "request", None):
        raise Refused(
            "--json carries the whole decision, and the command line named more",
            "put the whole decision in the JSON, or drop --json and use the flags",
        )
    value = read_decision(source)
    return tuple(value.get(key) for key in ("action", "reason", "answer", "contract", "request"))


def _open_request(args, unit, unit_dir, action, number):
    """(requests, request) the unit's newest request, refused when it is not open or not the one `number` names."""
    about = permissions.GONE if action in contracts.PERMISSION_ACTIONS else ""
    requests = numbered(unit_dir, "request", ".json")
    try:
        request = contracts.load(requests[-1], contracts.validate_request) if requests else None
    except contracts.ContractError as error:
        raise Refused(
            str(error), "the driver writes the request again on its next round; decide then"
        ) from None
    if request is None or request["status"] != "open":
        raise Refused(
            about + "%s has no open request" % unit,
            "a unit has a request only while the driver waits for the Lead: `await %s` names the next one"
            % args.plan,
        )
    if number is not None and number != len(requests):
        raise Refused(
            about + "request #%d of %s is not open, request #%d is" % (number, unit, len(requests)),
            "read %s before you answer it" % requests[-1],
        )
    return requests, request


def _contract_version(request, named):
    """The contract version the decision is written in, refused when the request does not hold it."""
    try:
        return contracts.answer_version(request, named)
    except contracts.ContractError as error:
        raise Refused(
            str(error),
            "write the decision in the request's contract version (%s), or leave `contract` out"
            % request["contract"],
        ) from None


def _retry_refused(state):
    """The archive's retry: a plan that is not accepted is refused here, and the request stays open."""
    if archive_retry_allowed(state):
        return
    reason, way_out = archive_retry_refusal(state)
    raise Refused(reason, way_out)


def _answer_refused(request, action, answer, unit):
    """An answer that names another attempt than the one the request holds is refused, naming both."""
    if action != "answer" or not answer:
        return
    wrong = foreign_attempt(answer, unit, request["task"])
    if wrong:
        raise Refused(
            "the answer names attempt %r, but the request is for %r and the worker resumes on %r"
            % (wrong, request["task"], request["task"]),
            "name %r, or leave the id out" % request["task"],
        )


def _decision_document(action, reason, answer, version):
    """The decision contract, refused when it does not validate."""
    try:
        return contracts.validate_decision(
            dict(
                {"contract": version, "action": action, "reason": reason},
                **({"answer": answer} if answer else {}),
            )
        )
    except contracts.ContractError as error:
        raise Refused(
            str(error),
            "give a reason, and an answer for the answer action only",
        ) from None


def decided(args, source):
    """`decide`: the Lead's decision written beside the request it answers, under the unit's own lock."""
    action, reason, answer, named, number = _decision_fields(args, source)
    _, ledger_path, run_dir = _engine().plan_home(args)
    unit = args.unit.lower()
    unit_dir = run_dir / unit
    with _unit_lock(unit_dir):
        requests, request = _open_request(args, unit, unit_dir, action, number)
        version = _contract_version(request, named)
        prompt = None
        data = ledgers.snapshot(ledger_path) or {}
        asked = permissions.booked(data, unit, requests[-1])
        if asked.get("permission") or action in contracts.PERMISSION_ACTIONS:
            lead = data.get("lead_terminal")
            prompt = permissions.answerable_prompt(
                run_dir, lead, asked, requests, request, action, number
            )
        menu = contracts.menu_actions(request)
        if action not in menu:
            raise Refused(
                "action %r is not on the menu" % (action,),
                "choose one of: %s" % ", ".join(menu),
            )
        if unit == ARCHIVE and action == "retry":
            _retry_refused(plan_state_of(ledger_path))
        _answer_refused(request, action, answer, unit)
        decision = _decision_document(action, reason, answer, version)
        if prompt:
            permissions.answer_prompt(run_dir, prompt, action, reason)
        path = _resolve(requests[-1], request, decision)
    return {
        "unit": unit,
        "action": action,
        "decision": str(path),
        "request": str(requests[-1]),
    }


def _resolve(path, request, decision):
    """Write the decision, then the request it resolves, so nobody sees a resolved request without its decision.
    Returns the decision's path. The caller holds the unit's lock."""
    decision_path = next_path(path.parent, "decision", ".json")[0]
    write_atomic(decision_path, json.dumps(decision, indent=2) + "\n")
    resolved = dict(request, status="resolved", decision=str(decision_path))
    write_atomic(path, json.dumps(resolved, indent=2) + "\n")
    return decision_path


def _applying(task, gate, drive):
    """What a step was applying, or None when it was not applying a decision and nothing is owed."""
    if task.get("gate") != gate:
        return None
    applying = (task.get("decision") or {}).get("applying")
    if gate == "decided":
        return applying or drive.decided_action(task)
    if gate in ("redo-pending", "fix-pending") and applying:
        return applying
    return None


def _handover_target(task, gate, applying):
    """(worker, from_gate, menu, the way out) the new request names, after a hand-over the pane refused."""
    worker, from_gate, menu = task["packet"]["worker"], None, None
    way_out = "retry it once the pane works, or fresh worker, mark blocked or skip"
    if (
        gate == "decided"
        and applying == "answer"
        and (task.get("request") or {}).get("from_gate") == "reviewing"
        and task.get("review")
    ):
        # The answer was for the reviewer: the new request names it and keeps the review routing, so the Lead's next
        # `answer` reaches the reviewer again, not the implementer.
        worker, from_gate = task["review"]["name"], "reviewing"
        # `retry` and `fresh worker` on this request resume the implementer, not the reviewer: name and offer only
        # the actions that reach the reviewer.
        way_out = "answer again once the pane works, or mark blocked or skip"
        menu = ("answer", "mark blocked", "skip")
    return worker, from_gate, menu, way_out


class Answers:
    """The Lead's requests and the answers they are given, mixed into the Driver.

    A member writes one record - a request, a report, a decision's answer - and asks the driver it
    belongs to for everything else, so a refusal lives where the record it refuses lives.
    """

    def __getattr__(self, name) -> Any:
        """The engine behind this mixin: the record, the plan and the processes are the
        Driver's own, and only what this module owns lives here."""
        raise AttributeError(name)

    def decision_unapplied(self, task_id, gate, error):
        """A step that was applying the Lead's decision failed (the hand-over was refused, e.g. the pane is blocked on
        a login): the unit gets a new request naming the failure and the way out, instead of sitting stuck for the rest
        of the run. A worker message that lands while it is open is held, and the next decision acts on it. False when
        the step was not applying a decision."""
        task = self.task(task_id)
        applying = _applying(task, gate, self)
        if applying is None:
            return False
        worker, from_gate, menu, way_out = _handover_target(task, gate, applying)
        # the wake cuts a reason at 200 characters: the way out comes first, the runtime's words (all in the file) after
        reason = "the Lead's decision (%s) could not reach %s; %s: %s" % (
            applying or "decision",
            worker,
            way_out,
            " ".join(str(error).split())[:600],
        )
        with self.book() as data:
            if "decision" in data["tasks"][task_id]:
                data["tasks"][task_id]["decision"].pop("applying", None)
        self.log(
            "error",
            unit=task["packet"]["unit"],
            task=task_id,
            gate=gate,
            error=str(error)[:500],
        )
        self.request(task_id, "handover", reason, menu=menu, from_gate=from_gate)
        return True

    def decided_action(self, task):
        try:
            return contracts.load(task["decision"]["path"], contracts.validate_decision)["action"]
        except (contracts.ContractError, KeyError, OSError, ValueError):
            return None

    def request(self, task_id, kind, reason, **asks):
        """The unit needs the Lead. A unit that already has an open request keeps it. `menu` narrows
        the actions the Lead may take, and `intent` names the intents the decision settles."""
        with self.book() as data:
            unit = self.book_request(data, task_id, kind, reason, **asks)
        if unit is not None:
            self.announce_request(task_id, kind, reason, unit)

    def book_request(self, data, task_id, kind, reason, **asks):
        """The ledger half of `request`, for a caller that books it with other changes in one write: the unit's
        id, or None when the unit already has an open request."""
        task = data["tasks"][task_id]
        if task.get("gate") == "requested":
            return None
        unit = task["packet"]["unit"]
        path, _ = next_path(self.run_dir / unit, "request", ".json")
        asked = {
            "path": str(path),
            "kind": kind,
            "from_gate": asks.get("from_gate") or task.get("gate"),
        }
        if asks.get("from_hand_in"):
            asked["from_hand_in"] = True
        if asks.get("menu"):
            asked["menu"] = list(asks["menu"])
        if asks.get("intent"):
            asked["intent"] = list(asks["intent"])
        if asks.get("prompt"):
            asked["prompt"] = asks["prompt"]
        if asks.get("permission"):
            asked.update(
                permission=asks["permission"],
                seen=bool(asks.get("seen")),
                # An answer that names no request could mean the earlier prompt.
                another=any(
                    other.get("prompted") and other["packet"]["unit"] == unit
                    for other in data["tasks"].values()
                ),
            )
            task["prompted"] = True
        task.update(
            event={"at": now(), "kind": kind, "reason": reason},
            gate="requested",
            updated_at=now(),
            request=asked,
        )
        if asks.get("fix"):
            task["fix"] = asks["fix"]
        return unit

    def announce_request(self, task_id, kind, reason, unit):
        """What follows the booking of a request: the pane, the log, the ticket's status, the file and the wake. A
        crash before the file is on disk is repaired by `step_requested`."""
        narrate.say("ask", "decide", "Lead decision needed (%s): %s" % (kind, reason), task=task_id)
        self.log("escalation", unit=unit, task=task_id, cause=kind, reason=reason[:500])
        self.write_status(unit.upper(), "IN PROGRESS · decision pending: " + cell(reason))
        self.write_request(task_id)

    def write_request(self, task_id):
        """Write the request file of a `requested` task and its wake, under the unit's decision lock. A caller that
        already holds that lock calls `_write_request_file` instead: flock belongs to the open file description, so
        asking for the same lock twice in one process waits on itself for ever."""
        task = self.task(task_id)
        with _unit_lock(Path(task["request"]["path"]).parent):
            self._write_request_file(task)

    def _write_request_file(self, task):
        """`write_request`'s body, for a caller already holding the unit's lock: the file is written again when it is
        missing (the driver died before it was on disk) or unreadable (a crash left it empty), so the Lead can always
        `decide`, and the Lead is woken once per request path."""
        task_id, unit = task["packet"]["task_id"], task["packet"]["unit"]
        path = Path(task["request"]["path"])
        if readable_request(path) is None:
            candidates = [
                unit_task_md(self.run_dir, unit),
                Path((task.get("review") or {}).get("path") or "/nonexistent"),
                self.run_dir / task_id / "findings.json",
                self.run_dir / "events.jsonl",
            ]
            row = contracts.make_request(
                unit,
                task_id,
                task["event"]["kind"],
                task["event"]["reason"],
                [str(c) for c in candidates if c.exists()],
                menu=task["request"].get("menu") or (ARCHIVE_MENU if unit == ARCHIVE else None),
                # An intent request keeps the string menu (contract 2): its readers compare the two action names.
                typed=task["event"]["kind"] != "intent",
                permission=permissions.prompt_shown(
                    self.run_dir,
                    task["request"].get("permission"),
                    "decide %s %s" % (getattr(self, "plan_path", "<plan>"), unit),
                    _request_number(path),
                ),
            )
            write_atomic(path, json.dumps(row, indent=2) + "\n")
        self.wake(
            "decision",
            unit,
            "decision %s: %s -> %s" % (unit, cell(task["event"]["reason"], 200), path),
            key=str(path),
        )

    def close_request(self, task_id, reason):
        """The unit no longer needs the Lead: its open request is resolved with the decision that says why, under the
        unit's decision lock. A caller that already holds that lock calls `_close_request` instead."""
        request = self.task(task_id).get("request")
        if not request:
            return
        with _unit_lock(Path(request["path"]).parent):
            self._close_request(request, reason)

    def _close_request(self, request, reason):
        """`close_request`'s body, for a caller already holding the unit's lock: an open request is resolved with the
        decision that says why, and one the Lead has answered is left exactly as it is. A `decide` that died after the
        hook had its answer left the request open: the decision is then that answer, which took effect."""
        path = Path(request["path"])
        if not path.exists():
            return
        document = contracts.load(path, contracts.validate_request)
        if document["status"] != "open":
            return
        given = permissions.leads_answer(self.run_dir, request.get("permission"))
        decision = {"contract": document["contract"], "action": "skip", "reason": reason}
        if given:
            decision.update(action=given["answer"], reason=given["reason"])
        _resolve(path, document, contracts.validate_decision(decision))

    def close_prompt(self, task_id, reason, left=False):
        """Close one prompt request and hand the unit back to the step it interrupted. False when the Lead has already
        decided it: it is left to the decision. `left` says nobody answered and the harness's own prompt stands."""
        request = self.task(task_id)["request"]
        path = Path(request["path"])
        with _unit_lock(path.parent):
            document = readable_request(path)
            if document is None or document["status"] != "open":
                return False
            if permissions.leads_answer(self.run_dir, request.get("permission")):
                self._close_request(request, reason)
                return False
            if request.get("permission"):
                permissions.give_answer(
                    self.run_dir, request["permission"], permissions.CLOSED, reason
                )
            self.mark(task_id, gate=request["from_gate"], held=[], request=dict(request, left=left))
            self._close_request(request, reason)
        return True

    def expire_prompt(self, task_id, left=False):
        """The prompt is gone before anyone answered its request."""
        task = self.task(task_id)
        request, unit = task["request"], task["packet"]["unit"]
        path = Path(request["path"])
        if not self.close_prompt(task_id, "expired: the prompt is gone", left):
            return
        number = _request_number(path)
        narrate.say("info", None, "the prompt is gone; request #%d expired" % number, task=task_id)
        self.write_status(unit.upper(), "IN PROGRESS")
        self.log("request-resolved", unit=unit, task=task_id, by="driver")
        self.wake(
            "expired",
            unit,
            "%s: the prompt is gone, request #%d expired; send no keys, nothing to decide"
            % (unit, number),
            key=str(path),
        )
        self.replay_held(task, task_id)  # what arrived behind it still reaches the Lead

    def hold(self, task_id, assignment_id, kind, text):
        """A worker message that arrives while its unit has an open request is kept on the task and acted on after the
        decision. The event that caused the request, and a repeat of a held message, are not held. Every held message
        is also listed in the open request and wakes the Lead at once, so no answer is given blind."""
        with self.book() as data:
            task = data["tasks"][task_id]
            held = task.setdefault("held", [])
            if kind == task["event"]["kind"] or any(
                h["assignment_id"] == assignment_id and h["kind"] == kind for h in held
            ):
                return
            message = {"at": now(), "kind": kind, "assignment_id": assignment_id, "text": text}
            held.append(message)
            unit = task["packet"]["unit"]
            request_path = (task.get("request") or {}).get("path")
        self.log(
            "held",
            unit=unit,
            task=task_id,
            held=kind,
            assignment_id=assignment_id,
            text=cell(text, 200),
        )
        # The request first, the wake after: the Lead a wake sends to the request finds the message there.
        self.list_held(task_id, request_path, message)
        self.wake("held", unit, _held_text(unit, kind, _request_number(request_path), text))

    def list_held(self, task_id, request_path, message):
        """Add a held message to its unit's open request, under the unit's decision lock, so a message arriving while
        the Lead answers cannot write their decision back to `open`; a request file the driver cannot read is written
        again first, as `step_requested` does."""
        if not request_path:
            return False
        with _unit_lock(Path(request_path).parent):
            return self._list_held(task_id, Path(request_path), message)

    def _list_held(self, task_id, path, message):
        """`list_held`'s body, for a caller already holding the unit's lock: a broken request is repaired by the
        unlocked body, never by the locking wrapper, so the lock is not asked for twice."""
        document = readable_request(path)
        if document is None:
            self._write_request_file(self.task(task_id))
            document = readable_request(path)
        if document is None or document["status"] != "open":
            return False
        entries = list(document.get("held") or [])
        entries.append({"kind": message["kind"], "text": message["text"], "at": message["at"]})
        write_atomic(path, json.dumps(dict(document, held=entries), indent=2) + "\n")
        return True

    def replay_held(self, task, successor_id):
        """After a decision handed the unit on: a held blocked or decision message that the Lead has not seen becomes
        a request on the unit's new task. A held complete never gets here (`step_decided` takes it first)."""
        for held in task.get("held") or []:
            if held["kind"] in ("blocked", "decision"):
                self.log(
                    "held-acted",
                    unit=task["packet"]["unit"],
                    task=successor_id,
                    held=held["kind"],
                    acted="request",
                )
                self.request(
                    successor_id,
                    held["kind"],
                    "%s (arrived while the earlier request was open)"
                    % (held["text"] or "worker " + held["kind"]),
                )

    def record_report(self, task_id, report, **changes):
        """Checkpoint the worker's report as PARTIAL: the unit is not COMPLETE until CI and the merge."""
        with self.book() as data:
            self.book_report(data, task_id, report, **changes)

    @staticmethod
    def book_report(data, task_id, report, **changes):
        # review_rounds is the driver's own count: the worker's value is never trusted.
        checkpoint(
            data,
            task_id,
            dict(report, status="PARTIAL", **dict({"review_rounds": 0}, **changes)),
        )

    def take_report(self, task_id, text):
        """The hand-in one worker's `report` call carried, read the moment it arrives: accepted, or refused back to
        that worker with the exact errors. The Lead is asked only for a BLOCKED report, or when the same worker has
        been refused `PAYLOAD_WARNINGS` times already."""
        report, error = read_hand_in(self.task(task_id), task_id, text)
        unit = self.unit_of(task_id)
        if error:
            self.log("report-refused", unit=unit, task=task_id, reason=error, payload=text)
            return self.refuse_report(task_id, error)
        requested = None
        with self.book() as data:
            notes = _unread_notes(data, unit)
            if not notes:
                self.log("report", unit=unit, task=task_id, report=report)
                if report["status"] == "BLOCKED":
                    reason = "%s: %s" % (report["summary"], report["blocker"])
                    requested = self.book_request(
                        data, task_id, "blocked", reason, from_hand_in=True
                    )
                else:
                    data["tasks"][task_id].update(
                        gate="reported", handed_in=report, updated_at=now()
                    )
        if notes:
            return _return_notes(self, task_id, notes)
        if requested is not None:
            self.announce_request(task_id, "blocked", reason, requested)

    def refuse_report(self, task_id, error):
        """Tell the worker what its hand-in got wrong, in its own session; a third refusal is the Lead's."""
        refused = int(self.task(task_id).get("refused") or 0)
        if refused >= PAYLOAD_WARNINGS:
            return self.contract_error(
                task_id, "report", "refused %d times: %s" % (refused + 1, error)
            )
        self.mark(task_id, refused=refused + 1)
        return self.nudge(
            task_id,
            "Your hand-in was refused: %s. Fix it and hand it in again: your agent-runtime `report` call "
            "carries the whole report JSON as its text." % error,
        )

    def nudge(self, task_id, text, *, note_ids=()):
        """Put `text` to the task's worker in its own session: the live pane is resumed, a gone one replaced. The
        new assignment is the one whose report the task then waits for."""
        task = self.task(task_id)
        packet = task["packet"]
        name = packet["worker"]
        runtime_id, assignment_id = self.ensure_agent(
            name,
            "worker",
            self.unit_of(task_id),
            {
                "kind": "worker",
                "name": name,
                "task": text,
                "cwd": packet["checkout"],
                "cli": packet.get("backend") or self.args.cli,
                "model": packet.get("model"),
                "effort": packet.get("effort"),
            },
            attempt="%s-nudge%d" % (task_id, int(task.get("nudges") or 0)),
        )
        with self.book() as data:
            data["tasks"][task_id].update(
                runtime_id=str(runtime_id),
                assignment_id=assignment_id,
                nudges=int(task.get("nudges") or 0) + 1,
                gate=None,
                updated_at=now(),
            )
            self.keep_address(data, task_id, name)
            _book_returned_notes(self, data, task_id, note_ids)
        self.nudged = True

    def take_verdict(self, task_id, text):
        """The verdict one reviewer's `report` call carried, read the moment it arrives: accepted and booked on the
        task, or refused back to that reviewer with the exact errors. The Lead is asked only after
        `PAYLOAD_WARNINGS` refusals. A verdict is the reviewer's reading of the commit the worker reported."""
        task, unit = self.task(task_id), self.unit_of(task_id)
        verdict, error = read_verdict(text)
        if error:
            self.log("review-refused", unit=unit, task=task_id, reason=error, payload=text)
            return self.refuse_verdict(task_id, error)
        self.log("review", unit=unit, task=task_id, commit=task["report"]["head"], **verdict)
        self.pull.defer_review(unit, task["report"]["head"], verdict.get("findings", []))
        self.mark(task_id, gate="reviewed", verdict=verdict, reviewed_commit=task["report"]["head"])

    def refuse_verdict(self, task_id, error):
        """Tell the reviewer what its verdict got wrong, in its own session; a third refusal is the Lead's."""
        review = self.task(task_id)["review"]
        refused = int(review.get("refused") or 0)
        if refused >= PAYLOAD_WARNINGS:
            return self.contract_error(
                task_id, "review", "verdict refused %d times: %s" % (refused + 1, error)
            )
        self.mark(task_id, review=dict(review, refused=refused + 1))
        return self.resume_reviewer(
            task_id,
            "Your verdict was refused: %s. Fix it and hand it in again: your agent-runtime `report` call "
            "carries the verdict JSON alone as its text, with no prose before or after it." % error,
        )

    def review_ended(self, task_id, reason):
        """The reviewer's turn ended with no verdict: it is told so once, and the Lead is asked when it happens again."""
        review = self.task(task_id)["review"]
        self.log("review-ended", unit=self.unit_of(task_id), task=task_id, reason=reason)
        if review.get("ended"):
            return self.request(task_id, "review", reason)
        self.mark(task_id, review=dict(review, ended=True))
        return self.resume_reviewer(
            task_id,
            "You ended without a verdict; hand it in: your agent-runtime `report` call carries the verdict JSON as "
            "its text.",
        )

    def resume_reviewer(self, task_id, text, fresh=False):
        """Put `text` to the unit's reviewer in its own session (a gone pane is replaced, and told where its brief
        is); the new assignment is the one whose verdict the task then waits for. `fresh` is a reviewer put on in
        place of one stopped for never starting: `text` is its whole task, the first-review brief, and the round
        remembers it was replaced."""
        task = self.task(task_id)
        packet, review = task["packet"], task["review"]
        backend, model = self.gate_step("reviewer", "large")
        sent = int(review.get("sent") or 0) + 1
        _, assignment_id = self.ensure_agent(
            review["name"],
            "reviewer",
            packet["unit"],
            {
                "kind": "worker",
                "name": review["name"],
                "task": text
                if fresh
                else "%s Your brief: %s." % (text, Path(review["dir"]) / "task.md"),
                "cwd": packet["checkout"],
                "cli": backend,
                "model": model,
                "effort": self.step_effort("reviewer", "high"),
            },
            fresh=fresh,
            attempt="%s-%d" % (Path(review["dir"]).name, sent),
        )
        self.nudged = True
        self.mark(
            task_id,
            gate="reviewing",
            review=dict(
                self.task(task_id)["review"],
                assignment_id=assignment_id,
                sent=sent,
                **({"replaced": True} if fresh else {}),
            ),
        )

    def not_started(self, task_id, role, assignment_id, reason):
        """The runtime saw an attempt produce nothing. A reviewer not yet replaced in this round is stopped and a
        fresh one gets the first-review brief, with no request; a worker, or a reviewer already replaced, is the
        Lead's, who is told the way out. The attempt is named so the Lead can tell which one never started."""
        review = self.task(task_id).get("review") or {}
        if role == "reviewer" and not review.get("replaced"):
            self.stop_agent(review["name"], self.unit_of(task_id), "not_started")
            return self.resume_reviewer(
                task_id,
                "Read %s and follow it. Hand in the verdict as the text of your `report` call."
                % (Path(review["dir"]) / "task.md"),
                fresh=True,
            )
        return self.request(task_id, "not_started", "%s (attempt %s)" % (reason, assignment_id))

    def contract_error(self, task_id, where, error):
        """A handoff file broke its contract: log it, and the Lead decides."""
        self.log(
            "contract-error",
            unit=self.unit_of(task_id),
            task=task_id,
            where=where,
            error=str(error)[:500],
        )
        return self.request(task_id, where, str(error))

    def log_clarifications(self, task_id, source, document, path):
        """One `clarification` event per entry the agent listed; a file is read once, however often its step runs."""
        key = str(path) + json.dumps(document.get("clarifications") or [], sort_keys=True)
        if key in (self.task(task_id).get("clarified") or []):
            return
        for entry in document.get("clarifications") or []:
            self.log(
                "clarification",
                unit=self.unit_of(task_id),
                task=task_id,
                source=source,
                finding=entry["finding"],
                asked_by=entry["asked_by"],
                note=cell(entry["note"], 300),
            )
        with self.book() as data:
            data["tasks"][task_id].setdefault("clarified", []).append(key)
