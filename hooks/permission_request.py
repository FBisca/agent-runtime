#!/usr/bin/env python3
"""Claude PermissionRequest hook: answer a shell prompt in the session of a run's current implementer.

`agent_runtime.permission_rules` judges the command; this entry finds the run the session works for, writes the
verdict to the run's log, and only then prints an allow or a refusal in the host's shape. In every other session,
for a verdict that leaves the prompt to someone, and on any error it prints nothing, so the host's own prompt stays:
this hook is never the only thing that holds a command back."""

import fcntl
import json
import os
import re
import shlex
import sys
from datetime import datetime, timezone
from typing import NamedTuple

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

DRIVER = "orchestrate:"  # a driver leads its workers under this name and its plan's slug
LOG = ("receipts", "permissions.jsonl")  # the receipts guard keeps workers from writing here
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
    name: str
    worktree: str
    branch: str


def assignment(hook_lib):
    """(the assignment this session works on, the slug of the run that gave it, hc's record of the terminal), or None.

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
    terminal = hook_lib.lib.hc_get(who[1])
    if (row["proven"] and not row["mine"]) or not started_here(
        hook_lib.lib, who[2], terminal["pid"]
    ):
        return None
    return row["id"], row["generation"][len(DRIVER) :], terminal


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


def run_dirs(slug, terminal):
    """Every folder that may hold the run: in the default state folder, one per repository, and wherever the command
    that started the terminal says. A run can keep its state anywhere, and its driver starts a worker by naming a file
    below `<state>/<repository>/<slug>/`."""
    from pre_tool_use import DEFAULT_ROOT

    root = os.path.expanduser(DEFAULT_ROOT)
    if os.path.isdir(root):
        yield from (os.path.join(root, name, slug) for name in sorted(os.listdir(root)))
    words = terminal["argv"]
    if words[1:2] == ["-lc"]:  # the runtime quoted the command for the login shell that runs it
        words = shlex.split(words[2])
    for word in words:
        for end in re.finditer("/%s(?=/)" % re.escape(slug), word):
            for start in re.finditer(r"(?<!\S)/", word[: end.start() + 1]):
                yield word[start.start() : end.end()]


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
    assignment_id, slug, terminal = found
    for run_dir in run_dirs(slug, terminal):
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
                return Implementer(run_dir, packet["worker"], packet["checkout"], claim["branch"])
    return None


def record(worker, verdict):
    """One line in the run's log, or an error: a verdict nobody can read back is not given.

    A write that was cut short left a line without its end. Its verdict was never given either, so the next writer
    takes it out. The lock keeps the run's other workers from writing meanwhile."""
    line = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "worker": worker.name,
        "verdict": verdict.kind,
        "rule": verdict.rule,
        "programs": list(verdict.programs),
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


def answer(verdict, rules):
    """The host's decision for a verdict, or None when the prompt is left to someone."""
    if verdict.kind == rules.ALLOW:
        return {"behavior": "allow"}
    if verdict.kind == rules.REFUSE:
        return {"behavior": "deny", "message": verdict.reason}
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
    worker = implementer(hook_lib)
    if not worker:
        return
    place = rules.Place(worker.worktree, worker.branch, payload.get("scratchpad_dir"), cwd)
    verdict = rules.judge(command, place)
    record(worker, verdict)
    decision = answer(verdict, rules)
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
