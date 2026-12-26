"""What a triage or a plan says and asks of the operator, short enough to be read in seconds.

The agents that do the work fill it in; this checks that a person can read it without
the work itself: few words, an example before each question, and none of the plan's own numbers or files.
What the operator picks is kept beside it, and becomes the words the plan is sent back with.
"""

import contextlib
import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from . import interactive_result, triage, triage_consent, triage_evidence
from .plan_check import Refused

ASKS = 5  # a person decides no more than this at once
# The most characters of each, so that a phone shows it whole.
SAYS = {"change": 120, "today": 80, "after": 80, "affects": 80, "live": 80}
STEP = 26  # and of each step's name, which stands beside how far it is
# The title of the pull request that a build of the plan ends in, as this owner's commits have it.
TITLE = re.compile(
    r"(?:build|chore|ci|docs|feat|fix|perf|refactor|revert|style|test)"
    r"(?:\([a-z0-9][a-z0-9_,/-]*\))?!?: (?![A-Z][a-z ])\S(?:[^\n]*[^\n.\s])?"
)
# What would link, close or name something from the commit that the title becomes.
POINTS = re.compile(r"[#@]|\bGH-\d|://", re.IGNORECASE)
TITLED = 80
TRIES = 2  # how often a question nobody could follow is sent back before it is asked as it is
TRIAGED = {"problem": 120, "case": 80, "today": 80, "after": 80, "affects": 80, "proof": 80}
TRIAGE_ASKS = 3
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


def card(text: str, yours: set[str], ids: Iterable[str] = (), tickets: Iterable[str] = ()) -> dict:
    """The card its planner wrote, with a question for each decision that is the owner's and a name
    for each ticket. `ids` are the numbers of this plan, which mean nothing to them."""
    try:
        said = triage.parsed(text.encode())
    except ValueError:
        said = None
    if not isinstance(said, dict):
        raise Refused("the card is no JSON object")
    if set(said) != {*SAYS, "pull_request", "steps", "asks"}:
        raise Refused(f"the card holds exactly {', '.join(SAYS)}, pull_request, steps and asks")
    lines = {name: _line(name, said[name], most, ids) for name, most in SAYS.items()}
    lines["pull_request"] = titled(said["pull_request"], ids)
    if not isinstance(said["steps"], dict) or set(said["steps"]) != set(tickets):
        raise Refused(f"the card's steps name exactly {', '.join(sorted(tickets)) or 'nothing'}")
    steps = {name: _line("step", each, STEP, ids) for name, each in said["steps"].items()}
    if len({each.casefold() for each in steps.values()}) < len(steps):
        raise Refused(
            "two of the card's steps have the same name; the owner has to tell them apart"
        )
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
    return {**lines, "steps": steps, "asks": asks}


def titled(said, ids: Iterable[str] = ()) -> str:
    """The title of a pull request, where it holds as one."""
    if not isinstance(said, str) or len(said) > TITLED or not TITLE.fullmatch(said):
        raise Refused(
            f"pull_request is a title such as `fix(api): keep the last row`: at most {TITLED}"
            " characters, a type that commits have, a scope in small letters without spaces or none,"
            " a small letter after the colon and no full stop"
        )
    if POINTS.search(said) or [each for each in NUMBERED.findall(said) if each in ids]:
        raise Refused("pull_request names no number of the plan, no issue, no address and nobody")
    if triage_consent.inert(said) != said or triage_evidence.SENSITIVE_TEXT.search(said):
        raise Refused("pull_request holds a sign the screen cannot draw, or what may be a secret")
    return said


def triaged(said) -> dict:
    """The card a triage handed in. The first option of a question is what happens unanswered."""
    if not isinstance(said, dict) or set(said) != {*TRIAGED, "asks"}:
        raise Refused(f"the card holds exactly {', '.join(TRIAGED)} and asks")
    if not isinstance(said["asks"], list) or len(said["asks"]) > TRIAGE_ASKS:
        raise Refused(f"the card's asks are a list of at most {TRIAGE_ASKS}")
    lines, asks, wrong = {}, [], []  # all that is wrong is said at once: it goes back only twice
    for name, most in TRIAGED.items():
        try:
            lines[name] = _line(name, said[name], most, ())
        except Refused as error:
            wrong.append(str(error))
    for at, each in enumerate(said["asks"], 1):
        try:
            asks.append(ask(each, f"A{at}", "triage"))
        except Refused as error:
            wrong.append(str(error))
    if wrong:
        raise Refused("; ".join(wrong))
    return {**lines, "asks": asks}


def triage_kept(said) -> dict | None:
    """The same card as it was kept, or None where that does not hold."""
    try:
        asks = [{k: v for k, v in each.items() if k not in ("id", "by")} for each in said["asks"]]
        return triaged({**{name: said[name] for name in TRIAGED}, "asks": asks})
    except (Refused, KeyError, TypeError, AttributeError):
        return None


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
        # A card of an older build says neither when it is live nor what its steps are called.
        said = dict[str, Any]({"live": "", "steps": {}}, **said)
        lines = {
            name: _line(name, said[name], most, ()) if said[name] or name != "live" else ""
            for name, most in SAYS.items()
        }
        lines["pull_request"] = ""  # nor does one from before it had this
        with contextlib.suppress(Refused):
            lines["pull_request"] = titled(said.get("pull_request"))
        steps = {str(k): _line("step", v, STEP, ()) for k, v in said["steps"].items()}
        asks = [
            ask({k: v for k, v in each.items() if k not in ("id", "by")}, each["id"], each["by"])
            for each in said["asks"]
            if isinstance(each["id"], str)
        ]
    except (Refused, KeyError, TypeError, AttributeError):
        return None
    answers = answered(folder / "answers.json", asks)
    return {**lines, "steps": steps, "asks": asks, "answers": answers}


def put(folder: Path, said: dict, name: str) -> dict:
    """What a team's board shows of a question an agent asks while it works; the whole of it is kept
    for the screen. Raises Refused when a person could not follow it."""
    each = ask(said, name, "agent")
    interactive_result._note(
        folder / "asks.json", {**(_read(folder / "asks.json") or {}), name: each}, "the question"
    )
    first = each["options"][0]
    return {"question": each["question"], "recommendation": first["says"], "why": first["why"]}


def as_it_is(said: dict) -> dict:
    """The same of a question that stayed hard to follow: an agent that waits is not left waiting."""
    options = said.get("options")
    first = options[0] if isinstance(options, list) and options else None
    first = first if isinstance(first, dict) else {}
    none = "It gave none."
    return {
        "question": said.get("question"),
        "recommendation": said.get("recommendation") or first.get("says") or none,
        "why": said.get("why") or first.get("why") or none,
    }


def waiting(folder: Path, names: Iterable[str]) -> list[dict]:
    """Those of these questions that can be read in seconds."""
    kept, found = _read(folder / "asks.json") or {}, []
    for name in names:
        each = kept.get(name)
        if isinstance(each, dict):
            with contextlib.suppress(Refused):
                fields = {k: v for k, v in each.items() if k not in ("id", "by")}
                found.append(ask(fields, name, "agent"))
    return found


def answered(file: Path, asks: list[dict]) -> dict:
    """What was answered, without what answers no question of these."""
    found, answers = _read(file) or {}, {}
    for each in asks:
        answer = found.get(each["id"])
        if type(answer) is int and 0 <= answer < len(each["options"]):
            answers[each["id"]] = answer
        elif isinstance(answer, str) and answer.strip():
            answers[each["id"]] = answer
    return answers


def pick(file: Path, question: str, answer: int | str) -> None:
    """Keep what the operator answered: the option they picked, or their own words."""
    if isinstance(answer, str):
        interactive_result.require_answer(answer)
    answers = _read(file) or {}
    interactive_result._note(file, {**answers, question: answer}, "what you answered")


def short(each: dict, answers: dict) -> str:
    """The answer to a question in a word or two; the plan's own while there is none."""
    answer = answers.get(each["id"], 0)
    return "your own" if isinstance(answer, str) else each["options"][answer]["short"]


def changes(said: dict) -> int:
    """How many of the answers are not what the plan does already."""
    return sum(1 for each in said["asks"] if said["answers"].get(each["id"], 0) != 0)


def gaps(said: dict, concerns: list[dict]) -> int:
    """How many of the reviewer's concerns the planner can settle and never tried to: those of a plan
    that an older Dispatcher wrote."""
    asked = {each["id"] for each in said["asks"]}
    return sum(1 for each in concerns if each["id"] not in asked and not each.get("came"))


def words(said: dict, open_gaps: int = 0) -> str:
    """The answers, and that the gaps are to be settled, as the words a plan is sent back with; ""
    when there is neither."""
    lines = answers(said)
    if open_gaps:
        lines.append("- Settle the reviewer's concerns that I was not asked about.")
    if not lines:
        return ""
    return "\n".join(["Keep this plan and change only what follows.", *lines])


def quoted(each: dict) -> str:
    """What an agent asked, so that none of it reads as the owner's own words."""
    about = " · ".join(x.rstrip(".") for x in (each["title"], *each["example"]))
    return json.dumps(f"{about}. {each['question']}", ensure_ascii=False)


def answers(said: dict) -> list[str]:
    """Each answer with its question, for an agent that has not seen the card."""
    lines = []
    for each in said["asks"]:
        if (answer := said["answers"].get(each["id"])) is None:
            continue
        if not isinstance(answer, str):
            first = "suggested" if each["by"] == "triage" else "planned"
            answer = each["options"][answer]["says"] + (f" (as {first})" if answer == 0 else "")
        lines.append(f"- My answer: {' '.join(answer.split())} · The question was {quoted(each)}")
    return lines


def _read(file: Path) -> dict | None:
    try:
        found = json.loads(file.read_bytes())
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None
