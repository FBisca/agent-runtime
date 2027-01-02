"""One read-only answer for the operator's screens: the dispatcher's status, what needs the operator
and every repository's active plans.

A repository is on this machine when a live terminal sits in it or a run ledger leads to it. Its plans
are read in every checkout, because a plan being written often exists only in its planning worktree.
Nothing is written and GitHub is never asked.
"""

import contextlib
import json
import os
import re
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from types import SimpleNamespace

from agent_orchestrator import ledger, workbench, workbench_needs
from agent_orchestrator import plan as yaml_plan
from agent_orchestrator.driver.book import ARCHIVE
from agent_orchestrator.driver.state import repo_key, state_layout

from . import controls, triage_terminal

SCHEMA_VERSION = 1
# A repository's directory under the state dir ends with the hash of its git common dir.
REPO_HOME = re.compile(r"-[0-9a-f]{12}$")
# What the lead of a plan acts on. The operator is only asked once the lead stopped without doing so.
# Without its driver a plan whose agents are all done is not stuck: only its merges are left.
LEFT = "merges_left"
LEADS = ("driver_gone", "lead_pending", LEFT)
# What holds a plan up. A plan waiting for approval or its first start is not stuck, a live driver
# gets past its own errors, and the plan's own row says that its file is broken or a merge waits.
STUCK = (*LEADS, "needs_you")
# How long a lead has to pick up what it is asked. Three of four past decisions were answered in it.
LEAD_SECONDS = 120
# An interactive triage job's phases, the same for every provider: healthy work, what waits on the
# operator, and how it ended. The dispatcher's status lists the jobs as `interactive_jobs`.
WORKING_PHASES = ("preparing", "collecting", "investigating")
RUNNING_PHASES = (*WORKING_PHASES, "approval")
TRIAGE_NEEDS = {"approval": "triage_approval", "blocked": "triage_blocked"}
# A proposal that was not applied to its issue, or not wholly, and what each need of a run is called.
HELD = "triage_held"
# A question an agent of a run put to the operator, and waits on.
QUESTION = "run_question"
# A whole plan that waits for the operator.
PLANNED = "plan_ready"
# A built plan whose pull request waits for the operator.
BUILT = "build_ready"
# A run that failed, which goes on only once the operator says so.
FAILED = "run_failed"
# What was merged and, as GitHub says, did not reach the people who use it.
NOT_LIVE = "not_live"
RUN_NEEDS = (*TRIAGE_NEEDS.values(), HELD, QUESTION, PLANNED, BUILT, FAILED, NOT_LIVE)
# The phases of a run that ended by itself or was stopped, with nothing left to settle.
ENDED = ("completed", "failed", "cancelled")
# While in these a job accounts for its own slot. An outcome is published once its supervisor has
# settled, so a slot held past one is a shutdown nobody has proven.
SLOT_PHASES = (*WORKING_PHASES, *TRIAGE_NEEDS)
PHASES = (*RUNNING_PHASES, "completed", "blocked", "failed", "cancelled")


def failed(checkout, error):
    return {"checkout": None if checkout is None else str(checkout), "reason": str(error)}


def live_terminals() -> list[dict]:
    """The rows `hc` reports as live; an unreadable listing raises, and is never an empty one."""
    way_out = "run `hc ls --all --json` and fix what it reports"
    try:
        result = subprocess.run(
            ["hc", "ls", "--all", "--json"], capture_output=True, text=True, timeout=30
        )
        if result.returncode:
            detail = (result.stderr or result.stdout).strip()
            raise ValueError(f"exit {result.returncode}: {detail}")
        rows = json.loads(result.stdout)["terminals"]
        return [row for row in rows if row["state"] == "live"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as error:
        raise ValueError(f"the terminals cannot be listed ({error}) — {way_out}") from None


def checkouts_of(folder: str) -> list[Path]:
    """The checkouts of the repository holding `folder`, the main one first; none outside a repository."""
    if not os.path.isdir(folder):
        return []
    result = subprocess.run(
        ["git", "-C", folder, "worktree", "list", "--porcelain"],
        capture_output=True,
        text=True,
        timeout=15,
        env={**os.environ, "LC_ALL": "C"},
    )
    if result.returncode:
        if "not a git repository" in result.stderr:
            return []
        raise ValueError(result.stderr.strip())
    blocks = [block.splitlines() for block in result.stdout.split("\n\n") if block]
    paths = [Path(lines[0].removeprefix("worktree ")) for lines in blocks if "bare" not in lines]
    return [path for path in paths if path.is_dir()]


def places(path: str):
    """`path`, then where the repository sits for each `<repository>.worktrees/<name>` above it, which
    is how the driver places a worktree: the ledger still leads there after the worktree is removed."""
    found = Path(path)
    yield found
    for part in (found, *found.parents):
        holder = part.parent
        if holder.name.endswith(".worktrees"):
            yield holder.with_name(holder.name.removesuffix(".worktrees"))


def ledger_folder(home: Path, path: Path, refused: dict) -> Path | None:
    """A folder of the repository `home` keeps state for, as one of its ledgers names it. A folder
    that cannot be asked about is noted in `refused` and not asked again."""
    for task in ledger.snapshot(path)["tasks"].values():
        packet = task["packet"]
        for named in (packet.get("checkout"), packet.get("plan")):
            for place in places(named) if named else ():
                if place in refused:
                    continue
                try:
                    # The key proves the folder is this repository's and no neighbour's.
                    if place.is_dir() and is_keyed(place, home.name):
                        return place
                except (OSError, subprocess.SubprocessError) as error:
                    refused[place] = error
    return None


def is_keyed(folder: Path, key: str) -> bool:
    try:
        return repo_key(folder) == key
    except yaml_plan.PlanError:
        return False


def home_folder(home: Path, errors: list) -> Path | None:
    """A folder of the repository `home` keeps state for. None when its ledgers lead to none, with
    why in `errors` when one of them, or a folder it names, could not be read."""
    unread, refused = [], {}
    for path in sorted(home.glob("*.json"), key=os.path.getmtime, reverse=True):
        try:
            folder = ledger_folder(home, path, refused)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            unread.append(failed(path, f"unreadable run ledger: {error}"))
            continue
        if folder:
            return folder
    # One home is one repository: the first folder that refused stands for it.
    errors.extend(failed(place, error) for place, error in list(refused.items())[:1])
    errors.extend(unread)
    return None


def driven(errors: list) -> list[str]:
    """One folder of each repository the run ledgers lead to. A repository that is gone has none."""
    state = Path(yaml_plan.DEFAULT_STATE).expanduser()
    try:
        homes = sorted(state.iterdir()) if state.is_dir() else []
    except OSError as error:
        errors.append(failed(state, error))
        return []
    found = []
    for home in homes:
        try:
            if REPO_HOME.search(home.name) and home.is_dir():
                folder = home_folder(home, errors)
                if folder:
                    found.append(str(folder))
        except OSError as error:
            errors.append(failed(home, error))
    return found


def repositories(folders: list, pool, errors: list) -> dict[Path, list[Path]]:
    """{main checkout: every checkout} of the repositories holding `folders`."""

    def read(folder):
        try:
            return checkouts_of(folder), None
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            return [], failed(folder, error)

    found = {}
    for checkouts, error in pool.map(read, sorted(set(folders))):
        if error:
            errors.append(error)
        elif checkouts:
            found[checkouts[0]] = checkouts
    return found


def plan_files(checkout: Path):
    """(plan entries of one checkout with each file's mtime, None), or ([], why they cannot be read)."""
    try:
        entries = workbench.without_twins(yaml_plan.discover(checkout))
        return [(os.path.getmtime(entry["path"]), entry) for entry in entries], None
    except Exception as error:
        return [], failed(checkout, error)


def ledger_of(checkout: Path, entry: dict) -> Path:
    state = Path(yaml_plan.DEFAULT_STATE)
    return state_layout(state, entry["path"], checkout, entry["slug"])[0]


def is_over(checkout: Path, entry: dict) -> bool:
    """Whether the plan is `older` whatever its file says, so it is not worth loading."""
    state = workbench_needs.ledger_state_of(ledger_of(checkout, entry))
    return workbench_needs.group_of(None, entry["format"] == "markdown", state) == "older"


def archive_waiting(path: Path) -> str | None:
    """The pull request that archives the plan of this ledger, while it waits for the operator's
    merge. The plan is ACCEPTED then, which on its own would count it as older."""
    if not (workbench_needs.ledger_state_of(path) or "").startswith("ACCEPTED"):
        return None
    task = ledger.snapshot(path)["tasks"].get(ARCHIVE) or {}
    return task.get("pr") if task.get("gate") == "awaiting-merge" else None


def project_plans(checkouts: list[Path], pool, errors: list, built: frozenset[Path] = frozenset()):
    """(shown plan, what it holds for the operator) of the repository's active plans, newest first,
    without those that Dispatcher `built` itself, whose build has a row of its own.

    Every checkout shares one ledger, so the plan file's own time tells the copies of a slug apart."""
    newest, read = {}, list(zip(checkouts, pool.map(plan_files, checkouts)))
    every = [entry for _, (entries, _) in read for _, entry in entries]
    over = {each["slug"] for each in every if Path(each["path"]).parent.resolve() in built}
    for checkout, (entries, error) in read:
        if error:
            errors.append(error)
        for moved, entry in entries:
            if entry["slug"] in over:  # also the copy that another checkout has of it
                continue
            if entry["slug"] not in newest or moved > newest[entry["slug"]][0]:
                newest[entry["slug"]] = (moved, checkout, entry)
    args = SimpleNamespace(state_dir=yaml_plan.DEFAULT_STATE)
    rows = []
    for _, checkout, entry in newest.values():
        try:
            archiving = archive_waiting(ledger_of(checkout, entry))
            if not archiving and is_over(checkout, entry):
                continue
            shown, items = workbench.listing(entry, checkout, args)
            if archiving:
                held = [{"ticket": ARCHIVE, "pr": archiving}]
                run = workbench.run_of(ledger.snapshot(ledger_of(checkout, entry)), [])
                shown.update(run, group="active", awaiting_merge=held)
        except Exception as error:
            errors.append(failed(checkout, error))
            continue
        if shown["group"] == "active":
            rows.append((shown, stuck(shown, items)))
    return sorted(rows, key=lambda row: workbench_needs.order_key(row[0]))


def need(kind, project, plan=None, ticket=None, since=None, reservation_id=None) -> dict:
    return {
        "kind": kind,
        "project": project,
        "plan": plan,
        "ticket": ticket,
        "since": since,
        "reservation_id": reservation_id,
    }


def stuck(shown: dict, items: list) -> list[tuple]:
    """(kind, ticket, since when) of one plan. A ticket that needs the operator and its escalation
    are one question."""
    asked = {item["ticket"] for item in items if item["kind"] == "needs_you"}
    since = {row["ticket"]: row["since"] for row in shown["asking"]}
    gone = LEFT if merges_left(shown) else "driver_gone"
    # A driver logs as it goes, so a gone one stopped when its plan last moved.
    return [
        (gone, ticket, shown["last_activity"])
        if kind == "driver_gone"
        else (kind, ticket, since.get(ticket))
        for kind, ticket in ((item["kind"], item["ticket"]) for item in items)
        if kind in STUCK and not (kind == "lead_pending" and ticket in asked)
    ]


def merges_left(shown: dict) -> bool:
    """Whether every ticket that is not done waits for its merge and for nothing else."""
    tickets, waits = shown["tickets"] or {}, len(shown["awaiting_merge"])
    done = (tickets.get("by_state") or {}).get("COMPLETE", 0)
    return waits > 0 and done + waits == tickets.get("total")


def lead_state(lead: dict | None, live: dict | None) -> str | None:
    """What the lead's terminal does; None when that cannot be told."""
    if lead is None or live is None:
        return None
    if lead["address"] not in live:
        return "gone"
    return "working" if live[lead["address"]] == "working" else "idle"


def overdue(since: str | None, now: datetime) -> bool:
    moment = workbench_needs.parsed(since)
    return moment is None or (now - moment).total_seconds() >= LEAD_SECONDS


def for_operator(shown: dict, items: list, live: dict | None, now: datetime) -> list[tuple]:
    """The items that hold the plan up, with the lead's state written on the plan.

    A working lead takes care of its own, and a step of the operator's can wait while another
    ticket gets on. The log's times cannot tell that: a driver with nothing to do logs too."""
    lead = shown["lead"]
    state = lead_state(lead, live)
    begun = ((shown["tickets"] or {}).get("by_state") or {}).get("IN PROGRESS", 0)
    moving = begun > len(shown["awaiting_merge"]) + len(shown["asking"])
    held = [
        item
        for item in items
        if state != "working" and (overdue(item[2], now) if item[0] in LEADS else not moving)
    ]
    if state == "idle" and any(item[0] in LEADS and item[0] != LEFT for item in held):
        state = "stopped"
    if lead:
        lead["state"] = state
    return held


def names(repos) -> dict[Path, str]:
    """A repository is named by its folder, with its parent's when two share one."""
    shared = Counter(repo.name for repo in repos)
    return {
        repo: repo.name if shared[repo.name] == 1 else f"{repo.parent.name}/{repo.name}"
        for repo in repos
    }


def dispatcher_status() -> dict:
    from . import (  # which import modules that import this one
        building,
        following,
        history,
        interactive_result,
        planning,
        team_board,
    )

    offered = cache(planning.offered)  # it reads the settings, and many runs are of one repository
    try:
        status = controls.request("status")
        for job in status.get("interactive_jobs", ()):
            job["board"] = team_board.read(job["assignment_id"])
            job["title"] = interactive_result.title_of(job["assignment_id"])
            if job.get("result"):
                job["update"] = interactive_result.update_of(job["assignment_id"])
                job["asks"] = interactive_result.asks(job["assignment_id"])
                job["answered"] = interactive_result.answered(job["assignment_id"])
                job["card"] = interactive_result.card_of(job["assignment_id"])
                job["next_step"] = interactive_result.step_of(job["assignment_id"])
                done = interactive_result.built(job["assignment_id"])
                job["plan_with"] = [] if done else offered(job["repository"])
        status["building"] = planning.listed("building")
        status["follows"] = following.due()
        status["planning"] = planning.listed()
        status["past"] = history.past()
        for run in (*status.get("interactive_jobs", ()), *status["planning"], *status["building"]):
            run["explains"] = offered(run["repository"])
        for plan in status["planning"]:
            made = building.of(plan["assignment_id"]) if plan["phase"] == "ready" else None
            plan["build"] = made.id if made else ""
            plan["built"] = bool(made and made.phase == "ready")
            can = offered(plan["repository"], "building")
            plan["can_build"] = not made and plan["route"] in can
            ready = plan["can_build"] and plan["phase"] == "ready"
            plan["behind"] = building.behind(plan["assignment_id"]) if ready else []
        return status
    except Exception as error:
        return {
            "error": str(error),
            "way_out": "fix what the error names, then run `agent-dispatcher status`",
        }


def triage_jobs(status: dict, phases: tuple = PHASES) -> list[dict]:
    """The status's interactive jobs in one of `phases`."""
    return [job for job in status.get("interactive_jobs", ()) if job["phase"] in phases]


def terminal_at(address: str) -> dict:
    """What hc says of one terminal, live or over."""
    result = subprocess.run(
        ["hc", "get", address, "--json"], capture_output=True, text=True, timeout=15
    )
    if result.returncode:
        raise ValueError((result.stderr or result.stdout).strip() or f"exit {result.returncode}")
    return json.loads(result.stdout)


def its_terminal(job: dict) -> dict:
    """What hc says of the terminal a run that is over had, while it is still that run's."""
    listed = terminal_at(job["ran_at"])
    if listed.get("name") != (job.get("ran_as") or triage_terminal.child_name(job)):
        raise ValueError("that terminal is no longer this run's, so nothing was read")
    return listed


def run_times(job: dict) -> dict:
    """When a run began and ended, in seconds; None while it runs, and once nothing says so any more."""
    listed = {}
    if job["ran_at"]:
        with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError):
            listed = its_terminal(job)
    over = listed.get("finished_ms")
    began, ended = (listed["created_ms"] / 1000, over / 1000) if over else (None, None)
    return {"began_at": began, "ended_at": ended}


def opened_at(job: dict) -> float | None:
    """When the terminal of a run that goes on was opened, in seconds, where hc says so."""
    with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        listed = terminal_at(job["address"])
        if listed["name"] == job["child"]:
            return listed["created_ms"] / 1000
    return None


def with_times(status: dict, last: dict | None = None) -> dict:
    """The status with each run's times. A run that `last`, an earlier status, already had as over
    keeps what was found then, so following a run asks hc for nothing else."""
    jobs = status.get("interactive_jobs")
    if not jobs:
        return status
    found = {
        job["assignment_id"]: {key: job[key] for key in ("began_at", "ended_at")}
        for job in (last or {}).get("interactive_jobs", ())
        if job.get("ran_at") and "ended_at" in job
    }
    new = [job for job in jobs if job["assignment_id"] not in found]
    with ThreadPoolExecutor(8) as pool:
        read = dict(zip((job["assignment_id"] for job in new), pool.map(run_times, new)))
        # Asked once for each run, also where hc could not say.
        opened = {
            job["assignment_id"]: job["opened_at"]
            for job in (last or {}).get("interactive_jobs", ())
            if "opened_at" in job
        }
        new = [job for job in jobs if job.get("address") and job["assignment_id"] not in opened]
        opened |= dict(zip((job["assignment_id"] for job in new), pool.map(opened_at, new)))
    timed = [{**job, **(found | read)[job["assignment_id"]]} for job in jobs]
    for job in timed:
        if job.get("address"):
            job["opened_at"] = opened[job["assignment_id"]]
    return {**status, "interactive_jobs": timed}


def with_children(status: dict, terminals: list | None) -> dict:
    """The status with each job's address kept only while hc lists that job's own child there.

    The address is the one the launch verified; a name alone never gives a job a terminal. A job
    that ended, or whose address holds another terminal or none, has nothing to open; `ran_at` says
    where one that ended ran, for a reader that checks whose terminal is there now."""
    if "interactive_jobs" not in status:
        return status
    listed = {row["address"]: row.get("name") for row in terminals or ()}
    jobs = []
    for job in status["interactive_jobs"]:
        child = ran_as = triage_terminal.child_name(job)
        address = job.get("address")
        if (
            terminals is not None
            and address
            and job["phase"] in RUNNING_PHASES
            and listed.get(address) != child
            and "held" in job
        ):
            # Losing the terminal proves neither successful completion nor guest shutdown.
            job = {**job, "phase": "blocked" if job["held"] else "failed", "request": None}
        if job["phase"] not in RUNNING_PHASES or listed.get(address) != child:
            child = address = None
        ran_at = None if job["phase"] in RUNNING_PHASES else job.get("address")
        ran = {"ran_at": ran_at, "ran_as": ran_as}
        jobs.append({**job, "address": address, "child": child, **ran})
    return {**status, "interactive_jobs": jobs}


def held_slots(status: dict, live: dict) -> list[dict]:
    """A held slot whose worker no live terminal holds. A hold with no address has none.

    A triage job in a slot phase speaks for its own, matched by assignment and never by name."""
    spoken = {job["assignment_id"] for job in triage_jobs(status, SLOT_PHASES)}
    return [
        need("held_slot", hold.get("repository"), reservation_id=hold["reservation_id"])
        for hold in status.get("unresolved_operations", ())
        if hold.get("address") not in live and hold.get("assignment_id") not in spoken
    ]


def free_dead() -> list[str] | None:
    """Free the slot of every triage whose terminal is gone, such as after a restart. Returns the
    containers that are left of them, or None where no slot was freed.

    The runtime does it only on proof that the run's machine ended. Without that the slot stays held,
    and is the operator's to settle. The status is read before the terminals: a run that starts in
    between then has a terminal that is not known here, and none that seems gone."""
    try:
        status = with_children(dispatcher_status(), live_terminals())
    except (ValueError, KeyError, OSError, subprocess.SubprocessError):
        return None  # what lives is unknown
    dead = {job["assignment_id"] for job in triage_jobs(status, ("blocked",))}
    freed = []
    for hold in status.get("unresolved_operations", ()):
        if hold.get("assignment_id") in dead:
            with contextlib.suppress(controls.ControlError, OSError):
                freed.append(controls.reconcile(hold["reservation_id"]))
    freed = [each for each in freed if each["released"]]
    return [each["container"] for each in freed if each["container"]] if freed else None


def left_behind(container: str) -> str:
    """What to do about a container that may still hold what its agent read."""
    return (
        f"if `container list --all` still shows {container}, remove it with "
        f"`container delete {container}`"
    )


def triage_needs(status: dict) -> list[dict]:
    """One item for each job that waits on a decision or cannot go on, named by its assignment,
    and one for each issue whose latest proposal waits for the operator and that no run is
    looking into again."""
    found = [(TRIAGE_NEEDS[job["phase"]], job) for job in triage_jobs(status, tuple(TRIAGE_NEEDS))]
    latest: dict = {}
    for job in status.get("interactive_jobs", ()):  # the newest comes first
        if job.get("result"):
            latest.setdefault((job["repository"], job["number"]), job)
    running = triage_jobs(status, RUNNING_PHASES)
    # Without an address its start was cut off, or it is about to have one.
    again = {(job["repository"], job["number"]) for job in running if job.get("address")}
    found += [(HELD, job) for of, job in latest.items() if of not in again and is_held(job)]
    return [
        _run_need(kind, job, job.get("ended_at") if kind == HELD else None) for kind, job in found
    ] + [
        {**_run_need(QUESTION, job, asked["since"]), "question": asked["id"]}
        for job in (*running, *status.get("planning", ()), *status.get("building", ()))
        for asked in open_questions(job)
    ]


def open_questions(job: dict) -> list[dict]:
    """What the run's agents asked and wait for; a run that is over waits for nothing."""
    goes_on = job.get("live", job["phase"] in RUNNING_PHASES)
    board = job.get("board") if goes_on else None
    return [asked for asked in board["questions"] if asked["answer"] is None] if board else []


def _run_need(kind: str, job: dict, since: float | None = None) -> dict:
    when = None if since is None else datetime.fromtimestamp(since, timezone.utc).isoformat()
    return {
        **need(kind, job["repository"], ticket=f"#{job['number']}", since=when),
        "assignment_id": job["assignment_id"],
    }


def is_held(job: dict) -> bool:
    """Whether the run is over and its proposal still waits for the operator's word."""
    from . import interactive_result  # which imports modules that import this one

    state = (job.get("update") or {}).get("state")
    published = state == "updated" and job["update"].get("pending_decision")
    return job["phase"] in ENDED and (state in interactive_result.WAITS or bool(published))


def to_check(run: dict) -> bool:
    """Whether what was built is live, or was checked, and its issue waits for what its owner says."""
    after = run.get("after") or {}
    return bool(after.get("live") == "yes" or after.get("found")) and not after.get("closed")


def failures(status: dict) -> list[dict]:
    """The runs that failed and are the latest of their issue. A check is about no issue."""
    latest: dict = {}
    for step in ("building", "planning", "interactive_jobs"):
        for run in status.get(step, ()):  # the newest comes first
            issue = (run["repository"], run["number"])
            if not run["assignment_id"].startswith("check-") and (
                issue not in latest or _start(run) > _start(latest[issue])
            ):
                latest[issue] = run
    return [run for run in latest.values() if run["phase"] == "failed" and not run.get("result")]


def _start(run: dict) -> float:
    """When a run began. What nobody can say is long ago, or right now for one that goes on."""
    unknown = float("-inf") if run["phase"] in ENDED else float("inf")
    return run.get("began_at") or run.get("opened_at") or unknown


def run_needs(status: dict, live: dict | None) -> list[dict]:
    """What the dispatcher's own runs hold for the operator."""
    # With no listing, whether a slot's worker is alive is unknown.
    held = held_slots(status, live) if live is not None else []
    waits = [
        _run_need(kind, run, run["ended_at"])
        for kind, step in ((PLANNED, "planning"), (BUILT, "building"))
        for run in status.get(step, ())
        if run["phase"] == "ready" and not run.get("build")
        if not run.get("became") or to_check(run)
    ]
    waits += [_run_need(FAILED, run, run.get("ended_at")) for run in failures(status)]
    waits += [
        _run_need(NOT_LIVE, run, run["ended_at"])
        for run in status.get("building", ())
        if (run.get("after") or {}).get("live") == "failed" and not run["after"].get("closed")
    ]
    return held + triage_needs(status) + waits


def listed_terminals(errors: list) -> tuple[list | None, dict | None]:
    """hc's live rows and each address's status, or None for both and why among `errors`."""
    try:
        terminals = live_terminals()
        return terminals, {row["address"]: row.get("status") for row in terminals}
    except (ValueError, KeyError) as error:
        errors.append(failed(None, error))
        return None, None


def runs_now(last: dict | None) -> dict:
    """`last`, an earlier overview, with the dispatcher's status and its runs read anew.

    It starts one program, and one more for a run that just ended, where the whole overview starts
    several for each checkout, so a run can be followed closely without slowing it down."""
    from . import attention  # which imports this one

    errors = []
    terminals, live = listed_terminals(errors)
    status = with_times(
        with_children(dispatcher_status(), terminals), (last or {}).get("dispatcher")
    )
    fresh = {
        "schema_version": SCHEMA_VERSION,
        "dispatcher": status,
        "projects": [],
        "needs_you": attention.rated(run_needs(status, live), status, cleared=attention.cleared()),
        "errors": errors,
    }
    return with_runs(last, fresh) if last else fresh


def with_runs(projects: dict, runs: dict) -> dict:
    """Combine independent reads without rolling either half back to the other's start time."""
    kinds = ("held_slot", *RUN_NEEDS)
    return {
        **projects,
        "dispatcher": runs["dispatcher"],
        "needs_you": [
            *(item for item in projects["needs_you"] if item["kind"] not in kinds),
            *(item for item in runs["needs_you"] if item["kind"] in kinds),
        ],
        "errors": [
            *(item for item in projects["errors"] if item["checkout"] is not None),
            *(item for item in runs["errors"] if item["checkout"] is None),
        ],
    }


def overview() -> dict:
    from . import attention, building, planning  # which import modules that import this one

    errors: list = []
    terminals, live = listed_terminals(errors)
    folders = [row["cwd"] for row in terminals or () if row.get("cwd")]
    building.notice_ended()
    status = with_times(with_children(dispatcher_status(), terminals))
    built = building.holds()
    projects, needs, now = [], [], datetime.now(timezone.utc)
    with ThreadPoolExecutor(8) as pool:
        repos = repositories(folders + driven(errors), pool, errors)
        named = names(repos)
        for repo, checkouts in repos.items():
            rows = project_plans(checkouts, pool, errors, built)
            if rows:
                projects.append((named[repo], repo, rows))
    projects.sort(key=lambda row: (workbench_needs.order_key(row[2][0][0]), row[0]))
    called = {row["address"]: row["name"] for row in terminals or () if row.get("name")}
    for name, repo, rows in projects:
        for shown, items in rows:
            for agent in shown["agents"]:
                agent["live"] = None if live is None else agent["address"] in live
                agent["status"] = (live or {}).get(agent["address"])
            held = for_operator(shown, items, live, now)
            needs += [need(item[0], name, shown["slug"], *item[1:]) for item in held]
            if held:
                shown["explains"] = planning.offered(repo.name)
            if shown["lead"] and (child := called.get(shown["lead"]["address"])):
                shown["lead"]["name"] = child
    needs += run_needs(status, live)
    return {
        "schema_version": SCHEMA_VERSION,
        "dispatcher": status,
        "needs_you": attention.rated(needs, status, cleared=attention.cleared()),
        "projects": [
            {"name": name, "repo": str(repo), "plans": [shown for shown, _ in rows]}
            for name, repo, rows in projects
        ],
        "errors": errors,
    }
