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
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

from agent_orchestrator import plan as yaml_plan
from agent_orchestrator import workbench, workbench_needs

from . import (
    attention,
    checking,
    controls,
    explaining,
    following,
    history,
    interactive_result,
    issue_list,
    overview,
    plan_card,
    plan_concerns,
    planning,
    prompts,
    queue_report,
    quota,
    reading,
    team_board,
    triage_approval,
    triage_consent,
    triage_routes,
    triage_terminal,
)
from .reading import REASONS, clean

# What a check is said to be about, as the runtime names it; the screen starts without the runtime.
CHECK_REPOSITORY = "synthetic-example/readiness-check"
PULL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")
NOT_YET = re.compile(r"\b(?:do not|don't) merge\b", re.IGNORECASE)
EXPLAIN = "Explain"  # what the outcome of opening an explanation is called
GITHUB = "GitHub"  # what the outcome of opening an issue there is called
# The way back from an agent's session. hc's own key could close an outer one instead.
BACK = "Ctrl+] back"
# Reading every project starts several programs for each checkout; reading the runs starts one.
REFRESH_SECONDS = 60
FOLLOW_SECONDS = 120  # between two looks at what became of the builds that were merged
QUEUE_SECONDS = 300  # between two looks at the issues, where the operator may lift a pause
HEARD_SECONDS = 1  # that `working` stands between two alerts, for Herdr to see both
FREE_SECONDS = 300  # between two tries to free the slot of a run whose end is not proven
RUNS_SECONDS = 0.35
# How often a run that was chosen is looked at until it asks for its approval.
ANSWER_SECONDS = 0.15
# An Enter this soon after a question came up is the one that opened it, pressed twice.
TWICE_SECONDS = 0.5
# The phases of a run that has not been approved yet.
BEFORE_APPROVAL = ("preparing", "collecting", "approval")
APPROVED = ("investigating", "completed")
NEVER_ASKED = "it ended before it was approved. Dispatcher shows why in its History."
# A wider terminal would only push a row's state away from its name.
WIDTH = 72
SIDE_PREVIEW = WIDTH + 40
ROUTES = {"claude-code": "Claude", "pi-openai": "OpenAI"}
# The agent each route's guest runs, as the actions name it.
AGENTS = {"claude-code": "Claude", "pi-openai": "Pi"}
COMPANIES = {"claude-code": "Anthropic", "pi-openai": "OpenAI"}
# A release is a few hundred megabytes to download, then to install.
UPDATE_SECONDS = 1200
STEPS = {
    "release-verification": "verify",
    "build-eligibility-check": "build",
    "planning": "plan",
    "backlog-reassessment": "backlog",
}
# What each kind of need says on the running line of its plan.
NEEDS = {
    "driver_gone": "driver stopped",
    "lead_pending": "decision open",
    overview.LEFT: "",  # the line counts its merges
    "needs_you": "asks you",
}
# The colour of each level: of a card's border, its mark and its words.
LEVELS = {attention.URGENT: "bad", attention.HIGH: "need"}
NEEDS_YOU = " ! NEEDS YOU "
# As wide as the grid of what an agent works on, so that all names start in one column.
STILL = "◇  "
# The eight outer dots of a three by three grid, clockwise from the top left.
RING = ((0, 0), (0, 1), (0, 2), (1, 2), (2, 2), (2, 1), (2, 0), (1, 0))
# The bits of a braille character's lower three rows, left and right. The words beside the grid are
# lowercase, so a grid in the upper three would float above them.
DOTS = ((1, 4), (2, 5), (6, 7))
STEP_SECONDS = 0.2
# The mark, words and style of a lead that does not work; one at work has the grid.
LEADS = {
    "idle": ("◇", "lead idle", "dim"),
    "stopped": ("◇", "lead stopped", "need"),
    "gone": ("✕", "lead gone", "bad"),
}
REACHED = ("working", "idle", "stopped")  # the states of a lead whose terminal is there
# How a live worker's state reads: its mark, its word and their style. One at work needs no word.
WORKERS = {
    "working": ("●", "", "next"),
    "blocked": ("!", "blocked", "bad"),
    "done": ("◇", "waiting", "dim"),
    "idle": ("◇", "waiting", "dim"),
}
# How a triage job's phase reads: its mark, its words and their style.
JOB_LOOKS = {
    "preparing": ("●", "preparing", "work"),
    "collecting": ("●", "collecting evidence", "work"),
    "investigating": ("●", "investigating", "work"),
    "approval": ("!", "approve start", "bad"),
    "completed": ("✓", "completed", "ok"),
    "blocked": ("!", "blocked", "bad"),
    "failed": ("✕", "failed", "bad"),
    "cancelled": ("○", "cancelled", "dim"),
}
# The same for a run that plans an issue.
PLAN_LOOKS = {
    "starting": ("●", "starts", "work"),
    "preparing": ("●", "preparing", "work"),
    "planning": ("●", "planning", "work"),
    "building": ("●", "building", "work"),
    "reviewing": ("●", "in review", "work"),
    "checking": ("●", "checks it live", "work"),
    "asking": ("!", "asks you", "bad"),
    "ready": ("✓", "plan to approve", "need"),
    "failed": ("✕", "failed", "bad"),
    "stopped": ("○", "stopped", "dim"),
    "set aside": ("○", "set aside", "dim"),
}
# How a step of an issue stands, in the history. What is over is quiet.
STEP_LOOKS = {
    "asks": ("!", "bad"),
    "ready": ("◆", "need"),
    "moves": ("", "next"),
    "done": ("✓", "dim"),
    "failed": ("✕", "dim"),
    "dropped": ("○", "dim"),
}
# What a card says under its first sentence.
CHANGES = ("today", "after", "affects")
FOUND = ("case", "today", "after", "affects", "proof")
# The same for one agent of a run's team.
AGENT_LOOKS = {
    "working": ("●", "next"),
    "waiting": ("◇", "dim"),
    "done": ("✓", "ok"),
    "failed": ("✕", "bad"),
}
# What a proposal's row says once it was settled.
UPDATED = {"updated": "updated", "left": "issue left as it was"}
# What `folds` keeps once the operator opens the whole list of issues to plan.
TO_PLAN = "every issue to plan"
FEW = 3  # how many of a list that asks for nothing are shown until it is opened
# What the runtime says of an agent whose guest was never prepared: it is not installed.
NOT_INSTALLED = "guest-unprepared"
CLOSED = "It is not open any more."
ELSEWHERE = "It is not among this workspace's open issues."
STATES = {"DRAFT": "needs approval", "APPROVED": "ready to start"}
HALTED = ("paused", "draining")
GAPS = {"thread": "Issue thread", "duplicates": "Duplicates", "code": "Code"}
NO_TERMINAL = (
    "agent-dispatcher: tui draws on a terminal — run it in one, such as "
    "`hc run --name dispatcher agent-dispatcher tui`"
)


class Line(NamedTuple):
    """One drawn row: `right`, its state, sits against the right edge.

    `tail` styles the state on its own and `spans` parts of `left`, as (start, stop, style); `edge`
    is the style of the card's border on both sides of a row inside one."""

    left: str = ""
    right: str = ""
    style: str = ""
    selected: bool = False
    tail: str = ""
    spans: tuple[tuple[int, int, str], ...] = ()
    edge: str = ""


class Row(NamedTuple):
    line: Line
    # What the row names, and what Enter does to it; both None on a row that only informs.
    key: tuple | None = None
    open: Callable[[], None] | None = None
    # Whether that only shows more, so that Right does it too. Right never runs a control.
    enters: bool = False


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
    # The issue a triage screen reads, as (repository, number), once it is picked.
    picked: tuple[str, int] | None = None
    data: Any = None
    failure: str | None = None
    loading: bool = False
    # What the operator typed to find an issue, and the one repository they look at.
    typed: str = ""
    finding: bool = False  # whether the letters pressed on the history are typed into its search
    only: str = ""
    attention: str = ""
    # What a run asks before it starts, once it was read, by its `request`; or its `failure`.
    asked: dict | None = None


def width_of(char: str) -> int:
    if unicodedata.category(char) in ("Mn", "Me"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in "WF" else 1


def cells(text: str) -> int:
    return sum(map(width_of, text))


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


def ending(text: str, room: int) -> str:
    """A path that is too long loses its start: the file it names is at its end."""
    text = clean(text)
    while cells(text) > room:
        text = "…" + text.lstrip("…")[1:]
    return text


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


def phrase(room: int, *parts: tuple[str, str], right: str = "", tail: str = "") -> Line:
    """One row of (text, style) parts, for a line whose words do not all weigh the same."""
    left, spans = "", []
    for text, style in parts:
        spans.append((len(left), len(left) + len(clean(text)), style))
        left += clean(text)
    return fit(room, left, right)._replace(tail=tail, spans=tuple(spans))


def heading(room: int, title: str, right: str = "") -> list[Row]:
    return [Row(Line()), Row(fit(room, title, right, "head")._replace(tail="dim"))]


def section(room: int, title: str, style: str, rows: list[Row], right: str = "") -> list[Row]:
    """The rows under their coloured label; nothing at all when there are none."""
    label = phrase(room, (title, f"{style} head"), right=right, tail=style)
    return [Row(label), *rows] if rows else []


def steps(room: int, *actions: tuple[str, str]) -> list[Row]:
    """What the operator can do, numbered, with the action itself in bold."""
    rows = []
    for number, (action, rest) in enumerate(actions, 1):
        lead = f"{number}. "
        first, *others = wrapped(room, f"{lead}{action} {rest}")
        end = min(len(lead) + len(action), len(first.line.left))
        rows += [Row(first.line._replace(spans=((len(lead), end, "head"),))), *others]
    return rows


def card(room: int, title: Line, *sections: list[Row], edge: str = "dim") -> list[Row]:
    """A bordered card of its title and every section that has rows, an empty line between them.

    Its border has the colour of its level, and is dim where nothing in it waits on the operator."""
    rows = [Row(title)]
    for found in sections:
        rows += [Row(Line()), *found] if found else []
    return [
        Row(Line(f"╭{'─' * (room - 2)}╮", style=edge)),
        *(row._replace(line=row.line._replace(edge=edge)) for row in rows),
        Row(Line(f"╰{'─' * (room - 2)}╯", style=edge)),
    ]


def action_line(room: int, verb: str, target: str, style: str = "work") -> Line:
    """Keep the verb and the end of the target (usually an issue number) on narrow screens."""
    left = f"↳ {verb}"
    space = room - cells(left) - 1
    right = ending(target, space) if space > 0 else ""
    return fit(room, left, right, "bad" if style == "bad" else "")._replace(
        spans=((0, 2, style), (2, len(left), "head" if style == "work" else style)),
        tail="dim",
    )


def keys_line(room: int, *hints: str, controls: bool = False) -> Line:
    """Bracket command keys, leaving navigation hints plain."""
    parts = []
    for hint in hints:
        key, _, does = hint.partition(" ")
        parts += [(f"[{key}]", "work head") if controls else (key, "head"), (f" {does}  ", "dim")]
    return phrase(room, *parts)


def issue_name(hold: dict) -> str:
    """A held slot by its issue; a runtime that does not say names it by its assignment."""
    repository = hold.get("repository")
    if not repository:
        return str(hold.get("assignment_id"))
    return f"{repository.split('/')[-1]} #{hold.get('number')}"


def open_issue(url: str) -> str:
    """Open the issue in this Mac's browser. The address is said, for who reads this elsewhere."""
    run_command(["open", url], 10)
    return f"opened on this Mac, {url}"


def step_word(step) -> str:
    return STEPS.get(step, step or "")


def blocks(count: int, share: float) -> str:
    """`count` blocks, `share` of them filled."""
    filled = min(max(round(count * share), 0), count)
    return "▰" * filled + "▱" * (count - filled)


def quota_rows(room: int, route: str, provider: dict, now: float) -> list[Row]:
    """The share of the week's quota left, above the share of the week it must last. Only from a
    reading the dispatcher itself trusts, never as 0."""
    name = ROUTES.get(route, route)
    if (provider.get("quota") or {}).get("reason") == "sample-stale":
        return [Row(fit(room, name, "reading expired", "need"))]
    weekly = (provider.get("observation") or {}).get("weekly") or {}
    used = weekly.get("used_percent") if provider.get("available") else None
    if used is None:
        return [Row(fit(room, name, "no reading", "dim"))]
    state = (provider.get("quota") or {}).get("state")
    # Without a count for today the week's own reading still stands, and nothing asks for the operator.
    today = " today unknown" if state in (None, "unknown") else ""
    style, word = ("ok", "") if today or state == "eligible" else ("need", f" {state}")
    wide = room >= 50
    count, left = 12 if wide else 10, 100 - used
    bar = f"{blocks(count, left / 100)}  {left:.0f}%{word}"
    rows = [Row(phrase(room, (f"{name:<8}", ""), (bar, style), (today, "dim")))]
    resets, minutes = weekly.get("resets_at"), weekly.get("window_minutes")
    if resets and minutes:
        rest, at = resets - now, datetime.fromtimestamp(resets)
        week = f"  week  {blocks(count, rest / (minutes * 60))}  {spelled(rest)}"
        when = f"resets {at:%a} {at.day} {at:%b, %H:%M}" if wide else f"{at:%a %H:%M} ↻"
        # On a terminal too narrow for both, the time left stays.
        fits = cells(week) + 1 + cells(when) <= room
        rows.append(Row(fit(room, week, when if fits else "", "dim")))
    return rows


def past_limits(room: int, job: dict) -> list[Row]:
    """The limits the operator set aside for this one run, if any."""
    limits = job.get("passed_limits")
    return wrapped(room, f"run past {limits}", "dim", "   ") if limits else []


def job_name(job: dict) -> str:
    return f"{issue_name(job)} · {AGENTS.get(job['route'], job['route'])}"


def number_of(pr) -> str:
    """`#12` for a pull request's URL; nothing for one that is not recorded."""
    return f"#{str(pr).rstrip('/').split('/')[-1]}" if pr else ""


def read_pulls(urls: list[str]) -> dict[str, dict]:
    """What GitHub says of these pull requests: the `state`, the `body`, what `holds` it by its own
    words, and the `trouble` that keeps it from being merged. One it did not answer for is empty."""
    found = {}
    for url in urls:
        found[url] = {}
        with contextlib.suppress(ValueError, OSError, subprocess.SubprocessError):
            asked = ["gh", "pr", "view", url, "--json", "state,body,mergeable,statusCheckRollup"]
            said = json.loads(run_command(asked, 15))
            first = next(filter(None, map(str.strip, (said["body"] or "").splitlines())), "")
            trouble = ""
            if said["state"] == "CLOSED":
                trouble = "was closed without a merge"
            elif said["state"] == "OPEN" and said["mergeable"] == "CONFLICTING":
                trouble = "conflicts with what is new"
            elif said["state"] == "OPEN" and any(map(_failed, said["statusCheckRollup"] or ())):
                trouble = "fails its checks"
            found[url] = {
                "state": said["state"],
                "body": said["body"],
                "holds": first.replace("*", "") if NOT_YET.search(first) else "",
                "trouble": trouble,
            }
    return found


def _failed(check: dict) -> bool:
    """A check run has a conclusion, and an older kind of status only a state."""
    said = check.get("conclusion") or check.get("state")
    return said in ("FAILURE", "ERROR", "TIMED_OUT", "STARTUP_FAILURE")


def pulls_of(plan: dict) -> list[str]:
    """The pull requests that this plan waits for, and that can be opened."""
    urls = (each["pr"] or "" for each in plan.get("awaiting_merge", ()))
    return [url for url in urls if PULL.fullmatch(url)]


def merges(plan: dict, pulls: dict, tell: str) -> str:
    """What is left to do about a plan's merges, where `tell` is how its lead is reached."""
    urls, ask = pulls_of(plan), f"and ask it to finish {plan['slug']}."
    known = {url: pulls.get(url, {}) for url in urls}
    if wrong := [url for url in urls if known[url].get("trouble")]:
        said = " and ".join(f"{number_of(url)} {known[url]['trouble']}" for url in wrong)
        return f"{said}. {tell}, and ask it to go on with {plan['slug']}." if tell else f"{said}."
    left = [url for url in urls if known[url].get("state") != "MERGED"]
    named = " and ".join(map(number_of, left or urls)) or "what is left"
    if left or not urls:
        then = f" Then: {tell[:1].lower()}{tell[1:]}, {ask}" if tell else ""
        held = any(known[url].get("holds") for url in left)
        return f"{'Once that has happened, merge' if held else 'Merge'} {named} on GitHub.{then}"
    return f"{named} {'are' if len(urls) > 1 else 'is'} merged.{f' {tell}, {ask}' if tell else ''}"


def to_do(plan: dict, need: dict, repo: str, pulls: dict) -> str:
    """What the operator can do about a plan that they drive themselves."""
    lead, kind = (plan.get("lead") or {}).get("state"), need["kind"]
    tell = "Open its lead"
    if lead == "gone":
        tell = f"Its lead is gone: open an agent in {Path(repo).name}"
    elif lead not in REACHED:  # nobody can tell, so it may still be there
        tell = "Go to its lead's terminal"
    if kind == overview.LEFT:
        return merges(plan, pulls, tell)
    if kind == "driver_gone":
        return f"{tell}, and ask it to go on with {plan['slug']}."
    if kind == "needs_you":
        return (
            f"{need['ticket']} is yours. Once it is done: {tell[:1].lower()}{tell[1:]}, and say so."
        )
    return f"{tell}, and answer what it was asked about {need['ticket']}."


def plan_word(plan: dict) -> str:
    """Where a plan that is not being driven stands."""
    if plan.get("error"):
        return "load error"
    if merges := plan.get("awaiting_merge"):
        return f"{len(merges)} to merge"
    state = plan.get("state") or ""
    return STATES.get(state, state.lower())


def driven(plan: dict) -> bool:
    return bool(plan.get("started_at")) and not plan.get("finished_at")


def lasted(since: str | None, until: float) -> str:
    """How long from a moment the ledger names to `until`, in at most two units."""
    moment = workbench_needs.parsed(since)
    if moment is None:
        return ""
    return spelled(until - moment.timestamp())


def spelled(seconds: float) -> str:
    """A length of time in at most two units."""
    minutes = max(int(seconds) // 60, 0)
    if minutes < 60:
        return f"{minutes}m" if minutes else "<1m"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02}m" if hours < 24 else f"{hours // 24}d {hours % 24}h"


def ended(when: str | None, now: float) -> float:
    moment = workbench_needs.parsed(when)
    return moment.timestamp() if moment else now


def lead_grid(moment: float) -> str:
    """Three by three dots, five of the outer eight lit and turning clockwise around the middle.

    Braille draws them: a character is two dots wide, so the third column is a second character."""
    head = int(moment / STEP_SECONDS) % len(RING)
    lit = {RING[(head - behind) % len(RING)] for behind in range(5)} | {(1, 1)}
    cell = [0x2800, 0x2800]
    for row, column in lit:
        cell[column // 2] |= 1 << DOTS[row][column % 2]
    return "".join(map(chr, cell))


def lead_parts(plan: dict, now: float) -> list[tuple[str, str]]:
    """The mark and words for the plan's lead; none when its state is not known."""
    state = (plan.get("lead") or {}).get("state")
    if state == "working":
        return [(f"{lead_grid(now)} lead working", "next")]
    if state not in LEADS:
        return []
    mark, words, style = LEADS[state]
    # As wide as the grid, so that the words of every plan start in one column.
    return [(f"{mark}  {words}", style)]


def agents_word(plan: dict) -> str:
    count = len(live_agents(plan))
    return f"{count} agent{'s' * (count > 1)}" if count else ""


def bar(room: int, plan: dict) -> Line:
    """The share of the tickets that is done, with its numbers whole at the right."""
    tickets = plan["tickets"]
    done, total = tickets["by_state"].get("COMPLETE", 0), tickets["total"]
    words = f"{done} of {total}"
    cells_wide = max(room - cells(words) - 2, 1)
    filled = round(cells_wide * done / total) if total else 0
    parts = (("━" * filled, "ok"), ("─" * (cells_wide - filled), "dim"))
    return phrase(room, *parts, right=words, tail="dim")


def progress(plan: dict) -> str:
    tickets = plan.get("tickets")
    if not tickets:
        return ""
    return f"{tickets['by_state'].get('COMPLETE', 0)}/{tickets['total']}"


def live_agents(plan: dict) -> list[dict]:
    return [agent for agent in plan.get("agents", ()) if agent.get("live")]


def ticket_state(ticket: dict, done: set, now: float) -> tuple[str, str]:
    """(where a ticket stands, its time from its first attempt until it was done)."""
    state = ticket.get("state") or ""
    attempts = ticket.get("attempts") or []
    if not attempts:
        waits = [blocker for blocker in ticket.get("blocked_by") or () if blocker not in done]
        waiting = state in ("", "TO-DO") and waits
        return (f"after {', '.join(waits)}" if waiting else state.lower()), ""
    if state != "COMPLETE":
        return state.lower(), lasted(attempts[0]["started_at"], now)
    finished = attempts[-1]["finished_at"]
    # A finished ticket whose end nobody wrote down has no time, never a growing one.
    time_taken = lasted(attempts[0]["started_at"], ended(finished, now)) if finished else ""
    return "merged", time_taken


def ticket_rows(room: int, tickets: list, now: float) -> list[Row]:
    rows = []
    done = {ticket["id"] for ticket in tickets if ticket.get("state") == "COMPLETE"}
    for ticket in tickets:
        state = ticket.get("state")
        mark, style = {"COMPLETE": ("✓", "ok"), "IN PROGRESS": ("●", "next")}.get(
            state, ("○", "dim")
        )
        word, taken = ticket_state(ticket, done, now)
        # The times stand in a column of their own, wide enough for the longest.
        right = f"{word} {taken:>7}" if taken else word
        name = (ticket["id"], "" if state == "COMPLETE" else "head")
        rows.append(Row(Line()))
        line = phrase(room, (f"{mark} ", style), name, right=right)
        rows.append(Row(line._replace(tail="next" if state == "IN PROGRESS" else "dim")))
        rows += wrapped(room, ticket.get("delivers") or "", "dim", "  ")
    return rows


def run_command(argv: list[str], timeout: float, *, cwd=None) -> str:
    result = subprocess.run(
        argv,
        cwd=cwd,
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


def start_agent(  # noqa: PLR0913
    provider: str,
    workspace: str,
    issue: str | None,
    opened=None,
    any_open: bool = False,
    asks: bool = False,
) -> str:
    """Open the child that checks this provider's route or investigates `issue` on it.

    It names the route, so a limit does not refuse it here: the run names the limit and asks.
    `opened` is told the assignment of an investigation, and `asks` that choosing it was not its
    approval; `any_open` says that the operator chose the issue among every open one.
    """
    step = ["--investigate", "--issue", issue] if issue else ["--check"]
    step += ["--any"] if any_open else []
    route = triage_routes.name_of(triage_routes.built_in(provider))
    command = [sys.executable, "-P", "-m", "agent_dispatcher.cli", "triage-interactive"]
    said = run_command([*command, *step, "--route", route], 120, cwd=workspace)
    if opened and (found := re.search(r"\btriage-[0-9a-f]{32}\b", said)):
        opened(found[0])
        if not asks:
            return "opened; it starts by itself"
    return "opened; it starts once you approve it"


def start_plan(provider: str, workspace: str, issue: str, triaged: str) -> str:
    """Let a team plan this issue in a terminal of its own; the choice is the approval of the run."""
    command = [sys.executable, "-P", "-m", "agent_dispatcher.cli", "plan", issue]
    agent = next(cli for cli, route in planning.ROUTES.items() if route == provider)
    run_command([*command, "--agent", agent, "--triage", triaged], 120, cwd=workspace)
    return "opened; it waits for you when the plan is whole"


def send_back(run: str, said: str) -> str:
    """Have a plan written again with what the operator said of it; their words are the approval."""
    command = [sys.executable, "-P", "-m", "agent_dispatcher.cli", "plan", "--again", run]
    run_command([*command, f"--say={said}"], 120)
    return "opened; it waits for you when the new plan is whole"


def go_on(run: str) -> str:
    """Have a plan that failed or was stopped go on where it was."""
    run_command([sys.executable, "-P", "-m", "agent_dispatcher.cli", "plan", "--go-on", run], 120)
    return "opened; it waits for you when the plan is whole"


def start_build(run: str) -> str:
    """Approve this plan and let a team build it, or let a build go on; the choice is the approval."""
    run_command([sys.executable, "-P", "-m", "agent_dispatcher.cli", "build", run], 120)
    return "opened; its pull request waits for you when it is built"


def get_ready(run: str) -> str:
    """Have what the default branch got since brought into the pull request of this build."""
    run_command([sys.executable, "-P", "-m", "agent_dispatcher.cli", "build", "--renew", run], 120)
    return "opened; its pull request waits for you again once it is tested"


def check_live(run: str) -> str:
    """Have an agent look whether this merged build works in the version people use."""
    run_command([sys.executable, "-P", "-m", "agent_dispatcher.cli", "build", "--check", run], 120)
    return "opened; it says what works, and what is left for you"


def answer_choice(start: dict, over: threading.Event) -> str | None:
    """Approve the run the operator chose once it asks; what is left for them to do, or "", and None
    where the run was never approved.

    Nothing is approved once `over` is set: the run ended, or the operator left Dispatcher.
    """
    jobs = controls.interactive_boundary().jobs
    while not over.is_set():
        listed = jobs.status().get("interactive_jobs", ())
        job = next((job for job in listed if job["assignment_id"] == start["assignment"]), None)
        if job and job["phase"] == "approval" and job["request"] and not over.is_set():
            if controls.ssh_boundary().answer(job["request"], start):
                return ""
            return "A limit holds this run now, so it waits for your approval."
        if job and job["phase"] not in BEFORE_APPROVAL:
            return "" if job["phase"] in APPROVED else None
        over.wait(ANSWER_SECONDS)
    return None


def update_client(provider: str, version: str) -> str:
    """Install this version of the client in its guest."""
    agent = AGENTS[provider]
    command = [sys.executable, "-P", "-m", "agent_dispatcher.cli", "triage-interactive"]
    try:
        run_command([*command, f"--prepare-{agent.lower()}", version], UPDATE_SECONDS)
    except subprocess.TimeoutExpired as error:
        raise ValueError(
            f"not installed within {UPDATE_SECONDS // 60} minutes; check the network and update "
            f"{agent} again"
        ) from error
    return "installed"


def message_rows(room: int, text: str, failed: bool, hint: str) -> list[Row]:
    """Two lines for a long diagnostic. Only a confirmed refusal rules out a start."""
    lines = wrapped(room, text, "need" if failed else "dim")
    if len(lines) <= 2 or not failed:
        return lines
    refused = re.match(
        r"(?:Investigate(?: again)?|Check) with (Claude|Pi)(?: limit review)?, ", text
    )
    if (
        refused
        and "service-unavailable;" in text
        and "`container system" in text
        and "nothing was started and no other route is tried" in text
    ):
        title = f"{refused[1]} didn’t start · Check Container"
        return [
            Row(fit(room, title, style="need")),
            Row(
                phrase(
                    room, ("Try ", "work"), ("container system start", ""), right=hint, tail="dim"
                )
            ),
        ]
    first, second = lines[:2]
    summary = fit(room, second.line.left + "…", hint, "need")._replace(tail="dim")
    return [first, Row(summary)]


def limit_word(reason: str) -> str:
    return {
        "daily-discontinuity": "Daily usage unknown",
        "sample-stale": "Quota stale",
        "daily-limit-reached": "Daily limit reached",
        "weekly-reserve": "Weekly reserve",
    }.get(reason, reason.replace("-", " "))


def facts(room: int, *said: tuple[str, str, str]) -> list[Row]:
    """Each (label, words, style) with the words in a column of their own beside the label."""
    rows = []
    for label, words, style in said:
        for at, row in enumerate(wrapped(room - 9, words)):
            line = phrase(room, (f"{'' if at else label:<9}", "dim"), (row.line.left, style))
            rows.append(Row(line))
    return rows


def scope_fact(room: int, label: str, value: str) -> list[Row]:
    if room < 7 + cells(value):
        return wrapped(room, f"{label}: {value}")
    return [Row(phrase(room, (f"{label:7}", "dim"), (value, "")))]


def consequence(room: int, view: View, key: tuple, limits: list[str]) -> list[Line]:
    """The selected action's destination and scope, pinned above the key hints."""
    _, _, provider, issue, held = key
    agent, company = AGENTS[provider], COMPANIES[provider]
    if held:
        title = f"{agent} · Review only · one run"
    else:
        title = f"Enter approves one {agent} run"
    rows = [Row(Line("─" * room, style="dim")), *wrapped(room, title, "head")]
    if limits:
        rows += wrapped(room, "Limit: " + ", ".join(map(limit_word, limits)), "need")
    if issue:
        rows += wrapped(room, f"{company} ← {issue}", "work")
        rows += scope_fact(room, "Sends", "issue, related issues & repo code")
        if provider == "pi-openai":
            rows += wrapped(room, "Requires your personal ChatGPT plan", "dim")
        if view.kind == "issue" and not view.data["ordinary"]:
            unless = ", unless you answered its question" if view.data.get("decision") else ""
            rows += wrapped(room, f"No automatic edits · waits for you{unless}", "dim")
        else:
            rows += scope_fact(room, "Edits", "labels, type, Effort & Next step")
            rows += scope_fact(room, "Choice", "post question & pause")
            if view.kind == "run":
                said = "Paused or past triage: waits for you, unless you answered its question"
                rows += wrapped(room, said, "dim")
    return [row.line for row in rows]


def limits_on(status: dict, provider: str) -> list[str]:
    """What the shown status says would hold a new assignment of this provider."""
    found = [status["operator_intent"]] if status.get("operator_intent") in HALTED else []
    if status.get("unresolved_operations"):
        found.append("another job runs")
    quota = (status.get("providers", {}).get(provider) or {}).get("quota") or {}
    if not quota.get("available"):
        found.append(quota.get("reason") or "no reading")
    return found


def stop_job(assignment: str) -> str:
    return controls.stop_job(assignment)


def read_result(assignment: str) -> str:
    from . import interactive_result

    kept = interactive_result.reopen(assignment)
    return reading.proposal(kept, interactive_result.became(assignment))


def settle_result(workspace: str, assignment: str, *, leave: bool) -> str:
    from . import issue_update

    return issue_update.settle(Path(workspace), assignment, leave=leave)


def became(noted: dict) -> str:
    from . import interactive_result

    return interactive_result.said_of(noted)


def read_conversation(job: dict) -> str:
    overview.its_terminal(job)
    return run_command(["hc", "read", job["ran_at"], "--lines", "5000"], 15)


def why_over(conversation: str) -> str:
    """The reason the run itself printed last."""
    said = [line for line in conversation.splitlines() if line.startswith("agent-dispatcher:")]
    return said[-1].partition(":")[2].strip() if said else ""


@contextlib.contextmanager
def lent():
    """The controlling terminal is another program's until this ends; curses then has it back."""
    curses.def_prog_mode()
    curses.endwin()
    try:
        yield
    finally:
        curses.reset_prog_mode()
        curses.flushinp()


def page(text: str, language: str) -> None:
    """Show text that no longer changes in the reader until the operator comes back."""
    room = min(curses.COLS - 1, reading.WIDTH)
    with lent():
        reading.show(text, language, room)


def ask(assignment: str, agent: str, company: str) -> str:
    """Show what a proposal asks and read the operator's answer; "" when they give none."""
    kept = interactive_result.reopen(assignment)
    title = f"{kept['issue']['repository']}#{kept['issue']['number']} asks you"
    said = (
        f"Your answer goes to {company} with the issue and your repositories’ code, and "
        f"{agent} starts again with it. A later run of this issue reads it too. What follows "
        "from it is written on the issue."
    )

    def heading(room: int) -> str:
        asked = [
            "\n".join(row.line.left for row in quoted(room, line))
            for line in interactive_result.asked(kept)
        ]
        return "\n\n".join([textwrap.fill(title, room), *asked, textwrap.fill(said, room)])

    card = interactive_result.card_of(assignment)
    answers = "\n".join(plan_card.answers(card)) if card else ""
    return write(heading, _carried(assignment, answers), answers)


def ask_back(plan: dict) -> str:
    """Read what the operator wants changed in a plan; "" when they say nothing."""
    title, answers = f"Send back the plan for {issue_name(plan)}", ""
    if plan.get("card"):
        concerns = plan["board"]["concerns"] if plan["board"] else []
        quiet = plan_concerns.unasked(concerns, plan["card"])
        left = plan_concerns.left(quiet)
        answers = plan_card.words(plan["card"], left)
    draft = _carried(plan["assignment_id"], answers)
    said = (
        "Say what must be different. The same agent goes on in the same conversation and changes "
        "only what your words need. This plan stays until the new one is whole."
    )
    return write(
        lambda room: "\n\n".join(textwrap.fill(part, room) for part in (title, said)),
        draft,
        answers,
    )


# The text that the operator's draft for each plan began with.
_began: dict[str, str] = {}


def _carried(name: str, begins: str) -> str:
    """The name of the draft that begins with this. What the operator had added after an earlier
    beginning goes along; one they changed inside is left as it was, under its own name."""
    from . import writing

    before = _began.get(name, "")
    if before != begins:
        said = writing.drafts.get(f"{name} {before}", "")
        if said.startswith(before) and (added := said[len(before) :].strip()):
            writing.drafts[f"{name} {begins}"] = f"{begins}\n{added}".strip()
    _began[name] = begins
    return f"{name} {begins}"


def ask_own(plan: dict, each: dict) -> str:
    """Read the operator's own answer to a question of the plan's card; "" when they give none."""
    parts = [f"Your answer for {issue_name(plan)}", *each["example"], each["question"]]
    parts = [triage_consent.inert(part) for part in parts]
    return write(
        lambda room: "\n\n".join(textwrap.fill(part, room) for part in parts),
        f"{plan['assignment_id']} {each['id']}",
    )


def ask_saw(plan: dict) -> str:
    """Read what the operator saw of a merged build; "" when they say nothing."""
    told = plan.get("told") or {}
    parts = [f"What did you see for {issue_name(plan)}?"]
    parts += [f"Expected: {told['after']}"] if told.get("after") else []
    parts += ["Your words go on the issue as the proof, and close it."]
    parts = [triage_consent.inert(part) for part in parts]
    return write(
        lambda room: "\n\n".join(textwrap.fill(part, room) for part in parts),
        f"{plan['assignment_id']} saw",
    )


def write(heading: Callable[[int], str], draft: str, begins: str = "") -> str:
    """Lend the terminal to the box in which the operator writes, under this heading. Where they
    left no draft, it `begins` with this."""
    from . import writing  # its library is slow to load, and most screens never need it

    writing.drafts[draft] = writing.drafts.get(draft) or begins
    with lent():
        return writing.written(
            lambda room: heading(min(room, reading.WIDTH)) + "\n",
            draft,
            interactive_result.require_answer,
        )


def quoted(room: int, text: str, style: str = "") -> list[Row]:
    """What an agent wrote, inert and always indented: only Dispatcher writes at the margin."""
    return wrapped(room, triage_consent.inert(text), style, "  ")


def ask_for(job: dict, question: dict) -> str:
    """Show what an agent of a running team asks and read the operator's answer; "" for none."""
    said = f"Your answer goes to {COMPANIES[job['route']]} and the same run goes on with it."

    def heading(room: int) -> str:
        lines = [textwrap.fill(f"An agent asks you about {issue_name(job)}", room), ""]
        for label, name in (
            ("Agent", "agent"),
            ("It asks", "question"),
            ("It recommends", "recommendation"),
            ("Why", "why"),
        ):
            lines += [label, *(row.line.left for row in quoted(room, question[name])), ""]
        return "\n".join([*lines, textwrap.fill(said, room)])

    return write(heading, f"{job['assignment_id']} {question['id']}")


def goes_on(assignment: str) -> bool:
    """Whether the run still goes on, asked anew: it may have ended while the operator typed."""
    if planning.RUN.fullmatch(assignment):
        run = planning.load(assignment)
        return run.phase not in planning.OVER and planning.lives(run)
    jobs = overview.triage_jobs(controls.request("status"), overview.RUNNING_PHASES)
    return any(job["assignment_id"] == assignment for job in jobs)


def plan_look(run: dict) -> tuple[str, str, str]:
    """How a team's run is marked; a build that is over leaves a pull request, not a plan."""
    done = run.get("became") == "merged" or run.get("build")
    if run["phase"] != "ready" and not (run["phase"] == "set aside" and done):
        return PLAN_LOOKS.get(run["phase"], ("·", run["phase"], "dim"))
    if run["assignment_id"].startswith("building-"):
        ended = {"merged": ("✓", "merged", "ok"), "closed": ("○", "PR closed", "dim")}
        if overview.to_check(run) and not run.get("past"):
            level, word, _ = attention._built(run)
            return ("!", word, "bad") if level == attention.URGENT else ("✓", word, "need")
        if (run.get("after") or {}).get("closed"):
            return "✓", "done", "ok"
        waits = ("!", "PR conflicts", "need") if run.get("clash") else ("✓", "PR to merge", "need")
        return ended.get(run.get("became") or "", waits)
    if run.get("build"):  # nothing of it waits any more
        built = run.get("built") or run["build"] == "merged"
        return "✓", "built" if built else "approved", "ok"
    return PLAN_LOOKS["ready"]


def asked_of(run: dict) -> tuple[list[dict], dict]:
    """What a run asks its owner, and what they answered: what it waits for now, or its card's."""
    if run.get("open_asks"):
        return run["open_asks"], {}
    card = run.get("card")
    return (card["asks"], card["answers"]) if card else ([], {})


def work_on(run: str):
    return partial(start_build, run)


def counted(number: int, word: str) -> str:
    return f"{number} {word}{'' if number == 1 else 's'}"


def team_counts(board: dict) -> str:
    """How much the team decided, what of it is left for the operator, and what to look at."""
    decided, yours = board["decisions"], [row for row in board["decisions"] if row["yours"]]
    parts = [counted(len(decided), "decision")] if decided else []
    parts += [f"{len(yours)} yours"] if yours else []
    if concerns := [row for row in board["concerns"] if not plan_concerns.noted(row)]:
        left = plan_concerns.left(concerns)
        some = f"{counted(left, 'concern')}{' open' if left < len(concerns) else ''}"
        parts += [some] if left else []
    parts += [counted(len(board["pull_requests"]), "PR")] if board["pull_requests"] else []
    return " · ".join(parts)


def left_to_read(assignment: str) -> tuple[str, str]:
    """What a run that is over left, and its language: its proposal, or why it ended and its
    conversation."""
    # Read without the terminals, so only the run's own record says whether it is over.
    status = overview.with_children(controls.request("status"), None)
    jobs = status.get("interactive_jobs", ())
    job = next((each for each in jobs if each["assignment_id"] == assignment), None)
    if job is None:
        raise ValueError(f"No triage run is listed as {assignment}.")
    if job.get("result"):
        return read_result(assignment), "markdown"
    if job["phase"] in overview.RUNNING_PHASES:
        raise ValueError("This run is not over.")
    if not job["ran_at"]:
        raise ValueError("No terminal is recorded for this run.")
    said = read_conversation(job)
    return "\n\n".join(filter(None, (why_over(said), said))), "txt"


def read_run(assignment: str) -> int:
    """Show what a run left in the reader alone. A refusal is shown there too: the terminal this has
    may go away with it."""
    code = 0
    try:
        text, language = left_to_read(assignment)
    except Exception as error:
        text, language, code = str(error) or type(error).__name__, "txt", 2
    reading.show(text, language, min(shutil.get_terminal_size().columns - 1, reading.WIDTH))
    return code


def foreground(action: str, target: str, child: str = "") -> str:
    """Lend the controlling terminal to approval or HC; neither reads from curses."""
    if action == "agent":
        action, (target, child) = "attach", planning.where(target, child)
    if action == "attach":
        listed = json.loads(run_command(["hc", "get", target, "--json"], 15))
        if (listed.get("address"), listed.get("name") or target, listed.get("state")) != (
            target,
            child,
            "live",
        ):
            raise ValueError("That conversation is no longer there.")
    with lent():
        if action == "approve":
            return controls.ssh_boundary().approve(target)
        print("Ctrl+] brings you back here. The agent goes on.", flush=True)
        triage_terminal.attach(target)
        return "back in Dispatcher"


def read_workspace() -> dict:
    """The picker needs the queue's workspace, not a second GitHub snapshot."""
    workspace, refusals = queue_report.find_workspace(Path.cwd())
    if workspace is None:
        return {"queue": None, "way_out": queue_report.way_out(refusals)}
    return {"queue": {"workspace": str(workspace)}, "way_out": None}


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


def read_triage(workspace: str, picked) -> dict:
    """The report of `triage-one --evidence-only`: references and fixed reasons, no issue text."""
    from . import cli  # loads this module only to run it

    return cli.investigate(Path(workspace), picked)


def triage_warnings(report: dict, quota: dict) -> list[str]:
    """What keeps the evidence from being whole, or Claude from being asked."""
    found = [
        f"{GAPS.get(gap['source'], gap['source'])}, {gap['repository'].split('/')[-1]}: "
        f"{REASONS.get(gap['reason'], gap['reason'])}"
        for gap in report["gaps"]
    ]
    unsearched = any(gap["source"] == "duplicates" for gap in report["gaps"])
    if not (report["duplicates"] or report["no_duplicate_found"] or unsearched):
        found.append("Duplicates are not ruled out")
    if not (report["code"] or any(gap["source"] == "code" for gap in report["gaps"])):
        found.append("No code excerpt was collected")
    if quota.get("reason") == "daily-discontinuity":
        found.append("Claude's daily usage is unknown")
    elif quota.get("state") != "eligible":
        reason = quota.get("reason") or "no reading"
        found.append(f"Claude's quota holds: {reason.replace('-', ' ')}")
    return found


def triage_actions(report: dict, quota: dict) -> list[tuple[str, str]]:
    found = []
    if report["gaps"]:
        found.append(("Check the gaps", "before you conclude"))
    if report["duplicates"]:
        found.append(("Compare", "the possible duplicates below"))
    if quota.get("reason") == "daily-discontinuity":
        found.append(("Wait", "for the midnight quota reading"))
    elif quota.get("state") != "eligible":
        found.append(("Wait", "until Claude's quota allows it"))
    else:
        command = "agent-dispatcher triage-one --pilot"
        # On a line of its own, so that it can be copied from a phone.
        found.append(("Review and approve", f"it in a plain terminal:\n{command}"))
    return found


def evidence_rows(room: int, report: dict) -> list[Row]:
    """The references behind the card, for the operator who checks them."""
    rows = []
    if report["duplicates"]:
        rows += heading(room, "Possible duplicates", str(len(report["duplicates"])))
        for found in report["duplicates"]:
            rows.append(Row(fit(room, issue_name(found), found["state"])._replace(tail="dim")))
            rows += wrapped(room, found["reason"].replace("-", " "), "dim", "  ")
    if report["code"]:
        rows += heading(room, "Code", str(len(report["code"])))
        for found in report["code"]:
            place = f"{found['path']}:{found['first_line']}-{found['last_line']}"
            rows.append(Row(Line(ending(place, room), style="dim")))
    return rows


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
        text += f"; {overview.left_behind(container)}"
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
    that report the program status; `clock` is the time every duration and the lead's grid read;
    `folds` is the file that keeps the folded projects for the next start; `debug` also offers
    each agent's check; `pick` only lets the operator choose an issue, and is `over` once its run
    needs nothing more from here.
    """

    def __init__(
        self,
        start,
        terminal,
        clock=time.time,
        folds: Path | None = None,
        debug: bool = False,
        pick: bool = False,
    ):
        self.start, self.terminal, self.clock = start, terminal, clock
        self.answer: dict | None = None
        self.failure: str | None = None
        self.loading = self.again = False
        # When every project, and the runs alone, are read next; None until the first tick.
        self.due: float | None = None
        self.runs_due = 0.0
        # A successful run read cannot clear a project scan failure.
        self.scanned = self.outdated = False
        self.reading_runs = self.runs_again = False
        self.freeing, self.free_again = False, 0.0
        self.looks_after, self.follow_again = False, 0.0
        self.asked_free: set[str] = set()  # the dead runs whose slots were asked back last
        self.queue: dict | None = None
        self.queue_failure: str | None = None
        self.queue_loading = False
        self.last_issues: tuple[str, list[dict]] | None = None
        # The newest version of each guest's client at its publisher.
        self.newest: dict[str, str] = {}
        # Why each agent cannot start now, as last read; None until it was, or where it can't be.
        self.agents: dict[str, str | None] | None = None
        self.debug = debug
        # The actions whose agents are listed.
        self.menus: set[str] = set()
        self.pick, self.over = pick, False
        # What was started from a popup and still needs it open, and the runs among it that ask.
        self.waits: set[str] = set()
        self.asking: dict[str, str] = {}
        self.settling: set[str] = set()  # results whose approval is on its way to GitHub
        self.views = [View("issues" if pick else "main")]
        # The repositories whose plans the operator folded.
        self.folds = folds
        self.folded = attention.read_folds(folds) if folds else set()
        self.outcomes: list[dict] = []
        # The runs chosen here, whose approval is on its way or given, and what ends the wait.
        self.chosen: dict[str, threading.Event] = {}
        # What was answered of each plan since the last read began; and when a question last came up.
        self.picked: dict[str, dict] = {}
        self.asked_at = float("-inf")
        self.notice = ""
        self.reported: str | None = None
        # A start in flight: its command, then the first overview asked for after it, which lists
        # its job. Until then no other starts.
        self.starting: str | None = None
        # Events of runs that wait for the operator now with their level, and those that went away.
        self.standing: dict[str, str] = {}
        self.lapsed: set[str] = set()
        # How loudly Herdr heard of each event, and whether another of the same level must be told.
        self.heard = folds.with_name("tui-told.json") if folds and not pick else None
        self.told = attention.read_told(self.heard) if self.heard else {}
        self.tells_again = False
        self.tells_at: float | None = None
        # The issues that runs spoke for since the queue was asked for what it now says, and since
        # it was asked again. What it says of their pause may be over.
        self.spoken: set[tuple[str, str]] = set()
        self.spoken_next: set[tuple[str, str]] = set()
        self.pulls: dict[
            str, dict
        ] = {}  # what GitHub last said of the merges an open plan waits for
        self.asked_pulls: set[str] = set()
        self.titles: dict[tuple[str, int], str] = {}  # what GitHub calls an issue no run named
        self.explaining = False  # while the session that explains a screen opens
        self.queue_due: float | None = None
        self.size = (46, 40)
        self.previewed: tuple | None = None

    # What is read

    def refresh(self, queue: bool = False) -> None:
        """Reads the overview and the opened screen again, and GitHub's queue only when asked."""
        if self.pick:
            self._runs()
        elif self.loading or self.reading_runs:
            # What changed meanwhile may be missing from the answer on its way.
            self.again = True
        else:
            self.loading = True
            self.picked.clear()
            self.start(overview.overview, partial(self._loaded, self.answer))
            if queue and self.answer is None:
                self._runs()  # the controls need not wait for the first project scan
        if queue and not self.queue_loading:
            self._read_queue()
            if not self.pick:
                self.start(controls.newest_clients, self._newest_read)
            self.start(controls.agents, self._agents_read)
        view = self.views[-1]
        # Triage reads GitHub and the code for a minute or more, so the timer never starts it.
        if queue and (view.asked or {}).get("failure"):
            view.asked = None  # g asks again
        if queue and view.kind == "run":
            view.failure = None
        if queue or view.kind not in ("triage", "issues", "issue"):
            self._load(view)

    def _read_queue(self) -> None:
        if not self.queue_loading:
            self.queue_loading = True
            self.spoken_next = self._speaking()
            self.start(read_workspace if self.pick else read_queue, self._queue_read)

    def tick(self, now: float) -> None:
        """Reads what is due at `now`, a time that only grows: every project now and then, and in
        between only the runs, while one is under way."""
        if self.tells_again:
            self.tells_at = now + HEARD_SECONDS if self.tells_at is None else self.tells_at
            if now >= self.tells_at:
                self.tells_again, self.tells_at = False, None
                self._report()
        if self.queue_due is None or now >= self.queue_due:
            if self.queue_due and not self.pick:
                self._read_queue()
            self.queue_due = now + QUEUE_SECONDS
        if self.due is None:
            self.due, self.runs_due = now + REFRESH_SECONDS, now + RUNS_SECONDS
        elif now >= self.due:
            self.due = now + REFRESH_SECONDS
            self.refresh()
            if self.pick:
                self.runs_due = now + RUNS_SECONDS
        if now >= self.runs_due and not self.reading_runs:
            self.runs_due = now + RUNS_SECONDS
            last = self.answer
            if last and self._followed(last["dispatcher"]):
                self._runs()

    def _followed(self, status: dict) -> bool:
        """Whether a run is under way, or may be: one was just started, or the last try to read
        them failed."""
        running = overview.triage_jobs(status, overview.RUNNING_PHASES)
        teams = (*status.get("planning", ()), *status.get("building", ()))
        plans = any(run["live"] for run in teams)
        return bool(running) or plans or self.starting == "listing" or "error" in status

    def _loaded(self, before, answer, error) -> None:
        self.loading = False
        if error:
            self.failure = str(error) or type(error).__name__
            self.outdated = True
        else:
            self.scanned = True
            self.outdated, self.failure = False, None
            if self.answer is not before and self.answer is not None:
                # A faster local read completed while the checkouts were being scanned.
                answer = overview.with_runs(answer, self.answer)
            self._show(answer)
        if self.again:
            self.again = False
            self.refresh()

    def _runs(self) -> None:
        """One short read at a time, independent of discovery. Coalesce commands, not polls."""
        if self.reading_runs:
            self.runs_again = True
            return
        before = self.answer
        self.reading_runs = True
        if not self.loading:  # an older project scan may still return pre-answer plan cards
            self.picked.clear()
        listing = self.starting == "listing"

        def done(answer, error):
            self.reading_runs = False
            if error:
                self.failure = str(error) or type(error).__name__
            else:
                if not self.outdated:
                    self.failure = None
                if listing and "error" not in answer["dispatcher"]:
                    self.starting = None
                if self.answer is not before and self.answer is not None:
                    answer = overview.with_runs(self.answer, answer)
                self._show(answer)
            if self.runs_again:
                self.runs_again = False
                self._runs()
            elif self.again and not self.loading:
                self.again = False
                self.refresh()

        self.start(partial(overview.runs_now, before), done)

    def _show(self, answer) -> None:
        before = self._status() or {}
        self.answer = self._spared(answer)
        self.spoken |= self._speaking()
        self.spoken_next |= self._speaking()
        running = overview.triage_jobs(before, overview.RUNNING_PHASES)
        ended = overview.triage_jobs(answer["dispatcher"], overview.ENDED)
        if not self.pick and {job["assignment_id"] for job in running} & {
            job["assignment_id"] for job in ended
        }:
            self._read_queue()  # which passes over the issue it investigated
        self._free_dead()
        self._follow_merged()
        self._report()
        if self.views[-1].kind == "run":
            self._load(self.views[-1])  # what it asks, or its conversation once it is over

    def _free_dead(self) -> None:
        """Free the slots of the triages that died, beside everything else: the proof can take a while.
        One that was refused is asked for again only after some minutes."""
        jobs = overview.triage_jobs(self._status() or {}, ("blocked",))
        dead = {job["assignment_id"] for job in jobs if job.get("held")}
        new = dead - self.asked_free or self.clock() >= self.free_again
        if self.pick or self.freeing or not dead or not new:
            return
        self.freeing, self.asked_free = True, dead
        self.free_again = self.clock() + FREE_SECONDS

        def done(left, _error):
            self.freeing = False
            if left is not None:
                said = "".join(f"; {overview.left_behind(each)}" for each in left)
                self.notice = f"A triage that died gave its slot back{said}"
                self._runs()

        self.start(overview.free_dead, done)

    def _follow_merged(self) -> None:
        """Do what is due for each build that was merged, beside everything else."""
        due = (self._status() or {}).get("follows")
        if self.pick or self.looks_after or not due or self.clock() < self.follow_again:
            return
        self.looks_after, self.follow_again = True, self.clock() + FOLLOW_SECONDS

        def done(changed, _error):
            self.looks_after = False
            if changed:
                self._runs()

        self.start(following.follow, done)

    def _spared(self, answer: dict) -> dict:
        """The answer without the approvals that a choice made here gives: what was read before
        one was given, or before its run went on, still lists it as waiting. In the same way an
        answer given while this was read stands."""
        said = answer["dispatcher"]
        for each in (*said.get("planning", ()), *said.get("interactive_jobs", ())):
            if each.get("card"):
                each["card"]["answers"].update(self.picked.get(each["assignment_id"], {}))
        if not self.chosen:
            return answer
        status = dict(answer["dispatcher"])
        for job in status.get("interactive_jobs", ()):
            if job["assignment_id"] in self.chosen and job["phase"] not in overview.RUNNING_PHASES:
                self.chosen[job["assignment_id"]].set()
        status["interactive_jobs"] = [
            {**job, "phase": "collecting", "request": None}
            if job["assignment_id"] in self.chosen and job["phase"] == "approval"
            else job
            for job in status.get("interactive_jobs", ())
        ]
        needs = [
            need
            for need in answer["needs_you"]
            if need["kind"] != overview.TRIAGE_NEEDS["approval"]
            or need["assignment_id"] not in self.chosen
        ]
        return {**answer, "dispatcher": status, "needs_you": needs}

    def _newest_read(self, versions, error) -> None:
        # One that was not read offers no update; what is installed works on.
        self.newest = versions or {}

    def _agents_read(self, agents, error) -> None:
        # Where it cannot be told, every agent is listed and its start says what is wrong.
        self.agents = {} if error else agents

    def _installed(self) -> dict[str, str]:
        """The agents that have a guest, by provider."""
        found = self.agents or {}
        return {
            provider: agent
            for provider, agent in AGENTS.items()
            if NOT_INSTALLED not in (found.get(provider) or "")
        }

    def _queue_read(self, answer, error) -> None:
        self.queue_loading = False
        if error:
            self.queue_failure = str(error) or type(error).__name__
        else:
            previous = self._workspace()
            self.queue, self.queue_failure = answer, None
            self.spoken = set(self.spoken_next)
            if previous and previous != self._workspace():
                self.last_issues = None
                if self.views[-1].kind in ("issues", "issue"):
                    # Remain in search mode: typed letters must not become command shortcuts.
                    closed = View("issues", failure="workspace changed; reopen the list")
                    self.views = [closed] if self.pick else [self.views[0], closed]
                    return
            if self.answer and not self.pick:
                self._report()  # an issue may be paused for the operator
        for view in (self.views[0], self.views[-1]):  # which need to know the workspace first
            if (view is self.views[0] and view.kind == "issues") or (
                view.kind == "issue" and view.data is None and not view.failure
            ):
                self._load(view)

    def _read_pulls(self, plan: dict) -> None:
        """Ask GitHub about the merges an open plan waits for. One that is asked about already is not
        asked about beside it, so no older answer comes last; a merge is final."""
        known = {url for url, said in self.pulls.items() if said.get("state") == "MERGED"}
        urls = [url for url in pulls_of(plan) if url not in self.asked_pulls | known]
        if not urls:
            return
        self.asked_pulls |= set(urls)

        def done(found, _error):
            self.asked_pulls -= set(urls)
            self.pulls.update(found or {url: {} for url in urls})

        self.start(partial(read_pulls, urls), done)

    def _load(self, view: View) -> None:
        """The read an opened screen needs of its own."""
        if view.loading:
            return
        own = {
            "issue": self._read_issue,
            "history": self._read_titles,
            "planned": self._read_kept,
        }
        if view.kind in own:
            own[view.kind](view)
            return
        if view.kind == "worker":
            work = partial(read_output, view.target[1])
        elif view.kind == "run" and (job := self._job(view.target[1])) and job.get("request"):
            self._read_asked(view, job["request"])
            return
        elif view.kind == "run" and (job := self._job(view.target[1])) and job.get("ran_at"):
            if view.data is not None or view.failure:
                return  # what is over does not change; g reads it again
            work = partial(read_conversation, job)
        elif view.kind == "plan" and (found := self._plan(*view.target)):
            work = partial(read_tickets, found[1]["path"], view.target[0])
            self._read_pulls(found[1])
        elif view.kind == "triage":
            view.picked = None
            work = partial(read_triage, view.target[0], partial(setattr, view, "picked"))
        elif view.kind == "issues" and view.data is None and (workspace := self._workspace()):
            if self.last_issues and self.last_issues[0] == workspace:
                view.data = self.last_issues[1]
            work = partial(issue_list.read, workspace)
        else:
            return
        view.loading = True

        def done(data, error):
            view.loading = False
            if view.kind == "issues":
                if self.views[-1] is not view:
                    return
                view.data = None  # a failed read leaves no actionable rows
                if workspace != self._workspace():
                    view.only = ""
                    view.failure = "workspace changed; reopen the list"
                    return
                if error or not any(i["repository"] == view.only for i in data):
                    view.only = ""
                if not error:
                    self.last_issues = workspace, data
            if error:
                view.failure = str(error) or type(error).__name__
            else:
                view.data, view.failure = data, None

        self.start(work, done)

    def _read_issue(self, view: View) -> None:
        """The issue of a card that was opened without the list, which has it already."""
        workspace, (repository, number) = self._workspace(), view.target[1:]
        wanted = repository.casefold(), number
        if view.data is not None or not workspace:
            return

        def find(issues) -> dict | None:
            its = ((i, (i["repository"].casefold(), i["number"])) for i in issues)
            return next((issue for issue, name in its if name == wanted), None)

        if self.last_issues and self.last_issues[0] == workspace:
            view.data = find(self.last_issues[1])
        view.loading = True

        def done(issues, error):
            view.loading, view.data = False, None  # what is not read again starts nothing
            self.asked_at = self.clock()  # its actions come up now
            if error:
                view.failure = str(error) or type(error).__name__
            elif workspace != self._workspace():
                view.failure = "workspace changed; go back"
            else:
                view.data = find(issues)
                if self.views[-1] is view:  # a card left meanwhile may bring an older list
                    self.last_issues = workspace, issues
                here = any(i["repository"].casefold() == wanted[0] for i in issues)
                view.failure = None if view.data else CLOSED if here else ELSEWHERE

        self.start(partial(issue_list.read, workspace), done)

    def _read_kept(self, view: View) -> None:
        """A plan or a build that was set aside, read once: nothing about it changes. The status
        holds every other one whole."""
        name = view.target[1]
        past = (self._status() or {}).get("past", ())
        if view.data or view.failure or not any(run["assignment_id"] == name for run in past):
            return
        view.loading = True

        def done(run, error):
            view.loading, view.data = False, run
            view.failure = str(error) if error else None

        self.start(partial(planning.kept, name), done)

    def _read_titles(self, view: View) -> None:
        """What the issues are called of which no run kept it, asked of GitHub once."""
        asked = self.titles.keys() if view.data is None else ()
        untitled = [
            e for e in self._entries() if not e.title and (e.repository, e.number) not in asked
        ]
        if view.data is not None or not untitled:
            return
        view.data, view.loading = (), True
        self.titles |= {(each.repository, each.number): "" for each in untitled}

        def done(titles, _error):
            view.loading = False
            self.titles |= titles or {}

        self.start(partial(history.titles, untitled), done)

    def _issue_view(self, repository: str, number: int, name: str = "", data=None) -> View:
        name = name or repository.rpartition("/")[2]
        return View("issue", (f"{name} #{number}", repository, number), data=data)

    def _read_asked(self, view: View, request: str) -> None:
        """What this run asks before it starts, read once."""
        if view.asked and view.asked["request"] == request:
            return
        view.loading = True

        def done(asked, error):
            view.loading = False
            said = {"failure": str(error) or type(error).__name__} if error else asked
            view.asked, self.asked_at = {**said, "request": request}, self.clock()

        self.start(partial(triage_approval.read, request), done)

    def _report(self) -> None:
        """OSC 7501: what lists this terminal among Herdr's agents, and where in its Inbox.

        Herdr alerts when the word changes. One more event of the level it already heard is told by
        going back to work for a moment."""
        if self.tells_again:
            return  # that moment is not over
        status, needs = (self.answer or {})["dispatcher"], self._needs()
        of_runs = {n["event"]: n["level"] for n in needs if n.get("assignment_id")}
        others = {n["event"]: n["level"] for n in needs if not n.get("assignment_id")}
        before = self.told
        # A status that cannot be read says nothing about its jobs: what stood still stands.
        if "error" not in status:
            self.lapsed |= (set(self.standing) - set(of_runs)) & set(self.told)
            self.standing = of_runs
            kept = {*self.standing, *self.lapsed, *others}
            if self.scanned and self.queue:  # all that can ask was read
                self.told = {event: level for event, level in self.told.items() if event in kept}
        # An event of a run alerts once: one that comes back is shown, never raised again.
        loud = {e: n for e, n in self.standing.items() if e not in self.lapsed} | others
        rank = attention.RANK
        new = {e for e, n in loud.items() if rank[n] > rank[self.told.get(e, attention.NOTHING)]}
        fresh = {loud[event] for event in new}
        words = attention.REPORTS
        level = attention.MEDIUM if self._works(status) else attention.NOTHING
        if attention.URGENT in loud.values():
            level = attention.URGENT
        elif attention.HIGH in fresh or (
            self.reported == words[attention.HIGH] and attention.HIGH in loud.values()
        ):
            level = attention.HIGH
        word = words[level]
        if level == attention.NOTHING and not self.scanned:
            return  # project needs are not yet known
        if word == self.reported and level in fresh:
            self.tells_again, word = True, words[attention.MEDIUM]
        elif level in LEVELS:
            self.told = self.told | {event: level for event in new if loud[event] == level}
        if self.heard and self.told != before:
            attention.keep_told(self.heard, self.told)
        if word != self.reported:
            self.reported = word
            self.terminal(triage_terminal.status_report(word))

    def _works(self, status: dict) -> bool:
        """Whether an agent of the dispatcher is at work, or holds a place to be."""
        return bool(status.get("slots_held")) or any(map(attention.goes_on, attention.runs(status)))

    # What the answers hold

    def _status(self) -> dict | None:
        return (self.answer or {}).get("dispatcher")

    def _holds(self) -> list[dict]:
        return (self._status() or {}).get("unresolved_operations", [])

    def _job(self, assignment_id: str) -> dict | None:
        status = self._status() or {}
        teams = (*status.get("planning", ()), *status.get("building", ()))
        past = (view.data for view in self.views if view.kind == "planned" and view.data)
        jobs = (*status.get("interactive_jobs", ()), *teams, *past)
        return next((job for job in jobs if job["assignment_id"] == assignment_id), None)

    def _projects(self) -> list[dict]:
        return (self.answer or {}).get("projects", [])

    def _needs(self) -> list[dict]:
        """What asks for the operator, with its level, the most urgent first."""
        found, paused = (self.answer or {}).get("needs_you", []), self._paused()
        return attention.rated(found, self._status() or {}, paused, self.folded)

    def _paused(self) -> list[dict]:
        """The issues that wait for the operator's decision, as far as the queue can still say."""
        found = ((self.queue or {}).get("queue") or {}).get("paused", [])
        return [i for i in found if (i["repository"], f"#{i['number']}") not in self.spoken]

    def _speaking(self) -> set[tuple[str, str]]:
        found = (self.answer or {}).get("needs_you", [])
        return attention.speaking(found, self._status() or {})

    def _level(self, assignment: str) -> str:
        """How loudly this run asks for the operator."""
        asks = (n["level"] for n in self._needs() if n.get("assignment_id") == assignment)
        return next(asks, attention.NOTHING)

    def _look(self, state: str) -> tuple[str, str]:
        """How an agent of a run's team is marked: one at work moves, and all are as wide."""
        mark, style = AGENT_LOOKS[state]
        return self._mark("" if state == "working" else mark)[:-1], style

    def _mark(self, still: str = "") -> str:
        """The mark of what an agent works on, which moves; or `still`, as wide."""
        return f"{still:<3}" if still else f"{lead_grid(self.clock())} "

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

    def _workspace(self) -> str | None:
        """Where triage picks its issue: the workspace whose queue is shown."""
        return ((self.queue or {}).get("queue") or {}).get("workspace")

    def running(self) -> list[str]:
        return [outcome["label"] for outcome in self.outcomes if outcome["running"]]

    # What Enter does

    def _open(self, view: View) -> None:
        self.views.append(view)
        if view.kind in ("ask", "run", "issue"):
            self.asked_at = self.clock()
        self._load(view)

    def _choose(self, label: str, provider: str, workspace: str, issue: str, **how) -> None:
        """Start an investigation whose choice is also the operator's approval of it."""
        found: list[str] = []
        here = self.views[-1]
        work = partial(start_agent, provider, workspace, issue, opened=found.append, **how)

        def opened():
            if found:
                start = {"assignment": found[0], "issue": issue, "provider": provider}
                self._answer(label, start, here)

        self._start(label, work, opened)

    def _begin(self, label: str, provider: str, workspace: str, issue: str | None, **how) -> None:
        """Start an agent; past a limit, or without an issue, it asks before it goes on."""
        if issue and not limits_on(self._status() or {}, provider):
            self._choose(label, provider, workspace, issue, **how)
            return
        self.waits.add(label)
        found: list[str] = []
        here = self.views[-1]
        if issue:
            how |= {"opened": found.append, "asks": True}

        def opened():
            if found and issue:
                self._asks(here, found[0], label, issue, provider)

        self._start(label, partial(start_agent, provider, workspace, issue, **how), opened)

    def _asks(self, here: View, assignment: str, label: str, issue: str, provider: str) -> None:
        """Show the run that was just started, for the operator to approve it once it asks, unless
        they left the screen `here` that they started it from."""
        self.asking[assignment] = label
        if self.views[-1] is not here:
            return
        repository, _, number = issue.rpartition("#")
        job = {"repository": repository, "number": number, "route": provider}
        self._open(View("run", (job_name(job), assignment)))

    def _decide(self, view: View, job: dict, yes: bool) -> None:
        """Answer what this run asks, as it was read here."""
        asked = view.asked
        if not asked or "given" in asked or self.clock() - self.asked_at < TWICE_SECONDS:
            return  # an Enter that came before anyone could read it
        asked["given"] = yes

        def ended(error):
            if error:
                view.asked = None  # what it asks now is read again
                return
            asked["taken"] = True
            started = self.asking.pop(job["assignment_id"], "")
            self.waits.discard(started)
            # That it waited is settled, and no failure that keeps a popup open.
            self.outcomes = [old for old in self.outcomes if old["label"] != started]
            self._finished()

        label = f"{'Approve' if yes else 'Refuse'} {issue_name(job)}"
        self._act(
            label, partial(triage_approval.answer, asked["request"], asked["start"], yes), ended
        )

    def _reply(self, job: dict, workspace: str) -> None:
        """Take the operator's answer to what a proposal asks, and go on with it."""
        provider = job["route"]
        agent = AGENTS[provider]
        try:
            said = ask(job["assignment_id"], agent, COMPANIES[provider])
            if said:
                interactive_result.note_answer(job["assignment_id"], said)
        except Exception as error:
            self.notice = str(error)
            return
        if not said:
            self.notice = "Nothing was answered."
        elif self.starting or self._busy(provider) or provider not in self._installed():
            self.notice = f"Your answer is kept. {agent} can't start now: choose Investigate again."
        else:
            label = f"Investigate again with {agent}, {issue_name(job)}"
            issue = f"{job['repository']}#{job['number']}"
            self._begin(label, provider, workspace, issue, any_open=True)

    def _busy(self, provider: str) -> bool:
        """Whether its one conversation is open: its sign-in serves one at a time."""
        running = overview.triage_jobs(self._status() or {}, overview.RUNNING_PHASES)
        return any(job["route"] == provider for job in running)

    def _answer(self, label: str, start: dict, here: View) -> None:
        over = self.chosen[start["assignment"]] = threading.Event()

        self.waits.add(label)

        def done(left, error):
            if left is None and not error and self.pick:
                left = NEVER_ASKED  # the main screen lists the run itself
            if error or left:
                # Its approval is what is left, so it is shown again.
                del self.chosen[start["assignment"]]
                if left != NEVER_ASKED:
                    self._asks(here, start["assignment"], label, start["issue"], start["provider"])
                said = f"{label}: {left or str(error) or type(error).__name__}"
                self.outcomes = [old for old in self.outcomes if old["label"] != label]
                self.outcomes.append(
                    {"label": label, "text": said, "failed": True, "running": False}
                )
            else:
                self.waits.discard(label)
                self._finished()
            self._runs()

        self.start(partial(answer_choice, start, over), done)

    def _finished(self) -> None:
        """A popup closes once all that was started from it went well and needs it no more."""
        failed = any(said["failed"] and said["label"] != GITHUB for said in self.outcomes)
        self.over = self.pick and not (self.waits or failed or self.starting == "command")

    def close(self) -> None:
        """The operator left: no choice approves anything more, and its run waits for a review.

        A command that is still finishing can keep the process alive after this.
        """
        for over in self.chosen.values():
            over.set()

    def _start(self, label: str, work, then=lambda: None) -> None:
        """One press starts one assignment, however often it is pressed until its job is listed.

        A start that failed is looked for too: one that ran out of time may have opened its job.
        """
        if self.starting:
            return
        self.starting = "command"

        def ended(error):
            self.starting = "listing"
            then()

        self._act(label, work, ended)

    def _act(self, label: str, work, ended=lambda error: None) -> None:
        """Every press runs its own command: a slow one never holds back a pause."""
        outcome = {"label": label, "text": f"{label}: running…", "failed": False, "running": True}
        # A popup is all the operator sees, so it goes on saying what still waits for them.
        waits = self.waits - {label} if self.pick else set()
        kept = [
            old
            for old in self.outcomes
            if old["running"] or old["label"] in waits or (label == GITHUB != old["label"])
        ]
        self.outcomes = [*kept, outcome]

        def done(result, error):
            said = result if not error else str(error) or type(error).__name__
            outcome.update(text=f"{label}: {said}", failed=bool(error), running=False)
            ended(error)
            self._runs()

        self.start(work, done, keep=True)

    def _page(self, read, language: str) -> None:
        """Opens what `read` returns in the reader."""
        try:
            page(read(), language)
        except Exception as error:
            self.notice = str(error)

    # Rows

    def _rows(self, view: View, room: int) -> list[Row]:
        if view.kind == "plan":
            return self._plan_rows(view, room)
        if view.kind == "worker":
            return self._output_rows(view, room)
        if view.kind == "run":
            return self._run_card(view, room)
        if view.kind == "team":
            return self._team_card(view, room)
        if view.kind == "planned":
            return self._planned_card(view, room)
        if view.kind == "ask":
            return self._ask_card(view, room)
        if view.kind == "triage":
            # Above the report, which then opens at its top and scrolls as before.
            other = self._other_issue(room, "Choose another issue")
            return [*other, Row(Line()), *self._triage_rows(view, room)]
        if view.kind == "history":
            return self._history_rows(view, room)
        if view.kind == "issues":
            return self._issue_rows(view, room)
        if view.kind == "issue":
            return self._issue_card(view, room)
        inner, needs = room - 4, self._needs()
        loudest = needs[0]["level"] if needs else attention.NOTHING
        top = card(
            room,
            self._title(inner),
            self._dispatcher_rows(inner),
            self._urgent_rows(inner, [n for n in needs if n["level"] == attention.URGENT]),
            self._ready_for_you(inner, [n for n in needs if n["level"] == attention.HIGH]),
            [Row(Line("✓ Nothing needs you", style="ok"))] if self.scanned and not needs else [],
            self._working_rows(inner),
            self._recent_rows(inner),
            self._to_plan_rows(inner),
            section(inner, "→ Next issue", "next", self._queue_rows(inner)),
            section(inner, "Actions", "work", self._action_rows(inner), "Enter to run"),
            edge=LEVELS.get(loudest, "dim"),
        )
        if not self.scanned:
            return top
        return top + self._project_rows(room) + self._error_rows(room)

    def _title(self, room: int) -> Line:
        status = self._status() or {}
        halted = status.get("operator_intent") in HALTED
        word = status.get("operator_intent") if halted else status.get("mode", "")
        if held := status.get("slots_held"):
            word = f"{word} · {held} held"
        if "error" in status:
            word = "unavailable"
        return fit(room, "Dispatcher", str(word or ""), "head")._replace(tail="dim")

    def _dispatcher_rows(self, room: int) -> list[Row]:
        status = self._status() or {}
        if "error" in status:
            return wrapped(room, status["error"], "need") + wrapped(room, status["way_out"], "dim")
        providers = status.get("providers", {}).items()
        now, rows = self.clock(), []
        for route, provider in providers:
            rows += quota_rows(room, route, provider, now)
        # Every hold carries the same reason when the terminal records cannot be read.
        unread = {hold["address_error"] for hold in self._holds() if "address_error" in hold}
        rows += [row for reason in sorted(unread) for row in wrapped(room, reason, "need")]
        # A running job's slot is its row above: releasing it is no substitute for a shutdown.
        jobs = overview.triage_jobs(status, overview.RUNNING_PHASES)
        running = {job["assignment_id"] for job in jobs}
        for hold in self._holds():
            if hold.get("assignment_id") in running:
                continue
            rows.append(
                Row(fit(room, f"! {issue_name(hold)}", step_word(hold.get("step")), "need"))
            )
        return rows

    def _foreground(self, *args) -> None:
        try:
            self.notice = foreground(*args) or ""
        except Exception as error:
            self.notice = str(error)
        self._runs()

    def _actions(self, room, job):
        assignment = job["assignment_id"]
        if job["phase"] == "investigating" and not job.get("cancelled"):
            if job.get("address"):
                target = ("attach", job["address"], job["child"])
                yield Row(
                    action_line(room, "Open its conversation", BACK),
                    (*target, assignment),
                    partial(self._foreground, *target),
                    enters=True,
                )
            yield Row(
                action_line(room, "Stop", issue_name(job), "bad"),
                ("stop", assignment),
                partial(self._act, "stop", partial(stop_job, assignment)),
            )

    def _urgent_rows(self, room: int, needs: list[dict]) -> list[Row]:
        """What cannot go on without the operator, each with what it asks in a sentence."""
        if not needs:
            return []
        rows = [Row(phrase(room, (NEEDS_YOU, "alert"), right=str(len(needs)), tail="bad"))]
        for at, item in enumerate(needs):
            waited = lasted(item["since"], self.clock())
            right = " · ".join(filter(None, (item["run"] or item["word"], waited)))
            line = fit(room, self._need_name(item), right, "head")._replace(tail="bad")
            rows += [Row(Line())] if at else []
            rows += [self._need_row(line, item), *wrapped(room, item["says"], "", "  ")[:4]]
        return rows

    def _ready_for_you(self, room: int, needs: list[dict]) -> list[Row]:
        """What is ready for the operator while nothing is stopped."""
        rows = []
        for item in needs:
            name = (self._need_name(item), "head")
            waited = lasted(item["since"], self.clock())
            line = phrase(room, ("◆  ", "need"), name, right=waited, tail="dim")
            says = " · ".join(filter(None, (item["run"], item["word"])))
            rows += [self._need_row(line, item), Row(fit(room, f"   {says}", "", "dim"))]
        return section(room, "Ready for you", "need", rows, str(len(needs)))

    def _working_rows(self, room: int) -> list[Row]:
        """What goes on without the operator. It moves while an agent works on it, and stands still
        while only a machine is waited for."""
        now, rows, runs = self.clock(), [], self._working()
        for run in runs:
            since = run.get("began_at") or run.get("opened_at")
            still = STILL if self._released(run) else ""
            taken = spelled(now - (run["ended_at"] if still else since)) if since else ""
            mark = (self._mark(still), "dim" if still else "next")
            name = (issue_name(run), "" if still else "head")
            line = phrase(room, mark, name, right=taken, tail="dim")
            rows.append(self._run_row(run, line))
            says = f"   {attention.step(run)} · {self._doing(run)}"
            agent = AGENTS.get(run["route"], run["route"])
            rows.append(
                Row(phrase(room, (says, "dim"), *self._share(run), right=agent, tail="dim"))
            )
            rows += past_limits(room, run)
        return section(room, "Working", "next", rows, str(len(runs)))

    def _working(self) -> list[dict]:
        asks = {n.get("assignment_id") for n in self._needs()}
        return [
            run
            for run in attention.runs(self._status() or {})
            if run["assignment_id"] not in asks
            if attention.goes_on(run) or self._released(run)
        ]

    def _released(self, run: dict) -> bool:
        """Whether it was merged and is on its way to the people who use it."""
        after = run.get("after") or {}
        if after.get("live") != "no" or after.get("closed"):
            return False
        # After some days GitHub is not asked any more, so nobody would ever say that it is live.
        merged = after.get("merged") or run["ended_at"]
        return self.clock() - merged < following.LOOKS_SECONDS

    def _doing(self, run: dict) -> str:
        """What a run that goes on does now, in a few words."""
        if self._released(run):
            return "going live"
        if run.get("cancelled"):
            return "stopping"
        found = [each["state"] for each in (run.get("told") or {}).get("steps", ())]
        if "working" in found:
            return f"step {found.index('working') + 1} of {len(found)}"
        return {**JOB_LOOKS, **PLAN_LOOKS}[run["phase"]][1]

    def _share(self, run: dict) -> list[tuple[str, str]]:
        """A short bar of the steps of a build that are done."""
        found = [each["state"] for each in (run.get("told") or {}).get("steps", ())]
        if len(found) < 2 or not attention.goes_on(run) or run["told"].get("doing"):
            return []
        full = 8 * found.count("done") // len(found)
        return [("  ", ""), ("▰" * full, "next"), ("▱" * (8 - full), "dim")]

    def _run_row(self, run: dict, line: Line) -> Row:
        """A run opens to its own screen, whatever it does now."""
        name = run["assignment_id"]
        kind = "run" if attention.step(run) == "Triage" else "planned"
        view = View(kind, (job_name(run), name))
        return Row(line, (kind, name), partial(self._open, view), enters=True)

    def _waiting(self) -> set[str]:
        """The runs whose result still waits for the operator's word."""
        return {n["assignment_id"] for n in self._needs() if n["kind"] == overview.HELD}

    # The history

    def _entries(self) -> list[history.Entry]:
        """Every issue an agent worked on, each with a name if anything knows one."""
        levels = {n["assignment_id"]: n["level"] for n in self._needs() if n.get("assignment_id")}
        found = history.entries(self._status() or {}, levels, self.debug)
        _, issues = self.last_issues or ("", [])
        for each in found:
            if not each.title:
                its = each.repository, each.number
                same = (i["title"] for i in issues if (i["repository"], i["number"]) == its)
                each.title = next(same, "") or self.titles.get(its, "")
        return found

    def _recent_rows(self, room: int) -> list[Row]:
        """The last issues whose runs are over, so that none is lost from sight as it ends."""
        entries = self._entries()
        quiet = self._quiet(entries)
        if not quiet:
            return []
        fresh, usual = self._fresh(quiet)[:FEW], history.usual(entries)
        rows = [row for each in fresh for row in self._entry_rows(room, each, usual, dated=True)]
        if more := len(quiet) - len(fresh):
            line = Line(f"▸ {more} {'more' if fresh else 'in History'}", style="dim")
            act = partial(self._open, View("history"))
            rows.append(Row(line, ("history",), act, enters=True))
        label = phrase(room, ("Recent", "dim head"), right="[h] History", tail="work")
        return [Row(label), *rows]

    def _quiet(self, entries: list[history.Entry]) -> list[history.Entry]:
        """Those that stand nowhere above on the main screen."""
        above = {run["assignment_id"] for run in self._working()}
        asks = {(need["project"].casefold(), need["ticket"]) for need in self._needs()}
        return [
            each
            for each in entries
            if not above & each.states.keys()
            and (each.repository.casefold(), f"#{each.number}") not in asks
            and not any(state in history.LOUD for _, state in each.steps)
        ]

    def _fresh(self, quiet: list[history.Entry]) -> list[history.Entry]:
        """Those that the operator did not clear from the main screen since their last run."""
        return [each for each in quiet if not self._tidied(each) & self.folded]

    def _tidied(self, entry: history.Entry) -> set[str]:
        """What says that the last run on an issue was cleared from the main screen. A plan or a
        build goes on under the name it had, so its start is part of it."""
        run = entry.runs[0]
        name = run["assignment_id"]
        if attention.step(run) == "Triage":  # one that was set aside, or cleared by an older build
            return {attention.TIDIED + name, attention.CLEARED + name}
        return {f"{attention.TIDIED}{name} {run['began_at']}"}

    def _entry_rows(
        self, room: int, entry: history.Entry, usual: str, dated: bool = False
    ) -> list[Row]:
        """One issue: what it is called, then each step it went through and when the last began."""
        its = entry.repository, entry.number
        short = entry.repository.rpartition("/")[2]
        steps: list[tuple[str, str]] = [("       ", "")]
        for step, state in entry.steps:
            mark, style = STEP_LOOKS[state]
            steps.append((f"{mark} {step}  " if mark else f"{self._mark()}{step}  ", style))
        when = "now" if entry.moves else self._when(entry.at, dated)
        title, taken = triage_consent.inert(entry.title), sum(cells(said) for said, _ in steps)
        if entry.repository != usual and title:
            if taken + cells(short) + 1 + cells(when) <= room:
                steps.append((short, "dim"))
            else:
                title = f"{short} · {title}"
        name = (f"#{entry.number}".ljust(6) + " ", "head"), (title or short, "" if title else "dim")
        act = partial(self._open, self._issue_view(*its))
        tail = "next" if entry.moves else "dim"
        return [
            Row(phrase(room, *name), ("past", *its), act, enters=True),
            Row(phrase(room, *steps, right=when, tail=tail)),
        ]

    def _when(self, at: float | None, dated: bool) -> str:
        """The time of a day, or `dated` the day where that is not today."""
        if at is None:
            return ""
        moment = datetime.fromtimestamp(at)
        if dated and moment.date() != datetime.fromtimestamp(self.clock()).date():
            return f"{moment.day} {moment:%b}"
        return f"{moment:%H:%M}"

    def _day(self, entry: history.Entry) -> str:
        """The heading an entry stands under."""
        if entry.moves or entry.order == history.NOW:
            return "Today"
        if entry.order == history.EVER:
            return "Earlier"
        now, day = (datetime.fromtimestamp(at).date() for at in (self.clock(), entry.order))
        if (ago := (now - day).days) < 2:
            return "Yesterday" if ago == 1 else "Today"
        return f"{day:%A} {day.day} {day:%B}{f' {day.year}' if day.year != now.year else ''}"

    def _history_rows(self, view: View, room: int) -> list[Row]:
        entries, rows, day = self._entries(), [], ""
        usual = history.usual(entries)
        for each in entries:
            if not each.says(view.typed):
                continue
            if (its := self._day(each)) != day:
                rows += [Row(Line())] if rows else []
                rows.append(Row(Line(its, style="dim")))
                day = its
            rows += self._entry_rows(room, each, usual)
        status = self._status()
        if not status or "error" in status:
            said = status["error"] if status else self.failure
            return wrapped(room, said or "reading what ran…", "need" if said else "dim")
        said = "No issue matches." if entries else "No agent worked on an issue yet."
        return rows or wrapped(room, said, "dim")

    def _history_head(self, view: View, room: int) -> list[Line]:
        count = counted(len(self._entries()), "issue")
        lines = [fit(room, "‹ History", count, "head")._replace(tail="dim")]
        if view.finding or view.typed:
            caret = ("▏", "work") if view.finding else ("", "")
            lines.append(phrase(room, ("> ", "work head"), (view.typed, "head"), caret))
        return [*lines, Line()]

    def _search(self, view: View, key: str) -> bool:
        """A key while the history is searched; False for one that means what it always does."""
        if key == "escape" and (view.finding or view.typed):
            view.typed, view.finding = "", False
        elif key == "/" and not view.finding:
            view.typed, view.finding = "", True
        elif view.finding and key == "enter":
            view.finding = False
            self._move(1) if view.selected is None else None
            return False
        elif view.finding and key == "backspace":
            view.typed = view.typed[:-1]
        elif view.finding and len(key) == 1 and key.isprintable():
            view.typed += key
        else:
            return False
        view.selected, view.lost, view.top, view.pinned = None, False, 0, True
        return True

    def _entry(self, view: View) -> history.Entry | None:
        """The history of the issue on this card."""
        its = view.target[1].casefold(), view.target[2]
        return next(
            (e for e in self._entries() if (e.repository.casefold(), e.number) == its), None
        )

    def _ran_rows(self, view: View, room: int) -> list[Row]:
        """What ran on an issue: the last of each step and what is not over, and the earlier ones
        once they are opened."""
        if not (entry := self._entry(view)):
            return []
        last = {attention.step(run): run for run in reversed(entry.runs)}
        shown = [
            run
            for run in entry.runs
            if last[attention.step(run)] is run
            or entry.states[run["assignment_id"]] in history.LOUD
        ]
        earlier = [run for run in entry.runs if run not in shown]
        menu = f"ran {entry.repository}#{entry.number}"
        opened = menu in self.menus
        rows = [self._ran_row(room, run) for run in shown]
        if earlier:
            line = Line(f"{'▾' if opened else '▸'} {len(earlier)} earlier", style="dim")
            rows.append(Row(line, ("menu", menu), partial(self._toggle, menu), enters=not opened))
            rows += [self._ran_row(room, run) for run in earlier] if opened else []
        head = section(room, "What ran on it", "dim", rows, counted(len(entry.runs), "run"))
        return [Row(Line()), *head, Row(Line())]

    def _ran_row(self, room: int, run: dict) -> Row:
        step = attention.step(run)
        if step == "Triage":
            mark, word, style = JOB_LOOKS.get(run["phase"], ("·", run["phase"], "dim"))
            if run.get("result"):
                word = UPDATED.get((run.get("update") or {}).get("state"), "proposal")
        else:
            mark, word, style = plan_look(run)
            if run.get("replaced"):
                mark, word, style = "○", "planned again", "dim"
        if attention.goes_on(run) and mark == "●":
            mark, style = self._mark().rstrip(), "next"
        style = "dim" if style == "ok" else style
        agent = AGENTS.get(run["route"], run["route"])
        parts = (f"{mark} ", style), (f"{step:<8}", "head"), (f"{word} · {agent}", "dim")
        when = self._when(history.started(run), dated=True)
        return self._run_row(run, phrase(room, *parts, right=when, tail="dim"))

    def _clear_rows(self, room: int) -> list[Row]:
        done = self._fresh(self._quiet(self._entries()))
        if not done:
            return []
        names = set().union(*(self._tidied(each) for each in done))
        line = action_line(room, "Clear", f"{len(done)} finished")
        return [Row(line, ("clear",), partial(self._clear, names))]

    def _planned_card(self, view: View, room: int) -> list[Row]:
        """One plan: what it is for, how far it is, and what the operator can do with it."""
        inner, plan = room - 4, self._job(view.target[1])
        if plan is None:
            said = "reading it…" if view.loading else view.failure
            return wrapped(room, said or "This plan is no longer listed.", "dim")
        name = plan["assignment_id"]
        level = self._level(name)
        title = self._card_title(inner, level, plan_look(plan), job_name(plan), plan["live"])
        said, told = plan.get("card"), plan.get("told")
        rows = self._about_rows(inner, plan)
        if plan["phase"] == "asking" and not plan.get("open_asks"):  # one that has no short form
            for each in overview.open_questions(plan):
                rows += [
                    Row(Line()),
                    *wrapped(inner, triage_consent.inert(each["question"]), "head"),
                ]
                rows += wrapped(inner, "Answer it under Read decisions.", "need")
        actions, built, past = [], name.startswith("building-"), plan.get("past")
        if past and plan["plan"] and not built:
            read = partial(planning.brief, name)
            actions.append(self._read_row(inner, "plan", plan["plan"], read, "markdown"))
        elif plan["phase"] == "ready" and not built:
            actions += self._ready_rows(inner, plan)
        if plan["board"]:
            row = self._team_row(inner, plan, "")
            line = action_line(inner, "Read decisions", team_counts(plan["board"]))
            actions.append(row._replace(line=line))
        team = [
            row for row in self._team_rows(inner, plan, opens=True) if row.key != ("team", name)
        ]
        chosen = any(row.open for row in (rows if told else team))
        if plan["live"]:
            led = any(row.key and row.key[0] == "agent" and row.key[2] == "lead" for row in rows)
            if plan["address"] and not (led if built else chosen):
                target = ("attach", plan["address"], plan["child"])
                line = action_line(inner, "Open its terminal", BACK)
                act = partial(self._foreground, *target)
                actions.append(Row(line, target, act, enters=True))
            line = action_line(inner, "Stop", issue_name(plan), "bad")
            act = partial(self._act, "stop", partial(planning.stop, name))
            actions.append(Row(line, ("stop", name), act))
        elif not past:
            actions += self._over_actions(inner, plan)
        team = [] if said or told else team
        return card(
            room,
            title,
            *([self._ask_rows(inner, plan, "agent")] if plan.get("open_asks") else []),
            rows,
            *(self._ask_rows(inner, plan, by) for by in ("plan", "reviewer") if said and not past),
            section(inner, "Team", "work", team, f"Enter to open, {BACK}" if chosen else ""),
            section(
                inner,
                "Actions",
                "work",
                [*actions, *self._explain_rows(inner, plan), *self._github_rows(inner, plan)],
                "Enter to run",
            ),
            edge=LEVELS.get(level, "dim"),
        )

    def _over_actions(self, inner: int, plan: dict) -> list[Row]:
        """What the operator can do with a plan or a build that is over and not set aside."""
        actions, name = [], plan["assignment_id"]
        built = name.startswith("building-")
        if plan["phase"] in ("failed", "stopped"):
            line = action_line(inner, "Go on", issue_name(plan))
            work = work_on(name) if built else partial(go_on, name)
            start = None if self.starting else partial(self._start, "Go on", work)
            actions.append(Row(line, ("again", name), start))
        if built and plan["phase"] == "ready" and not plan.get("became"):
            why = "solves the conflict" if plan.get("clash") else "with what is new since"
            line = action_line(inner, "Get it ready", why)
            work = partial(get_ready, name)
            start = None if self.starting else partial(self._start, "Get it ready", work)
            actions.append(Row(line, ("ready", name), start))
        actions += self._live_rows(inner, plan)
        line = action_line(inner, "Set aside", issue_name(plan))
        act = partial(self._act, "set aside", partial(planning.set_aside, name))
        actions.append(Row(line, ("aside", name), act))
        return actions

    def _live_rows(self, room: int, plan: dict) -> list[Row]:
        """What the operator can do about a merged build whose issue is still open. What a check saw
        decides which of it stands first."""
        after, name = plan.get("after") or {}, plan["assignment_id"]
        if not (after.get("moved") or after.get("found")) or after.get("closed"):
            return []
        how, rows = checking.result(after), []
        if how == checking.WORKS:
            line = action_line(room, "Close the issue", "with the proof")
            act = partial(self._act, "close the issue", partial(following.close, name))
            rows.append(Row(line, ("close", name), act))
        if how == checking.FAILS:
            line = action_line(room, "Back to triage", "with what it saw")
            act = partial(self._act, "take it back", partial(following.take_back, name))
            rows.append(Row(line, ("retriage", name), act))
        if how:
            read = partial(checking.read, name)
            rows.append(self._read_row(room, "check", "how it saw that", read, "markdown"))
        if after.get("page") and after.get("live") not in ("no", "failed"):
            label = "Check it again" if how else "Check it live"
            start = (
                None if self.starting else partial(self._start, label, partial(check_live, name))
            )
            rows.append(Row(action_line(room, label, "an agent does it"), ("check", name), start))
        line = action_line(room, "It works", "closes the issue")
        return [*rows, Row(line, ("saw", name), partial(self._saw, plan), enters=True)]

    def _ready_rows(self, room: int, plan: dict) -> list[Row]:
        """What a plan that waits can become. What the operator most likely wants stands first."""
        said, name = plan.get("card"), plan["assignment_id"]
        differ = plan_card.changes(said) if said else 0
        gaps = plan_card.gaps(said, plan["board"]["concerns"]) if said and plan["board"] else 0
        build, back = self._build_rows(room, plan, differ), []
        if plan.get("replaced"):
            build = wrapped(room, "It is being planned again.", "dim")
        elif not self._job(plan.get("build") or ""):
            why = f"{counted(gaps, 'concern')} to settle" if gaps else "say what to change"
            line = action_line(room, "Send back", "with your answers" if differ else why)
            back = [Row(line, ("back", name), partial(self._send_back, plan), enters=True)]
        read = self._read_row(room, "plan", plan["plan"], partial(planning.brief, name), "markdown")
        return [*back, *build, read] if differ or gaps else [*build, *back, read]

    def _about_rows(self, inner: int, plan: dict) -> list[Row]:
        """What the plan or the build is for and how far it is, in as few words as it has."""
        said, told = plan.get("card"), plan.get("told")
        if told:
            rows = self._told_rows(inner, plan, told)
        elif said:
            rows = self._in_seconds(inner, said, "change", CHANGES)
        else:
            rows = wrapped(inner, triage_consent.inert(plan["title"]), "head")
            rows += quoted(inner, plan["goal"]) if plan["goal"] else []
            rows += wrapped(inner, plan["note"], "dim") if plan["note"] else []
        if said and plan["board"]:
            quiet = plan_concerns.unasked(plan["board"]["concerns"], said)
            if summary := plan_concerns.summary(quiet):
                rows += wrapped(inner, summary, "need" if "open" in summary else "dim")
        for each in plan.get("records", ()) if not told else ():
            rows += wrapped(inner, f"Your approval also writes down: {each}")
        if plan["tickets"] and not told:
            rows += wrapped(inner, counted(plan["tickets"], "ticket"), "dim")
        rows += wrapped(inner, prompts.SAID, "need") if plan.get("unvalidated") else []
        rows += wrapped(inner, plan["proposal"], "dim") if plan.get("proposal") else []
        if plan.get("github"):
            said = f"GitHub does not show all of this: {plan['github']}"
            rows += wrapped(inner, triage_consent.inert(said), "need")
        if told and told["pull"]:
            rows += [Row(Line()), *wrapped(inner, told["pull"], "work")]
        return rows

    def _told_rows(self, room: int, plan: dict, told: dict) -> list[Row]:
        """A build: what it changes, then how far each step is, or what was checked once it is done."""
        inert, steps = triage_consent.inert, told["steps"]
        names = [name for name in ("today", "after") if told[name]]
        if plan["phase"] == "ready":
            rows = self._in_seconds(room, told, "change", tuple(names))
            rows += (
                [*wrapped(room, inert(told["cut"]), "need"), Row(Line())] if told.get("cut") else []
            )
            for well, says in told["checks"]:
                for at, row in enumerate(wrapped(room - 2, inert(says))):
                    mark = ("✓ " if well else "! ") if not at else "  "
                    parts = (
                        (mark, "ok" if well else "need"),
                        (row.line.left, "" if well else "head"),
                    )
                    rows.append(Row(phrase(room, *parts)))
            return rows
        rows = [*wrapped(room, inert(told["change"]), "head"), Row(Line())]
        if steps:
            done = sum(1 for each in steps if each["state"] == "done")
            busy = sum(1 for each in steps if each["state"] == "working")
            count = f"{done} of {len(steps)} done"
            cells_ = max(len(steps), min(24, room - len(count) - 2))
            full, some = (cells_ * n // len(steps) for n in (done, busy))
            bar = ("▰" * full, "ok"), ("▰" * some, "work"), ("▱" * (cells_ - full - some), "dim")
            rows += [Row(phrase(room, *bar, right=count)), Row(Line())]
        team = self._leading_rows(room, plan)
        rows += team
        under = "  └ " if team else ""  # the drive starts the agents of the steps
        for each in steps:
            mark, style = self._look(each["state"])
            weight = "head" if each["state"] == "working" else "dim" if mark.strip() == "◇" else ""
            parts = (under, "dim"), (f"{mark} ", style), (inert(each["name"]), weight)
            line = phrase(room, *parts, right=inert(each["says"]), tail="dim")
            nobody = each["says"] in ("later", "yours to do", "left open")
            begun = each["state"] in ("working", "waiting") and not nobody
            rows.append(self._agent_row(plan, each["id"], line, begun))
        if any(row.open for row in rows):
            rows += wrapped(room, f"Enter opens the agent's session. {BACK}.", "dim")
        rows += [Row(Line())] if steps else []
        if plan["live"]:
            if told.get("doing"):
                rows += wrapped(room, inert(told["doing"][:1].upper() + told["doing"][1:]), "work")
            parts = ("Needs you  ", "dim"), ("nothing", "ok")
            rows += [] if plan["phase"] == "asking" else [Row(phrase(room, *parts))]
        elif plan["note"]:
            rows += wrapped(room, inert(plan["note"]), "need")
        return rows

    def _leading_rows(self, room: int, plan: dict) -> list[Row]:
        """Who leads a build that goes on, and the drive under it, each with a session to open."""
        agents = plan["board"]["agents"] if plan["board"] else ()
        if plan["told"].get("doing"):
            return self._fitting_rows(room, plan, agents)
        states = [each["state"] for each in agents if each["name"] == "lead"]
        if not plan["live"] or not states or states[0] not in ("working", "waiting"):
            return []
        says = "decides" if states[0] == "working" else "watches"
        lead = (self._mark("" if states[0] == "working" else "◇"), "next")
        rows = []
        for agent, parts, right in (
            ("lead", (lead, ("Leader", "")), says),
            ("drive", (("└ ", "dim"), (self._mark(), "next"), ("Drive", "")), "runs"),
        ):
            line = phrase(room, *parts, right=right, tail="dim")
            rows.append(self._agent_row(plan, agent, line, True))
        return rows

    def _fitting_rows(self, room: int, plan: dict, agents) -> list[Row]:
        """Who fits a finished build to the default branch or looks whether it works, each with a
        session to open."""
        rows, team = [], (("merger", "Solves what does not fit"), ("reviewer", "Checks it"))
        if plan.get("became"):
            team = (("tester", "Runs the live version"),)
        for agent, name in team:
            states = [each["state"] for each in agents if each["name"] == agent]
            if plan["live"] and states and states[0] in ("working", "waiting"):
                mark, style = self._look(states[0])
                line = phrase(room, (f"{mark} ", style), (name, ""), right=states[0], tail="dim")
                rows.append(self._agent_row(plan, agent, line, True))
        return rows

    def _in_seconds(self, room: int, said: dict, first: str, names: tuple) -> list[Row]:
        """What it comes to in one sentence, then in one case, and who notices."""
        rows = [*wrapped(room, triage_consent.inert(said[first]), "head"), Row(Line())]
        for name in names:
            label = name.capitalize()
            lines = wrapped(room, f"{label:<9}{triage_consent.inert(said[name])}")
            if len(lines) > 1:  # what follows stands under the words, not under their label
                rest = wrapped(room - 9, triage_consent.inert(said[name]))
                lines = [
                    Row(Line(f"{label if not at else '':<9}{row.line.left}"))
                    for at, row in enumerate(rest)
                ]
            top = lines[0].line._replace(spans=((0, len(label), "dim"),))
            rows += [Row(top), *lines[1:]]
        return [*rows, Row(Line())]

    def _ask_rows(self, room: int, plan: dict, by: str) -> list[Row]:
        """The questions of a triage, a plan or its reviewer, each with its answer so far."""
        (asks, answers), rows = asked_of(plan), []
        for each in asks:
            if each["by"] != by:
                continue
            view = View("ask", (job_name(plan), plan["assignment_id"], each["id"]))
            answered = each["id"] in answers
            short = triage_consent.inert(plan_card.short(each, answers)) if by != "agent" else "→"
            title = triage_consent.inert(each["title"])
            right = f"✓ {short}" if answered else short
            line = phrase(room, ("↳ ", "work"), (title, "head"), right=right)
            line = line._replace(tail="work" if answered else "dim")
            key = ("ask", plan["assignment_id"], each["id"])
            rows.append(Row(line, key, partial(self._open, view), enters=True))
        warns = by == "reviewer"
        number = counted(len(rows), "warning" if warns else "question")
        title = f"{number} from the reviewer" if warns else f"{number} for you"
        asked = {each["id"] for each in asks}
        calls = plan["board"]["decisions"] if by == "plan" and plan["board"] else ()
        if more := sum(1 for each in calls if each["yours"] and each["id"] not in asked):
            rows += wrapped(room, f"{more} more in Read decisions", "dim")
        held = by == "agent" or (by == "triage" and plan.get("asks"))
        waits = "it waits for you" if held else "if you skip"
        right = "" if self._answered(plan) else waits
        style = "bad" if warns else LEVELS.get(self._level(plan["assignment_id"]), "need")
        return section(room, title, style, rows, right)

    def _answered(self, plan: dict) -> str:
        """Why the questions of this plan, or triage, take no answer any more, or ""."""
        if plan["assignment_id"].startswith("triage-"):
            since = plan.get("began_at") or float("inf")  # not known once its terminal is gone
            planned = [
                each
                for each in (self._status() or {}).get("planning", ())
                if issue_name(each) == issue_name(plan)
                and each["began_at"] > since
                and each["phase"] not in ("failed", "stopped")
            ]
            return "Its plan was started, so say it there: send the plan back." if planned else ""
        if self._job(plan.get("build") or ""):
            return "This plan has a build, so an answer would change nothing."
        return "It is being planned again." if plan.get("replaced") else ""

    def _ask_card(self, view: View, room: int) -> list[Row]:
        """One question: its example first, then what the operator can pick."""
        inner, plan = room - 4, self._job(view.target[1])
        asks, answers = asked_of(plan) if plan else ([], {})
        at = next((i for i, each in enumerate(asks) if each["id"] == view.target[2]), None)
        if plan is None or at is None:
            return wrapped(room, "This question is no longer asked.", "dim")
        each, picked, over = asks[at], answers.get(view.target[2]), self._answered(plan)
        inert, warns = triage_consent.inert, each["by"] == "reviewer"
        name = "The reviewer warns" if warns else "Your call"
        title = phrase(
            inner, (name, "bad head" if warns else "need head"), right=f"{at + 1}/{len(asks)}"
        )
        case = [row for line in each["example"] for row in wrapped(inner, inert(line))]
        options = []
        for number, option in enumerate(each["options"]):
            planned = "suggested" if each["by"] in ("triage", "agent") else "the plan"
            right = "✓" if picked == number else planned if not number else ""
            says, first = inert(option["says"]), f"{number + 1} "
            # One too long for its row is named by its short word, and said whole under it.
            whole = cells(first + says) + cells(right) + 1 <= inner
            name = says if whole else inert(option["short"])
            line = phrase(inner, (first, "work"), (name, "head"), right=right)
            act = None if over else partial(self._pick, plan, each, number)
            options.append(Row(line, ("pick", number), act))
            options += [] if whole else wrapped(inner, says, "", "  ")
            options += [*wrapped(inner, inert(option["why"]), "dim", "  "), Row(Line())]
        right = "✓" if isinstance(picked, str) else ""
        line = action_line(inner, "Write my own answer", right)
        own = Row(line, ("pick", "own"), partial(self._pick_own, plan, each))
        options += wrapped(inner, over, "need") if over else [own]
        options += quoted(inner, picked, "dim") if isinstance(picked, str) else []
        options += [] if over else self._explain_rows(inner, plan)
        question = wrapped(inner, inert(each["question"]), "head")
        return card(room, title, case, question, options, edge="need" if picked is None else "dim")

    def _pick_own(self, plan: dict, each: dict) -> None:
        try:
            said = ask_own(plan, each)
        except Exception as error:
            self.notice = str(error)
            return
        if said:
            self._pick(plan, each, said)

    def _pick(self, plan: dict, each: dict, answer: int | str) -> None:
        """Keep the answer, and show the next question that has none, or the plan again."""
        if isinstance(answer, int) and self.clock() - self.asked_at < TWICE_SECONDS:
            return  # the same key, pressed twice: nobody has read the question that came up
        if each["by"] == "agent":
            said = each["options"][answer]["says"] if isinstance(answer, int) else answer
            if self._give(plan, each["id"], said):
                plan["open_asks"] = [ask for ask in plan["open_asks"] if ask["id"] != each["id"]]
                self.views.pop()
                self._runs()
            return
        name, said = plan["assignment_id"], plan["card"]
        try:
            keep = interactive_result.answer_card if each["by"] == "triage" else planning.answer
            keep(name, each["id"], answer)
        except Exception as error:
            self.notice = str(error)
            return
        said["answers"][each["id"]] = answer
        self.picked.setdefault(name, {})[each["id"]] = answer
        self._report()
        self.views.pop()
        left = [ask for ask in said["asks"] if ask["id"] not in said["answers"]]
        if left:
            self._open(View("ask", (job_name(plan), name, left[0]["id"])))

    def _send_back(self, plan: dict) -> None:
        """Take what the operator wants changed, and have the plan written again with it."""
        if self.starting:
            self.notice = "Something else is starting; send it back once that is done."
            return
        try:
            said = ask_back(plan)
        except Exception as error:
            self.notice = str(error)
            return
        if not said:
            self.notice = "Nothing was sent back."
        else:
            work = partial(send_back, plan["assignment_id"], said)
            self._start(f"Plan again, {issue_name(plan)}", work)

    def _saw(self, plan: dict) -> None:
        """Take what the operator saw where people use it, and close the issue with it."""
        try:
            said = ask_saw(plan)
        except Exception as error:
            self.notice = str(error)
            return
        if not said:
            self.notice = "The issue stays open."
        else:
            work = partial(following.close, plan["assignment_id"], said)
            self._act("close the issue", work)

    def _build_rows(self, room: int, plan: dict, differ: int = 0) -> list[Row]:
        """The approval of a whole plan, which starts its build; or where that build is. `differ` is
        how many answers the plan does not hold yet: a build would not follow them."""
        name = plan["assignment_id"]
        if made := self._job(plan.get("build") or ""):
            view = View("planned", (job_name(made), made["assignment_id"]))
            line = action_line(room, "Open its build", plan_look(made)[1])
            return [Row(line, ("built", name), partial(self._open, view), enters=True)]
        if not plan.get("can_build"):
            return []
        if any(run["live"] for run in (self._status() or {}).get("building", ())):
            return wrapped(room, "It can be built once the other build is over.", "dim")
        first = " and ".join(f"#{number}" for number in plan.get("behind") or ())
        label = "Build it anyway" if differ or first else "Approve and build"
        right = f"before {first} is merged" if first else issue_name(plan)
        right = "without your answers" if differ else right
        start = None if self.starting else partial(self._start, label, work_on(name))
        said = f"Merge {first} first: it changes the same files, and this build would not have it."
        why = wrapped(room, said, "dim") if first else []
        return [*why, Row(action_line(room, label, right), ("build", name), start)]

    def _plan_menu(self, room: int, job: dict) -> list[Row]:
        """The agents that can plan the issue of this triage run, where planning has a place."""
        offered, workspace = job.get("plan_with") or [], self._workspace()
        if not offered or not workspace:
            return []
        opened, target = "Plan" in self.menus, issue_name(job)
        parts = (f"{'▾' if opened else '▸'} ", "work"), ("Plan", "head")
        line = phrase(room, *parts, right=target, tail="dim")
        rows = [Row(line, ("menu", "Plan"), partial(self._toggle, "Plan"), enters=not opened)]
        busy = any(plan["live"] for plan in (self._status() or {}).get("planning", ()))
        if opened and busy:
            return [*rows, *wrapped(room, "Another plan is being written.", "dim", "  ")]
        issue = f"{job['repository']}#{job['number']}"
        for provider in offered if opened else ():
            work = partial(start_plan, provider, workspace, issue, job["assignment_id"])
            label = f"Plan with {AGENTS[provider]}, {target}"
            start = None if self.starting else partial(self._start, label, work)
            line = phrase(room, ("  ↳ ", "work"), (AGENTS[provider], "head"))
            rows.append(Row(line, ("plan", provider, issue), start))
        return rows

    def _team_rows(self, room: int, job: dict, opens: bool = False) -> list[Row]:
        """Under a run that goes on: each agent of its team, then what the team has to show. Where
        `opens`, Enter on an agent that is not done opens the session it works in."""
        board, rows, told = job.get("board"), [], job.get("told")
        if not board:
            return rows
        for each in told["steps"] if told else ():  # a build's, by the names its owner knows
            if each["state"] == "working":
                mark, style = self._look("working")
                parts = (f"  {mark} ", style), (triage_consent.inert(each["name"]), "")
                says = triage_consent.inert(each["says"])
                rows.append(Row(phrase(room, *parts, right=says, tail="dim")))
        for agent in board["agents"] if not told else ():
            mark, style = self._look(agent["state"])
            line = phrase(
                room,
                (f"  {mark} ", style),
                (f"{triage_consent.inert(agent['name'])}  ", ""),
                (triage_consent.inert(agent["doing"]), "dim"),
                right=spelled(self.clock() - agent["since"]) if agent["state"] == "working" else "",
                tail="dim",
            )
            begun = opens and agent["state"] in ("working", "waiting")
            rows.append(self._agent_row(job, agent["name"], line, begun))
        if said := team_counts(board):
            rows.append(self._team_row(room, job, f"  {said}"))
        return rows

    def _agent_row(self, job: dict, agent: str, line: Line, begun: bool) -> Row:
        """One of a run's agents; where it has begun, Enter opens the session it works in."""
        if not (begun and job["live"] and job["address"]):
            return Row(line)
        key = ("agent", job["assignment_id"], agent)
        return Row(line, key, partial(self._foreground, *key), enters=True)

    def _team_row(self, room: int, job: dict, said: str) -> Row:
        view = View("team", (job_name(job), job["assignment_id"]))
        line = fit(room, said, "→", "head")._replace(tail="dim")
        return Row(line, ("team", job["assignment_id"]), partial(self._open, view), enters=True)

    def _team_card(self, view: View, room: int) -> list[Row]:
        """All a run's team has to say: its questions first, then what it did and why."""
        inner, job = room - 4, self._job(view.target[1])
        board = job.get("board") if job else None
        if job is None or not board:
            return wrapped(room, "This run has nothing to show any more.", "dim")
        asked, level = overview.open_questions(job), self._level(job["assignment_id"])
        questions, decisions, concerns, pulls = [], [], [], []

        def told(rows, label, text, style=""):
            rows.append(Row(Line(label, style="dim")))
            rows += quoted(inner, text, style)

        for row in asked:
            told(questions, "Asks", row["question"], "head")
            told(questions, "Recommends", row["recommendation"])
            told(questions, "Why", row["why"])
            told(questions, "Agent", row["agent"])
            line = action_line(
                inner, "Answer and continue", triage_consent.inert(row["id"]), "need"
            )
            reply = partial(self._reply_to, job, row)
            key = ("reply", job["assignment_id"], row["id"])
            questions.append(Row(line, key, reply, enters=True))
        for row in board["concerns"]:
            note = plan_concerns.noted(row)
            label = "Note" if note else "Concern"
            told(concerns, label, f"{row['about']}: {row['concern']}", "head")
            told(concerns, "Suggests", row["suggestion"])
            if (came := row.get("came")) and not note:
                label = "Settled" if came["settled"] else "Still open"
                told(concerns, label, came["how"] if came["settled"] else came["why"])
            told(concerns, "Agent", row["agent"])
        for row in sorted(board["decisions"], key=lambda row: not row["yours"]):
            label = "Decided, yours to confirm" if row["yours"] else "Decided"
            told(decisions, label, f"{row['id']} {row['choice']}", "head")
            told(decisions, "Instead of", row["rejected"])
            told(decisions, "Why", row["why"])
            told(decisions, "Source", row["source"])
        for row in board["pull_requests"]:
            pulls.append(Row(Line(f"#{row['number']} {row['state']}")))
            pulls += quoted(inner, f"{row['repository']} #{row['number']} into {row['into']}")
            pulls += quoted(inner, row["title"])
        actions = []
        if not any(each.target == view.target for each in self.views if each is not view):
            line = action_line(inner, "Open the run", "its agents, and Stop")
            actions.append(self._run_row(job, line))
        actions += self._explain_rows(inner, job)
        return card(
            room,
            self._card_title(inner, level, ("", "Team", ""), job_name(job)),
            [Row(fit(inner, team_counts(board), "", "dim"))],
            section(inner, "? Asks you", "bad", questions),
            section(inner, "Concerns", "need", concerns),
            section(inner, "Decisions", "work", decisions),
            section(inner, "Pull requests", "work", pulls),
            section(inner, "Actions", "work", actions, "Enter to run"),
            edge="bad" if asked else "dim",
        )

    def _reply_to(self, job: dict, question: dict) -> None:
        """Take the operator's answer to a question of a run that waits for it."""
        try:
            said = ask_for(job, question)
        except Exception as error:
            self.notice = str(error)
            return
        if not said:
            self.notice = "Nothing was answered."
        elif self._give(job, question["id"], said):
            self._runs()

    def _give(self, job: dict, question: str, said: str) -> bool:
        """Hand the operator's answer to the run that waits for it; whether it was taken."""
        kept = "Your answer is with the agent."
        try:
            try:
                over = not goes_on(job["assignment_id"])
            except controls.ControlError:  # what the operator typed is not lost to a failed read
                over, kept = False, "Your answer is kept, but the run's status could not be read."
            if over:
                self.notice = "This run is over, so your answer was not sent."
                return False
            team_board.answer(job["assignment_id"], question, said)
        except Exception as error:
            self.notice = str(error)
            return False
        self.notice = kept
        return True

    def _run_card(self, view: View, room: int) -> list[Row]:
        """One run: what it asks before it starts, how it goes on, or how it went."""
        job = self._job(view.target[1])
        if job is None:
            said = "It is starting…" if self.starting else "This run is no longer listed."
            return wrapped(room, said, "dim")
        if job["phase"] == "approval":
            return self._asking_card(view, job, room)
        if job["phase"] in overview.RUNNING_PHASES:
            return self._going_card(job, room)
        return self._over_card(view, job, room)

    def _card_title(self, room: int, level: str, look: tuple, right: str, moves=False) -> Line:
        """The first line of a run's card: its level, or what it does while it asks for nothing."""
        mark, word, style = look
        if moves:  # what an agent works on is blue wherever it stands
            mark, style = self._mark().rstrip(), "next" if style == "work" else style
        shown = f"{mark} {word}".strip()
        if level == attention.URGENT:
            first = (NEEDS_YOU, "alert")
        elif level == attention.HIGH:
            first = (f"◆  {word}", "need head")
        else:
            first = (shown, f"{style} head".strip())
        return phrase(room, first, right=right, tail="dim")

    def _about(self, room: int, job: dict) -> list[Row]:
        return wrapped(room, triage_consent.inert(job.get("title") or issue_name(job)), "head")

    def _asking_card(self, view: View, job: dict, room: int) -> list[Row]:
        """What the operator says yes to before this run starts, and every limit it goes past."""
        inner, request = room - 4, job.get("request")
        asked = view.asked if view.asked and view.asked["request"] == request else {}
        start, provider = asked.get("start") or {}, job["route"]
        its = (job["assignment_id"], f"{job['repository']}#{job['number']}", provider)
        # Nothing is offered for a question that is about another run than this card.
        mine = (start.get("assignment"), start.get("issue"), start.get("provider")) == its
        title = phrase(inner, (NEEDS_YOU, "alert"), ("  Start this triage?", "head"))
        rows, past, actions, limits = [], [], [], []
        if mine:
            about = asked.get("about") or {}
            changes = "labels, type, effort" if about.get("types") else "labels"
            unread = [f"part of the discussion ({gap})" for gap in about.get("gaps", ())]
            rows = [
                ("Reads", "this issue, related ones and the code", ""),
                *(("Not read", gap, "need") for gap in unread),
                ("Sends", f"what it reads, to {COMPANIES[provider]}", ""),
                ("Changes", f"{changes} and next step; may post a question and pause it", ""),
                ("", "waits for you if paused or past triage", "dim"),
                ("", "an answered question ends its pause", "dim"),
            ]
            if provider == "pi-openai":
                rows.append(("Plan", "your own ChatGPT, not a company's", "need"))
            rows = facts(inner, *rows)
            limits = triage_approval.limits(
                start, AGENTS[provider], self._left(provider), self._others(job)
            )
            for name, means in limits:
                past += [
                    Row(phrase(inner, ("! ", "need"), (row.line.left, "")))
                    for row in wrapped(inner - 2, name)
                ]
                past += wrapped(inner, means, "dim", "  ")
        if "failure" in asked:
            rows += wrapped(inner, f"not read: {asked['failure']}", "need")
        elif not asked:
            rows += [Row(Line("reading what it asks…", style="dim"))]
        if "given" in asked and "taken" not in asked:
            rows += wrapped(inner, "Sending your answer…", "dim")
        elif "given" in asked:
            rows += wrapped(
                inner, "Approved. It starts now." if asked["given"] else "Refused.", "ok"
            )
        elif mine:
            for yes, verb, right in (
                (True, "Approve and start", ""),
                (False, "Don't start", "nothing is sent"),
            ):
                act = partial(self._decide, view, job, yes)
                actions.append(Row(action_line(inner, verb, right), ("decide", request, yes), act))
        elif asked:  # a check, or what this screen could not read
            act = partial(self._foreground, "approve", request)
            line = action_line(inner, "Review", issue_name(job), "need")
            actions.append(Row(line, ("approve", job["assignment_id"], request), act))
        if asked.get("text"):
            what = "model, account"
            actions.append(self._read_row(inner, "all details", what, lambda: asked["text"], "txt"))
        actions += self._explain_rows(inner, job)
        actions += self._github_rows(inner, job)
        return card(
            room,
            title,
            self._about(inner, job),
            rows,
            section(
                inner, f"{counted(len(limits), 'limit')} it goes past", "bad", past, "this run only"
            ),
            section(inner, "Actions", "work", actions, "Enter to run"),
            edge="dim" if "given" in asked else "bad",
        )

    def _left(self, provider: str) -> float | None:
        """The share of the week's quota that is left, where a trusted reading says."""
        read = ((self._status() or {}).get("providers") or {}).get(provider) or {}
        used = ((read.get("observation") or {}).get("weekly") or {}).get("used_percent")
        return None if used is None or not read.get("available") else 100 - used

    def _others(self, job: dict) -> list[str]:
        """The other runs that go on, by name."""
        running = overview.triage_jobs(self._status() or {}, overview.WORKING_PHASES)
        return [job_name(each) for each in running if each["assignment_id"] != job["assignment_id"]]

    def _going_card(self, job: dict, room: int) -> list[Row]:
        """A run that goes on: what it is about, whether it needs the operator, and its session."""
        inner = room - 4
        mark, word, style = JOB_LOOKS[job["phase"]]
        word = "stopping" if job.get("cancelled") else word
        since = job.get("opened_at")
        ago = spelled(self.clock() - since) if since else ""
        asks = len(overview.open_questions(job))
        level = attention.URGENT if asks else attention.NOTHING
        title = self._card_title(inner, level, (mark, word, style), ago, moves=True)
        needs = (f"{counted(asks, 'answer')}", "bad") if asks else ("nothing", "ok")
        rows = [Row(phrase(inner, ("Needs you  ", "dim"), needs))]
        rows += past_limits(inner, job) + self._team_rows(inner, job)
        actions = [
            *self._actions(inner, job),
            *self._explain_rows(inner, job),
            *self._github_rows(inner, job),
        ]
        actions = section(inner, "Actions", "work", actions, "Enter to run")
        return card(
            room, title, self._about(inner, job), rows, actions, edge=LEVELS.get(level, "dim")
        )

    def _over_card(self, view: View, job: dict, room: int) -> list[Row]:
        """A run that is over: how it went, and what can still be read of it. One whose result
        waits asks for the operator's word first."""
        inner, waits = room - 4, job["assignment_id"] in self._waiting()
        where, look, over = (
            "",
            JOB_LOOKS.get(job["phase"], ("·", job["phase"], "")),
            job.get("ended_at"),
        )
        ago = f"{spelled(self.clock() - over)} ago" if over else ""
        level = self._level(job["assignment_id"])
        title = self._card_title(inner, level, look, ago)
        if waits:
            posted = (job.get("update") or {}).get("pending_decision")
            asks = [(NEEDS_YOU, "alert"), ("  It needs your decision", "head")]
            if level != attention.URGENT:
                asks = [("◆  Approve this result?", "need head")]
            title, where = phrase(inner, *asks), "" if posted else "not on GitHub yet"
        found, rows = job.get("card"), wrapped(inner, where, "dim")
        rows += self._in_seconds(inner, found, "problem", FOUND) if found else []
        rows += self._about(inner, job) if not found and job.get("title") else []
        rows += wrapped(inner, prompts.SAID, "need") if found and found.get("unvalidated") else []
        rows += wrapped(inner, f"ran for {spelled(over - job['began_at'])}" if over else "", "dim")
        rows += past_limits(inner, job)
        why = wrapped(inner, why_over(view.data or "")) if not job.get("result") else []
        if view.failure or not job.get("ran_at"):
            gone = view.failure or "no terminal is recorded for this run"
            rows += wrapped(inner, f"conversation not read: {gone}", "need")
        actions = self._settle_rows(inner, job)
        if job.get("update"):
            rows += wrapped(inner, became(job["update"]), "need" if actions else "")
            if actions and job.get("answered"):
                said = "Your answer is kept for the next run. A new answer replaces it."
                rows += wrapped(inner, said, "dim")
            if actions and not self._workspace():
                rows += wrapped(inner, "You can apply it once the triage queue is read.", "dim")
        again = job.get("result") or job["phase"] == "failed"
        if again and job["repository"] != CHECK_REPOSITORY and (workspace := self._workspace()):
            actions += self._plan_menu(inner, job) if job.get("result") else []
            # The queue passes over it until something on it changes; the operator need not wait.
            issue, installed = f"{job['repository']}#{job['number']}", self._installed()
            target = issue_name(job)
            actions += self._menu_rows(
                inner, "Investigate again", target, workspace, installed, issue, "again"
            )
        if job.get("result"):
            left = (found or {}).get("unchecked")
            what = f"{left} not checked" if left else issue_name(job)
            read = partial(read_result, job["assignment_id"])
            actions.append(self._read_row(inner, "whole report", what, read, "markdown"))
        if job.get("board"):
            row = self._team_row(inner, job, "")
            line = action_line(inner, "Read decisions", team_counts(job["board"]))
            actions.append(row._replace(line=line))
        actions += self._aside_rows(inner, job, level) + self._explain_rows(inner, job)
        if view.data:
            actions.append(
                self._read_row(inner, "conversation", job["ran_at"], lambda: view.data, "txt")
            )
        actions += self._github_rows(inner, job)
        return card(
            room,
            title,
            rows,
            self._step_rows(inner, job.get("next_step") or "", "more in the report"),
            *([self._ask_rows(inner, job, "triage")] if found else []),
            section(inner, "Why it ended", "need", why),
            section(inner, "Actions", "work", actions, "Enter to run"),
            edge=LEVELS.get(level, "dim"),
        )

    def _aside_rows(self, room: int, job: dict, level: str) -> list[Row]:
        """What takes a triage that failed off what needs the operator."""
        if level != attention.URGENT or job["phase"] != "failed" or job.get("result"):
            return []
        name = job["assignment_id"]
        act = partial(self._leave_failed, attention.CLEARED + name)
        return [Row(action_line(room, "Set aside", issue_name(job)), ("aside", name), act)]

    def _settle_rows(self, room: int, job: dict) -> list[Row]:
        """The operator’s word on an unapplied proposal or a published question."""
        workspace, assignment = self._workspace(), job["assignment_id"]
        # A later run of the same issue replaces what this one proposed.
        if assignment not in self._waiting():
            return []
        answers = []
        if job.get("asks") and workspace:
            line = action_line(room, "Answer and continue", f"with {AGENTS[job['route']]}", "need")
            reply = partial(self._reply, job, workspace)
            answers.append(Row(line, ("answer", assignment), reply, enters=True))
        posted = (job.get("update") or {}).get("pending_decision")
        offers = (
            [("Dismiss question", "dismiss", True, issue_name(job))]
            if posted
            else [("Leave the issue as it is", "leave", True, "")]
        )
        if workspace and not posted:
            offers.insert(0, ("Approve", "approve", False, "updates the issue"))
        return answers + [
            Row(
                action_line(room, verb, right),
                ("settle", assignment, leave),
                partial(
                    self._settle,
                    assignment,
                    label,
                    partial(settle_result, workspace or "", assignment, leave=leave),
                ),
            )
            for verb, label, leave, right in offers
        ]

    def _settle(self, assignment: str, label: str, work) -> None:
        if self.clock() - self.asked_at < TWICE_SECONDS or assignment in self.settling:
            return  # the Enter that opened the card, or a second one for the same result
        self.settling.add(assignment)

        def ended(_error):
            self.settling.discard(assignment)
            self.asked_at = self.clock()

        self._act(label, work, ended)

    def _explain_rows(self, room: int, of: dict, needs: list[dict] | None = None) -> list[Row]:
        """What tells the operator in plain words what waits for them, wherever something does.
        `needs` is what a plan that they drive themselves waits for, which no issue names."""
        its = of["repository"], f"#{of['number']}"
        run, found = of.get("assignment_id"), of.get("explains")
        waits = (
            iter(needs)
            if needs is not None
            else (
                n
                for n in self._needs()
                if (n.get("assignment_id") == run if run else (n["project"], n["ticket"]) == its)
            )
        )
        if not found or (need := next(waits, None)) is None:
            return []
        route = of["route"] if of.get("route") in found else found[0]
        line = action_line(room, EXPLAIN, "an agent tells you")
        act = None if self.explaining else partial(self._explain, of, need, route)
        return [Row(line, ("explain", *its), act, enters=True)]

    def _explain(self, of: dict, need: dict, route: str) -> None:
        """Open the session that explains this screen, unless the operator left it meanwhile."""
        here, found = self.views[-1], []
        run = of.get("assignment_id") or need.get("assignment_id")  # an issue has its triage's
        kept = self._results(of, self._status() or {}) if not run else ()
        run = run or next((job["assignment_id"] for job in kept), "")
        about = {
            "repository": of["repository"],
            "number": of["number"],
            "run": run,
            "event": f"{need['event']} {' '.join(map(str, here.target))}",
            **{name: need[name] for name in ("word", "says")},
            "step": need["run"] or ("Plan" if "driven" in of else ""),
            "screen": "\n\n".join(self._as_read(view) for view in self.views[1:]),
        }

        def work() -> str:
            if "driven" in of:
                about["texts"] = self._plan_texts(of["driven"], here.data)
            found.extend(explaining.explain(about, route))
            return explaining.said()

        def ended(error) -> None:
            self.explaining = False
            if not error and self.views[-1] is here:
                self._foreground("attach", *found)

        self.explaining = True
        self._act(EXPLAIN, work, ended)

    def _plan_texts(self, plan: dict, tickets: list | None) -> dict[str, str]:
        """What explains a plan that is driven outside Dispatcher, by the name of its file."""
        at, seen = Path(plan["path"]), {url: self.pulls.get(url) for url in pulls_of(plan)}
        texts = {"tickets.json": json.dumps(tickets or [], indent=1)}
        texts["pulls.json"] = json.dumps(seen, indent=1)
        for file in (at.with_name("brief.md"), at):
            with contextlib.suppress(OSError, UnicodeDecodeError):
                texts[file.name] = file.read_text("utf-8")
        return texts

    def _as_read(self, view: View) -> str:
        """A screen as text, without its frame."""
        lines = (f"{row.line.left}  {row.line.right}" for row in self._rows(view, WIDTH))
        return "\n".join(line.strip("╭╮╰╯─│ ") for line in lines)

    def _github_rows(self, room: int, of: dict) -> list[Row]:
        """What opens the issue of a run, a plan, a build or the list; a check is about none."""
        if of["repository"] == CHECK_REPOSITORY:
            return []
        url = f"https://github.com/{of['repository']}/issues/{of['number']}"
        line = action_line(room, "Open on GitHub", issue_name(of))
        return [Row(line, ("github", url), partial(self._act, GITHUB, partial(open_issue, url)))]

    def _read_row(self, room: int, what: str, named: str, read, language: str) -> Row:
        line = action_line(room, f"Read {what}", named)
        return Row(line, ("read", what), partial(self._page, read, language), enters=True)

    def _action_rows(self, room: int) -> list[Row]:
        status = self._status() or {}
        rows = self._clear_rows(room)
        running = {
            j["assignment_id"] for j in overview.triage_jobs(status, overview.RUNNING_PHASES)
        }
        for hold in self._holds():
            if hold.get("step") != "triage" or hold.get("assignment_id") in running:
                continue
            reservation = hold["reservation_id"]
            rows.append(
                Row(
                    action_line(room, "Reconcile slot", issue_name(hold), "need"),
                    ("hold", reservation),
                    partial(self._act, "release", partial(release, reservation)),
                )
            )
        found = (self.queue or {}).get("queue") or {}
        workspace = found.get("workspace")
        if not workspace or self.queue_failure or "error" in status:
            return rows
        installed = self._installed()
        if any("sample-stale" in limits_on(status, provider) for provider in installed):
            rows.append(
                Row(
                    action_line(room, "Refresh quota", "[u]"),
                    ("quota",),
                    partial(self._act, QUOTA[0], QUOTA[2]),
                )
            )
        for provider in installed:
            has = (status.get("guest_clients") or {}).get(provider)
            newest = self.newest.get(provider)
            if has and newest and controls.newer(newest, has):
                rows.append(self._update_row(room, provider, has, newest))
        if not installed:
            said = "No agent is installed. Run agent-dispatcher with:"
            rows += wrapped(room, said, "dim")
            for option in ("--prepare-claude", "--prepare-pi"):
                rows.append(Row(Line(f"  triage-interactive {option}", style="dim")))
            return rows
        if candidate := found.get("triage"):
            issue = f"{candidate['repository']}#{candidate['number']}"
            rows += self._menu_rows(
                room, "Investigate", issue_name(candidate), workspace, installed, issue
            )
            if "Investigate" in self.menus:
                rows += self._other_issue(room, "Choose another issue", "  ")
        else:
            rows += self._other_issue(room, "Choose an issue")
        if self.debug:
            rows += self._menu_rows(room, "Check", "synthetic data", workspace, installed)
        return rows

    # Any open issue

    def _other_issue(self, room: int, said: str, indent: str = "") -> list[Row]:
        """What opens the list of every open issue."""
        line = phrase(room, (f"{indent}↳ ", "work"), (said, "head"), right="[i]", tail="dim")
        return [Row(line, ("issues",), partial(self._open, View("issues")), enters=True)]

    def _issue_rows(self, view: View, room: int) -> list[Row]:
        if view.data is None:
            if why := view.failure or self.queue_failure:
                return wrapped(room, f"the issues were not read: {why}", "need")
            if self.queue and not self._workspace():
                return wrapped(room, self.queue["way_out"], "dim")
            return [Row(Line("reading the open issues…", style="dim"))]
        rows, previous = [], ""
        found = issue_list.matching(view.data, view.typed, view.only, view.attention)
        counts = Counter(map(issue_list.attention, found))
        names = self._repo_names(view)
        for issue in found:
            group = issue_list.attention(issue)
            if group != previous and not view.typed.strip():
                if previous:
                    rows.append(Row(Line()))
                previous = group
                count = counts[group]
                style = issue_list.GROUPS[group]
                rows.append(
                    Row(phrase(room, (group, f"{style} head"), right=str(count), tail=style))
                )
            name = names[issue["repository"]]
            parts = (f"#{issue['number']} {name}  ", "dim"), (issue["title"], "")
            word, style = issue["word"], issue["style"]
            if group == "Review before build" and word == "ready to plan":
                word = shorten(issue_list.needs(issue), 12)
            if room < 54:
                word = {
                    "not investigated": "triage",
                    "ready to plan": "plan",
                    "ready to build": "build",
                    "your decision": "paused",
                    "your review": "review",
                }.get(word, word)
            line = phrase(room, *parts, right=word, tail=style)
            its = issue["repository"], issue["number"]
            act = partial(self._open, self._issue_view(*its, name, issue))
            rows.append(Row(line, ("issue", *its), act))
        return rows or wrapped(room, "No open issue matches.", "dim")

    def _assessment(self, room: int, issue: dict) -> list[Row]:
        style = issue_list.GROUPS[issue_list.attention(issue)]
        rows = wrapped(room, issue_list.summary(issue))
        rows += wrapped(room, f"Attention: {issue_list.needs(issue)}", style)
        return rows

    def _step_rows(self, room: int, step: str, whole: str) -> list[Row]:
        """The Next step, a sentence to a line; `whole` says where a longer one is complete."""
        shown, more = reading.brief(step)
        rows = [row for each in shown for row in wrapped(room, each)]
        return section(room, "Next step", "work", rows, whole if more else "")

    def _told(self, room: int, issue: dict, most: int) -> list[Row]:
        """The selection, its assessment and as much as fits of the Next step or report."""
        rows = [
            Row(
                phrase(
                    room,
                    (f"{issue['repository']} #{issue['number']}", "work head"),
                    right=issue["word"],
                    tail=issue["style"],
                )
            )
        ]
        rows.append(Row(fit(room, issue["title"], style="head")))
        rows += self._assessment(room, issue)
        step, more = reading.brief(issue.get("next_step") or "")
        if step:
            rows += wrapped(room, f"Next: {' '.join(step)}{' …' if more else ''}")
        else:
            rows += wrapped(room, issue["said"], "dim")
        if len(rows) > most:
            last = rows[most - 1].line
            rows[most - 1] = Row(last._replace(left=shorten(last.left + "…", room)))
        return rows[:most]

    def _results(self, issue: dict, status: dict) -> list[dict]:
        """The triage runs of this issue that kept a result, the newest first."""
        named = issue["repository"].casefold(), issue["number"]
        jobs = status.get("interactive_jobs", ())
        return [
            j
            for j in jobs
            if j.get("result") and (j["repository"].casefold(), j["number"]) == named
        ]

    def _proposal_rows(self, room: int, issue: dict, status: dict) -> list[Row]:
        """Only the newest result for this repository and number. Never apply from the picker."""
        for job in self._results(issue, status):
            assignment = job["assignment_id"]
            rows = []
            if issue.get("decision") and (job.get("update") or {}).get("pending_decision"):
                rows = self._settle_rows(room, job)
            line = action_line(room, "Read whole report", issue_name(issue))
            read = partial(self._page, partial(read_result, assignment), "markdown")
            return [*rows, Row(line, ("proposal", assignment), read, enters=True)]
        return []

    def _unread_card(self, view: View, room: int, ran: list[Row]) -> list[Row]:
        """An issue that GitHub was not read for, with what this Mac knows of it."""
        said, why = [Row(Line("reading the issue…", style="dim"))], view.failure
        if not self._workspace() and not self.queue_loading:
            why = why or self.queue_failure or (self.queue or {}).get("way_out")
        if why in (CLOSED, ELSEWHERE) and not view.loading:
            said = wrapped(room, why, "dim")
        elif why and not view.loading:
            said = wrapped(room, f"the issue was not read: {why}", "need")
        entry = self._entry(view)
        name = wrapped(room, triage_consent.inert(entry.title), "head") if entry else []
        of = {"repository": view.target[1], "number": view.target[2]}
        return [*name, *ran, *said, Row(Line()), *self._github_rows(room, of)]

    def _issue_card(self, view: View, room: int) -> list[Row]:
        """One open issue, and the agents that can plan or investigate it."""
        workspace, issue = self._workspace(), view.data
        ran = self._ran_rows(view, room)
        if issue is None:
            return self._unread_card(view, room, ran)
        rows = wrapped(room, issue["title"], "head")
        rows += ran
        rows += self._assessment(room, issue)
        facts = (*issue["labels"], issue["word"], issue_list.age(issue, self.clock()))
        rows += wrapped(room, " · ".join(filter(None, facts)), "dim")
        if step := self._step_rows(room, issue.get("next_step") or "", "more on GitHub"):
            rows += [Row(Line()), *step]
        rows += [Row(Line()), *wrapped(room, issue["said"])[:8], Row(Line())]
        status, installed = self._status(), self._installed()
        if view.loading:
            rows += [Row(Line("reading what it says now…", style="dim")), Row(Line())]
            return rows + self._github_rows(room, issue)
        if status is None or self.agents is None or not workspace:
            return [*rows, Row(Line("reading which agents can start…", style="dim"))]
        rows.append(Row(Line("Actions", style="work head")))
        rows += self._proposal_rows(room, issue, status)
        target, named = issue_name(issue), f"{issue['repository']}#{issue['number']}"
        # A result that cannot be read has no Next step here, and would stop the plan.
        results = [job for job in self._results(issue, status) if job.get("next_step")]
        triaged = results[0]["assignment_id"] if results else ""
        if issue["plan_with"] and any(plan["live"] for plan in status.get("planning", ())):
            rows += wrapped(room, "Another plan is being written.", "dim")
        else:
            for provider in issue["plan_with"]:
                work = partial(start_plan, provider, workspace, named, triaged)
                label = f"Plan with {AGENTS[provider]}, {target}"
                start = partial(self._start, label, work, self._finished)
                line = phrase(room, ("↳ ", "work"), (f"Plan with {AGENTS[provider]}", "head"))
                rows.append(Row(line, ("plan", provider, named), self._chosen(start)))
        if built := issue.get("built_as"):
            line = phrase(room, ("↳ ", "work"), ("Check it live", "head"), right="an agent does it")
            start = partial(self._start, f"Check it live, {target}", partial(check_live, built))
            rows.append(Row(line, ("check", built), self._chosen(start)))
        rows += self._explain_rows(room, issue)
        if not installed:
            rows += wrapped(room, "No agent is prepared to investigate.", "dim")
        for provider in installed:
            rows += self._agent_rows(
                room, "Investigate", target, workspace, provider, named, "list"
            )
        return rows + self._github_rows(room, issue)

    def _chosen(self, start):
        """`start`, after which the main screen shows how it goes; a popup stays to say it."""
        if self.starting:
            return None

        def begin():
            if self.clock() - self.asked_at < TWICE_SECONDS:
                return  # the Enter that opened the card, or one from before it was read
            if not self.pick:
                del self.views[1:]
            start()

        return begin

    def _under(self, view: View) -> dict | None:
        """The issue on the selected row of the list, or its first."""
        found = issue_list.matching(view.data or [], view.typed, view.only, view.attention)
        key = view.selected
        same = (i for i in found if ("issue", i["repository"], i["number"]) == key)
        return next(same, None) if key or view.lost else next(iter(found), None)

    def _repositories(self, view: View) -> list[str]:
        return sorted({issue["repository"] for issue in view.data or ()}, key=str.casefold)

    def _repo_names(self, view: View) -> dict[str, str]:
        """Include the owner when two configured repositories share a name."""
        short = {name: name.rpartition("/")[2] for name in self._repositories(view)}
        counts = Counter(short.values())
        return {name: leaf if counts[leaf] == 1 else name for name, leaf in short.items()}

    def _find(self, view: View, key: str) -> bool:
        """A key on the list, where letters are only typed; False when it asks to leave."""
        if key == "enter" and view.loading:
            self.notice = "Wait for the current issue list."
            return True
        if key in ("up", "down", "enter"):
            self._move(-1 if key == "up" else 1) if key != "enter" else self._enter()
            return True
        if key == "escape" and not view.typed:
            if len(self.views) == 1:
                return False
            self.views.pop()
            return True
        if key == "\x06":  # Ctrl+F; printable letters belong to search
            groups = ["", *issue_list.GROUPS]
            view.attention = groups[(groups.index(view.attention) + 1) % len(groups)]
        elif key in ("\t", "right", "left"):
            every = ["", *self._repositories(view)]
            view.only = every[(every.index(view.only) + (-1 if key == "left" else 1)) % len(every)]
        elif key == "escape":
            view.typed = ""
        elif key == "backspace":
            view.typed = view.typed[:-1]
        elif len(key) == 1 and key.isprintable():
            view.typed += key
        view.selected, view.lost, view.top, view.pinned = None, False, 0, True
        if first := self._under(view):  # so that Enter right after typing means the first match
            view.selected = ("issue", first["repository"], first["number"])
        return True

    def _menu_rows(
        self, room, menu, target, workspace, installed, issue=None, chosen=""
    ) -> list[Row]:
        """One action, which opens to the agents that can do it."""
        opened = menu in self.menus
        parts = (f"{'▾' if opened else '▸'} ", "work"), (menu, "head")
        line = phrase(room, *parts, right=target, tail="dim")
        rows = [Row(line, ("menu", menu), partial(self._toggle, menu), enters=not opened)]
        for provider in installed if opened else ():
            rows += self._agent_rows(room, menu, target, workspace, provider, issue, chosen)
        return rows

    def _agent_rows(self, room, menu, target, workspace, provider, issue, chosen="") -> list[Row]:
        """What starts one assignment. Past a limit it is another row, so that a limit that comes
        up under the cursor is never passed by a key meant for the plain one."""
        status, agent = self._status() or {}, AGENTS[provider]
        # `chosen` is where the operator named the issue: "again" on its run, or "list", where no
        # menu stands above the agents to say what they would do.
        before, verb = ("↳ ", f"{menu} with ") if chosen == "list" else ("  ↳ ", "")
        if self._busy(provider):
            return [Row(fit(room, f"{before}{verb}{agent}", "conversation open", "dim"))]
        held = limits_on(status, provider)
        if held:
            name = f"Review {agent} limit"
            hint = ", ".join(map(limit_word, held))
        else:
            name = (verb or ("Run " if issue else "")) + agent
            hint = COMPANIES[provider] if issue else ""
        key = ("start", workspace, provider, issue, bool(held))
        mode = " limit review" if held else ""
        label = f"{menu} with {agent}{mode}, {target}"
        how = {"any_open": True} if chosen else {}
        start = partial(self._begin, label, provider, workspace, issue, **how)
        start = self._chosen(start) if chosen == "list" else start
        space = room - cells(before + name) - 1
        if hint == "Daily usage unknown" and space < cells(hint):
            hint = "Usage unknown"
        hint = shorten(hint, space)
        line = phrase(
            room, (before, "work"), (name, "head"), right=hint, tail="need" if held else "dim"
        )
        return [Row(line, key, None if self.starting else start)]

    def _update_row(self, room: int, provider: str, has: str, newest: str) -> Row:
        """What installs a newer client in the agent's guest."""
        verb = f"Update {AGENTS[provider]}"
        work = partial(update_client, provider, newest)
        return Row(
            action_line(room, verb, f"{has} → {newest}"),
            ("update", provider, newest),
            None if self.starting else partial(self._start, f"{verb} {newest}", work),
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
            line = fit(room, issue_name(upcoming), step_word(upcoming["step"]))
            its = upcoming["repository"], upcoming["number"]
            act = partial(self._open, self._issue_view(*its))
            rows.append(Row(line._replace(tail="next"), ("next", *its), act, enters=True))
        else:
            rows.append(Row(Line("no next issue", style="dim")))
        counts = (f"{count} {step_word(step)}" for step, count in found["by_step"].items())
        return rows + wrapped(room, " · ".join(counts), "dim")

    def _to_plan_rows(self, room: int) -> list[Row]:
        """The triaged issues that wait for a plan. Nothing is stopped by them, so they are quiet."""
        spoken = self._speaking() | self.spoken
        found = [
            issue
            for issue in ((self.queue or {}).get("queue") or {}).get("to_plan", ())
            if (issue["repository"], f"#{issue['number']}") not in spoken
        ]
        opened, rows = TO_PLAN in self.folded, []
        for issue in found if opened else found[:FEW]:
            its = issue["repository"], issue["number"]
            act = partial(self._open, self._issue_view(*its))
            line = fit(room, f"#{issue['number']}  {triage_consent.inert(issue['title'])}")
            rows.append(Row(line, ("to-plan", *its), act, enters=True))
            effort = f"{issue['effort']} effort" if issue["effort"] else "no effort set"
            said = f"   {its[0].rpartition('/')[2]} · {effort}"
            rows.append(Row(fit(room, said, "", "dim")))
        if len(found) > FEW:
            said = "▾ show fewer" if opened else f"▸ {len(found) - FEW} more"
            fold = partial(self._fold, TO_PLAN)
            rows.append(Row(Line(said, style="dim"), ("all-to-plan",), fold, enters=not opened))
        return section(room, "Ready to plan", "dim", rows, str(len(found)))

    def _need_name(self, item: dict) -> str:
        if item["kind"] == "held_slot":
            holds = {hold["reservation_id"]: hold for hold in self._holds()}
            hold = holds.get(item["reservation_id"])
            return issue_name(hold) if hold else str(item["project"])
        if item["plan"]:
            return " · ".join(filter(None, (item["plan"], item["ticket"])))
        return f"{str(item['project']).rpartition('/')[2]} {item['ticket'] or ''}".strip()

    def _need_row(self, line: Line, item: dict) -> Row:
        """The first row of what asks for the operator, and what Enter opens for it."""
        kind, run = item["kind"], self._job(item.get("assignment_id") or "")
        if run and kind == overview.QUESTION and not run.get("open_asks"):
            view = View("team", (job_name(run), run["assignment_id"]))
            key = ("asked", run["assignment_id"], item["question"])
            return Row(line, key, partial(self._open, view), enters=True)
        if run:
            return self._run_row(run, line)
        if kind == attention.PAUSED:
            its = item["project"], int(item["ticket"][1:])
            act = partial(self._open, self._issue_view(*its))
            return Row(line, ("paused", *its), act, enters=True)
        # Held by the repository: a project's name can pass to another one that shares a folder.
        for project in self._projects():
            if project["name"] == item["project"] and self._plan(project["repo"], item["plan"]):
                act = partial(self._open, View("plan", (project["repo"], item["plan"])))
                key = ("need", project["repo"], kind, self._need_name(item))
                return Row(line, key, act, enters=True)
        return Row(line)

    def _project_rows(self, room: int) -> list[Row]:
        if not self._projects():
            return [Row(Line()), Row(Line("no active plans", style="dim"))]
        total = sum(len(project["plans"]) for project in self._projects())
        rows, opened = heading(room, "Plans", str(total)), False
        for project in self._projects():
            repo, plans = project["repo"], project["plans"]
            folded = repo in self.folded
            title = fit(
                room,
                f"{'▸' if folded else '▾'} {project['name']}",
                str(len(plans)) if folded else "",
                "dim",
            )
            # Folded projects stand together as a list; an open one keeps its plans apart.
            rows += [Row(Line())] if opened else []
            rows.append(Row(title, ("project", repo), partial(self._fold, repo), enters=folded))
            opened = not folded
            if not folded:
                rows += [row for plan in plans for row in self._plan_row(room, project, plan)]
        return rows

    def _plan_row(self, room: int, project: dict, plan: dict) -> list[Row]:
        """One line for a plan; a second one, for its lead and its time, while it is driven."""
        needs = self._needs_of(project["name"], plan)
        key = (project["repo"], plan["slug"])
        named = (("plan", *key), partial(self._open, View("plan", key)), True)
        count = progress(plan)
        if driven(plan):
            style = "need" if needs else "next"
            line = phrase(room, ("● ", style), (plan["slug"], "head"), right=count)
            rows = [Row(line, *named), Row(self._running_line(room, plan, needs))]
            return rows + self._worker_rows(room, key, plan)
        mark, style = "○", ""
        if plan.get("error"):
            mark, style = "✕", "bad"
        elif needs or plan.get("awaiting_merge"):
            mark, style = "!", "need"
        state = f"{plan_word(plan)} {count}".strip()
        return [Row(fit(room, f"{mark} {plan['slug']}", state, style), *named)]

    def _worker_rows(self, room: int, key: tuple, plan: dict) -> list[Row]:
        """The plan's live workers, each on a branch under its lead."""
        rows, workers = [], live_agents(plan)
        for left, worker in zip(range(len(workers) - 1, -1, -1), workers):
            name, address = worker["name"], worker["address"]
            mark, word, style = WORKERS.get(worker["status"], ("●", "", "dim"))
            branch = (f"  {'├' if left else '└'} ", "dim")
            does = f"{worker['ticket']} {worker['step']}"
            said = [(f"  {word}", style)] if word else []
            taken = lasted(worker["since"], self.clock())
            line = phrase(room, branch, (f"{mark} ", style), (does, ""), *said, right=taken)
            view = View("worker", (name, address), top=None)
            opened = partial(self._open, view)
            rows.append(Row(line._replace(tail="dim"), ("agent", *key, name), opened, enters=True))
        return rows

    def _needs_of(self, project: str, plan: dict) -> list[dict]:
        return [
            item
            for item in self._needs()
            if item["project"] == project and item["plan"] == plan["slug"]
        ]

    def _running_line(self, room: int, plan: dict, needs: list) -> Line:
        now = self.clock()
        kind = needs[0]["kind"] if needs else None
        merges = len(plan.get("awaiting_merge") or ())
        lead = lead_parts(plan, now)
        # The rows below name the agents; with no lead to speak of, their count is what the line says.
        words = [NEEDS.get(kind, kind) if kind else "" if lead else agents_word(plan)]
        yours = ((plan.get("tickets") or {}).get("by_state") or {}).get("needs you", 0)
        if yours and not kind:
            words.append(f"{yours} step{'s' * (yours > 1)} for you")
        words += [f"{merges} to merge"] if merges else []
        said = " · ".join(filter(None, words))
        rest = [(" · " if lead else "", "dim"), (said, "dim")] if said else []
        return phrase(room, ("  ", ""), *lead, *rest, right=lasted(plan["started_at"], now))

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
            rows.append(
                Row(line, ("unread",), partial(self._page, self._unread, "markdown"), enters=True)
            )
        return rows

    def _unread(self) -> str:
        """Each checkout that cannot be read, with its reason."""
        errors = [error for error in (self.answer or {})["errors"] if error["checkout"]]
        lines = [f"- `{error['checkout']}` {error['reason']}\n" for error in errors]
        return "\n".join(["# Not read\n", *lines])

    def _plan_rows(self, view: View, room: int) -> list[Row]:
        found = self._plan(*view.target)
        if found is None:
            return wrapped(room, "This plan is no longer listed. Press esc to go back.", "need")
        project, plan = found
        rows = self._plan_card(room, view.target[0], project, plan)
        if error := plan.get("error"):
            rows += wrapped(room, error["message"], "bad")
        for agent in live_agents(plan):
            name, address = agent["name"], agent["address"]
            rows.append(
                Row(
                    fit(room, f"● {name}", agent.get("status") or "live", "next"),
                    ("worker", name, address),
                    partial(self._open, View("worker", (name, address), top=None)),
                    enters=True,
                )
            )
        for held in plan.get("awaiting_merge", ()):
            merged = self.pulls.get(held["pr"], {}).get("state") == "MERGED"
            said, style = ("✓ {} merged", "ok") if merged else ("! {} to merge", "need")
            rows.append(Row(fit(room, said.format(held["ticket"]), number_of(held["pr"]), style)))
        if view.failure:
            rows += wrapped(room, f"tickets not read: {view.failure}", "need")
        if view.data is None:
            if view.loading:
                rows.append(Row(Line("loading the tickets…", style="dim")))
            return rows
        return rows + ticket_rows(room, view.data, self.clock())

    def _plan_card(self, room: int, repo: str, project: str, plan: dict) -> list[Row]:
        inner, now, needs = room - 4, self.clock(), self._needs_of(project, plan)
        level = needs[0]["level"] if needs else attention.NOTHING
        waits = "needs you" if level == attention.URGENT else "ready for you"
        said = waits if needs else "running" if driven(plan) else plan_word(plan)
        title = fit(inner, f"‹ {plan['slug']}", said, "head")
        rows = []
        if driven(plan) and (lead := lead_parts(plan, now)):
            rows.append(Row(phrase(inner, *lead, right=agents_word(plan), tail="dim")))
        rows += [Row(bar(inner, plan))] if plan.get("tickets") else []
        if taken := lasted(plan.get("started_at"), ended(plan.get("finished_at"), now)):
            rows.append(Row(phrase(inner, ("Total time", "dim"), right=taken, tail="head")))
        tail = LEVELS.get(level) or ("next" if driven(plan) else "dim")
        at = Path(plan["path"])
        read = [
            self._read_row(inner, what, path.name, partial(path.read_text, "utf-8"), language)
            for what, path, language in (
                ("brief", at.with_name("brief.md"), "markdown"),
                ("plan", at, "yaml" if at.suffix == ".yaml" else "markdown"),
            )
        ]
        does = self._plan_does(inner, repo, plan, needs)
        actions = section(inner, "Actions", "work", [*does, *read], "Enter to run")
        edge = LEVELS.get(level, "dim")
        what = self._plan_waits(inner, repo, plan, needs)
        return card(room, title._replace(tail=tail), rows, what, actions, edge=edge)

    def _plan_waits(self, room: int, repo: str, plan: dict, needs: list[dict]) -> list[Row]:
        """What the operator can do about each thing that waits, and what speaks against a merge."""
        rows = []
        for held in plan.get("awaiting_merge", ()):
            seen = self.pulls.get(held["pr"])
            if seen == {}:
                rows += wrapped(room, f"GitHub didn't answer about {number_of(held['pr'])}.", "dim")
            elif seen and seen.get("holds") and seen["state"] == "OPEN":
                says = triage_consent.inert(f"{number_of(held['pr'])} says: {seen['holds']}")
                rows += wrapped(room, says, "bad")
        for need in needs:
            rows += wrapped(room, to_do(plan, need, repo, self.pulls))
        if not needs and pulls_of(plan):  # nothing else stops it, so nobody has to be told
            rows += wrapped(room, merges(plan, self.pulls, ""))
        return section(room, "→ What to do", "next", rows) if rows else []

    def _plan_does(self, room: int, repo: str, plan: dict, needs: list[dict]) -> list[Row]:
        """What can be opened of a plan that is driven outside Dispatcher, which only watches it."""
        rows, lead = [], plan.get("lead") or {}
        if driven(plan) and lead.get("state") in REACHED:
            target = ("attach", lead["address"], lead.get("name") or lead["address"])
            line, act = action_line(room, "Open its lead", BACK), partial(self._foreground, *target)
            rows.append(Row(line, target, act, enters=True))
        for held in plan.get("awaiting_merge", ()):
            if PULL.fullmatch(url := held["pr"] or ""):
                line = action_line(room, f"Open {number_of(url)} on GitHub", held["ticket"])
                act = partial(self._act, GITHUB, partial(open_issue, url))
                rows.append(Row(line, ("github", url), act))
        of = {
            "repository": Path(repo).name,
            "number": plan["slug"],
            "explains": plan.get("explains"),
            "driven": plan,
        }
        return rows + self._explain_rows(room, of, needs)

    def _triage_rows(self, view: View, room: int) -> list[Row]:
        inner, report = room - 4, view.data
        safe = [Row(Line("Read-only · nothing is sent to Claude", style="dim"))]
        picked = view.picked
        if not view.loading and report and (found := report["candidate"]):
            picked = (found["repository"], found["number"])
        name = issue_name({"repository": picked[0], "number": picked[1]}) if picked else ""
        title = fit(inner, "Triage", name, "head")._replace(tail="next")
        if view.loading:
            done, now, later = ("✓ ", "ok", "dim"), ("● ", "need", ""), ("○ ", "dim", "dim")
            marks = (done, now) if picked else (now, later)
            names = ("Pick the next issue to triage", "Read its thread, code and duplicates")
            under_way = [
                Row(phrase(inner, (mark, colour), (name, style)))
                for (mark, colour, style), name in zip(marks, names)
            ]
            return card(room, title, under_way, edge="dim") + safe
        if view.failure:
            why = section(inner, "! Watch out", "bad", wrapped(inner, view.failure))
            again = section(inner, "→ Next", "next", steps(inner, ("Press g", "to try again")))
            return card(room, title, why, again, edge="need") + safe
        if report is None:
            return []
        if report["candidate"] is None:
            nothing = section(inner, "✓ Result", "ok", [Row(Line("No issue waits for triage"))])
            return card(room, title, nothing, edge="dim") + safe
        return self._report_rows(room, title, report) + safe + evidence_rows(room, report)

    def _report_rows(self, room: int, title: Line, report: dict) -> list[Row]:
        inner = room - 4
        provider = (self._status() or {}).get("providers", {}).get("claude-code", {})
        quota = provider.get("quota") or {}
        code, duplicates = len(report["code"]), len(report["duplicates"])
        results = [
            "Issue thread collected" if report["thread"] == "included" else "",
            f"{code} code excerpt{'s' * (code > 1)} collected" if code else "",
            f"{duplicates} possible duplicate{'s' * (duplicates > 1)} found" if duplicates else "",
            "No duplicate issue found" if report["no_duplicate_found"] else "",
        ]
        result = [row for text in results if text for row in wrapped(inner, text)]
        warned = [row for text in triage_warnings(report, quota) for row in wrapped(inner, text)]
        return card(
            room,
            title,
            section(inner, "✓ Result", "ok", result),
            section(inner, "! Watch out", "bad", warned),
            section(inner, "→ Next", "next", steps(inner, *triage_actions(report, quota))),
            edge="need",
        )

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

    def _layout(self, *, drawing=False) -> tuple[list[Line], list[Row], list[Line], int]:
        """(head, body rows, foot, rows of the body in sight) at the size last drawn."""
        width, height = self.size
        room = max(min(width, WIDTH) - 2, 6)  # a card needs its borders and a cell between them
        view = self.views[-1]
        head = self._head(view, room)
        foot = self._foot(room, height)
        rows = self._rows(view, room)
        if drawing:
            self.previewed = None
            if view.selected is None and not view.lost:
                # Neither GitHub nor Explain is what Enter does first: a run's own action may come later.
                keys = (row.key for row in rows if row.open and row.key)
                view.selected = next(
                    (key for key in keys if key[0] not in ("github", "explain")), None
                )
        key = view.selected
        if key and key[0] == "start" and (key[3] or key[4]):
            at = self._found(view, rows)
            if at is not None and rows[at].open:
                scope = consequence(room, view, key, limits_on(self._status() or {}, key[2]))
                if len(head) + len(scope) + len(foot) >= height or width < 8:
                    self.previewed = None
                    scope = [fit(room, "Resize to see what Enter does", style="need")]
                elif drawing:
                    self.previewed = key
                if key != self.previewed:
                    rows[at] = rows[at]._replace(open=None)
                foot = scope + foot
        return head, rows, foot, max(height - len(head) - len(foot), 1)

    def _head(self, view: View, room: int) -> list[Line]:
        if view.kind in ("main", "triage", "plan"):
            return []  # their card carries the title, and scrolls with what it holds
        if view.kind == "issues":
            return self._find_head(view, room)
        if view.kind == "history":
            return self._history_head(view, room)
        return [fit(room, f"‹ {view.target[0]}", "", "head"), Line()]

    def _find_head(self, view: View, room: int) -> list[Line]:
        typed = (
            (view.typed, "head"),
            ("▏", "work"),
            ("" if view.typed else "number or words", "dim"),
        )
        parts, issues = [], view.data or []
        counts = Counter(
            i["repository"]
            for i in issues
            if not view.attention or issue_list.attention(i) == view.attention
        )
        for name, label in {"": "all", **self._repo_names(view)}.items():
            count = counts[name] if name else sum(counts.values())
            style = "work head" if name == view.only else "dim"
            parts += [(f"{label} {count}", style), ("   ", "")]
        if view.only and sum(cells(name) for name, _ in parts) > room:
            parts = [(f"{view.only} · {counts[view.only]}", "work head")]
        filters = [("[^F] ", "work head")]
        for group, label in zip(
            ("", *issue_list.GROUPS), ("All", "Decide", "Review", "Indep.", "Unset"), strict=True
        ):
            filters.append(
                (f"[{label}] ", "work head") if group == view.attention else (label + " ", "dim")
            )
        if room < 38:
            filters = [("[^F] ", "work head"), (view.attention or "All attention", "head")]
        return [
            fit(room, "Choose an issue", "refreshing…" if view.loading else "", "head"),
            phrase(room, ("> ", "work head"), *typed),
            phrase(room, *(parts if issues else [])),
            phrase(room, *filters),
        ]

    def _find_foot(self, view: View, room: int, height: int) -> list[Line]:
        """Reserve a stable preview below the list unless it fits beside it."""
        if self.size[0] >= SIDE_PREVIEW or height < 17:
            return []
        issue = self._under(view)
        if not issue:
            return []
        most = min(9, height // 3)
        told = [row.line for row in self._told(room, issue, most)]
        edge = Line("─" * room, style="dim")
        return [edge, *told, *[Line()] * (most - len(told)), edge]

    def side_preview(self) -> list[Line]:
        width, height = self.size
        view = self.views[-1]
        if view.kind != "issues" or width < SIDE_PREVIEW or height < 1:
            return []
        issue = self._under(view)
        if not issue:
            return []
        return [row.line for row in self._told(min(WIDTH, width - WIDTH - 4), issue, height)]

    def _messages(self):
        for outcome in self.outcomes:
            yield outcome["text"], outcome["failed"]
        if self.notice:
            yield self.notice, True
        if self.failure:
            yield f"overview failed: {self.failure} — press g to retry", True

    def _foot(self, room: int, height: int) -> list[Line]:
        hint = "[^E] Details" if self.views[-1].kind == "issues" else "[?] Details"
        said = [
            row
            for text, failed in self._messages()
            for row in message_rows(room, text, failed, hint)
        ]
        # Always there, so that a read starting or ending moves no other line.
        reading = "loading the overview…" if self.loading or self.again else ""
        kind = self.views[-1].kind
        hints = [hint for _, hint, _ in self._offered().values()]
        if kind == "main" and self._workspace():
            hints += ["t triage", "i issues"]
        if kind == "main" and self._status():
            hints.append("h history")
        keys = {
            "main": ("↑↓ move", "→ open", "← fold", "g refresh", "q quit"),
            "plan": ("↑↓ move", "→ open", "← back", "q quit"),
            "worker": ("↑↓ scroll", "← back", "q quit"),
            "run": ("↑↓ move", "→ open", "← back", "q quit"),
            "team": ("↑↓ move", "← back", "q quit"),
            "planned": ("↑↓ move", "← back", "q quit"),
            "ask": ("↑↓ move", "↵ choose", "← later", "q quit"),
            "triage": ("↑↓ move", "g again", "← back", "q quit"),
            "history": ("↑↓ move", "↵ open", "/ search", "← back", "q quit"),
            "issues": ("↑↓ move", "tab repo", "↵ choose", "esc back"),
            "issue": ("↑↓ move", "↵ choose", "← back", "q quit"),
        }[kind]
        if kind == "issues":
            view = self.views[-1]
            messages = said[: max(height // 2, 1)]
            return [
                *(row.line for row in messages),
                *self._find_foot(view, room, height - len(messages)),
                keys_line(room, *keys),
            ]
        # A narrow screen gives the commands that need a workspace a line of their own.
        lines = [hints[:3], hints[3:]] if cells("".join(hints)) + 4 * len(hints) > room else [hints]
        return [
            *(row.line for row in said[: max(height // 2, 1)]),
            Line(reading, style="dim"),
            *(keys_line(room, *line, controls=True) for line in lines if line),
            keys_line(room, *keys),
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
        head, rows, foot, room = self._layout(drawing=True)
        view = self.views[-1]
        at = self._found(view, rows)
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
        types = self.views[-1].kind == "issues" or self.views[-1].finding
        if key == "\x05" or (key == "?" and not types):
            details = "\n\n".join(text for text, failed in self._messages() if failed)
            if details:
                self._page(lambda: details, "txt")
            return True
        self.notice = ""
        if self.views[-1].kind == "issues":
            return self._find(self.views[-1], key)
        if self.views[-1].kind == "history" and self._search(self.views[-1], key):
            return True
        if key == "q":
            return False
        if key in ("up", "down"):
            self._move(-1 if key == "up" else 1)
        elif key in ("enter", "right"):
            self._enter(only_more=key == "right")
        elif key in ("escape", "left") and len(self.views) > 1:
            self.views.pop()
        elif key == "left":
            self._leave()
        elif key == "g":
            self.refresh(queue=True)
        elif key in self._offered():
            label, _, work = self._offered()[key]
            self._act(label, work)
        else:
            self._go_to(key)
        return True

    def _go_to(self, key: str) -> None:
        """The key that opens a screen of its own."""
        kind, workspace = self.views[-1].kind, self._workspace()
        if key == "h" and kind == "main":
            self._open(View("history"))
        elif key == "t" and len(self.views) == 1 and workspace:
            self._open(View("triage", (workspace,)))
        elif key == "i" and kind in ("main", "triage") and workspace:
            self._open(View("issues"))

    def _enter(self, only_more: bool = False) -> None:
        row = self._selected_row()
        if row and row.open and (row.enters or not only_more):
            row.open()

    def _selected_row(self) -> Row | None:
        """The row a key acts on; None when it is gone, or out of sight and only brought back."""
        _, rows, _, room = self._layout()
        view = self.views[-1]
        at = self._found(view, rows)
        if view.lost:
            self.notice = "That row is gone, so nothing ran. Move to select another."
        elif at is not None and view.top is not None and not view.top <= at < view.top + room:
            view.pinned = True  # never act on a row that is out of sight
        elif at is not None:
            return rows[at]
        return None

    def _leave(self) -> None:
        """Left on the main screen: from a worker to its plan, from a plan to its project, and an
        open project folds."""
        row = self._selected_row()
        kind, *named = row.key if row and row.key else (None,)
        if kind == "agent":
            self.views[-1].selected, self.views[-1].pinned = ("plan", *named[:2]), True
        elif kind == "plan":
            self.views[-1].selected, self.views[-1].pinned = ("project", named[0]), True
        elif kind == "project" and named[0] not in self.folded:
            self._fold(named[0])
        elif kind == "all-to-plan" and TO_PLAN in self.folded:
            self._fold(TO_PLAN)
        elif kind == "menu" and named[0] in self.menus:
            self._toggle(named[0])
        elif kind == "start":
            menu = "Investigate" if named[2] else "Check"
            self._toggle(menu)
            self.views[-1].selected, self.views[-1].pinned = ("menu", menu), True

    def _toggle(self, menu: str) -> None:
        self.menus ^= {menu}

    def _fold(self, repo: str) -> None:
        """Folds what is open or opens what is folded, and keeps that for the next start."""
        opened = repo in self.folded
        kept = self._kept_folds()
        self._keep_folds(kept - {repo} if opened else kept | {repo})

    def _clear(self, names: set[str]) -> None:
        """Take finished issues off the main screen. Nothing of them is removed: History has them."""
        self._keep_folds(self._kept_folds() | names)
        self.views[-1].selected, self.views[-1].pinned = ("history",), True

    def _leave_failed(self, name: str) -> None:
        """Take one failed triage off what needs the operator; it still opens from what is over."""
        self._keep_folds(self._kept_folds() | {name})
        self.views.pop()
        self._report()

    def _kept_folds(self) -> set[str]:
        """What is folded now, with what another open screen kept since this one started."""
        if self.folds:
            with contextlib.suppress(OSError, ValueError, TypeError):
                return set(json.loads(self.folds.read_text(encoding="utf-8")))
        return self.folded

    def _keep_folds(self, folded: set[str]) -> None:
        self.folded = folded
        if self.folds:
            try:
                self.folds.parent.mkdir(parents=True, exist_ok=True)
                self.folds.write_text(json.dumps(sorted(self.folded)), encoding="utf-8")
            except OSError as error:
                self.notice = f"This lasts only until you leave: {error.strerror} ({self.folds})"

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
    curses.KEY_LEFT: "left",
    curses.KEY_RIGHT: "right",
    curses.KEY_ENTER: "enter",
    curses.KEY_BACKSPACE: "backspace",
    127: "backspace",
    8: "backspace",
    10: "enter",
    13: "enter",
    27: "escape",
}


def palette() -> dict[str, int]:
    curses.use_default_colors()
    colours = {
        "work": curses.COLOR_CYAN,
        "need": curses.COLOR_YELLOW,
        "ok": curses.COLOR_GREEN,
        "next": curses.COLOR_BLUE,
        "bad": curses.COLOR_RED,
    }
    styles = {"": 0, "dim": curses.A_DIM, "head": curses.A_BOLD}
    styles["dim head"] = curses.A_DIM | curses.A_BOLD
    for number, (style, colour) in enumerate(colours.items(), 1):
        curses.init_pair(number, colour, -1)
        styles[style] = curses.color_pair(number)
        styles[f"{style} head"] = styles[style] | curses.A_BOLD
    curses.init_pair(len(colours) + 1, curses.COLOR_WHITE, curses.COLOR_RED)
    styles["alert"] = curses.color_pair(len(colours) + 1) | curses.A_BOLD
    return styles


def draw(window, screen: Screen, styles: dict[str, int]) -> None:
    height, width = window.getmaxyx()
    end = min(width, WIDTH) - 1
    window.erase()
    for y, line in enumerate(screen.frame(width, height)):
        attr = styles[line.style] | (curses.A_REVERSE if line.selected else 0)
        inset = 2 if line.edge else 0
        # A terminal too narrow or short for a row loses that row, not the screen.
        with contextlib.suppress(curses.error):
            if line.edge:
                window.addstr(y, 1, "│", styles[line.edge])
                window.addstr(y, end - 1, "│", styles[line.edge])
            if line.selected:
                window.addstr(y, inset, " " * (end - 2 * inset), attr)
            window.addstr(y, 1 + inset, line.left, attr)
            # A selected row is one colour throughout, so that it reads as one thing.
            for start, stop, style in () if line.selected else line.spans:
                at = 1 + inset + cells(line.left[:start])
                window.addstr(y, at, line.left[start:stop], styles[style])
            if line.right:
                tail = attr if line.selected or not line.tail else styles[line.tail]
                window.addstr(y, end - inset - cells(line.right), line.right, tail)
    for y, line in enumerate(screen.side_preview()):
        with contextlib.suppress(curses.error):
            window.addstr(y, WIDTH, "│", styles["dim"])
            window.addstr(y, WIDTH + 2, line.left, styles[line.style])
            if line.right:
                window.addstr(
                    y,
                    min(width - 2, WIDTH * 2 + 2) - cells(line.right),
                    line.right,
                    styles[line.tail],
                )
    window.refresh()


def loop(window, screen: Screen, results: queue.SimpleQueue) -> None:
    styles = palette()
    with contextlib.suppress(curses.error):
        curses.curs_set(0)
    curses.set_escdelay(50)
    window.timeout(40)
    screen.refresh(queue=True)
    while True:
        while not results.empty():
            done, result, error = results.get()
            done(result, error)
        screen.tick(time.monotonic())
        draw(window, screen, styles)
        # Deliver background work promptly without redrawing an idle terminal at 25 fps.
        redraw = time.monotonic() + STEP_SECONDS
        if not screen.reading_runs:
            redraw = min(redraw, screen.runs_due)
        while (key := window.getch()) == -1:
            if screen.over or not results.empty() or time.monotonic() >= redraw:
                break
        if key == curses.KEY_RESIZE:
            window.clear()
        elif key != -1:
            name = KEYS.get(key) or (chr(key) if key < 256 else "")
            if not screen.press(name):
                return
        if screen.over:
            return


def run(debug: bool = False, pick: bool = False) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(NO_TERMINAL, file=sys.stderr)
        return 2
    results: queue.SimpleQueue = queue.SimpleQueue()
    terminal = partial(os.write, sys.stdout.fileno())
    if pick:  # Herdr already lists the Dispatcher; a popup beside it is not another one
        terminal = lambda _said: None  # noqa: E731
    screen = Screen(
        background(results), terminal, folds=attention.folds_path(), debug=debug, pick=pick
    )
    try:
        try:
            with triage_terminal.undisturbed():
                curses.wrapper(loop, screen, results)
        finally:
            screen.close()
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
