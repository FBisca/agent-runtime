"""Text the operator reads in a pager of its own: what it says, how it is folded and what shows it."""

import os
import re
import shlex
import shutil
import subprocess
import textwrap

from .triage_consent import inert
from .triage_terminal import last_line

# Longer lines are hard to follow, however wide the terminal is.
WIDTH = 92
REASONS = {
    "bound-reached": "too many matches to read them all",
    "no-match": "nothing matched",
    "read-failed": "GitHub could not be read",
    "revision-unavailable": "its latest version could not be read",
    "sensitive-content": "held back, it may contain a secret",
    "source-omitted": "some files were held back",
    "unverified-repository": "the checkout could not be verified",
    "unverified-revision": "its latest version could not be verified",
}
# How long a Next step may be, and how many sentences of a longer one are shown.
SENTENCES, STEP_CHARS = 3, 320
# An indent with a list item's mark, which the rest of its text stands under.
LEAD = re.compile(r"\s*(?:(?:[-*]|\d+\.) +)?")
LESS = ["less", "-R", "-+F", "-Ps↑↓ scroll  ← back"]
# Left goes back, as on every other screen; a less that does not know this variable has `q`.
LESS_KEYS = {"LESSKEY_CONTENT": "#command\n\\kl quit\n"}


def clean(text) -> str:
    """Text from a plan, a ledger or a terminal, with nothing that could move the cursor."""
    return "".join(char for char in str(text).expandtabs() if char.isprintable())


def folded(text: str, room: int, language: str = "") -> str:
    """The text in lines of at most `room`, broken between words: bat itself cuts anywhere."""
    lines = []
    for line in text.splitlines():
        line = clean(line)
        lead = "> " if line.startswith("> ") else " " * (len(line) - len(LEAD.sub("", line, 1)))
        # In YAML a value's next line would otherwise read as a key of its own.
        lead += "  " if language == "yaml" else ""
        lines += textwrap.wrap(
            line, room, subsequent_indent=lead[: room // 2], break_on_hyphens=False
        ) or [""]
    return "\n".join(lines) + "\n"


def viewer(language: str) -> list[str]:
    """The command that shows what it is given and waits for the operator."""
    if not shutil.which("bat"):
        return LESS
    shown = ["--style=plain", "--color=always", "--wrap=never", "--paging=always"]
    return ["bat", f"--language={language}", *shown, f"--pager={shlex.join(LESS)}"]


def show(text: str, language: str, room: int) -> None:
    """Show the text in lines of at most `room` until the operator comes back."""
    done = subprocess.run(
        viewer(language),
        input=folded(text, room, language).encode(),
        env={**os.environ, **LESS_KEYS},
        stderr=subprocess.PIPE,
    )
    if done.returncode:
        why = last_line(done.stderr) or f"exit {done.returncode}"
        raise ValueError(f"the reader stopped: {why}")


def section(title: str, lines: list[str]) -> list[str]:
    return ["", f"## {title}", "", *lines] if lines else []


def evidence(cited: list[str]) -> list[str]:
    """What the proposal rests on, its code by repository and file."""
    lines, code = [], {}
    for each in cited:
        kind, _, rest = each.partition(":")
        if kind == "code":
            where, path, span = rest.split(":", 2)
            code.setdefault(where, {}).setdefault(path, []).append(span)
        else:
            lines.append(
                "- the issue thread" if kind == "thread" else f"- {inert(kind)} {inert(rest)}"
            )
    for where, files in code.items():
        lines.append(f"- {pinned(*where.split('@', 1))}")
        lines += [f"  - `{inert(path)}` {', '.join(files[path])}" for path in files]
    return lines


def pinned(repository: str, revision: str) -> str:
    return f"**{inert(repository)}** at `{inert(revision[:8])}`"


def proposal(kept: dict, said: str = "Proposal only. Nothing was published.") -> str:
    """A kept result as Markdown: what became of it and what to do first, what it rests on last."""
    issue = kept["issue"]
    lines = [
        f"# {inert(issue['repository'])} #{issue['number']}",
        "",
        f"> {inert(said)}",
        "",
        *(
            [f"**Type** {inert(a['type'])} · {inert(a['effort'])} effort"]
            if (a := kept.get("assessment"))
            else []
        ),
        f"**Labels** {inert(', '.join(kept['labels'])) or 'none'}",
        f"**Coverage** {'complete' if kept['complete'] else 'incomplete'}",
        *section("Next step", [inert(kept["next_step"])]),
        *section("Recommended handoff", [inert(kept["handoff"])] if kept["handoff"] else []),
        *section("Open questions", [f"- {inert(each)}" for each in kept["open_questions"]]),
        *section("Not checked", [f"- {inert(each)}" for each in kept["missing_checks"]]),
        *section(
            "Gaps",
            [
                f"- **{inert(gap['repository'])}** {REASONS.get(gap['reason'], inert(gap['reason']))}"
                for gap in kept["gaps"]
            ],
        ),
        *section("Evidence", evidence(kept["evidence"])),
        *section(
            "Run",
            [
                f"- {inert(kept['route'])}",
                *(f"- read {pinned(*each)}" for each in kept["revisions"].items()),
                f"- terminal `{inert(kept['terminal'])}`",
            ],
        ),
    ]
    return "\n".join(lines) + "\n"


def brief(step: str) -> tuple[list[str], bool]:
    """A Next step a sentence to a line, and whether it says more than is shown.

    Only one that is too long is cut: people, and triage before it was told to be short, write
    such ones. Nothing of a short one is ever left out, however its sentences are told apart."""
    step = " ".join(step.split())
    said = [each for each in re.split(r"(?<=[^\d\s][.?!]) (?=[^a-z])", step) if each]
    if len(step) <= STEP_CHARS:
        return said, False
    shown: list[str] = []
    for each in said[:SENTENCES]:
        if sum(map(len, shown)) + len(each) > STEP_CHARS:
            break
        shown.append(each)
    if not shown:
        return [f"{said[0][: STEP_CHARS - 1].rstrip()}…"], True
    return shown, len(shown) < len(said)
