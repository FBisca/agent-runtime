"""Check on this host a plan that an agent wrote: its contract, its brief and its reasoning.

The two texts are only data. The orchestrator's own checker reads the contract, in a private folder
that holds nothing else but the repository's published spec, so no checkout is touched. What that
checker leaves to people is asked here: every scenario is built by a ticket and shown in the brief,
and every decision says what it rejected, why, and from which source.
"""

import posixpath
import re
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import yaml
from agent_orchestrator import config
from agent_orchestrator import plan as contract

from . import triage_evidence, triage_sources
from .discovery import PreviewError

# Above the largest plan or brief written so far, and well under what a guest may send at once.
TEXT_BYTES = 150_000
LOG, CALLS = "Decision log", "Your calls"
# How deep a plan's YAML may nest: twice what the contract's own shape needs.
DEPTH = 16
ENTRY = re.compile(r"(?:[-*] )?\*\*(D\d+)\b[ .:]*(.*)")
CALL = re.compile(r"[-*] \[[ xX]\] (.*)")
GROUP = re.compile(r"#{3,6} (?!.*\bD\d)")
# A decision wherever it stands, so that none is left outside the log.
DECIDED = re.compile(r"^[ \t]*(?:[-*+] |\d+[.)] )?\*\*(D\d+)\b", re.MULTILINE)
# A line that starts something of its own, so it is no continuation of the entry above it.
STARTS = re.compile(r"\s*(?:[-*+] |\d+[.)] |#|>|\||<|\**D\d+\b)")
OPENS = (yaml.BlockMappingStartToken, yaml.BlockSequenceStartToken)
OPENS += (yaml.FlowMappingStartToken, yaml.FlowSequenceStartToken)
CLOSES = (yaml.BlockEndToken, yaml.FlowMappingEndToken, yaml.FlowSequenceEndToken)


class Refused(PreviewError):
    """The plan completes nothing yet; what to change in it, for whoever wrote it."""


@dataclass(frozen=True)
class Decision:
    """One choice the plan made, with its reasoning. `yours` is one left for the owner to confirm."""

    id: str
    choice: str
    rejected: str
    why: str
    source: str
    yours: bool


@dataclass(frozen=True)
class Checked:
    slug: str
    goal: str
    tickets: tuple[str, ...]
    decisions: tuple[Decision, ...]
    ids: frozenset[str]  # what it numbers: its scenarios, tickets and decisions


def checked(checkout: Path, revision: str, plan: str, brief: str) -> Checked:
    """What a sound plan for the repository at `checkout` says, or a refusal that names the fix.

    `revision` is the published one the plan was written against.
    """
    for name, text in (("plan.yaml", plan), ("brief.md", brief)):
        _require_text(name, text)
    model = _contract(checkout, revision, plan)
    scenarios = [scenario.id for scenario in model.scenarios]
    built = {name for ticket in model.tickets for name in ticket.satisfies}
    _require_all("plan.yaml: no ticket satisfies", [s for s in scenarios if s not in built])
    named = set(re.findall(r"\b[ST]\d+[a-z]?\b", brief))
    ids = [*scenarios, *(ticket.id for ticket in model.tickets)]
    _require_all("brief.md: it leaves out", [name for name in ids if name not in named])
    log = decisions(brief)
    every = frozenset([*ids, *(decision.id for decision in log)])
    return Checked(model.slug, model.goal, tuple(each.id for each in model.tickets), log, every)


def decisions(brief: str) -> tuple[Decision, ...]:
    """Every decision of the brief's log, each with its reasoning."""
    entries, calls = _entries(brief, LOG, ENTRY, GROUP), _entries(brief, CALLS, CALL)
    stray = Counter(DECIDED.findall(brief)) - Counter(name for (name, _), _ in entries)
    _require_all(f"brief.md: {LOG} is one section, and these stand outside it:", sorted(stray))
    yours = set()
    for (said,), rest in calls:
        named = re.findall(r"\bD\d+\b", f"{said} {rest}")
        if not named:
            raise Refused(f"brief.md: {CALLS}: name the decision of the log in: {said[:200]}")
        yours.update(named)
    found = []
    for (name, first), rest in entries:
        choice, _, reasoned = f"{first} {rest}".partition("**")
        lead, _, reasoned = reasoned.partition("Rejected:")
        rejected, _, reasoned = reasoned.partition(" Why:")
        why, _, source = reasoned.partition(" Source:")
        parts = [part.strip() for part in (choice, rejected, why, source)]
        if lead.strip() or not all(parts):
            raise Refused(
                f"brief.md: {LOG}: {name} does not give its reasoning — write it as "
                f"**{name} <the choice>** Rejected: <the alternative>. Why: <the reason>. "
                "Source: <who or where>."
            )
        found.append(Decision(name, *parts, yours=name in yours))
    logged = [decision.id for decision in found]
    if len(set(logged)) < len(logged):
        raise Refused(f"brief.md: {LOG}: two decisions share an id — number each once")
    _require_all(f"brief.md: {CALLS} names what {LOG} does not hold:", sorted(yours - set(logged)))
    return tuple(found)


def _entries(
    brief: str, title: str, form: re.Pattern, group: re.Pattern | None = None
) -> list[tuple[tuple[str, ...], str]]:
    """The section's entries, each with the lines that continue it. Anything else in it is refused,
    so that nothing said there can go unread; `group` is a heading it may stand under."""
    section, found, going = _section(brief, title), [], False
    if section.strip() == "None.":
        return []
    for line in section.splitlines():
        if entry := form.fullmatch(line.rstrip()):
            found.append((entry.groups(), []))
            going = True
        elif not line.strip() or (group and group.match(line)):
            going = False
        elif going and not STARTS.match(line):
            found[-1][1].append(line.strip())
        else:
            raise Refused(
                f"brief.md: {title}: this line is no entry of its own — write it as one, or join it "
                f"to the line above: {line.strip()[:200]}"
            )
    if not found:
        raise Refused(f"brief.md: {title} is empty — list each entry, or write None.")
    return [(groups, " ".join(rest)) for groups, rest in found]


def _require_all(what: str, missing: list[str]) -> None:
    if missing:
        raise Refused(f"{what} {', '.join(missing)}")


def _require_text(name: str, text: str) -> None:
    if len(text.encode("utf-8", "surrogatepass")) > TEXT_BYTES:
        raise Refused(f"{name}: too long — keep it under {TEXT_BYTES} bytes")
    if not all(character.isprintable() or character in "\n\t" for character in text):
        raise Refused(f"{name}: it holds control characters — write plain text")
    if triage_evidence.SENSITIVE_TEXT.search(text):
        raise Refused(f"{name}: it may hold a secret — leave the value out and name what it is for")


def _section(brief: str, title: str) -> str:
    """The text under one heading of the brief, whatever the heading's level."""
    headings = list(re.finditer(rf"^(#+) {re.escape(title)}[ \t]*$", brief, re.MULTILINE))
    if len(headings) != 1:
        how = "more than one" if headings else "no"
        raise Refused(f"brief.md: it has {how} {title} section — write one, with None. if empty")
    rest = brief[headings[0].end() :]
    after = re.search(rf"^(?:#{{1,{len(headings[0][1])}}} |---[ \t]*$)", rest, re.MULTILINE)
    return rest[: after.start()] if after else rest


def _contract(checkout: Path, revision: str, text: str) -> contract.Plan:
    """The plan as the orchestrator's checker reads it, against the published spec."""
    try:
        ours = config.load(checkout)
    except (config.ConfigError, OSError) as error:
        raise PreviewError("the plan could not be checked on this host") from error
    try:
        given = _values(text)
        spec = _published_spec(checkout, revision, given)
        with tempfile.TemporaryDirectory(prefix="agent-dispatcher-plan-") as private:
            return _load(Path(private).resolve(), ours, text, spec)
    except PreviewError:
        raise
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        raise Refused(f"plan.yaml: it is no valid YAML{where}") from None
    except (ValueError, TypeError, RecursionError):
        raise Refused("plan.yaml: it holds a value that cannot be read") from None
    except OSError as error:
        raise PreviewError("the plan could not be checked on this host") from error


def _load(root: Path, ours: config.RepoConfig, text: str, spec: tuple | None) -> contract.Plan:
    repository, folder = root / "repository", root / "plans" / "plan"
    settings = {
        "plans": {"dir": str(root / "plans")},
        "archive": {"mode": ours.archive_mode},
        "tests": {"patterns": list(ours.test_patterns)},
    }
    _write(repository / config.CONFIG_PATH, yaml.safe_dump(settings))
    if spec:
        _write(repository / spec[0], spec[1])
    _write(folder / "plan.yaml", text)
    try:
        return contract.load(folder / "plan.yaml", repo=repository, verify=False, lint=True)
    except contract.PlanError as error:
        # Its paths are of the private folder, which means nothing to whoever reads this.
        said = str(error).replace(f"{folder}/", "").replace(f"{root}/", "")
        raise Refused(said if said.startswith("plan.yaml") else f"plan.yaml: {said}") from None


def _values(text: str):
    """What the YAML says, once it is known to stay small and to hold only plain text."""
    depth = 0
    for token in yaml.scan(text):  # read as it goes, so that a refusal stops it early
        # An alias can stand for a whole tree, so a short text could grow without a bound.
        if isinstance(token, yaml.AliasToken):
            raise Refused("plan.yaml: it uses a YAML alias — write each value out")
        depth += isinstance(token, OPENS) - isinstance(token, CLOSES)
        if depth > DEPTH:
            raise Refused("plan.yaml: it is nested too deeply to be read")
    try:
        given = yaml.safe_load(text)
    except yaml.YAMLError:
        raise
    except Exception as error:  # what its tags raise on a value they cannot turn has no one class
        raise Refused("plan.yaml: it holds a value that cannot be read") from error
    if isinstance(given, dict) and "approval" in given:
        raise Refused("plan.yaml: only the owner approves a plan — remove approval")
    left = [given]
    while left:
        value = left.pop()
        if isinstance(value, dict):
            left += [*value, *value.values()]
        elif isinstance(value, list | tuple | set):
            left += value
        elif isinstance(value, str):
            _require_text("plan.yaml", value)  # an escape can stand for what the text did not show
    return given


def _published_spec(checkout: Path, revision: str, given) -> tuple[str, str] | None:
    """The spec the plan names and its published text; None for one that is not published yet."""
    spec = given.get("spec") if isinstance(given, dict) else None
    if not isinstance(spec, str) or not spec:
        return None
    named = posixpath.normpath(spec)
    for entry in triage_sources.tree(checkout, revision):
        if entry.path.casefold() != named.casefold():
            continue
        if entry.path != spec:
            raise Refused(f"plan.yaml: spec: name it as it is published: {entry.path}")
        readable = triage_sources.permitted(entry, (".",))
        text = triage_sources.contents(checkout, [entry])[0] if readable else b"\0"
        if (said := triage_sources.decode(text)) is None:
            raise Refused(f"plan.yaml: spec: {spec} is published but cannot be read here")
        return spec, said
    if named != spec:
        raise Refused(f"plan.yaml: spec: write the path plainly: {named}")
    return None


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
