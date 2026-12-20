"""The permission prompts of a run's implementers: what the Lead is shown, and how the answer gets back.

The permission hook (`hooks/permission_request.py`) holds the prompt of a command its rules leave to someone. While it
waits, the prompt is a file under `PROMPTS` which the hook's process keeps locked, and the answer is a file of the same
name under `ANSWERS`. Whoever creates the answer first settles the prompt: the Lead through `decide`, the driver when
it sees the prompt is gone, or the hook when it lets go. Both folders lie under the run's `receipts/`, which the
PreToolUse guard keeps workers from writing.
"""

import fcntl
import json
import os
import re
import tempfile
from pathlib import Path

from .. import contracts, narrate
from ..runtime_client import permission_refusal
from ..timeutil import iso as now
from .state import Refused

PROMPTS = ("receipts", "prompts")
ANSWERS = ("receipts", "answers")
PERMISSION_LOG = ("receipts", "permissions.jsonl")
CLOSED = "closed"  # the answer that settles a prompt nobody answered
GONE = "the prompt is gone: "
LEFT_STANDING = "; nobody answered its permission request in time, so this prompt is a person's to answer: press no key yourself"


def _prompt_path(run_dir, prompt_id):
    """The prompt's file, or None for an id that is not the hook's: it names a file."""
    if not re.fullmatch(r"[0-9a-f]{32}", str(prompt_id)):
        return None
    return Path(run_dir).joinpath(*PROMPTS, prompt_id + ".json")


def open_prompt(run_dir, prompt_id):
    """The prompt as its hook wrote it, or None once it is closed: answered, or its hook no longer holds the lock."""
    path = _prompt_path(run_dir, prompt_id)
    if path is None or Path(run_dir).joinpath(*ANSWERS, path.name).exists():
        return None
    try:
        with open(path, encoding="utf-8") as stream:
            try:
                # Shared, so two readers never take each other for the hook.
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return json.load(stream)
    except FileNotFoundError:
        pass
    return None


def open_prompts(run_dir):
    """Every open prompt of the run, oldest first."""
    found = (open_prompt(run_dir, p.stem) for p in Path(run_dir).joinpath(*PROMPTS).glob("*.json"))
    return sorted(filter(None, found), key=lambda prompt: prompt["at"])


def give_answer(run_dir, prompt_id, answer, reason):
    """Settle an open prompt. False when it closed first, and then nothing was given."""
    if open_prompt(run_dir, prompt_id) is None:
        return False
    folder = Path(run_dir).joinpath(*ANSWERS)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, draft = tempfile.mkstemp(dir=folder, suffix=".draft")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"answer": answer, "reason": reason}, stream)
        os.link(draft, folder / (prompt_id + ".json"))
    except FileExistsError:
        return False
    finally:
        os.unlink(draft)
    return True


def prompt_shown(run_dir, prompt_id, decide):
    """What the Lead's request says of the prompt it is about, or None when the prompt closed before it was written."""
    prompt = prompt_id and open_prompt(run_dir, prompt_id)
    return _shown(prompt, decide) if prompt else None


def _shown(prompt, decide):
    """The request's `permission`. `decide` is how the command that answers it begins, as the ledger holds it."""
    return dict(
        {key: prompt[key] for key in contracts.PERMISSION_FIELDS},
        decide='%s "<action>" --reason "<why>" --prompt %s' % (decide, prompt["id"]),
    )


def leads_answer(run_dir, prompt_id):
    """What the Lead answered this prompt, as the hook reads it, or None when the Lead did not."""
    path = _prompt_path(run_dir, prompt_id)
    if path is None:
        return None
    try:
        given = json.loads(Path(run_dir).joinpath(*ANSWERS, path.name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return given if given["answer"] in contracts.PERMISSION_ACTIONS else None


def booked(data, unit, path):
    """What the ledger holds of the unit's open request at this path, or {}. The request's file lies where a worker
    can write and the ledger does not, so the ledger says which prompt it is about."""
    for task in data.get("tasks", {}).values():
        asked = task.get("request") or {}
        if task.get("gate") == "requested" and task["packet"]["unit"] == unit:
            return asked if Path(asked["path"]).name == path.name else {}
    return {}


def answerable_prompt(run_dir, lead, asked, path, request, action, read):  # noqa: PLR0913
    """The open prompt this answer may settle, or a refusal. `asked` is the ledger's own record of the unit's open
    request, `path` and `request` that request's file, and `read` the id of the prompt the Lead read.

    Only that id says which prompt an answer is for: a request's number comes back when its file was removed. The
    prompt itself says who may allow it. The request says what the Lead read, so all it shows of the prompt must be
    what the driver would write of it now.

    This stops mistakes and mix-ups, not a worker set on deceiving: one that changes the file and puts it back, or
    leaves its terminal and drops every marker, runs as the same user as the Lead and is not stopped."""
    waits = asked.get("permission")
    if not waits:
        raise Refused(GONE + "the unit's open request asks about something else", "read %s" % path)
    refusal = permission_refusal(lead)
    if refusal:
        raise Refused(refusal, "leave it to them; a worker waits, or hands in what it cannot do")
    if not read:
        raise Refused(
            "the answer does not name the prompt it is for",
            "read %s, and run the `decide` command it spells out, with --prompt" % path,
        )
    if read != waits:
        raise Refused(
            GONE + "%s has another prompt open now" % path.parent.name,
            "read %s before you answer it" % path,
        )
    prompt = open_prompt(run_dir, waits)
    if prompt is None:
        raise Refused(
            GONE + "nothing waits on the command in %s any more" % path,
            "the driver closes the request on its next round; answer nothing",
        )
    shown, wrote = request.get("permission") or {}, _shown(prompt, asked.get("decide"))
    changed = sorted(key for key in {*shown, *wrote} if shown.get(key) != wrote.get(key))
    if changed:
        raise Refused(
            GONE + "%s shows another %s than the one that waits" % (path, " and ".join(changed)),
            "that file was changed after the driver wrote it; answer nothing here, and have a person answer in the "
            "worker's terminal",
        )
    if action == contracts.ALLOW_ONCE and prompt["person"]:
        raise Refused(
            "only a person may allow this command: a person must answer it in the worker's terminal",
            "hand it to a person, or `refuse` it with a reason the worker can act on",
        )
    return prompt


def answer_prompt(run_dir, prompt, action, reason):
    """Log the Lead's answer, then hand it to the hook: an answer nobody can read back is not given."""
    try:
        _record(run_dir, prompt, action, reason)
    except OSError as error:
        raise Refused(
            "the run's permission log cannot be written (%s), so the answer was not given" % error,
            "make %s writable, then answer again" % Path(run_dir).joinpath(*PERMISSION_LOG),
        ) from None
    if not give_answer(run_dir, prompt["id"], action, reason):
        _record(run_dir, prompt, CLOSED, "the prompt closed before the answer above reached it")
        raise Refused(GONE + "it closed while you answered", "answer nothing; nothing was allowed")


def _record(run_dir, prompt, action, reason):
    """One line in the log the hook writes its verdicts to, under the same lock, after taking out a line that was cut
    short."""
    line = {
        "at": now(),
        "worker": prompt["worker"],
        "request": prompt["id"],
        "answer": action,
        "reason": reason,
    }
    path = Path(run_dir).joinpath(*PERMISSION_LOG)
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b", buffering=0) as log:
        fcntl.flock(log, fcntl.LOCK_EX)
        held = log.read()
        if held and not held.endswith(b"\n"):
            log.truncate(held.rfind(b"\n") + 1)
        data = (json.dumps(line) + "\n").encode()
        if log.write(data) != len(data):
            raise OSError("the permission log took only part of a line")


def at_a_prompt(assignments):
    """The assignments whose terminal the runtime saw waiting on a prompt."""
    return {
        a.get("assignment_id")
        for a in assignments
        if a.get("state") == "blocked" and a.get("runtime_state") == "blocked"
    }


def expire_prompts(driver, assignments):
    """Expire each prompt request whose dialog is gone: its agent is back at work, or ended its turn, with no report of
    its own. A permission request also ends with its hook, and one whose terminal was not seen blocked yet is not over:
    the terminal's state arrives after the prompt does."""
    blocked = at_a_prompt(assignments)
    back = {
        a.get("assignment_id")
        for a in assignments
        if a.get("state") == "working" and a.get("runtime_state") in ("working", "idle", "done")
    }
    gone = {}  # task id -> whether the harness's own prompt is still on the screen
    with driver.book() as data:
        for task_id, task in data["tasks"].items():
            asked = task.get("request") or {}
            waits, held = asked.get("prompt"), asked.get("permission")
            if task.get("gate") != "requested" or not waits:
                continue
            if held and waits in blocked:
                asked["seen"] = True
            if held and open_prompt(driver.run_dir, held) is None:
                gone[task_id] = waits in blocked
            elif waits in back and (asked.get("seen") or not held):
                gone[task_id] = False
    for task_id, left in gone.items():
        driver.expire_prompt(task_id, left)


def attend_prompts(driver, assignments):
    """Ask the Lead about each open prompt whose ticket waits for its worker. A unit has one request at a time, so a
    second prompt waits for the first; the request the driver raised for the same dialog before its hook had judged
    the command makes way."""
    for prompt in open_prompts(driver.run_dir):
        mine = prompt["assignment_id"]
        with driver.book() as data:
            task_id, early = next(
                (
                    (key, task.get("gate") == "requested")
                    for key, task in data["tasks"].items()
                    if task.get("assignment_id") == mine
                    and task["status"] not in ("COMPLETE", "RELEASED")
                    and (not task.get("gate") or _raised_early(task, mine))
                ),
                (None, False),
            )
        if task_id is None:
            continue
        if early and not driver.close_prompt(
            task_id, "the prompt's permission request replaces it"
        ):
            continue
        if prompt["person"]:
            menu = (contracts.REFUSE,)
            way_out = (
                "a person must answer it in the worker's terminal, or `refuse` it with a reason"
            )
        else:
            menu = contracts.PERMISSION_ACTIONS
            way_out = "read the command in this request, then `allow once` or `refuse` it"
        driver.request(
            task_id,
            "permission",
            "%s waits on a permission prompt: %s; %s" % (prompt["worker"], prompt["why"], way_out),
            menu=menu,
            prompt=mine,
            permission=prompt["id"],
            seen=mine in at_a_prompt(assignments),
        )


def _raised_early(task, assignment_id):
    """Whether the unit's request is about this worker's dialog but not yet about its command."""
    asked = task.get("request") or {}
    return (
        task.get("gate") == "requested"
        and asked.get("prompt") == assignment_id
        and not asked.get("permission")
    )


def settle_prompt(driver, task_id, request):
    """The Lead answered: the hook has the answer already, so the unit goes back to its step in one write, and what
    its worker sent meanwhile is read."""
    task = driver.task(task_id)
    unit, held = task["packet"]["unit"], task.get("held") or []
    try:
        decision = contracts.load(request["decision"], contracts.validate_decision)
    except contracts.ContractError as error:  # the answer took effect all the same
        decision = {"action": "unreadable", "reason": str(error)}
    action, reason = decision["action"], decision["reason"]
    narrate.say("info", "decide", "Lead answered %s: %s" % (action, reason), task=task_id)
    driver.log("decision", unit=unit, task=task_id, action=action, reason=reason[:500])
    driver.mark(task_id, gate=task["request"]["from_gate"], held=[])
    driver.write_status(unit.upper(), "IN PROGRESS")
    finished = next((m for m in held if m["kind"] == "complete"), None)
    if finished:
        driver.log("held-acted", unit=unit, task=task_id, held="complete", acted="reported")
        return driver.take_report(task_id, finished["text"])
    driver.replay_held(task, task_id)
