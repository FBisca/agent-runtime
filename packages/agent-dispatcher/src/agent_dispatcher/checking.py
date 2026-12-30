"""See whether what was merged does what its issue asked for, in the version people use.

Once a merge is live, an agent that did not build it runs that version in the sandbox with made-up
data, the way the repository's own page says. Of each thing the issue asked for it says whether it
works, does not, or cannot be told there, and how it saw that. It has no login and no way to production:
what it cannot prove stays its owner's. Without that page nobody checks but them.
"""

import contextlib
import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import (
    building,
    controls,
    following,
    leader,
    planning,
    prompts,
    publishing,
    run_place,
    team_board,
    triage_evidence,
    trusted,
)
from .places import Refused
from .planning import Failed, _git, _line

PAGE = "docs/guides/live-check.md"  # where a repository says how it is checked, and what never is
ALLOWED = "<!-- dispatcher:live-check-v1 -->"  # the published rule that lets one start by itself
ROOM, AGENT = "check", "tester"
WORKS, FAILS, UNSURE = "works", "fails", "unsure"
SHORT_CHARS, PROOF_CHARS = 60, 400
COMMITS = 10  # how far back from the newest commit it looks for one that is live
START_SECONDS = 120
CUT = "The check did not finish"  # what one says that ended early
HEADING = re.compile(r"\s{0,3}(#+)\s+(.*?)[\s#:]*")
ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(.*)")


# Starting one -----------------------------------------------------------------------------------


def start(name: str) -> building.Build:
    """Have an agent check what this merged build changed. Its row comes back if it was set aside."""
    with following._alone(planning.load(name), following.WAIT_SECONDS) as ours:
        if not ours:
            raise Refused("Dispatcher is at work on this issue; try again in a minute")
        return _started(planning.load(name))


def _started(run: planning.Run) -> building.Build:
    if isinstance(run, building.Build) and run.checks and planning.ended_early(run):
        if time.time() - run.began < planning.OPEN_SECONDS:  # its terminal opens only now
            raise Refused(run.BUSY)
        run.cut_short()
    if not isinstance(run, building.Build) or run.phase not in ("ready", "set aside"):
        raise Refused("only a finished build can be checked")
    if run.became != "merged" or run.after.get("closed"):
        raise Refused("only a merged build whose issue is still open can be checked")
    planning.may_start("building", run.repository, run.cli)
    live = following._live(run)
    if live["live"] in ("no", "failed"):
        said = "is not live yet" if live["live"] == "no" else "did not go live, says GitHub"
        raise Refused(f"what was merged {said}; there is nothing to check")
    if not following.published(run.repository, PAGE):
        raise Refused(f"{run.repository} has no {PAGE}, which says how to check it")
    gone = ("found", "holds", "owes", "refused")
    run.after = {each: run.after[each] for each in run.after if each not in gone} | live
    # However it ends, none starts by itself again.
    run.after |= {"page": True, "tried": time.time()}
    run.checks = True
    planning.restarted(run, "checking")
    return run


def of(repository: str, number: int) -> str:
    """The merged build of this issue that this Mac keeps, whether or not it was set aside."""
    for run in planning.runs("building"):
        if isinstance(run, building.Build) and (run.repository, run.number) == (repository, number):
            return run.id if run.became == "merged" and not run.after.get("closed") else ""
    return ""


def begin(run: building.Build) -> bool:
    """Whether the check of this merge starts now, which it does once and by itself: where it is live,
    the published rules allow it, the repository has its page and no limit holds its agent. Otherwise
    note what it waits for."""
    before = run.after.get("tried")
    _begin(run)
    return run.after.get("tried") != before


@publishing._guarded
def _begin(run: building.Build) -> None:
    after = run.after
    if not after.get("moved") or run.phase != "ready":
        return
    if any(after.get(each) for each in ("closed", "owes", "found", "tried")):
        return
    after["page"] = bool(following.published(run.repository, PAGE))  # so its owner can start one
    allowed = after["page"] and after.get("live") == "yes" and _allowed(run)
    after["holds"] = _held(run) if allowed else ""
    if allowed and not after["holds"]:
        after["tried"] = time.time()  # first: one that cannot start is not tried again and again
    following._note(run)


def _allowed(run: building.Build) -> bool:
    place = publishing._place(run)
    rules = following.published(place[0], following.RULES) if place else ""
    return ALLOWED in rules.splitlines()


def launch(name: str) -> None:
    """Start it as its owner's press does. Why it did not start stays with the build until one does."""
    run = planning.load(name)
    if not isinstance(run, building.Build) or run.phase != "ready":  # its owner set it aside
        return
    command = [sys.executable, "-P", "-m", "agent_dispatcher.cli", "build", "--check", name]
    try:
        said = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=START_SECONDS,
        )
        why = _line(said.stderr)[-300:] or "it did not say why" if said.returncode else ""
    except (OSError, subprocess.SubprocessError) as error:
        why = _line(str(error))
    if why:
        run.after = {"refused": why}
        following._note(run)


def _held(run: building.Build) -> str:
    """What keeps an agent from starting by itself now. The operator can start it all the same."""
    if any(each.phase not in planning.OVER for each in planning.runs("building")):
        return "the other build is over"
    status = controls.request("status")
    if status["operator_intent"] != "running":
        return "Dispatcher is resumed"
    quota = status["providers"].get(planning.ROUTES[run.cli], {}).get("quota") or {}
    if quota.get("state") != "eligible":
        return f"{run.cli.capitalize()}'s limit allows it"
    return ""


# What it looks at -------------------------------------------------------------------------------


def wanted(run: building.Build, body: str) -> list[str]:
    """What has to be true: the "Done when" of the issue, or the cases of the plan where it has none.
    Nothing is left out: whatever stands here and is not checked would be taken as working."""
    found, inside, fence = [], 0, ""  # how deep the heading is that it stands under
    for line in body.splitlines():
        mark = line.strip()[:3]
        if mark in ("```", "~~~") and fence in ("", mark):
            fence = "" if fence else mark
        elif fence and inside:  # what stands in a block of code is part of its item
            found[-1:] = [" ".join([*found[-1:], line.strip()])]
        elif fence:
            continue
        elif heading := HEADING.fullmatch(line):
            deep = len(heading[1])
            if not inside or deep <= inside:
                inside = deep if heading[2].lower() == "done when" else 0
        elif inside and (item := ITEM.fullmatch(line)):
            found.append(item[1])
        elif inside and line.strip():  # the rest of an item, or a text without any
            found[-1:] = [f"{found[-1]} {line.strip()}" if found else line.strip()]
    if not found:
        plan = yaml.safe_load((run.folder / "plan.yaml").read_text(encoding="utf-8"))
        out = following.left(run)
        done = [each for each in plan["tickets"] if str(each["id"]).upper() not in out]
        met = {str(each) for ticket in done for each in ticket.get("satisfies") or ()}
        found = [
            f"{case['when']} → {case['then']}"
            for group in (plan.get("requirements") or {}).values()
            for each in group or ()
            for case in each.get("scenarios") or ()
            if str(case.get("id")) in met
        ]
    if not (found := [said for each in found if (said := _whole(each))]):
        raise Failed("neither the issue nor its plan says what has to be true")
    return found


def answers(run: building.Build, body: str) -> bool:
    """Whether what a check saw is about all that the issue asks for as it stands now."""
    with contextlib.suppress(Failed):
        rows = (run.after.get("found") or {}).get("rows", ())
        return [each["asks"] for each in rows] == wanted(run, body)
    return False


def settles(run: building.Build, body: str) -> bool:
    """Whether a check closes the issue by itself: all of it works in what is live, the published rules
    let one do so, and its owner had judged live runs of its instructions when it began."""
    found = run.after.get("found") or {}
    if result(run.after) != WORKS or not found.get("judged") or run.after.get("live") != "yes":
        return False
    return answers(run, body) and _allowed(run)


def judged(content: dict, names: list[str]) -> tuple[list[dict], str]:
    """What the agent says of each of these, or why that cannot be kept."""
    rows = content.get("results")
    if not isinstance(rows, list) or not all(isinstance(each, dict) for each in rows):
        return [], "Hand in `what: checked`, with `results`: one object for each line."
    if sorted(str(each.get("id")) for each in rows) != sorted(names):
        return [], f"`results` needs exactly one entry for each of {', '.join(names)}."
    found = []
    for each in sorted(rows, key=lambda row: names.index(str(row["id"]))):
        name, how = each["id"], each.get("result")
        if how not in (WORKS, FAILS, UNSURE):
            return [], f"{name}: `result` is one of {WORKS}, {FAILS} or {UNSURE}."
        said = {"id": name, "result": how}
        for field, most in (("short", SHORT_CHARS), ("proof", PROOF_CHARS)):
            text = _whole(each.get(field))
            if not text or len(text) > most:
                return [], f"{name}: `{field}` is one plain line of at most {most} characters."
            if triage_evidence.SENSITIVE_TEXT.search(text):
                return [], f"{name}: `{field}` may hold a secret; say it without the value."
            said[field] = text
        found.append(said)
    return found, ""


def _whole(text) -> str:
    return " ".join(text.split()) if isinstance(text, str) and text.strip() else ""


def result(after: dict) -> str:
    """What a check came to as a whole: one thing that fails outweighs all others."""
    hows = {each["result"] for each in (after.get("found") or {}).get("rows", ())}
    return next((how for how in (FAILS, UNSURE, WORKS) if how in hows), "")


def report(found: dict) -> str:
    """Each thing it looked at, with how it saw that: for the owner, and as the proof on the issue."""
    says = {WORKS: "Works", FAILS: "Doesn't work", UNSURE: "Not proven"}
    inert = publishing._inert
    which = (
        "live" if found["live"] else "merged"
    )  # GitHub does not say of every one that it is live
    lines = [f"An agent ran the {which} version, `{found['commit'][:9]}`, with made-up data:", ""]
    lines += [
        f"- **{says[each['result']]}:** {inert(each['short'])}. {inert(each['proof'])}"
        for each in found["rows"]
    ]
    return "\n".join([*lines, ""])


def read(name: str) -> str:
    run = planning.load(name)
    if not isinstance(run, building.Build) or not run.after.get("found"):
        raise Refused("nothing was checked yet")
    found = run.after["found"]
    asked = "\n".join(f"{at}. {each['asks']}" for at, each in enumerate(found["rows"], 1))
    return f"# What the check saw\n\n{report(found)}\n## What was asked, in the same order\n\n{asked}\n"


# The check itself -------------------------------------------------------------------------------


def check(run: building.Build) -> None:
    found = _checked(run)
    run.after["found"] = found
    run.checks = False
    says = {
        WORKS: "all of it works",
        FAILS: "something does not work",
        UNSURE: "something is left for you",
    }
    run.enter("ready", f"checked live: {says[result(run.after)]}")


def _place(run: building.Build) -> str:
    return f"{run.id}-live"  # short: a tool's socket in it has only so much room for its path


def dropped(run: building.Build) -> None:
    """Drop its copy and its place."""
    run_place._removed(run_place.folder(_place(run)))
    run_place._removed(run.folder / ROOM)


@dataclass
class Desk:
    code: Path  # its copy, which stands beside the checkout as a ticket's does
    tree: Path  # the live version
    given: Path
    commit: str
    live: bool  # whether GitHub says so of that commit
    wanted: dict[str, str]  # what has to be true, by its number


def _checked(run: building.Build) -> dict:
    trusts = not prompts.unvalidated("checking")
    run.enter("preparing", "copies the version people use")
    dropped(run)
    desk = _desk(run)
    into = leader.folder(run.folder / ROOM / "in")
    name, work = _place(run), [desk.code, desk.tree]
    file = run_place.create(
        name, "building", run.repository, work, [desk.given], team=False, hands_in=into
    )
    if (run.folder / "setup.sh").is_file():
        done = building.made_ready(run, file, desk.tree, str(desk.code))
        if done.returncode:
            raise Failed(f"the live version could not be set up: {done.stdout.strip()[-300:]}")
    run.enter("checking", "an agent runs the live version")
    does = ("checks it", "has checked it")
    tester = leader.Leader(run, team_board.Board(run.id), AGENT, file, desk.tree, into, doing=does)
    try:
        line = f"Read {desk.given / 'wanted.md'}, check each line, and hand in what you saw."
        words = {"code": str(desk.tree), "given": str(desk.given), "goal": _line(run.goal)}
        # A new conversation each time: what an earlier check saw is no proof now.
        tester._opened()
        tester.resumed = False
        tester.start(planning._prompt("check-live.md", words), line)
        rows = _handed(tester, list(desk.wanted))
        tester.settled()
    finally:
        tester.close()
    rows = [{**each, "asks": desk.wanted[each["id"]]} for each in rows]
    said = {"at": time.time(), "commit": desk.commit, "live": desk.live, "judged": trusts}
    return {**said, "rows": rows}


def _handed(tester: leader.Leader, names: list[str]) -> list[dict]:
    wrong = ""
    for _ in range(planning.ROUNDS):
        what, content = tester.handed()
        rows, wrong = judged(content if what == "checked" else {}, names)
        if not wrong:
            return rows
        tester.back(wrong)
    raise Failed(f"what it saw could not be read: {wrong}")


def _desk(run: building.Build) -> Desk:
    source = planning._top(Path((run.folder / "checkout").read_text(encoding="utf-8")))
    commit, live = _live(run)
    page = following.published(run.repository, PAGE)
    if not page:
        raise Refused(f"{run.repository} has no {PAGE}, which says how to check it")
    planning._about(run)  # the issue as it is now
    issue = json.loads((run.folder / "issue.json").read_bytes())
    code = run.folder / ROOM / planning._under_home(source)
    tree, given = code.parent / f"{code.name}.worktrees" / "live", run.folder / ROOM / "given"
    given.mkdir(parents=True, mode=0o700)
    planning._copied(source, code, whole=True, revision=commit)
    # As a ticket's: which files a checkout holds can be chosen only in one beside the copy.
    _git("config", "extensions.worktreeConfig", "true", cwd=code)
    _git("worktree", "add", "-q", "--detach", str(tree), commit, cwd=code)
    if run.cli == "claude":
        trusted.trust(run.folder, code)
    lines = wanted(run, issue["body"] or "")
    asked = {f"C{at}": line for at, line in enumerate(lines, 1)}
    listed = [f"- **{name}** {line}" for name, line in asked.items()]
    if steps := following.left(run):
        filed = run.after.get("filed", {})
        listed += ["", "## Left over: not part of what was merged", ""]
        listed += [f"- {following._title(run, s)} {filed.get(s, '')}".rstrip() for s in steps]
    texts = {"wanted.md": "\n".join(["# What has to be true", "", *listed, ""]), "page.md": page}
    if following._private(run.repository):
        texts |= {"issue.md": planning._issue(run)}
        texts |= {
            n: (run.folder / n).read_text(encoding="utf-8") for n in ("plan.yaml", "brief.md")
        }
    else:  # what it says goes on the issue, so it reads nothing that is not public
        texts["issue.md"] = f"# {issue['title']}\n\n{issue['body'] or ''}\n"
    for name, text in texts.items():
        (given / name).write_text(text, encoding="utf-8")
    return Desk(code, tree, given, commit, live, asked)


def _live(run: building.Build) -> tuple[str, bool]:
    """The newest commit since the merge that GitHub says is live. Where it says so of none, the merge
    itself is what gets checked. And whether GitHub says so."""
    seen = json.loads(publishing._gh("pr", "view", run.pull, "--json", "mergeCommit"))
    merge, there = seen["mergeCommit"]["oid"], f"repos/{run.repository}"
    newest = json.loads(publishing._gh("api", f"{there}/commits?per_page={COMMITS}"))
    for each in newest:
        if each["sha"] == merge:
            break
        if following.went_live(run.repository, each["sha"]) == "yes":
            return each["sha"], True
    return merge, run.after.get("live") == "yes"
