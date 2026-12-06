"""The playbook agent's brief, and the end of a run's word about its pending copies.

A run ends with the stalls it met - the requests it raised and the Lead's decisions on them, the messages held
behind those requests, the facts the driver stated - and with the pending copies of the two playbooks the agent
rewrites. `brief_for` hands the stalls and every path to the playbook agent and seeds the run's pending copies from
the live playbooks; `finish_lines` states, where the Lead already reads the end of a run, which pending copy differs
from its live playbook and by how many lines.

The live playbooks are read here and never written: a rewrite waits for the Lead's approval of the copy's diff.
"""

import difflib
import json
from pathlib import Path

from .. import events
from .answers import _request_number, readable_request
from .prompts import render
from .report import cell
from .state import numbered, write_atomic

# Where a repository's playbook sits when its config names none.
_REPO_PLAYBOOK = Path(".orchestrate") / "playbook.md"
# The run's pending copies, in the order their live playbooks are read.
_PENDING = ("orchestration.md", "repo.md")
_NO_STALLS = "The run recorded no stall: no unit of it holds a request or a fact wake."


def brief(**values):
    """The playbook agent's brief, every placeholder of `prompts/playbook.md` filled from `values`."""
    return render("playbook", **values)


def orchestration_playbook():
    """The orchestration playbook that ships with the engine: the one beside the package's own modules."""
    return Path(__file__).resolve().parent.parent / "playbook.md"


def repo_playbook(repo, config=None):
    """The repository's playbook: the path its config names (absolute, `~` or relative to the repository), else the
    one beside the config."""
    named = getattr(config, "playbook", None)
    if not named:
        return Path(repo) / _REPO_PLAYBOOK
    path = Path(named).expanduser()
    return path if path.is_absolute() else Path(repo) / path


def pending(run_dir):
    """(the run's pending orchestration copy, its pending repository copy)."""
    return Path(run_dir) / "playbook" / _PENDING[0], Path(run_dir) / "playbook" / _PENDING[1]


def _live_playbooks(repo, config=None):
    """(the live orchestration playbook, the live repository playbook), in the order of `PENDING`."""
    return orchestration_playbook(), repo_playbook(repo, config)


def _text(path):
    """A file's text, or "" when it is not there: a playbook nobody wrote is an empty one."""
    try:
        return Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _seed(run_dir, live):
    """Give the run a pending copy of each live playbook it holds none of yet, and return those paths.

    A copy already there is kept unchanged, so the agent's rewrite is what each later call builds on and one run ends
    with one rewrite. A live playbook the repository never wrote seeds an empty copy for the first approved rewrite."""
    copies = pending(run_dir)
    copies[0].parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    for copy, live_path in zip(copies, live):
        if not copy.exists():
            write_atomic(copy, _text(live_path))
    return copies


def brief_for(run_dir, repo, config=None):
    """The brief for a run: the stalls it recorded, both playbooks' paths and the path of each pending copy, which is
    seeded from its live playbook first."""
    copies = _seed(run_dir, _live_playbooks(repo, config))
    repository = repo_playbook(repo, config)
    return brief(
        stalls=_stall_blocks(run_dir),
        orchestration_playbook=orchestration_playbook(),
        repo_playbook=_repo_line(repository),
        pending_orchestration=copies[0],
        pending_repo=copies[1],
    )


def _repo_line(path):
    """A repository playbook's path, saying it is empty when the file is not there."""
    path = Path(path)
    return str(path) if path.is_file() else "%s (the file is not there: it is empty)" % path


def _stall_blocks(run_dir):
    """One block per unit the run recorded a stall for, or a line saying it recorded none.

    A stalled unit is one the run holds a request for, or one it stated a fact about: its block carries its requests
    with the Lead's decisions and reasons, the messages held behind them, then the facts stated about it."""
    run_dir = Path(run_dir)
    facts = _fact_texts(run_dir)
    blocks = []
    for unit in sorted(set(facts) | set(_request_units(run_dir))):
        lines = ["### " + unit]
        for path in numbered(run_dir / unit, "request", ".json"):
            lines.extend(_request_lines(path))
        lines.extend("- fact: " + text for text in facts.get(unit, []))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) or _NO_STALLS


def _request_units(run_dir):
    """The units the run holds a request for: its own directories, which it names after the unit."""
    if not Path(run_dir).is_dir():
        return set()
    return {
        path.name
        for path in Path(run_dir).iterdir()
        if path.is_dir() and numbered(path, "request", ".json")
    }


def _fact_texts(run_dir):
    """{unit: the lines the run's fact wakes state about it}, in the order the run wrote them."""
    found = {}
    for row in events.read(Path(run_dir) / "wakes.jsonl"):
        if row.get("kind") == "fact" and row.get("unit"):
            found.setdefault(str(row["unit"]), []).append(str(row.get("text") or ""))
    return found


def _request_lines(path):
    """One request with the Lead's decision and reason, and the messages held behind it."""
    request = readable_request(path)
    if request is None:
        return ["- request #%d: unreadable, so the driver writes it again" % _request_number(path)]
    lines = [
        "- request #%d · %s: %s"
        % (_request_number(path), cell(request["event"]), cell(request["reason"]))
    ]
    lines.extend(_decision_lines(request))
    lines.extend(_held_lines(request))
    return lines


def _decision_lines(request):
    """The Lead's decision on a request, or that the run is still waiting on one."""
    path = request.get("decision")
    if not path:
        return ["  - no decision yet: the run waits on the Lead"]
    decision = _readable_json(path)
    if not isinstance(decision, dict):
        return ["  - decision: %s" % path]
    return ["  - decision: %s — %s" % (decision.get("action"), cell(decision.get("reason") or ""))]


def _held_lines(request):
    """The messages a worker sent while the request was open."""
    return [
        "  - held %s: %s" % (cell(entry.get("kind") or ""), cell(entry.get("text") or ""))
        for entry in request.get("held") or []
        if isinstance(entry, dict)
    ]


def _readable_json(path):
    """The object a run wrote at `path`, or None when it is gone or does not parse."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def finish_lines(run_dir, repo, config=None):
    """One clause per pending copy that differs from its live playbook: the end of a run's word about its rewrites."""
    clauses = []
    for copy, live in zip(pending(run_dir), _live_playbooks(repo, config)):
        if not copy.exists():
            continue
        added, removed = _line_counts(_text(live), _text(copy))
        if added or removed:
            clauses.append("playbook %s differs from %s: +%d -%d" % (copy, live, added, removed))
    return clauses


def _line_counts(before, after):
    """(lines added, lines removed) between two texts, as a reader of the diff counts them."""
    added = removed = 0
    for row in difflib.ndiff(before.splitlines(), after.splitlines()):
        if row.startswith("+ "):
            added += 1
        elif row.startswith("- "):
            removed += 1
    return added, removed
