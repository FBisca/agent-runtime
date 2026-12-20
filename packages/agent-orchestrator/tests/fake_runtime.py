"""The fake agent-runtime: the runtime the driver talks to, answered in process.

The driver asks the runtime through one seam (`runtime_process` in `orchestrate.py`), so the tests answer it here
instead of starting a process per call. The executable the fixture puts on PATH is a wrapper around this module: one
contract, two ways to reach it.

The state lives in files under `FAKE_RUNTIME_HOME`, so a run can be scripted before it starts and read after it ends:
`calls.jsonl` (every call), `waits.json` (the scripted wait steps), `states.json` (the agents' states: a name's state is what `status` answers, `error` makes the call fail, `not_found`
answers `unknown` the way hc does for a terminal it has none of, and `unreadable` answers `unknown` for a failed
read), `refuse.json`
(the names the runtime refuses to spawn), `refuse_resume.json` (name -> the error text the runtime refuses each resume of
that name with, as it does a pane blocked on a login), `stopped.json` (the names the driver stopped) and `assignments.json` (the
assignment ids each agent was given).

A wait step may name the agents it reports for: `agents` lists the agents the runtime still holds open, `complete`
lists the agents that finished their turn with a `complete` message, and `runtime_state` is the state the runtime
observed for them (`idle` when the turn ended without a message). The ids come from the assignments the runtime gave
out, so a step keeps naming the right agent after a resume.

A resume of a worker (a fix round) replaces `checks.json` with `checks-fixed.json` when scripted, so CI turns
green once the fix is pushed. A worker hands its report, and a reviewer its verdict, in as the text of its `complete` message: a step's `write` of a path named
`report.json`, `review.json` or `report.<n>.json` is not written to disk, its text becomes the text of the step's `complete`
messages, with `@HEAD` read as the sha the checkout is at once the step's commands ran.
"""

import io
import json
import os
import re
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from typing import Any


class Completed:
    """What `subprocess.run` returns: the exit code and the two streams."""

    def __init__(self, argv, returncode=0, stdout="", stderr=""):
        self.args = argv
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def read_lines(path):
    """The file's lines, or nothing when it is not there."""
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as stream:
        return stream.read().splitlines()


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as stream:
        stream.write(text)


def read_json(path, default=None) -> Any:
    """The file's JSON, or the default when it is not there."""
    if not os.path.exists(path):
        return default if default is not None else []
    with open(path, encoding="utf-8") as stream:
        return json.load(stream)


def write_json(path, value):
    """The file's new content."""
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(value, stream)


def assignment_ids(home):
    """The assignment ids each agent was given, oldest first: name -> [id, ...]."""
    return read_json(os.path.join(home, "assignments.json"), {}) or {}


def remember_assignment(home, name, assignment_id):
    """The agent's assignment ids, for the wait steps that name it."""
    ids = assignment_ids(home)
    known = list(ids.get(name) or [])
    if assignment_id not in known:
        known.append(assignment_id)
    ids[name] = known[-5:]
    write_json(os.path.join(home, "assignments.json"), ids)


def answer(name, assignment_id):
    """The agent's answer: its worker id, assignment id, name, address and parent."""
    return {
        "worker_id": "w-" + name,
        "assignment_id": assignment_id,
        "name": name,
        "address": "term-" + name,
        "parent": "driver",
    }


def run_command(command):
    """A command the Lead runs during a wait step. The engine's own CLI runs in this process: a process per `decide`
    cost a wake test seconds, and the CLI's exit code and output are the same either way."""
    if command[1:4] == ["-B", "-m", "agent_orchestrator"]:
        from agent_orchestrator import driver

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = driver.run_cli(command[4:])
            except SystemExit as exit:
                code = exit.code if isinstance(exit.code, int) else int(exit.code is not None)
        if code:
            raise subprocess.CalledProcessError(code, command, out.getvalue(), err.getvalue())
        return
    subprocess.run(command, check=True, capture_output=True)


def process(argv, timeout=None):  # noqa: PLR0912, PLR0915
    """The answer to one `agent-runtime call <tool> --lead <lead> --json <arguments>` argv (without the program name)."""
    del timeout  # the seam passes one; the fake answers at once, so there is nothing to time out
    if argv[:1] == ["resolve"]:  # `plan approve` asks who the caller is; here a verified Lead
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({"role": "lead", "caller": {"kind": "lead", "verified": True}}), ""
        )
    home = os.environ["FAKE_RUNTIME_HOME"]
    tool = argv[1]
    lead = argv[argv.index("--lead") + 1] if "--lead" in argv else None
    args = json.loads(argv[argv.index("--json") + 1]) if "--json" in argv else {}
    events_path = os.environ.get("FAKE_EVENTS", "")
    seen = read_lines(events_path) if events_path and os.path.exists(events_path) else []
    with open(os.path.join(home, "calls.jsonl"), "a", encoding="utf-8") as log:
        log.write(json.dumps({"tool": tool, "lead": lead, "args": args, "events": seen}) + "\n")
    rows = [json.loads(line) for line in read_lines(os.path.join(home, "calls.jsonl"))]
    nth = sum(1 for r in rows if r["tool"] == tool and r["args"].get("name") == args.get("name"))
    if tool == "spawn":
        if args["name"] in read_json(os.path.join(home, "refuse.json")):
            return Completed(
                argv,
                1,
                json.dumps({"content": [{"type": "text", "text": "name_taken"}], "isError": True}),
            )
        # A name spawned again has a new, live terminal. The first spawn keeps the state a test scripted for the name.
        states = read_json(os.path.join(home, "states.json"))
        if nth > 1 and states.pop(args["name"], None) is not None:
            write_json(os.path.join(home, "states.json"), states)
        stopped_path = os.path.join(home, "stopped.json")
        stopped = read_json(stopped_path)
        if args["name"] in stopped:
            write_json(stopped_path, [n for n in stopped if n != args["name"]])
        assignment = answer(
            args["name"], "a-%s%s" % (args["name"], "" if nth == 1 else "-%d" % nth)
        )
        addresses = read_json(os.path.join(home, "addresses.json"), {})
        assignment["address"] = addresses.get(args["name"], assignment["address"])
        remember_assignment(home, args["name"], assignment["assignment_id"])
        return Completed(argv, 0, json.dumps(assignment))
    if tool == "receive_events":
        queue_path = os.path.join(home, "waits.json")
        queue = read_json(queue_path)
        step = queue.pop(0) if queue else {}
        write_json(queue_path, queue)
        # A step's files land first and its commands run next; a file naming `@HEAD` is written last, with the sha
        # the checkout is at once those commands ran, as a reviewer who reviewed that commit would record it.
        writes = step.pop("write", [])
        # A worker hands its report in as the text of its `complete`, so a step that "writes" a task's
        # `report*.json` has the worker say that text; nothing is written to disk.
        handed = [
            w
            for w in writes
            if re.fullmatch(r"(report|review)(\.\d+)?\.json", os.path.basename(w[0]))
        ]
        writes = [w for w in writes if w not in handed]
        for path, text in writes:
            if "@HEAD" not in text:
                write_text(path, text)
        for path, old, new in step.pop("replace", []):
            with open(path, encoding="utf-8") as stream:
                text = stream.read()
            assert old in text, old
            with open(path, "w", encoding="utf-8") as stream:
                stream.write(text.replace(old, new, 1))
        for command in step.pop("run", []):
            run_command(command)
        for path, text in writes:
            if "@HEAD" in text:
                head = subprocess.run(
                    ["git", "-C", os.environ["FAKE_CHECKOUT"], "rev-parse", "HEAD"],
                    capture_output=True,
                    text=True,
                ).stdout.strip()
                write_text(path, text.replace("@HEAD", head))
        answered = wait_answer(home, step)
        for message in answered.get("messages") or []:
            if handed and message["kind"] == "complete":
                message["text"] = handed[-1][1]
            if message["kind"] == "complete":
                if (
                    "@HEAD" in message["text"]
                ):  # the sha the checkout is at once the step's commands ran
                    head = subprocess.run(
                        ["git", "-C", os.environ["FAKE_CHECKOUT"], "rev-parse", "HEAD"],
                        capture_output=True,
                        text=True,
                    ).stdout.strip()
                    message["text"] = message["text"].replace("@HEAD", head)
        keep_progress(home, answered)
        return Completed(argv, 0, json.dumps(answered))
    if tool == "message":
        if read_json(os.path.join(home, "refuse_message.json"), False):
            return Completed(argv, 1, "", "message temporarily refused")
        inbox_path = os.path.join(home, "inbox.json")
        inbox = read_json(inbox_path, [])
        envelope = dict(args, lead=lead)
        previous = next((m for m in inbox if m["message_id"] == args["message_id"]), None)
        if previous is not None and previous != envelope:
            return Completed(argv, 1, "", "message_id conflict")
        if previous is None:
            inbox.append(envelope)
            write_json(inbox_path, inbox)
        return Completed(argv, 0, json.dumps(envelope))
    if tool == "status":
        states = read_json(os.path.join(home, "states.json"))
        state = states.get(args["name"], "idle")
        if state == "error":
            return Completed(argv, 1, "", "the runtime does not know this agent")
        if state in ("not_found", "unreadable"):
            # what the real `status` answers when hc cannot read the terminal: `unknown`, with the reason in
            # `native.error`. hc's own "no such terminal" is `not_found`; anything else is a failed read.
            reason = (
                json.dumps(
                    {"error": {"kind": "not_found", "message": 'no terminal "%s"' % args["name"]}}
                )
                if state == "not_found"
                else "hc get timed out"
            )
            return Completed(
                argv,
                0,
                json.dumps({"name": args["name"], "state": "unknown", "native": {"error": reason}}),
            )
        record = {"name": args["name"], "state": state}
        progress = (read_json(os.path.join(home, "progress.json")) or {}).get(args["name"])
        if progress:
            record["progress"] = progress
        return Completed(argv, 0, json.dumps(record))
    if tool == "stop":
        states = read_json(os.path.join(home, "states.json"))
        states[args["name"]] = "exited"
        write_json(os.path.join(home, "states.json"), states)
        stopped_path = os.path.join(home, "stopped.json")
        write_json(stopped_path, read_json(stopped_path) + [args["name"]])
        return Completed(argv, 0, json.dumps({"name": args["name"], "state": "exited"}))
    if tool == "resume":
        refusals = read_json(os.path.join(home, "refuse_resume.json"), {})
        if args["name"] in refusals:
            return Completed(
                argv,
                1,
                json.dumps(
                    {"content": [{"type": "text", "text": refusals[args["name"]]}], "isError": True}
                ),
            )
        assignment = answer(args["name"], "r%d-%s" % (nth, args["name"]))
        remember_assignment(home, args["name"], assignment["assignment_id"])
        fixed = os.path.join(home, "checks-fixed.json")  # the checks a worker's fix leaves behind
        if os.path.exists(fixed) and not args["name"].endswith("-review"):
            os.replace(fixed, os.path.join(home, "checks.json"))
        return Completed(argv, 0, json.dumps(assignment))
    return Completed(argv, 0, json.dumps({}))


def keep_progress(home, answered):
    """As the runtime does: a progress report a step names is no message of `receive_events`; `status` holds it."""
    messages = answered.get("messages") or []
    if not any(message["kind"] == "progress" for message in messages):
        return
    path = os.path.join(home, "progress.json")
    kept = read_json(path) or {}
    for message in messages:
        if message["kind"] == "progress":
            kept.setdefault(message["worker_id"].removeprefix("w-"), []).append(
                {key: message[key] for key in ("message_id", "assignment_id", "text")}
            )
    write_json(path, kept)
    answered["messages"] = [m for m in messages if m["kind"] != "progress"]


def wait_answer(home, step):
    """What one wait answers: the step's own fields, plus the agents it names.

    `agents` lists the agents the runtime still holds open, `complete` the ones that finished their turn with a
    `complete` message, and `runtime_state` the state the runtime observed for them (`idle` when the turn ended
    without a message). The ids are the ones the runtime gave out, so a step keeps naming the right agent after a
    resume.
    """
    result: dict[str, Any] = dict({"reason": "empty", "reports": [], "unfinished": []}, **step)
    runtime_state = result.pop("runtime_state", None)
    complete = [name for name in result.pop("complete", []) or []]
    agents = [name for name in result.pop("agents", []) or [] if name not in complete]
    if not complete and not agents:
        return result
    known = assignment_ids(home)
    entries = list(result.get("assignments") or [])
    messages = list(result.get("messages") or [])
    for name in agents + complete:
        ids = list(known.get(name) or []) or ["a-" + name]
        entry = {
            "assignment_id": ids[-1],
            "worker_id": "w-" + name,
            "state": "working",
            "name": name,
        }
        if runtime_state:
            entry["runtime_state"] = runtime_state
        if name in complete:
            entry["state"] = "complete"
            for (
                assignment_id
            ) in ids:  # the message names every id the agent had: the driver keeps the one it knows
                messages.append(
                    {
                        "message_id": "m-fake-%s-%s" % (name, assignment_id),
                        "team_id": "team",
                        "worker_id": "w-" + name,
                        "assignment_id": assignment_id,
                        "sender": "w-" + name,
                        "recipient": "lead",
                        "kind": "complete",
                        "text": "complete - see run directory",
                    }
                )
        entries.append(entry)
    result["assignments"] = entries
    result["messages"] = messages
    result["unfinished"] = [
        entry["assignment_id"] for entry in entries if entry["state"] != "complete"
    ]
    return result


def main(argv):
    """The executable on PATH: answer one call and exit with its code."""
    result = process(argv)
    if result.stdout:
        print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="", file=sys.stderr)
    return result.returncode
