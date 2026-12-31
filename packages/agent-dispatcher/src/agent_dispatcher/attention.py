"""How loudly each thing asks for the operator: the one rule of every screen and channel.

- urgent: work cannot go on without the operator. An agent asks, a run failed, an issue is paused for
  their decision, or a check saw that what went live does not work. Herdr alerts.
- high: something is ready for them, and nothing is stopped. Herdr says so once, more quietly.
- medium: an agent works. It shows on the screen, where it moves.
- nothing: it is over, or it only informs.

A channel takes `level`, `word` and `says` from here, and tells the operator of each `event` once.
"""

import contextlib
import json
import os
from pathlib import Path

from . import overview, plan_concerns, triage_consent

URGENT, HIGH, MEDIUM, NOTHING = "urgent", "high", "medium", "nothing"
RANK = {URGENT: 3, HIGH: 2, MEDIUM: 1, NOTHING: 0}
# What a program tells its terminal at each level (OSC 7501), which is how Herdr sorts its Inbox:
# needs you, done, working, idle. There `done` is a result that the operator has not seen yet.
REPORTS = {URGENT: "blocked", HIGH: "done", MEDIUM: "working", NOTHING: "idle"}
RUNS = {"planning": "Plan", "building": "Build"}
PAUSED = "issue_paused"
CLEARED = "cleared "  # and the run, once the operator took it off the list
# And the run, once the operator tidied it off the main screen. It silences nothing.
TIDIED = "tidied "
# What each kind says where nothing of its run says more: its word, and what holds it up.
SAID = {
    "driver_gone": ("driver stopped", "Its driver stopped, and its lead did not restart it."),
    overview.LEFT: ("to finish", "Its agents are done. Its lead finishes it once it is merged."),
    "lead_pending": ("decision", "Its lead stopped without answering a question."),
    "needs_you": ("asks you", "This step is yours, and the others wait for it."),
    "held_slot": ("held slot", "A run that is gone still holds a place."),
    "triage_approval": ("approve start", "It starts once you approve what it sends."),
    "triage_blocked": ("blocked", "It ended, and its place could not be freed."),
    overview.NOT_LIVE: ("not live", "It was merged, but GitHub says that it did not go live."),
    PAUSED: ("your decision", "It is paused until you decide. Its Next step has the question."),
}


def folds_path() -> Path:
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return root / "agent-dispatcher" / "tui-folded.json"


def read_folds(path: Path) -> set[str]:
    """What the operator left folded or cleared; nothing when nothing readable was kept."""
    try:
        return set(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return set()


def read_told(path: Path) -> dict[str, str]:
    """The events the operator already heard of, each with how loudly; none when unreadable."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {e: n for e, n in found.items() if n in RANK} if isinstance(found, dict) else {}


def keep_told(path: Path, told: dict[str, str]) -> None:
    """A screen opened later says none of these again. Unwritten, it does."""
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(told, sort_keys=True), encoding="utf-8")


def cleared(path: Path | None = None) -> set[str]:
    return {name for name in read_folds(path or folds_path()) if name.startswith(CLEARED)}


def runs(status: dict) -> list[dict]:
    """Every run the dispatcher lists, of all three steps."""
    return [
        *status.get("interactive_jobs", ()),
        *status.get("planning", ()),
        *status.get("building", ()),
    ]


def step(run: dict) -> str:
    return RUNS.get(run["assignment_id"].partition("-")[0], "Triage")


def rated(needs, status: dict, paused=(), cleared=frozenset()) -> list[dict]:
    """What asks for the operator, each with its level: the urgent first, then the oldest.

    `paused` are the issues that wait for their decision, `cleared` the runs they took off the list."""
    known, found = {run["assignment_id"]: run for run in runs(status)}, []
    for each in needs:
        run = known.get(each.get("assignment_id"))
        if each["kind"] == overview.FAILED and CLEARED + each["assignment_id"] in cleared:
            continue
        if each["kind"] == overview.PLANNED and run and run.get("replaced"):
            continue  # it is being planned again
        found.append({**each, **_said(each, run)})
    spoken = speaking(needs, status) | dismissed(status)
    for issue in paused:
        each = overview.need(PAUSED, issue["repository"], ticket=f"#{issue['number']}")
        if (each["project"], each["ticket"]) not in spoken:
            found.append({**each, **_said(each, None)})
    return sorted(found, key=lambda each: (-RANK[each["level"]], each["since"] or "9"))


def speaking(needs, status: dict) -> set[tuple[str, str]]:
    """The issues whose own runs go on or already ask."""
    spoken = {(each["project"], each["ticket"]) for each in needs if each.get("assignment_id")}
    return spoken | {(r["repository"], f"#{r['number']}") for r in runs(status) if goes_on(r)}


def dismissed(status: dict) -> set[tuple[str, str]]:
    """The issues whose latest triage asked for a decision that the operator waved aside here."""
    latest: dict = {}
    for job in status.get("interactive_jobs", ()):  # the newest comes first
        latest.setdefault((job["repository"], f"#{job['number']}"), job)
    return {issue for issue, job in latest.items() if _waved_aside(job)}


def _waved_aside(job: dict) -> bool:
    update = job.get("update") or {}
    settled = update.get("state") == "updated" and not update.get("pending_decision")
    return update.get("state") == "left" or bool(settled and job.get("asks"))


def goes_on(run: dict) -> bool:
    return run.get("live", run["phase"] in overview.RUNNING_PHASES)


def _said(each: dict, run: dict | None) -> dict:
    """The level, the word, the sentence and the lasting name of one thing."""
    kind = each["kind"]
    word, says = SAID.get(kind, (kind, ""))
    level, stage = URGENT, ""
    if kind == overview.QUESTION:
        word, says, stage = "asks you", _question(each, run), each["question"]
    elif kind == overview.FAILED:
        # Its end may be learned later, so a second failure is told by when that try began.
        again = run is not None and step(run) != "Triage"
        word, says = "failed", _failed(run)
        stage = str(run.get("began_at")) if run and again else ""
    elif kind == overview.HELD:
        level, word, says = _result(run)
    elif kind == overview.PLANNED:
        level, word, says = _plan(run)
        stage = str(each["since"])
    elif kind == overview.BUILT:
        level, word, says = _built(run)
        stage = f"{word} {each['since']}"
    elif kind == overview.LEFT:
        level = HIGH
    if each.get("assignment_id"):
        # A triage that died is first blocked and then failed, once its place is free.
        ended = kind in (overview.FAILED, overview.TRIAGE_NEEDS["blocked"])
        name = (each["assignment_id"], "ended" if ended else kind, stage)
    else:
        name = (each["project"], each["plan"], each["ticket"], each["reservation_id"], kind)
        name += () if each["since"] is None else (each["since"],)
    return {
        "level": level,
        "word": word,
        "says": triage_consent.inert(says),
        "run": step(run) if run else "",
        "event": " ".join(str(part) for part in name if part),
    }


def _question(each: dict, run: dict | None) -> str:
    """What the agent asks, in its short form where it has one."""
    board = ((run or {}).get("board") or {}).get("questions", ())
    for asked in (*(run or {}).get("open_asks", ()), *board):
        if asked["id"] == each["question"]:
            return asked["question"]
    return "One of its agents asks you something."


def _failed(run: dict | None) -> str:
    if run is None or step(run) == "Triage":
        return "It ended without a result. Investigate again, or set it aside."
    why = (run.get("note") or "it ended early").strip().rstrip(".")
    return f"{why[:1].upper()}{why[1:]}. Go on, or set it aside."


def _result(run: dict | None) -> tuple[str, str, str]:
    posted = ((run or {}).get("update") or {}).get("pending_decision")
    if not run or not (run.get("asks") or posted):
        return HIGH, "result to approve", ""
    asks = _first(run.get("card"))
    return URGENT, "asks you", asks or "Its result needs your decision."


def _plan(run: dict | None) -> tuple[str, str, str]:
    if run and not plan_concerns.undecided(run):
        return HIGH, "plan to approve", ""
    asks = _first((run or {}).get("card"))
    return URGENT, "asks you", asks or "The plan leaves something for you to decide."


def _first(card: dict | None) -> str:
    """The first question of a card that has no answer yet."""
    if not card:
        return ""
    left = (each for each in card.get("asks", ()) if each["id"] not in card["answers"])
    return next((each["question"] for each in left), "")


def _built(run: dict | None) -> tuple[str, str, str]:
    from . import checking  # which imports modules that import this one

    if not run or not overview.to_check(run):
        return HIGH, "PR conflicts" if run and run.get("clash") else "PR to merge", ""
    how = checking.result(run["after"])
    rows = [
        row for row in (run["after"].get("found") or {}).get("rows", ()) if row["result"] == how
    ]
    if how == checking.FAILS:
        return URGENT, "doesn't work live", f"{rows[0]['short'].rstrip('.')}: it doesn't work live."
    if how == checking.UNSURE:
        return HIGH, f"checked, {len(rows)} left for you", ""
    return HIGH, "works, close it" if how else "check it live", ""
