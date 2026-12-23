"""The overview and the operator's actions on one narrow, key-driven terminal screen.

Herdr Mobile shows this terminal. It draws what `overview --json` prints, runs the dispatcher's own
controls, and reports its program status so that Herdr lists it. A row the operator can act on is
held by what it names, never by its place, so a refresh never moves an action to another row.

`Screen` turns answers and keys into lines and calls no curses function; `run` is the terminal.
"""

import contextlib
import curses
import json
import os
import queue
import subprocess
import sys
import textwrap
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from types import SimpleNamespace
from typing import Any, NamedTuple

from agent_orchestrator import plan as yaml_plan
from agent_orchestrator import workbench

from . import controls, overview, quota

REFRESH_SECONDS = 20
# A wider terminal would only push a row's state away from its name.
WIDTH = 72
ROUTES = {"claude-code": "Claude", "pi-openai": "OpenAI"}
STEPS = {
    "release-verification": "verify",
    "build-eligibility-check": "build",
    "planning": "plan",
    "backlog-reassessment": "backlog",
}
NEEDS = {
    "driver_gone": "driver stopped",
    "fix_plan": "fix plan",
    "lead_pending": "lead waiting",
    "needs_you": "asks you",
}
STATES = {"DRAFT": "needs approval", "APPROVED": "ready to start"}
HALTED = ("paused", "draining")
NO_TERMINAL = (
    "agent-dispatcher: tui draws on a terminal — run it in one, such as "
    "`hc run --name dispatcher agent-dispatcher tui`"
)


class Line(NamedTuple):
    """One drawn row: `right`, its state, sits against the right edge."""

    left: str = ""
    right: str = ""
    style: str = ""
    selected: bool = False


class Row(NamedTuple):
    line: Line
    # What the row names, and what Enter does to it; both None on a row that only informs.
    key: tuple | None = None
    open: Callable[[], None] | None = None


@dataclass
class View:
    """The main screen, or one opened from it, with where the operator stands on it."""

    kind: str = "main"
    target: tuple = ()
    selected: tuple | None = None
    # The first row shown; None follows the end of a worker's output.
    top: int | None = 0
    # Whether the screen scrolls to keep the selected row in sight.
    pinned: bool = True
    # The selected row left the screen's data: nothing else is selected in its place.
    lost: bool = False
    data: Any = None
    failure: str | None = None
    loading: bool = False


def width_of(char: str) -> int:
    if unicodedata.category(char) in ("Mn", "Me"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in "WF" else 1


def cells(text: str) -> int:
    return sum(map(width_of, text))


def clean(text) -> str:
    """Text from a plan, a ledger or a terminal, with nothing that could move the cursor."""
    return "".join(char for char in str(text).expandtabs() if char.isprintable())


def chunks(text: str, room: int) -> list[str]:
    found, used = [""], 0
    for char in text:
        if used + width_of(char) > room and found[-1]:
            found.append("")
            used = 0
        found[-1] += char
        used += width_of(char)
    return found


def shorten(text: str, room: int) -> str:
    if cells(text) <= room:
        return text
    return chunks(text, room - 1)[0] + "…" if room > 1 else "…"[: max(room, 0)]


def fit(room: int, left: str, right: str = "", style: str = "") -> Line:
    """One row of `room` cells: the state stays whole and the name gives way."""
    right = shorten(clean(right), room)
    taken = cells(right) + 1 if right else 0
    return Line(shorten(clean(left), room - taken), right, style)


def wrapped(room: int, text, style: str = "", indent: str = "") -> list[Row]:
    found = []
    for paragraph in str(text).splitlines():
        lines = textwrap.wrap(
            clean(paragraph), room, initial_indent=indent, subsequent_indent=indent
        )
        found += [Row(Line(part, style=style)) for line in lines for part in chunks(line, room)]
    return found


def heading(room: int, title: str, right: str = "") -> list[Row]:
    return [Row(Line()), Row(fit(room, title, right, "head"))]


def issue_name(hold: dict) -> str:
    """A held slot by its issue; a runtime that does not say names it by its assignment."""
    repository = hold.get("repository")
    if not repository:
        return str(hold.get("assignment_id"))
    return f"{repository.split('/')[-1]} #{hold.get('number')}"


def step_word(step) -> str:
    return STEPS.get(step, step or "")


def quota_line(room: int, route: str, provider: dict) -> Line:
    """The share of the week left, only from a reading the dispatcher itself trusts, never as 0."""
    name = ROUTES.get(route, route)
    weekly = (provider.get("observation") or {}).get("weekly") or {}
    used = weekly.get("used_percent") if provider.get("available") else None
    if used is None:
        return fit(room, name, "no reading", "dim")
    state = (provider.get("quota") or {}).get("state")
    eligible = state == "eligible"
    left = 100 - used
    bar = max(room - 24, 6)
    filled = min(max(round(bar * left / 100), 0), bar)
    return fit(
        room,
        f"{name:<7}{'━' * filled}{'─' * (bar - filled)}",
        f"{left:.0f}% {'ok' if eligible else state or 'unknown'}",
        "ok" if eligible else "need",
    )


def number_of(pr) -> str:
    """`#12` for a pull request's URL; nothing for one that is not recorded."""
    return f"#{str(pr).rstrip('/').split('/')[-1]}" if pr else ""


def need_word(item: dict) -> str:
    if item["kind"] == "merge":
        word = f"merge {number_of(item['pr'])}".strip()
    else:
        word = NEEDS.get(item["kind"], item["kind"])
    return f"{item['ticket']} {word}" if item["ticket"] else word


def plan_word(plan: dict, needs: list, live: int) -> str:
    """Where a plan stands, the thing that waits on the operator first."""
    if plan.get("error"):
        return "load error"
    if plan.get("awaiting_merge"):
        return f"{len(plan['awaiting_merge'])} to merge"
    if needs:
        return NEEDS.get(needs[0]["kind"], needs[0]["kind"])
    if live:
        return f"{live} live"
    state = plan.get("state") or ""
    return STATES.get(state, state.lower())


def progress(plan: dict) -> str:
    tickets = plan.get("tickets")
    if not tickets:
        return ""
    return f"{tickets['by_state'].get('COMPLETE', 0)}/{tickets['total']}"


def live_agents(plan: dict) -> list[dict]:
    return [agent for agent in plan.get("agents", ()) if agent.get("live")]


def ticket_rows(room: int, tickets: list) -> list[Row]:
    rows = []
    for ticket in tickets:
        state = ticket.get("state") or ""
        mark, style = {"COMPLETE": ("✓", "dim"), "IN PROGRESS": ("●", "work")}.get(state, ("○", ""))
        rows.append(Row(Line()))
        rows.append(Row(fit(room, f"{mark} {ticket['id']}", state.lower(), style)))
        rows += wrapped(room, ticket.get("delivers") or "", "dim", "  ")
    return rows


def run_command(argv: list[str], timeout: float) -> str:
    result = subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
    )
    if result.returncode:
        # The last line is the refusal; what precedes it is usage or a traceback.
        said = (result.stderr or result.stdout).strip().splitlines()
        raise ValueError(said[-1] if said else f"exit {result.returncode}")
    return result.stdout


def read_queue() -> dict:
    """What `queue --json` prints: a command of its own, since only it asks GitHub."""
    command = [sys.executable, "-m", "agent_dispatcher.cli", "queue", "--json"]
    return json.loads(run_command(command, 120))


def read_tickets(path: str, repo: str) -> list[dict]:
    args = SimpleNamespace(plan=path, repo=repo, state_dir=yaml_plan.DEFAULT_STATE)
    try:
        return workbench.plan(args)["tickets"]
    except workbench.WorkbenchError as error:
        refused: Any = error.output["error"]
        raise ValueError(f"{refused['message']} — {refused['way_out']}") from None


def read_output(address: str) -> str:
    return run_command(["hc", "read", address, "--lines", "60"], 15)


def control(action: str) -> str:
    controls.request(action)
    return "done"


def refresh_quota() -> str:
    failed = [
        f"{result['route']}: {result['attempt_reason']} — {result['remedy']}"
        for result in quota.refresh("all")
        if result["attempt_reason"] != "ok"
    ]
    if failed:
        raise controls.ControlError("\n".join(failed))
    return "done"


def release(reservation: str) -> str:
    result = controls.reconcile(reservation)
    text = "released" if result["released"] else "already released, nothing changed"
    if container := result["container"]:
        text += (
            f"; if `container list --all` still shows {container}, remove it with "
            f"`container delete {container}`"
        )
    return text


# key: (what the outcome calls it, the hint, what runs)
PAUSE = ("pause", "p pause", partial(control, "pause"))
DRAIN = ("drain", "d drain", partial(control, "drain"))
RESUME = ("resume", "r resume", partial(control, "resume"))
QUOTA = ("refresh quota", "u quota", refresh_quota)


class Screen:
    """What the terminal shows and what each key does.

    `start(work, done, keep=...)` runs `work` off the screen's thread and hands `done` its result or
    error back on it; `keep` marks work that leaving must not cut short. `terminal` takes the bytes
    that report the program status.
    """

    def __init__(self, start, terminal):
        self.start, self.terminal = start, terminal
        self.answer: dict | None = None
        self.failure: str | None = None
        self.loading = self.again = False
        self.queue: dict | None = None
        self.queue_failure: str | None = None
        self.queue_loading = False
        self.views = [View()]
        # The repositories whose plans the operator folded, while this screen runs.
        self.folded: set[str] = set()
        self.outcomes: list[dict] = []
        self.notice = ""
        self.reported: str | None = None
        self.size = (46, 40)

    # What is read

    def refresh(self, queue: bool = False) -> None:
        """Reads the overview and the opened screen again, and GitHub's queue only when asked."""
        if self.loading:
            # What changed meanwhile may be missing from the answer on its way.
            self.again = True
        else:
            self.loading = True
            self.start(overview.overview, self._loaded)
        if queue and not self.queue_loading:
            self.queue_loading = True
            self.start(read_queue, self._queue_read)
        self._load(self.views[-1])

    def _loaded(self, answer, error) -> None:
        self.loading = False
        if error:
            self.failure = str(error) or type(error).__name__
        else:
            self.answer, self.failure = answer, None
            self._report()
        if self.again:
            self.again = False
            self.refresh()

    def _queue_read(self, answer, error) -> None:
        self.queue_loading = False
        if error:
            self.queue_failure = str(error) or type(error).__name__
        else:
            self.queue, self.queue_failure = answer, None

    def _load(self, view: View) -> None:
        """The read an opened screen needs of its own."""
        if view.loading:
            return
        if view.kind == "worker":
            work = partial(read_output, view.target[1])
        elif view.kind == "plan" and (found := self._plan(*view.target)):
            work = partial(read_tickets, found[1]["path"], view.target[0])
        else:
            return
        view.loading = True

        def done(data, error):
            view.loading = False
            if error:
                view.failure = str(error) or type(error).__name__
            else:
                view.data, view.failure = data, None

        self.start(work, done)

    def _report(self) -> None:
        """OSC 7501: what lists this terminal among Herdr's agents, and in its Inbox when blocked."""
        answer = self.answer or {}
        held = answer["dispatcher"].get("slots_held")
        state = "blocked" if answer["needs_you"] else "working" if held else "idle"
        if state != self.reported:
            self.reported = state
            self.terminal(f"\x1b]7501;state={state}:app=agent-dispatcher\x1b\\".encode())

    # What the answers hold

    def _status(self) -> dict | None:
        return (self.answer or {}).get("dispatcher")

    def _holds(self) -> list[dict]:
        return (self._status() or {}).get("unresolved_operations", [])

    def _projects(self) -> list[dict]:
        return (self.answer or {}).get("projects", [])

    def _needs(self) -> list[dict]:
        return (self.answer or {}).get("needs_you", [])

    def _plan(self, repo: str, slug: str) -> tuple[str, dict] | None:
        """(project name, plan) of the plan with this slug in this repository, if still listed."""
        for project in self._projects():
            if project["repo"] == repo:
                for plan in project["plans"]:
                    if plan["slug"] == slug:
                        return project["name"], plan
        return None

    def _offered(self) -> dict[str, tuple]:
        """The controls that apply to the dispatcher as shown, by key."""
        status = self._status()
        if len(self.views) > 1 or not status or "error" in status:
            return {}
        if status.get("operator_intent") in HALTED:
            return {"r": RESUME, "u": QUOTA}
        return {"p": PAUSE, "d": DRAIN, "u": QUOTA}

    def running(self) -> list[str]:
        return [outcome["label"] for outcome in self.outcomes if outcome["running"]]

    # What Enter does

    def _open(self, view: View) -> None:
        self.views.append(view)
        self._load(view)

    def _act(self, label: str, work) -> None:
        """Every press runs its own command: a slow one never holds back a pause."""
        outcome = {"label": label, "text": f"{label}: running…", "failed": False, "running": True}
        self.outcomes = [old for old in self.outcomes if old["running"]] + [outcome]

        def done(result, error):
            said = result if not error else str(error) or type(error).__name__
            outcome.update(text=f"{label}: {said}", failed=bool(error), running=False)
            self.refresh()

        self.start(work, done, keep=True)

    # Rows

    def _rows(self, view: View, room: int) -> list[Row]:
        if view.kind == "plan":
            return self._plan_rows(view, room)
        if view.kind == "worker":
            return self._output_rows(view, room)
        if view.kind == "unread":
            return self._unread_rows(room)
        if self.answer is None:
            return []
        return [
            *self._dispatcher_rows(room),
            *self._queue_rows(room),
            *self._need_rows(room),
            *self._project_rows(room),
            *self._error_rows(room),
        ]

    def _dispatcher_rows(self, room: int) -> list[Row]:
        status = self._status() or {}
        if "error" in status:
            return wrapped(room, status["error"], "need") + wrapped(room, status["way_out"], "dim")
        # Every hold carries the same reason when the terminal records cannot be read.
        unread = {hold["address_error"] for hold in self._holds() if "address_error" in hold}
        rows = [row for reason in sorted(unread) for row in wrapped(room, reason, "need")]
        for hold in self._holds():
            step = step_word(hold.get("step"))
            line = fit(room, f"! {issue_name(hold)}", step, "need")
            if hold.get("step") == "triage":
                rows.append(self._release_row(room, line.left, f"{step} · release", hold))
            else:
                rows.append(Row(line))
        return rows

    def _release_row(self, room: int, left: str, right: str, hold: dict) -> Row:
        reservation = hold["reservation_id"]
        return Row(
            fit(room, left, right, "need"),
            ("hold", reservation),
            partial(self._act, "release", partial(release, reservation)),
        )

    def _queue_rows(self, room: int) -> list[Row]:
        rows = []
        if self.queue_failure:
            rows += wrapped(room, f"queue not read: {self.queue_failure}", "need")
        if self.queue is None:
            reading = [Row(Line("reading the queue…", style="dim"))] if self.queue_loading else []
            return rows + reading
        found = self.queue["queue"]
        if found is None:
            return rows + wrapped(room, self.queue["way_out"], "dim")
        if upcoming := found["next"]:
            word = f"next {step_word(upcoming['step'])}"
            rows.append(Row(fit(room, f"○ {issue_name(upcoming)}", word)))
        else:
            rows.append(Row(Line("no next issue", style="dim")))
        counts = (f"{count} {step_word(step)}" for step, count in found["by_step"].items())
        return rows + wrapped(room, " · ".join(counts), "dim", "  ")

    def _need_rows(self, room: int) -> list[Row]:
        needs = self._needs()
        if not needs:
            return []
        return heading(room, "Needs you", str(len(needs))) + [
            self._need_row(room, item) for item in needs
        ]

    def _need_row(self, room: int, item: dict) -> Row:
        if item["kind"] == "held_slot":
            reservation = item["reservation_id"]
            hold = next(
                (hold for hold in self._holds() if hold["reservation_id"] == reservation), {}
            )
            name = f"! {issue_name(hold) if hold else item['project']}"
            if hold.get("step") == "triage":
                row = self._release_row(room, name, "held · release", hold)
                return row._replace(key=("need", *item.values()))
            return Row(fit(room, name, "held slot", "need"))
        line = fit(room, f"! {item['project']} · {item['plan']}", need_word(item), "need")
        # Held by the repository: a project's name can pass to another one that shares a folder.
        repo = next(
            (
                project["repo"]
                for project in self._projects()
                if project["name"] == item["project"] and self._plan(project["repo"], item["plan"])
            ),
            None,
        )
        if repo is None:
            return Row(line)
        opened = View("plan", (repo, item["plan"]))
        return Row(line, ("need", repo, *item.values()), partial(self._open, opened))

    def _project_rows(self, room: int) -> list[Row]:
        if not self._projects():
            return [Row(Line()), Row(Line("no active plans", style="dim"))]
        rows = []
        for project in self._projects():
            repo, plans = project["repo"], project["plans"]
            folded = repo in self.folded
            title = fit(
                room,
                f"{'▸' if folded else '▾'} {project['name']}",
                str(len(plans)) if folded else "",
                "head",
            )
            # Folding is the set's own toggle, so the row stays where the selection is.
            toggle = partial(self.folded.symmetric_difference_update, [repo])
            rows += [Row(Line()), Row(title, ("project", repo), toggle)]
            if not folded:
                rows += [self._plan_row(room, project, plan) for plan in plans]
        return rows

    def _plan_row(self, room: int, project: dict, plan: dict) -> Row:
        needs = [
            item
            for item in self._needs()
            if item["project"] == project["name"] and item["plan"] == plan["slug"]
        ]
        live = len(live_agents(plan))
        hot = bool(needs or plan.get("awaiting_merge"))
        mark, style = ("!", "need") if hot else ("●", "work") if live else ("○", "")
        state = f"{plan_word(plan, needs, live)} {progress(plan)}".strip()
        key = (project["repo"], plan["slug"])
        return Row(
            fit(room, f"{mark} {plan['slug']}", state, style),
            ("plan", *key),
            partial(self._open, View("plan", key)),
        )

    def _error_rows(self, room: int) -> list[Row]:
        errors = (self.answer or {}).get("errors", [])
        if not errors:
            return []
        rows = heading(room, "Not read")
        for error in errors:
            if not error["checkout"]:
                rows += wrapped(room, error["reason"], "need")
        # An old checkout stays unreadable for months, so all of them take one line until opened.
        if count := len([error for error in errors if error["checkout"]]):
            line = fit(room, f"{count} checkout{'s' * (count > 1)} can't be read", style="dim")
            rows.append(Row(line, ("unread",), partial(self._open, View("unread", ("Not read",)))))
        return rows

    def _unread_rows(self, room: int) -> list[Row]:
        rows = []
        for error in (self.answer or {}).get("errors", []):
            if error["checkout"]:
                rows += wrapped(room, f"{error['checkout']}: {error['reason']}") + [Row(Line())]
        return rows

    def _plan_rows(self, view: View, room: int) -> list[Row]:
        found = self._plan(*view.target)
        if found is None:
            return wrapped(room, "This plan is no longer listed. Press esc to go back.", "need")
        project, plan = found
        state = STATES.get(plan.get("state"), (plan.get("state") or "").lower())
        rows = [Row(fit(room, f"{project} · {state}", progress(plan), "dim"))]
        if error := plan.get("error"):
            rows += wrapped(room, error["message"], "need")
        for agent in live_agents(plan):
            name, address = agent["name"], agent["address"]
            rows.append(
                Row(
                    fit(room, f"● {name}", agent.get("status") or "live", "work"),
                    ("worker", name, address),
                    partial(self._open, View("worker", (name, address), top=None)),
                )
            )
        for held in plan.get("awaiting_merge", ()):
            line = fit(room, f"! {held['ticket']} to merge", number_of(held["pr"]), "need")
            rows.append(Row(line))
        if view.failure:
            rows += wrapped(room, f"tickets not read: {view.failure}", "need")
        if view.data is None:
            if view.loading:
                rows.append(Row(Line("loading the tickets…", style="dim")))
            return rows
        return rows + ticket_rows(room, view.data)

    def _output_rows(self, view: View, room: int) -> list[Row]:
        rows = []
        if view.failure:
            rows += wrapped(room, f"output not read: {view.failure}", "need")
        if view.data is None:
            if view.loading:
                rows.append(Row(Line("reading the terminal…", style="dim")))
            return rows
        for line in str(view.data).rstrip().splitlines():
            rows += [Row(Line(part)) for part in chunks(clean(line), room)]
        return rows

    # The frame and the keys

    def _layout(self) -> tuple[list[Line], list[Row], list[Line], int]:
        """(head, body rows, foot, rows of the body in sight) at the size last drawn."""
        width, height = self.size
        room = max(min(width, WIDTH) - 2, 1)
        view = self.views[-1]
        head = self._head(view, room)
        foot = self._foot(room, height)
        rows = self._rows(view, room)
        return head, rows, foot, max(height - len(head) - len(foot), 1)

    def _head(self, view: View, room: int) -> list[Line]:
        if view.kind != "main":
            title = view.target[1] if view.kind == "plan" else view.target[0]
            return [fit(room, f"‹ {title}", "", "head"), Line()]
        status = self._status() or {}
        halted = status.get("operator_intent") in HALTED
        word = status.get("operator_intent") if halted else status.get("mode", "")
        if held := status.get("slots_held"):
            word = f"{word} · {held} held"
        if "error" in status:
            word = "unavailable"
        providers = status.get("providers", {}).items()
        return [
            fit(room, "Dispatcher", str(word or ""), "head"),
            *(quota_line(room, route, provider) for route, provider in providers),
            Line(),
        ]

    def _foot(self, room: int, height: int) -> list[Line]:
        said = []
        for outcome in self.outcomes:
            said += wrapped(room, outcome["text"], "need" if outcome["failed"] else "dim")
        said += wrapped(room, self.notice, "need")
        if self.failure:
            said += wrapped(room, f"overview failed: {self.failure} — press g to retry", "need")
        # Always there, so that a read starting or ending moves no other line.
        reading = "loading the overview…" if self.loading else ""
        hints = "  ".join(hint for _, hint, _ in self._offered().values())
        kind = self.views[-1].kind
        keys = {
            "main": "↑↓ move  ⏎ open  g refresh  q quit",
            "plan": "↑↓ move  ⏎ open  esc back  q quit",
            "worker": "↑↓ scroll  esc back  q quit",
            "unread": "↑↓ scroll  esc back  q quit",
        }[kind]
        return [
            *(row.line for row in said[: max(height // 2, 1)]),
            Line(reading, style="dim"),
            *(fit(room, line, style="dim") for line in (hints, keys) if line),
        ]

    def _found(self, view: View, rows: list[Row]) -> int | None:
        """Where the selected row is now. One that left the data is never replaced."""
        if view.selected is None:
            return None
        for index, row in enumerate(rows):
            if row.key == view.selected:
                return index
        view.selected, view.lost = None, True
        return None

    def frame(self, width: int, height: int) -> list[Line]:
        self.size = (width, height)
        head, rows, foot, room = self._layout()
        view = self.views[-1]
        at = self._found(view, rows)
        if at is None and not view.lost:
            at = next((index for index, row in enumerate(rows) if row.open), None)
            view.selected = None if at is None else rows[at].key
        last = max(len(rows) - room, 0)
        top = last if view.top is None else min(view.top, last)
        if at is not None and view.pinned:
            top = min(max(top, at - room + 1), at)
        if view.top is not None:
            view.top = top
        body = [
            row.line._replace(selected=index == at)
            for index, row in enumerate(rows[top : top + room], top)
        ]
        body += [Line()] * (room - len(body))
        return (head + body + foot)[:height]

    def press(self, key: str) -> bool:
        """Does what `key` does on the screen as drawn; False when it asks to leave."""
        self.notice = ""
        if key == "q":
            return False
        if key in ("up", "down"):
            self._move(-1 if key == "up" else 1)
        elif key == "enter":
            self._enter()
        elif key == "escape" and len(self.views) > 1:
            self.views.pop()
        elif key == "g":
            self.refresh(queue=True)
        elif key in self._offered():
            label, _, work = self._offered()[key]
            self._act(label, work)
        return True

    def _enter(self) -> None:
        _, rows, _, room = self._layout()
        view = self.views[-1]
        at = self._found(view, rows)
        if view.lost:
            self.notice = "That row is gone, so nothing ran. Move to select another."
        elif at is None:
            return
        elif view.top is not None and not view.top <= at < view.top + room:
            view.pinned = True  # never act on a row that is out of sight
        elif act := rows[at].open:
            act()

    def _move(self, step: int) -> None:
        """To the next row that opens; past the last one, the screen only scrolls."""
        _, rows, _, room = self._layout()
        view = self.views[-1]
        at = self._found(view, rows)
        last = max(len(rows) - room, 0)
        top = last if view.top is None else min(view.top, last)
        if at is not None and not view.pinned and (at < top if step < 0 else at >= top + room):
            view.pinned = True
            return
        start = at if at is not None else top - 1 if step > 0 else min(top + room, len(rows))
        ahead = range(start + step, len(rows) if step > 0 else -1, step)
        target = next((index for index in ahead if rows[index].open), None)
        if target is None:
            top = min(max(top + step, 0), last)
            view.top = None if view.kind == "worker" and top == last else top
            view.pinned = False
        else:
            view.selected, view.pinned, view.lost = rows[target].key, True, False


def background(results: queue.SimpleQueue):
    """Runs work in a thread and leaves its outcome in `results` for the screen's thread."""

    def start(work, done, *, keep=False):
        def job():
            try:
                outcome = (work(), None)
            except Exception as error:  # the screen says what failed
                outcome = (None, error)
            results.put((done, *outcome))

        # A control being run is finished before the process leaves; a read is not waited for.
        threading.Thread(target=job, daemon=not keep).start()

    return start


KEYS = {
    curses.KEY_UP: "up",
    curses.KEY_DOWN: "down",
    curses.KEY_ENTER: "enter",
    10: "enter",
    13: "enter",
    27: "escape",
}


def palette() -> dict[str, int]:
    curses.use_default_colors()
    colours = {"work": curses.COLOR_CYAN, "need": curses.COLOR_YELLOW, "ok": curses.COLOR_GREEN}
    styles = {"": 0, "dim": curses.A_DIM, "head": curses.A_BOLD}
    for number, (style, colour) in enumerate(colours.items(), 1):
        curses.init_pair(number, colour, -1)
        styles[style] = curses.color_pair(number)
    return styles


def draw(window, screen: Screen, styles: dict[str, int]) -> None:
    height, width = window.getmaxyx()
    window.erase()
    for y, line in enumerate(screen.frame(width, height)):
        attr = styles[line.style] | (curses.A_REVERSE if line.selected else 0)
        # A terminal too narrow or short for a row loses that row, not the screen.
        with contextlib.suppress(curses.error):
            if line.selected:
                window.addstr(y, 0, " " * (min(width, WIDTH) - 1), attr)
            window.addstr(y, 1, line.left, attr)
            if line.right:
                window.addstr(y, min(width, WIDTH) - 1 - cells(line.right), line.right, attr)
    window.refresh()


def loop(window, screen: Screen, results: queue.SimpleQueue) -> None:
    styles = palette()
    with contextlib.suppress(curses.error):
        curses.curs_set(0)
    curses.set_escdelay(50)
    window.timeout(200)
    screen.refresh(queue=True)
    due = time.monotonic() + REFRESH_SECONDS
    while True:
        while not results.empty():
            done, result, error = results.get()
            done(result, error)
        if time.monotonic() >= due:
            due = time.monotonic() + REFRESH_SECONDS
            screen.refresh()
        draw(window, screen, styles)
        key = window.getch()
        if key == curses.KEY_RESIZE:
            window.clear()
        elif key != -1:
            name = KEYS.get(key) or (chr(key) if key < 256 else "")
            if not screen.press(name):
                return


def run() -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(NO_TERMINAL, file=sys.stderr)
        return 2
    results: queue.SimpleQueue = queue.SimpleQueue()
    screen = Screen(background(results), partial(os.write, sys.stdout.fileno()))
    try:
        curses.wrapper(loop, screen, results)
    except KeyboardInterrupt:
        pass
    except curses.error as error:
        print(
            f"agent-dispatcher: this terminal cannot draw the screen ({error}) — set TERM to one "
            "this machine knows, such as xterm-256color",
            file=sys.stderr,
        )
        return 2
    if screen.running():
        print(f"agent-dispatcher: waiting for {', '.join(screen.running())} to finish")
    return 0
