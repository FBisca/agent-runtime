"""What Dispatcher's own agents are told, and whether real agents were judged on it.

A prompt's first line is its mark. It starts as `<!-- unvalidated: … -->`. Once live runs were
evaluated, it becomes `<!-- validated <date> <digest>: <which runs> -->`, where `digest` is of the
text below it: a prompt that changed since is unvalidated again. Scripted models validate nothing.
"""

import hashlib
import re
from importlib import resources

MARK = re.compile(r"<!-- (?:unvalidated|validated \d{4}-\d\d-\d\d ([0-9a-f]{12})): \S.* -->\n")
OF = {
    "triage": "triage-",
    "planning": "plan-",
    "building": "build-",
    "explaining": "explain-",
    "checking": "check-",
}  # which step each prompt's name starts with


SAID = "The instructions of its agents are not validated on live runs yet."


def _folder():
    return resources.files("agent_dispatcher").joinpath("prompts")


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def text(name: str, words: dict[str, str]) -> str:
    """The prompt as its agent gets it: without its mark, and with these words filled in."""
    said = _folder().joinpath(name).read_text(encoding="utf-8")
    if mark := MARK.match(said):
        said = said[mark.end() :]
    for word, value in words.items():
        said = said.replace(f"{{{word}}}", value)
    return said


def unvalidated(step: str) -> bool:
    """Whether any agent of this step follows a text that no live run was evaluated for."""
    for each in _folder().iterdir():
        if each.name.startswith(OF[step]) and each.name.endswith(".md"):
            said = each.read_text(encoding="utf-8")
            mark = MARK.match(said)
            if not mark or mark[1] != digest(said[mark.end() :]):
                return True
    return False
