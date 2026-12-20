#!/usr/bin/env python3
"""Claude PermissionRequest hook: answer a shell prompt in the session of a run's current implementer. On Pi the
extension's permission link (`extensions/agent-runtime/`) runs it with the same input and reads the same answer; it
adds `shell_prefix`, what Pi runs in the same shell before every command.

`agent_runtime.permission_rules` judges the command; this entry finds the run the session works for, writes the
verdict to the run's log, and only then prints an allow or a refusal in the host's shape. A command the rules leave to
someone is put in front of the run's Lead, and the prompt is held until the Lead answers or ten minutes pass. In every
other session, without an answer, and on any error it prints nothing, so the host's own prompt stays: this hook is
never the only thing that holds a command back.

A held prompt is a file under `PROMPTS` that this process keeps locked: no lock, no open prompt, however the process
ended. Its answer is a file of the same name under `ANSWERS`, which whoever comes first creates: the Lead, through the
orchestrator's `driver/permissions.py`, or this hook when it lets go. So no answer is taken for a prompt that closed."""

import fcntl
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import NamedTuple

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

DRIVER = "orchestrate:"  # a driver leads its workers under this name and its plan's slug
LOG = ("receipts", "permissions.jsonl")  # the receipts guard keeps workers from writing here
PROMPTS, ANSWERS = ("receipts", "prompts"), ("receipts", "answers")
WAIT_SECONDS = (
    600  # hooks.json gives the hook a little longer, so it lets go before the host kills it
)
POLL_SECONDS = 0.25
clock, sleep = time.monotonic, time.sleep  # a test brings its own
BUSY_MS = 2000  # a prompt is already waiting, so this hook can outwait a writer the others cannot

# `proven` counts the sessions that showed the runtime they hold this terminal's work, and `mine` this session's proof.
WORKING = (
    "SELECT a.id, t.generation, "
    "(SELECT COUNT(*) FROM callers c WHERE c.scope=t.scope AND c.address=w.address AND c.team=t.id) AS proven, "
    "(SELECT COUNT(*) FROM callers c WHERE c.scope=t.scope AND c.address=w.address AND c.team=t.id "
    "AND c.generation=?) AS mine FROM assignments a JOIN workers w ON w.id=a.worker "
    "JOIN teams t ON t.id=a.team WHERE t.scope=? AND w.address=? AND w.active=1 "
    "AND a.current=1 AND a.state='working' ORDER BY a.rowid DESC LIMIT 1"
)


class Implementer(NamedTuple):
    run_dir: str
    assignment_id: str
    name: str
    worktree: str
    branch: str
    remote: str | None  # None when a driver that did not record it yet started the run


def assignment(hook_lib):
    """(the assignment this session works on, the slug of the run that gave it), or None.

    Every process below a worker inherits its terminal's id, so the id does not say who asks. The session is the
    worker's own when it is the program hc started in that terminal, and when no other session there has proved the
    assignment to the runtime in its place."""
    who = hook_lib.identity()
    if not who:
        return None
    db = hook_lib.open_readonly(busy_ms=BUSY_MS)
    try:
        row = db.execute(WORKING, (who[2], who[0], who[1])).fetchone()
    finally:
        db.close()
    if not row or not row["generation"].startswith(DRIVER):
        return None
    root = hook_lib.lib.hc_get(who[1])["pid"]
    if (row["proven"] and not row["mine"]) or not started_here(hook_lib.lib, who[2], root):
        return None
    return row["id"], row["generation"][len(DRIVER) :]


def started_here(lib, generation, root):
    """Whether the session is the first harness in the terminal whose program is `root`: that program itself, or one
    below it with only launchers between them."""
    pid = int(generation.partition(":")[0])
    while pid != root:
        entry = lib.ps_entry(pid)
        above = lib.ps_entry(entry[0]) if entry else None
        if not above or lib.cli_of_args(above[1]):
            return False
        pid = entry[0]
    return True


def run_dirs(slug):
    """Every folder of the default state folder that may hold the run, one per repository.

    A run kept under another `--state-dir` is out of reach: its worker's prompts get no answer and no log line."""
    from pre_tool_use import DEFAULT_ROOT

    root = os.path.expanduser(DEFAULT_ROOT)
    return [os.path.join(root, name, slug) for name in sorted(os.listdir(root))]


def builds(task, assignment_id):
    """Whether this attempt waits for the work of this assignment. A request the driver opened for the very prompt
    the hook is judging leaves the attempt where it was."""
    if task.get("status") != "ACTIVE" or task.get("assignment_id") != assignment_id:
        return False
    request = task.get("request") or {}
    own_prompt = request.get("from_gate") is None and request.get("prompt") == assignment_id
    return not task.get("gate") or (task["gate"] == "requested" and own_prompt)


def implementer(hook_lib):
    """The ticket this session builds, as its run's ledger names it, or None. Two repositories can run the same slug,
    so the assignment decides which ledger is this run's."""
    from pre_tool_use import LEDGER_KIND

    found = assignment(hook_lib)
    if not found:
        return None
    assignment_id, slug = found
    for run_dir in run_dirs(slug):
        try:
            with open(run_dir + ".json", encoding="utf-8") as stream:
                ledger = json.load(stream)
        except (OSError, ValueError):
            continue  # no run is here, or one that cannot be read: it names nobody
        if ledger.get("kind") != LEDGER_KIND:
            continue
        for task in ledger["tasks"].values():
            if builds(task, assignment_id):
                packet, claim = task["packet"], task["checkout_at_claim"]
                return Implementer(
                    run_dir,
                    assignment_id,
                    packet["worker"],
                    packet["checkout"],
                    claim["branch"],
                    ledger.get("remote"),
                )
    return None


def record(worker, verdict, prompt_id):
    """One line in the run's log, or an error: a verdict nobody can read back is not given. A verdict that leaves the
    command to someone names the prompt, as the Lead's answer to it will.

    A write that was cut short left a line without its end. Its verdict was never given either, so the next writer
    takes it out. The lock keeps the run's other workers from writing meanwhile."""
    line = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "worker": worker.name,
        "verdict": verdict.kind,
        "rule": verdict.rule,
        "programs": list(verdict.programs),
        **({"request": prompt_id} if prompt_id else {}),
    }
    data = (json.dumps(line) + "\n").encode()
    path = os.path.join(worker.run_dir, *LOG)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            os.ftruncate(fd, os.pread(fd, size, 0).rfind(b"\n") + 1)
        if os.write(fd, data) != len(data):
            raise OSError("the permission log took only part of a line")
    finally:
        os.close(fd)


def create(path, value, locked=False):
    """Write a new file whole, or fail because its name is taken: a reader never sees half of one, and of two writers
    one wins. Returns the open file, which holds the lock when `locked`."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    draft = "%s.%s.draft" % (path, uuid.uuid4().hex)
    stream = os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w")
    try:
        if locked:
            fcntl.flock(stream, fcntl.LOCK_EX)
        json.dump(value, stream)
        stream.flush()
        os.link(draft, path)
    except BaseException:
        stream.close()
        raise
    finally:
        os.unlink(draft)
    return stream


def lead_answer(worker, prompt_id, command, why, person):
    """What the Lead answered while this prompt was held: the answer file's object, or None when nobody did."""
    prompt = {
        "id": prompt_id,
        "at": datetime.now(timezone.utc).isoformat(),
        "assignment_id": worker.assignment_id,
        "worker": worker.name,
        "worktree": worker.worktree,
        "command": command,
        "why": why,
        "person": person,
    }
    shown = os.path.join(worker.run_dir, *PROMPTS, prompt_id + ".json")
    answered = os.path.join(worker.run_dir, *ANSWERS, prompt_id + ".json")
    held = create(shown, prompt, locked=True)
    try:
        until = clock() + WAIT_SECONDS
        while clock() < until and not os.path.exists(answered):
            sleep(POLL_SECONDS)
        try:
            create(answered, {"answer": "closed"}).close()
        except FileExistsError:
            with open(answered, encoding="utf-8") as stream:
                return json.load(stream)
        return None
    finally:
        os.unlink(shown)  # it holds the whole command
        held.close()


def decide(verdict, rules, ask):
    """The host's decision for a verdict, or None when the prompt stays. `ask` holds the prompt for the Lead."""
    if verdict.kind == rules.ALLOW:
        return {"behavior": "allow"}
    if verdict.kind == rules.REFUSE:
        return {"behavior": "deny", "message": verdict.reason}
    answer = ask() or {}
    if answer.get("answer") == "allow once" and verdict.kind == rules.LEAD:
        return {"behavior": "allow"}
    if answer.get("answer") == "refuse":
        message = "The run's Lead refused this command: %s" % answer["reason"]
        return {"behavior": "deny", "message": message}
    return None


def main(argv=None):
    import hook_lib  # inside the fail-open path: an import error must not fail the host
    from agent_runtime import permission_rules as rules

    payload = hook_lib.read_payload()
    if not payload or payload.get("hook_event_name") != "PermissionRequest":
        return
    if payload.get("tool_name") != "Bash" or payload.get("agent_id"):
        return  # another tool's prompt, or a native subagent's
    command, cwd = payload["tool_input"]["command"], payload["cwd"]
    if not isinstance(command, str) or not os.path.isabs(cwd):
        return
    if not rules.harmless_prefix(payload.get("shell_prefix", "")):
        return
    worker = implementer(hook_lib)
    if not worker:
        return
    place = rules.Place(
        worker.worktree, worker.branch, payload.get("scratchpad_dir"), cwd, worker.remote
    )
    verdict = rules.judge(command, place)
    left = verdict.kind in (rules.LEAD, rules.PERSON)
    prompt_id = uuid.uuid4().hex if left else None
    record(worker, verdict, prompt_id)
    decision = decide(
        verdict,
        rules,
        lambda: lead_answer(
            worker, prompt_id, command, rules.LEFT[verdict.rule], verdict.kind == rules.PERSON
        ),
    )
    if decision:
        output = {"hookEventName": "PermissionRequest", "decision": decision}
        print(json.dumps({"hookSpecificOutput": output}))


if __name__ == "__main__":
    try:
        import hook_lib

        hook_lib.fail_open(main)
    except Exception:  # an import error also leaves the host's own prompt
        pass
    sys.exit(0)
