"""How an agent in a place hands something to the program that supervises its run, and is answered.

A program such as Dispatcher opens the place with a folder for this. The agent calls one tool, its call
becomes a file there, and what the program says about it is the tool's result: kept, or what to correct.
So nobody has to read a result out of a conversation, or to end one for it.
"""

import json
import os
import time
import uuid
from pathlib import Path

from . import place

NAME = "hand_in"
ABOUT = (
    "Hand in what this run asks of you, such as a decision or a question for its owner. The result says "
    "whether it was kept; if not, correct it and hand it in again."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "what": {"type": "string", "description": "what it is, as your instructions name it"},
        "content": {"type": "object", "description": "its fields, as your instructions list them"},
    },
    "required": ["what", "content"],
}
LISTED = (NAME, ABOUT, SCHEMA)
ANSWER_SECONDS, LOOK_SECONDS = 60, 0.1
CALL, REPLY = ".call.json", ".reply.json"


def folder(env):
    """Where this agent hands in, or None where nobody takes anything."""
    opened = place.load(env)
    return Path(opened["hands_in"]) if opened and opened.get("hands_in") else None


def alone(env):
    """Whether this is the one tool the agent has: it reaches no other agent."""
    opened = place.load(env)
    return bool(opened) and not opened.get("team", True)


def call(arguments, env, cancelled=lambda: False):
    """(what the program said, whether it was refused)."""
    into = folder(env)
    what, content = arguments.get("what"), arguments.get("content")
    if into is None:
        return "nothing is handed in here", True
    if not isinstance(what, str) or not isinstance(content, dict):
        return "hand_in takes `what`, a word, and `content`, an object", True
    name = f"{time.time_ns()}-{uuid.uuid4().hex[:8]}"
    asked, reply = into / (name + CALL), into / (name + REPLY)
    _write(asked, {"what": what, "content": content})
    until = time.monotonic() + ANSWER_SECONDS
    try:
        while time.monotonic() < until and not cancelled():
            try:
                said = json.loads(reply.read_bytes())
                return said["says"], not said["kept"]
            except FileNotFoundError:
                time.sleep(LOOK_SECONDS)
    finally:
        for each in (asked, reply):
            each.unlink(missing_ok=True)
    return "nobody took it: the run may be stopping. Hand it in once more", True


def waiting(into):
    """What agents handed in and nobody answered yet, the oldest first: (its name, what, content)."""
    found = []
    for each in sorted(Path(into).glob("*" + CALL)):
        name = each.name.removesuffix(CALL)
        if (each.parent / (name + REPLY)).exists():
            continue
        try:
            said = json.loads(each.read_bytes())
        except FileNotFoundError:  # its caller gave up meanwhile
            continue
        found.append((name, said["what"], said["content"]))
    return found


def answer(into, name, says, kept=True):
    _write(Path(into, name + REPLY), {"kept": kept, "says": says})


def _write(file, said):
    """In one step: the other side reads it at any time."""
    new = file.with_name(file.name + ".new")
    new.write_text(json.dumps(said), encoding="utf-8")
    os.replace(new, file)
