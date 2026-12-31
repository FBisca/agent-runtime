"""Every issue an agent worked on, the last one first, with how far it got."""

import contextlib
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from agent_runtime.interactive_triage import CHECK_REPOSITORY

from . import attention, building, interactive_result, overview, planning
from .discovery import PreviewError

STEPS = ("Triage", "Plan", "Build")
LOUD = ("asks", "ready", "moves")  # what a run says that is not over or waits, the loudest first
NOW, EVER = float("inf"), 0.0


@dataclass
class Entry:
    """One issue, with every run on it, the newest first."""

    repository: str
    number: int
    title: str
    runs: list[dict]
    at: float | None  # when the newest one started; None where nothing says so
    order: float  # the same, or the closest that is known: at the latest NOW, at the earliest EVER
    steps: list[tuple[str, str]]  # each step it went through, and how that stands
    states: dict[str, str]  # how each run stands

    @property
    def moves(self) -> bool:
        return any(state == "moves" for _, state in self.steps)

    def says(self, typed: str) -> bool:
        """Whether it holds every word typed."""
        text = f"#{self.number} {self.repository} {self.title}".casefold()
        return all(word in text for word in typed.casefold().split())


def past() -> list[dict]:
    """The plans and builds the operator set aside. `planning.kept` reads one of them whole."""
    builds = [run for run in planning.runs("building") if isinstance(run, building.Build)]
    came = {run.of: run.became or run.phase for run in reversed(builds)}
    return [
        {
            "assignment_id": run.id,
            "repository": run.repository,
            "number": run.number,
            "title": run.title,
            "route": planning.ROUTES.get(run.cli, run.cli),
            "phase": run.phase,
            "live": False,
            "began_at": run.began,
            "became": getattr(run, "became", ""),
            "build": came.get(run.id, ""),
        }
        for run in (*planning.runs(), *builds)
        if run.phase == "set aside"
    ]


def started(run: dict) -> float | None:
    """When it was approved, or else when its terminal opened."""
    return run.get("started_at") or run.get("began_at") or run.get("opened_at")


def _order(status: dict) -> dict[str, float]:
    """When each run began, as near as is known. The triages are listed the last first, so one that
    ended before it was approved, which has no time, comes right after the one before it."""
    order, last = {}, EVER
    for run in reversed(status.get("interactive_jobs", ())):
        unknown = last if run["phase"] in overview.ENDED else NOW
        order[run["assignment_id"]] = at = started(run) or unknown
        last = at if at != NOW else last
    return order


def state(run: dict, level: str | None) -> str:
    """How one run stands; `level` is how loudly it asks for the operator, if it does."""
    if level in (attention.URGENT, attention.HIGH):
        return "asks" if level == attention.URGENT else "ready"
    if attention.goes_on(run):
        return "moves"
    phase = run["phase"]
    if run.get("became") == "closed":  # its pull request, which nobody merged
        return "dropped"
    if phase in ("completed", "ready") or run.get("became") == "merged" or run.get("build"):
        return "done"
    return "failed" if phase in ("failed", "blocked") else "dropped"


def _stands(states: list[str]) -> str:
    """How a step stands after all its runs, the newest first: what was done once stays done."""
    return next(
        (each for each in LOUD if each in states), "done" if "done" in states else states[0]
    )


def entries(status: dict, levels: dict[str, str], checks: bool = False) -> list[Entry]:
    """The issues, what goes on first and then the last started. A check of an agent is about none."""
    found: dict[tuple, list[dict]] = {}
    order = _order(status)

    def began(run: dict) -> float:
        return order.get(run["assignment_id"]) or started(run) or EVER

    for run in (*attention.runs(status), *status.get("past", ())):
        if checks or run["repository"] != CHECK_REPOSITORY:
            found.setdefault((run["repository"].casefold(), run["number"]), []).append(run)
    listed = []
    for runs in found.values():
        runs.sort(key=began, reverse=True)
        states = {
            run["assignment_id"]: state(run, levels.get(run["assignment_id"])) for run in runs
        }
        by_step: dict[str, list[str]] = {}
        for run in runs:
            by_step.setdefault(attention.step(run), []).append(states[run["assignment_id"]])
        title = next((run["title"] for run in runs if run.get("title")), "")
        steps = [(step, _stands(by_step[step])) for step in STEPS if step in by_step]
        its = runs[0]["repository"], runs[0]["number"]
        listed.append(Entry(*its, title, runs, started(runs[0]), began(runs[0]), steps, states))
    return sorted(listed, key=lambda each: (not each.moves, -each.order))


def usual(listed: list[Entry]) -> str:
    """The repository most of them are of, which then needs no name."""
    return next((name for name, _ in Counter(e.repository for e in listed).most_common(1)), "")


def titles(untitled: list[Entry]) -> dict[tuple[str, int], str]:
    """What GitHub calls these issues. It is kept with their triage, so it is asked once."""

    def ask(entry: Entry) -> str:
        try:
            asked = ("issue", "view", str(entry.number), "--repo", entry.repository)
            return planning._gh(*asked, "--json", "title")["title"]
        except (PreviewError, OSError, ValueError, KeyError, subprocess.SubprocessError):
            return ""

    untitled = [entry for entry in untitled if entry.repository != CHECK_REPOSITORY]
    with ThreadPoolExecutor(4) as pool:
        said = dict(zip(((e.repository, e.number) for e in untitled), pool.map(ask, untitled)))
    for entry in untitled:
        for run in entry.runs:
            title = said[entry.repository, entry.number]
            if title and attention.step(run) == "Triage":
                with contextlib.suppress(PreviewError):  # it is asked again then
                    interactive_result.note_title(run["assignment_id"], title)
    return {issue: title for issue, title in said.items() if title}
