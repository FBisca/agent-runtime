"""What a plan asks of the operator, short enough to be read in seconds.

The agents that write and review a plan fill it in; this checks that a person can read it without
the plan: few words, an example before each question, and none of the plan's own numbers or files.
What the operator picks is kept beside it, and becomes the words the plan is sent back with.
"""

import json
import re
from collections.abc import Iterable
from pathlib import Path

from . import interactive_result, triage, triage_consent, triage_evidence
from .plan_check import Refused

ASKS = 5  # a person decides no more than this at once
# The most characters of each, so that a phone shows it whole.
SAYS = {"change": 120, "today": 80, "after": 80, "affects": 80}
ASK = {"title": 34, "question": 100}
OPTION = {"short": 10, "says": 60, "why": 140}
EXAMPLE = 80
# What only someone who has read the code can follow: a path, a file, or a name as code writes it.
INSIDE = re.compile(
    r"`|\b(?:apps|packages|src|lib|docs|tests|scripts)/\w"
    r"|\b[\w-]+\.(?:dart|js|json|md|py|sh|sql|ts|tsx|yaml|yml)\b"
    r"|\b[a-z]{2,}[A-Z][a-z]\w*|\b[a-z]+_\w+"
)
NUMBERED = re.compile(r"\b[A-Z]\d+[a-z]?\b")
# How the screen, which draws no other sign, says what a writer often puts.
PLAIN = str.maketrans(
    {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-"}
    | {
        "\u2212": "-",
        "\u2192": "->",
        "\u2026": "...",
        "\u2264": "<=",
        "\u2265": ">=",
        "\u00a0": " ",
    }
)


def card(text: str, yours: set[str], ids: Iterable[str] = ()) -> dict:
    """The card its planner wrote, with a question for each decision that is the owner's. `ids` are
    the numbers of this plan, which mean nothing to them."""
    try:
        said = triage.parsed(text.encode())
    except ValueError:
        said = None
    if not isinstance(said, dict):
        raise Refused("the card is no JSON object")
    if set(said) != {*SAYS, "asks"}:
        raise Refused(f"the card holds exactly {', '.join(SAYS)} and asks")
    lines = {name: _line(name, said[name], most, ids) for name, most in SAYS.items()}
    if not isinstance(said["asks"], list) or len(said["asks"]) > ASKS:
        raise Refused(f"the card's asks are a list of at most {ASKS}")
    asks = []
    for each in said["asks"]:
        about = each.get("about") if isinstance(each, dict) else None
        if not isinstance(about, str) or about not in yours or about in [ask["id"] for ask in asks]:
            raise Refused(
                f"the card asks about {about!r}, which is not one of Your calls, or twice"
            )
        asks.append(ask({k: v for k, v in each.items() if k != "about"}, about, "plan", ids))
    missing = sorted(yours - {each["id"] for each in asks})
    if missing and len(asks) < ASKS:
        raise Refused(f"the card asks nothing about {', '.join(missing)} of Your calls")
    return {**lines, "asks": asks}


def ask(said, name: str, by: str, ids: Iterable[str] = ()) -> dict:
    """One question for the owner. Its first option is what the plan does if they say nothing."""
    if not isinstance(said, dict) or set(said) != {*ASK, "example", "options"}:
        raise Refused(f"a question on the card holds exactly {', '.join(ASK)}, example and options")
    lines = {field: _line(field, said[field], most, ids) for field, most in ASK.items()}
    example, options = said["example"], said["options"]
    if not isinstance(example, list) or not 1 <= len(example) <= 3:
        raise Refused(f"{lines['title']}: its example is a list of one to three lines")
    if not isinstance(options, list) or not 2 <= len(options) <= 3:
        raise Refused(f"{lines['title']}: it has two or three options")
    for each in options:
        if not isinstance(each, dict) or set(each) != set(OPTION):
            raise Refused(f"{lines['title']}: an option holds exactly {', '.join(OPTION)}")
    return {
        "id": name,
        "by": by,
        **lines,
        "example": [_line("example", each, EXAMPLE, ids) for each in example],
        "options": [
            {k: _line(k, each[k], most, ids) for k, most in OPTION.items()} for each in options
        ],
    }


def _line(name: str, value, most: int, ids: Iterable[str]) -> str:
    if isinstance(value, str):  # a run of spaces could push words to a line that looks like ours
        value = re.sub(" {2,}", " ", value.translate(PLAIN)).strip()
    if not triage.is_line(value, most):
        raise Refused(
            f"the card's {name} is one plain line of at most {most} characters: {value!r}"
        )
    if triage_consent.inert(value) != value:
        raise Refused(f"the card's {name} holds a sign the screen cannot draw: {ascii(value)}")
    numbers = [each for each in NUMBERED.findall(value) if each in ids]
    if found := numbers or [each[0] for each in INSIDE.finditer(value)]:
        raise Refused(
            f"the card's {name} says {found[0]!r}, which the owner cannot follow; use plain words"
        )
    if triage_evidence.SENSITIVE_TEXT.search(value):
        raise Refused(f"the card's {name} may hold a secret; leave the value out")
    return value


def keep(folder: Path, said: dict) -> None:
    interactive_result._note(folder / "card.json", said, "the plan's card")


def kept(folder: Path) -> dict | None:
    """The card of this run with what the operator picked; None where it has none that holds."""
    said = _read(folder / "card.json") or {}
    try:
        lines = {name: _line(name, said[name], most, ()) for name, most in SAYS.items()}
        asks = [
            ask({k: v for k, v in each.items() if k not in ("id", "by")}, each["id"], each["by"])
            for each in said["asks"]
            if isinstance(each["id"], str)
        ]
    except (Refused, KeyError, TypeError, AttributeError):
        return None
    return {**lines, "asks": asks, "answers": _answers(folder, asks)}


def _answers(folder: Path, asks: list[dict]) -> dict:
    """What was answered, without what answers no question of these."""
    found, answers = _read(folder / "answers.json") or {}, {}
    for each in asks:
        answer = found.get(each["id"])
        if type(answer) is int and 0 <= answer < len(each["options"]):
            answers[each["id"]] = answer
        elif isinstance(answer, str) and answer.strip():
            answers[each["id"]] = answer
    return answers


def pick(folder: Path, question: str, answer: int | str) -> None:
    """Keep what the operator answered: the option they picked, or their own words."""
    if isinstance(answer, str):
        interactive_result.require_answer(answer)
    answers = _read(folder / "answers.json") or {}
    interactive_result._note(
        folder / "answers.json", {**answers, question: answer}, "what you answered"
    )


def short(each: dict, answers: dict) -> str:
    """The answer to a question in a word or two; the plan's own while there is none."""
    answer = answers.get(each["id"], 0)
    return "your own" if isinstance(answer, str) else each["options"][answer]["short"]


def changes(said: dict) -> int:
    """How many of the answers are not what the plan does already."""
    return sum(1 for each in said["asks"] if said["answers"].get(each["id"], 0) != 0)


def gaps(said: dict, concerns: list[dict]) -> int:
    """How many of the reviewer's concerns the planner can settle without the owner."""
    asked = {each["id"] for each in said["asks"]}
    return sum(1 for each in concerns if each["id"] not in asked)


def words(said: dict, open_gaps: int = 0) -> str:
    """The answers, and that the gaps are to be settled, as the words a plan is sent back with; ""
    when there is neither."""
    lines = []
    for each in said["asks"]:
        if (answer := said["answers"].get(each["id"])) is None:
            continue
        if not isinstance(answer, str):
            answer = each["options"][answer]["says"] + (" (as planned)" if answer == 0 else "")
        about = " · ".join(x.rstrip(".") for x in (each["title"], *each["example"]))
        lines.append(f"- {about}. {each['question']} My answer: {answer}")
    if open_gaps:
        lines.append("- Settle the reviewer's concerns that I was not asked about.")
    if not lines:
        return ""
    return "\n".join(["Keep this plan and change only what follows.", *lines])


def _read(file: Path) -> dict | None:
    try:
        found = json.loads(file.read_bytes())
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None
