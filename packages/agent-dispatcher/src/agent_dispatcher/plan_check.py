"""Check on this host a plan that an agent wrote: its contract, its brief and its reasoning.

The two texts are only data. The orchestrator's own checker reads the contract, in a private folder
that holds nothing else but the repository's published spec, so no checkout is touched. What that
checker leaves to people is asked here: every scenario is built by a ticket and shown in the brief,
and every decision says what it rejected, why, and from which source.
"""

import re
import tempfile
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
ENTRY = re.compile(r"^(?:[-*] )?\*\*(D\d+)\b[ .:]*", re.MULTILINE)
REASONED = re.compile(
    r"(?P<choice>.+?)\*\* *Rejected: *(?P<rejected>.+?) +Why: *(?P<why>.+?) +Source: *(?P<source>.+)"
)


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
    tickets: int
    decisions: tuple[Decision, ...]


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
    return Checked(model.slug, model.goal, len(model.tickets), decisions(brief))


def decisions(brief: str) -> tuple[Decision, ...]:
    """Every decision of the brief's log, each with its reasoning."""
    log, calls = _section(brief, LOG), _section(brief, CALLS)
    starts = list(ENTRY.finditer(log))
    if not starts and log.strip() != "None.":
        raise Refused(f"brief.md: {LOG} holds no decision — list each as **D1 …**, or write None.")
    left = [line for line in calls.splitlines() if re.match(r"[-*] \[[ xX]\]", line)]
    if unnamed := [line for line in left if not re.search(r"\bD\d+\b", line)]:
        raise Refused(f"brief.md: {CALLS}: name the decision of the log in: {unnamed[0][:200]}")
    yours = set(re.findall(r"\bD\d+\b", "\n".join(left)))
    found = []
    for at, start in enumerate(starts):
        end = starts[at + 1].start() if at + 1 < len(starts) else len(log)
        # A subheading groups the decisions after it; it is no part of the one before.
        said = re.split(r"^#", log[start.end() : end], maxsplit=1, flags=re.MULTILINE)[0]
        reasoned = REASONED.fullmatch(" ".join(said.split()))
        if reasoned is None:
            raise Refused(
                f"brief.md: {LOG}: {start[1]} does not give its reasoning — write it as "
                f"**{start[1]} <the choice>** Rejected: <the alternative>. Why: <the reason>. "
                "Source: <who or where>."
            )
        found.append(Decision(id=start[1], yours=start[1] in yours, **reasoned.groupdict()))
    logged = [decision.id for decision in found]
    if len(set(logged)) < len(logged):
        raise Refused(f"brief.md: {LOG}: two decisions share an id — number each once")
    _require_all(f"brief.md: {CALLS} names what {LOG} does not hold:", sorted(yours - set(logged)))
    return tuple(found)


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
    heading = re.search(rf"^(#+) {re.escape(title)}[ \t]*$", brief, re.MULTILINE)
    if heading is None:
        raise Refused(f"brief.md: it has no {title} section — add it, with None. if it is empty")
    rest = brief[heading.end() :]
    after = re.search(rf"^(?:#{{1,{len(heading[1])}}} |---[ \t]*$)", rest, re.MULTILINE)
    return rest[: after.start()] if after else rest


def _contract(checkout: Path, revision: str, text: str) -> contract.Plan:
    """The plan as the orchestrator's checker reads it, against the published spec."""
    try:
        # An alias can stand for a whole tree, so a short text could grow without a bound.
        if any(isinstance(token, yaml.AliasToken) for token in yaml.scan(text)):
            raise Refused("plan.yaml: it uses a YAML alias — write each value out")
        given = yaml.safe_load(text)
        if isinstance(given, dict) and "approval" in given:
            raise Refused("plan.yaml: only the owner approves a plan — remove approval")
        ours = config.load(checkout)
        with tempfile.TemporaryDirectory(prefix="agent-dispatcher-plan-") as private:
            root = Path(private).resolve()
            repository, folder = root / "repository", root / "plans" / "plan"
            folder.mkdir(parents=True)
            settings = {
                "plans": {"dir": str(root / "plans")},
                "archive": {"mode": ours.archive_mode},
                "tests": {"patterns": list(ours.test_patterns)},
            }
            _write(repository / config.CONFIG_PATH, yaml.safe_dump(settings))
            _publish_spec(checkout, revision, given, repository)
            _write(folder / "plan.yaml", text)
            try:
                return contract.load(folder / "plan.yaml", repo=repository, verify=False, lint=True)
            except contract.PlanError as error:
                # Its paths are of the private folder, which means nothing to whoever reads this.
                said = str(error).replace(f"{folder}/", "").replace(f"{root}/", "")
                raise Refused(
                    said if said.startswith("plan.yaml") else f"plan.yaml: {said}"
                ) from None
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        raise Refused(f"plan.yaml: it is no valid YAML{where}") from None
    except RecursionError:
        raise Refused("plan.yaml: it is nested too deeply to be read") from None
    except (config.ConfigError, OSError) as error:
        raise PreviewError("the plan could not be checked on this host") from error


def _publish_spec(checkout: Path, revision: str, given, repository: Path) -> None:
    """Put the spec the plan names, as it is published, where the checker looks for it."""
    spec = given.get("spec") if isinstance(given, dict) else None
    entries = triage_sources.tree(checkout, revision) if isinstance(spec, str) else []
    for entry in entries:
        # Only a listed path is written, so a name that leads elsewhere finds nothing here.
        if entry.path == spec and triage_sources.permitted(entry, (".",)):
            text = triage_sources.decode(triage_sources.contents(checkout, [entry])[0])
            _write(repository / spec, text or "")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
