"""What is left of an issue once its owner merged what was built for it.

The issue moves to where somebody checks it, a step that the build left over gets an issue of its own,
and GitHub is asked whether the merge is live. An agent may then look whether it works (checking.py).
Its owner closes the issue, with that proof or their own words; once they judged live runs of the check
and marked its instructions so, a check that saw all of it work closes it. All of this waits until the
published rules allow it, and none of it touches production.
"""

import contextlib
import fcntl
import json
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import yaml
from agent_orchestrator import config

from . import building, controls, plan_card, planning, publishing, taxonomy
from .places import Refused
from .planning import Failed
from .publishing import Trouble, _inert

RULES, ALLOWED = "company/issues.md", "<!-- dispatcher:after-merge-v1 -->"
LOOKS_SECONDS = 7 * 24 * 3600  # how long after its merge GitHub is asked whether it is live
WAIT_SECONDS = 20.0  # until the screen that follows it now is through
APART = (
    "status:",
    "impact:",
    "needs:",
)  # labels that say how far an issue is, not what it is about
PAUSES = {"independent", "blocked", "needs-decision"}


def follow() -> bool:
    """Do what is due for each merged build. Whether anything changed. No agent's session does it: all
    of it is written with the login of the owner."""
    from . import checking  # which is written on top of this module

    changed, runs = False, [run for run in planning.runs("building") if _follows(run)]
    runtime = controls.runtime_boundary()
    try:
        runtime.require_operator()
    except runtime.ControlError:
        return False
    for run in runs:
        with _alone(run) as ours:
            now = planning.load(run.id)
            ours = ours and _follows(now)  # its check may have begun since
            starts = False
            if ours and isinstance(now, building.Build):
                changed |= _followed(now)
                before = json.dumps(now.after)
                starts = checking.begin(now)
                changed |= json.dumps(now.after) != before
        if starts:  # its own program takes the run from here on, and waits for the lock
            checking.launch(run.id)
    return changed


def due() -> bool:
    """Whether something may be left to do for a merged build, also for one without a row."""
    return any(_follows(run) for run in planning.runs("building"))


def _follows(run) -> bool:
    if not isinstance(run, building.Build) or run.became != "merged":
        return False
    if run.phase == "set aside":  # its row is gone, and what it left over is not lost with it
        if time.time() - run.after.get("owes", 0) > LOOKS_SECONDS:
            return False
    elif run.phase != "ready":
        return False
    try:
        return not run.after.get("closed") or bool(_unfiled(run))
    except (OSError, ValueError, yaml.YAMLError):  # its plan is gone, so nobody knows of a step
        return False


def leave(run: building.Build) -> str:
    """Note, as its owner takes a merged build off the screen, that its issue is still seen to; and say
    which steps have none yet."""
    run.after["owes"] = time.time()
    with contextlib.suppress(OSError, ValueError, yaml.YAMLError):  # its plan may be gone
        steps = [_title(run, each) for each in _unfiled(run)]
        if steps and run.after.get("allowed"):
            return f" No issue yet for: {', '.join(steps)}. Dispatcher tries it for a week."
    return ""


@contextlib.contextmanager
def _alone(run, seconds: float = 0):
    """Whether no other Dispatcher does the same now, or none does any more after that time: two would
    file an issue twice."""
    until = time.monotonic() + seconds
    with open(run.folder / "after.lock", "w") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if time.monotonic() >= until:
                    yield False
                    return
                time.sleep(0.2)
            else:
                yield True
                return


def _followed(run: building.Build) -> bool:
    before = json.dumps([run.after, run.github])
    _follow(run)
    return json.dumps([run.after, run.github]) != before


@publishing._guarded
def _follow(run: building.Build) -> None:
    from . import checking

    after = run.after
    try:
        place = publishing._place(run)
        if not place or not _allowed(place[0]):
            return
    except Exception:
        if after.get("allowed"):
            raise
        return  # nobody asked for any of this yet, so its trouble is nobody's
    after["allowed"] = True
    _note(run)  # the label below goes by it
    issue = json.loads(publishing._gh("api", _path(run)))
    if issue["state"] != "open":
        after["closed"] = True
    elif not after.get("moved"):
        publishing.move(run)
        after["moved"] = not run.github.get("move")
    _note(run)
    wrong = _file(run, issue)
    recent = time.time() - after.get("merged", time.time()) < LOOKS_SECONDS
    if after.get("live") != "yes" and recent and not after.get("owes"):
        try:
            after |= _live(run)
        except Exception as error:
            wrong.append(f"{error or type(error).__name__}")
    if not after.get("closed") and checking.settles(run, issue["body"] or ""):
        wrong += _closed(run, "")
    if not wrong and (after.get("moved") or after.get("closed")):
        after.pop("owes", None)
        _note(run, "owes")
    _note(run)
    if wrong:
        raise Trouble(" ".join(wrong))


def _file(run: building.Build, issue: dict) -> list[str]:
    """See that each step that is left over has an issue. What went wrong with one stops no other."""
    wrong = []
    for step in _unfiled(run):
        try:
            run.after.setdefault("filed", {})[step] = _filed(run, step, issue)
        except Exception as error:
            wrong.append(
                f"{_title(run, step)!r} has no issue yet: {error or type(error).__name__}."
            )
        _note(run)
    return wrong


def _unfiled(run: building.Build) -> list[str]:
    return [each for each in left(run) if each not in run.after.get("filed", {})]


def _note(run: building.Build, *gone: str) -> None:
    """Keep what is known of it, and nothing else: its owner may have set it aside meanwhile."""
    kept = planning.load(run.id)
    assert isinstance(kept, building.Build)
    kept.after = {
        **{each: kept.after[each] for each in kept.after if each not in gone},
        **run.after,
    }
    kept.save()


def _path(run: building.Build) -> str:
    return f"repos/{run.repository}/issues/{run.number}"


def _allowed(plans: str) -> bool:
    """Whether the rules published beside the plans have this permission in them."""
    return ALLOWED in published(plans, RULES).splitlines()


def published(repository: str, path: str) -> str:
    """This file as it is on the default branch now, or "" where there is none."""
    raw = ("-H", "Accept: application/vnd.github.raw+json")
    try:
        return publishing._gh("api", *raw, f"repos/{repository}/contents/{path}")
    except Trouble as error:
        if "404" in str(error):
            return ""
        raise


# Whether it is live -----------------------------------------------------------------------------


def _live(run: building.Build) -> dict:
    """What GitHub was told of the deployments of the merge: "yes", "failed", "no" while they go on, or
    "" where nobody tells it. An older one that a newer took over from was live too."""
    seen = json.loads(publishing._gh("pr", "view", run.pull, "--json", "mergeCommit,mergedAt"))
    merged = datetime.fromisoformat(seen["mergedAt"]).timestamp()
    return {"merged": merged, "live": went_live(run.repository, seen["mergeCommit"]["oid"])}


def went_live(repository: str, commit: str) -> str:
    """The same of any commit."""
    states, there = set(), f"repos/{repository}"
    for each in json.loads(publishing._gh("api", f"{there}/deployments?sha={commit}&per_page=100")):
        told = json.loads(
            publishing._gh("api", f"{there}/deployments/{each['id']}/statuses?per_page=1")
        )
        states.add(told[0]["state"] if told else "pending")
    if not states:  # any other tool may tell of the commit, so that says nothing by itself
        return ""
    if {"failure", "error"} & states:
        return "failed"
    whole = json.loads(publishing._gh("api", f"{there}/commits/{commit}/status"))
    waits = whole["total_count"] and whole["state"] == "pending"  # one that is only announced
    return "no" if waits or states - {"success", "inactive"} else "yes"


# What the build left over -----------------------------------------------------------------------


def left(run: building.Build) -> list[str]:
    """The steps of the plan that were left out, that their owner left open, or that nobody confirmed."""
    out = [*(run.proof or {}).get("left", ()), *building._open(run)]
    return [*out, *sorted(building._unconfirmed(run))]


def _filed(run: building.Build, step: str, issue: dict) -> str:
    """The issue that covers this step: one that is there already, or a new one where the fix belongs."""
    plan = yaml.safe_load((run.folder / "plan.yaml").read_text(encoding="utf-8"))
    ticket = next(each for each in plan["tickets"] if str(each["id"]).upper() == step)
    where, ours = _belongs(run, ticket), f"{run.repository}#{run.number}"
    title = _title(run, step)
    there, near = _found(run, where, ours, title)
    if there:
        return there
    public = not _private(where)
    if public and _private(run.repository):
        raise Trouble(f"{where} is public, and its plan is not")
    labels, kind = _classified(issue, where)
    body = _body(run, plan, ticket, ours, public)
    if near:
        body += f"\nLook at this one first, it may be about the same: {near}\n"
    given = {"title": title, "body": body, "labels": labels, **kind}
    made = json.loads(
        publishing._gh("api", "-X", "POST", f"repos/{where}/issues", "--input", "-", given=given)
    )
    return made["html_url"]


def _title(run: building.Build, step: str) -> str:
    names = (plan_card.kept(run.folder) or {}).get("steps", {})
    return " ".join((names.get(step) or f"Step {step[1:]} of #{run.number}").split())


def _belongs(run: building.Build, ticket: dict) -> str:
    """The repository that the step names, of those the workspace has; without one, the issue's own.
    Its paths name none: they are always those of the repository it was planned for."""
    checkout = Path((run.folder / "checkout").read_text(encoding="utf-8"))
    beside = planning._top(config.load(checkout).plans_dir)
    said = " ".join(str(ticket.get(each) or "") for each in ("owner", "repo"))
    others = set()
    for folder in config.load(beside).repos.values():
        try:
            url = planning._git("config", "--get", "remote.origin.url", cwd=folder).strip()
        except (Failed, OSError):  # it is not on this Mac
            continue
        if not (found := publishing.REMOTE.fullmatch(url)):
            continue
        names = {found[1].rpartition("/")[2], Path(folder).name}
        named = any(re.search(rf"(?<![\w-]){re.escape(each)}(?![\w-])", said) for each in names)
        if named and found[1].casefold() != run.repository.casefold():
            others.add(found[1])
    return others.pop() if len(others) == 1 else run.repository


def _found(run: building.Build, where: str, ours: str, title: str) -> tuple[str, str]:
    """The issue in that repository that covers the step already, and one that only may. It covers it
    with the same title, open or for this issue. Any other that names this issue may be about
    something else, and a step that is lost costs more than an issue too many."""
    apart = where != run.repository
    query = f"repo:{where} is:issue in:title,body"
    named = f'"{ours}"' if apart else f'"{title}"'
    said = publishing._gh("api", "-X", "GET", "search/issues", "-f", f"q={query} {named}")
    # What no search finds yet.
    late = publishing._gh("api", f"repos/{where}/issues?state=all&per_page=50")
    near = ""
    for each in [*json.loads(said)["items"], *json.loads(late)]:
        url, text = each["html_url"], f"{each['title']}\n{each.get('body') or ''}"
        if "pull_request" in each or (where, each["number"]) == (run.repository, run.number):
            continue
        if url in run.after.get("filed", {}).values():  # that one is another step's
            continue
        same = each["title"].casefold() == title.casefold()
        names = bool(re.search(rf"{re.escape(ours)}(?!\d)", text))
        if same and (names or each["state"] == "open"):
            return url, ""
        near = near or (url if same or (apart and names) else "")
    return "", near


def _private(repository: str) -> bool:
    said = publishing._gh("repo", "view", repository, "--json", "visibility")
    return json.loads(said)["visibility"] != "PUBLIC"


def _classified(issue: dict, where: str) -> tuple[list[str], dict]:
    """The type and the area of the issue it comes from, as that repository says them. It has no status:
    its triage begins."""
    had = [each["name"] for each in issue["labels"]]
    kinds = [each for each in had if each in taxonomy.KINDS]
    native = (issue.get("type") or {}).get("name") or (taxonomy.KINDS[kinds[0]] if kinds else "")
    owner = json.loads(publishing._gh("api", f"repos/{where}"))["owner"]["type"]
    typed = owner == "Organization" and bool(native)  # a person's repository has no types
    if typed:
        kinds = [each for each in kinds if taxonomy.KINDS[each] == "Task"]
    elif not kinds:
        kinds = [each.lower() for each in (native,) if each.lower() in taxonomy.KINDS]
    area = [each for each in had if not each.startswith(APART) and each not in PAUSES]
    area = [each for each in area if each not in taxonomy.KINDS]
    labels = [each for each in (*kinds, *area) if each in publishing._labels(where)]
    return labels, {"type": native} if typed else {}


def _body(run: building.Build, plan: dict, ticket: dict, ours: str, public: bool) -> str:
    """What the issue says. In public it has no more of the private plan than its pull request has."""
    card = plan_card.kept(run.folder) or {}
    wanted, done = {str(each) for each in ticket.get("satisfies") or ()}, []
    for group in (plan.get("requirements") or {}).values():
        for each in group or ():
            for case in each.get("scenarios") or ():
                if str(case.get("id")) in wanted and not public:
                    done.append(f"- {_inert(case['when'])} → {_inert(case['then'])}")
    # A sign that begins a heading or a list would break the text apart.
    what, goal = (
        _inert(str(each).lstrip("#>*+- "))
        for each in (ticket["delivers"], card.get("change") or run.goal)
    )
    lines = ["## What", "", what, "", "## Why", "", goal]
    lines += [
        "",
        f"It is the part of {ours} that its build left over. The rest is merged: {run.pull}",
    ]
    lines += ["", "## Done when", "", *(done or ["- What is described above works for people."])]
    lines += ["", "## Next step", "", "Triage it."]
    if not public:
        lines[-1] += f" The approved plan it comes from is `{run.plan}`, step {ticket['id']}."
    return "\n".join(lines) + "\n"


# What its owner saw -----------------------------------------------------------------------------


def close(name: str, said: str = "") -> str:
    """Close the issue with what its owner saw as the proof, or with what a check saw where that was
    all of it, and take the build and its plan off the screen. A step that has no issue yet is still
    seen to."""
    from . import checking

    with _merged(name, "closed") as run:
        if not said.strip():
            if checking.result(run.after) != checking.WORKS:
                raise Refused("say what you saw: it is the proof that closes the issue")
            issue = json.loads(publishing._gh("api", _path(run)))
            if not checking.answers(run, issue["body"] or ""):
                raise Refused("the issue asks for something else since it was checked; check again")
        wrong = _closed(run, said.strip())
    planning.set_aside(name)
    told = f"{run.repository}#{run.number} is closed, with "
    return " ".join([f"{told}{'your words' if said.strip() else 'the proof'} on it.", *wrong])


def take_back(name: str) -> str:
    """Put what a check saw go wrong on the issue and have its triage begin again. Its build and its
    plan leave the screen: what mends it is planned anew."""
    from . import checking

    with _merged(name, "taken back") as run:
        if checking.result(run.after) != checking.FAILS:
            raise Refused("the check saw nothing that does not work")
        issue = json.loads(publishing._gh("api", _path(run)))
        if issue["state"] != "open":
            raise Refused("this issue is closed on GitHub; open it there first")
        _said_once(run, f"It does not work yet, seen after the merge of {run.pull}.", "")
        run.after["moved"] = True  # so nobody moves it to be checked again
        _note(run)
        for each in [label["name"] for label in issue["labels"]]:
            if each.startswith("status:"):
                there = f"{_path(run)}/labels/{quote(each, safe='')}"
                publishing._gh("api", "-X", "DELETE", there)
    planning.set_aside(name)
    return f"{run.repository}#{run.number} waits for triage again, with what the check saw on it."


@contextlib.contextmanager
def _merged(name: str, wants: str):
    """The merged build whose issue its owner acts on, while nothing else of Dispatcher's does."""
    runtime = controls.runtime_boundary()
    try:
        runtime.require_operator()
    except runtime.ControlError as error:
        raise Refused(str(error)) from error
    with _alone(planning.load(name), WAIT_SECONDS) as ours:
        if not ours:
            raise Refused("Dispatcher is at work on this issue; try again in a minute")
        run = planning.load(name)
        if not isinstance(run, building.Build) or run.phase != "ready" or run.became != "merged":
            raise Refused(f"only the issue of a merged build that is still open can be {wants}")
        place = publishing._place(run)
        if not place or not _allowed(place[0]):
            raise Refused("the published rules do not let Dispatcher change this issue yet")
        yield run


def _said_once(run: building.Build, begins: str, said: str) -> None:
    """Write this on the issue, with what a check saw. It is there already where a step after it went
    wrong, and is not said twice."""
    from . import checking

    found = run.after.get("found")
    words = "\n\n".join(filter(None, (begins, said, checking.report(found) if found else "")))
    if run.after.get("said") != words:
        post = ("api", "-X", "POST", f"{_path(run)}/comments", "--input", "-")
        publishing._gh(*post, given={"body": f"{words.rstrip()}\n"})
        run.after["said"] = words
        _note(run)


def _closed(run: building.Build, said: str) -> list[str]:
    _said_once(run, f"Checked after the merge of {run.pull}:", said)
    given = {"state": "closed", "state_reason": "completed"}
    publishing._gh("api", "-X", "PATCH", _path(run), "--input", "-", given=given)
    issue = json.loads(publishing._gh("api", _path(run)))
    if issue["state"] != "closed":
        raise Trouble(f"{run.repository}#{run.number} is still open; close it on GitHub")
    run.after["closed"] = True
    _note(run)
    return _file(run, issue)


def rows(run: building.Build, card: dict) -> list[list]:
    """What is known since the merge, and what is left to check: whether each is well, and what it says."""
    after = run.after
    asks = time.time() - after.get("merged", time.time()) < LOOKS_SECONDS
    live = {
        "yes": [True, "It is live"],
        "no": [False, "It is not live yet" if asks else "GitHub never said that it is live"],
        "failed": [False, "GitHub says that it did not go live"],
    }.get(after.get("live") or "")
    said, seen = [live] if live else [], after.get("found")
    if not live and after.get("moved"):
        said = [[False, card.get("live") or "GitHub does not say when it is live"]]
    for step, url in after.get("filed", {}).items():
        said.append([True, f"Left over: {_title(run, step)}. It is in {_short(url)}"])
    if seen:
        said += _seen(seen)
    if after.get("closed"):
        return [*said, [True, "Its issue is closed"]]
    if after.get("refused") and not seen:
        said.append([False, f"Its check did not start: {after['refused']}"])
    if after.get("holds") and not seen:
        said.append([False, f"An agent checks it once {after['holds']}, or when you choose to"])
    if after.get("moved") and card.get("after") and not seen:
        said.append([False, f"Check it where people use it: {card['after']}"])
    return said


def _seen(found: dict) -> list[list]:
    """What a check saw: what does not work first, then what is its owner's, then what works."""
    from . import checking

    begins = {checking.FAILS: "Doesn't work: ", checking.UNSURE: "For you: ", checking.WORKS: ""}
    rows = []
    for how, says in begins.items():
        for each in (row for row in found["rows"] if row["result"] == how):
            proof = "" if how == checking.WORKS else f". {each['proof']}"
            rows.append([how == checking.WORKS, f"{says}{each['short'].rstrip('.')}{proof}"])
    return rows


def _short(url: str) -> str:
    owner, _, rest = url.removeprefix("https://github.com/").partition("/")
    return rest.replace("/issues/", "#") if owner else url
