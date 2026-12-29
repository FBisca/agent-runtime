"""What a planned issue shows on GitHub: its plan, as one pull request in the plans repository, and
its status label.

It is done only for a repository that has the label `status:plan-review`, whose plans are kept in a
private repository on GitHub. This program writes there itself, by the operator's own login: the
agents have none. What GitHub refuses is kept with the run and shown; no plan or build waits for it.
"""

import base64
import json
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import quote

from agent_orchestrator import config

from . import plan_card, plan_concerns, prompts, records, team_board, triage_evidence
from .discovery import PreviewError

PLANNED, REVIEW = "status:ready-to-plan", "status:plan-review"
BUILT, BUILDING, FINISHED = "status:ready-to-build", "status:building", "status:ready-to-review"
AFTER = "status:verify"  # where a person's merge puts an issue: no run moves it back
FILES = ("plan.yaml", "brief.md")
SECONDS, PAUSE_SECONDS = 60, 3.0
REMOTE = re.compile(r"(?:https://github\.com/|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?/?")
# What GitHub would act on in an agent's words: an issue to link or, after "fixes", to close.
POINTS = re.compile(
    r"(?:https?://)?(?:[\w.-]+/)?[\w.-]+/[\w.-]+/(?:issues|pull|discussions)/\d+"
    r"|(?:[\w.-]+/[\w.-]+)?#\d+|(?<![A-Za-z0-9])GH-\d+",
    re.IGNORECASE,
)
NUMBER = re.compile(r"(#|GH-|/)(?=\d+)", re.IGNORECASE)
AT, APART = re.compile(r"@(?=\w)"), "@\u200b"
COMMIT = (
    "mutation($input:CreateCommitOnBranchInput!){createCommitOnBranch(input:$input){commit{oid}}}"
)


HELD = (
    "query($owner:String!,$name:String!,$at:String!){repository(owner:$owner,name:$name)"
    "{object(expression:$at){... on Blob{text}}}}"
)


class Trouble(PreviewError):
    """GitHub, or what would be published, stood in the way."""


class Unfit(Trouble):
    """It would be in the way at every try, so whoever wrote it has to change it."""


def _guarded(does):
    """Keep what goes wrong in this step with the run, instead of ending it, until it goes well."""

    def guarded(run, *given) -> None:
        said = ""
        try:
            does(run, *given)
        except Exception as error:  # whatever it is, no plan or build is lost for it
            said = " ".join(f"{error or type(error).__name__}".split())
            said = said if len(said) <= 300 else f"{said[:299]}…"
        if run.github.get(does.__name__, "") != said:
            _keep(run, **{does.__name__: said})

    return guarded


def _keep(run, **steps: str) -> None:
    """Save what is known of GitHub, and nothing else: the run may have gone on elsewhere."""
    from . import planning

    kept = planning.load(run.id)
    said = {**kept.github, **steps}
    run.github = {step: why for step, why in said.items() if why}
    kept.proposal, kept.proposed, kept.label = run.proposal, run.proposed, run.label
    kept.github = run.github
    kept.save()


def refuses(run, texts: dict[str, str]) -> str:
    """Why these cannot be written down with this plan. Where GitHub does not say, nothing: it is
    asked again before they are published."""
    try:
        if not (place := _place(run)):
            return ": this plan gets no pull request to carry them; make it a ticket of the owner's"
        _require_new(run, texts, *place)
    except Unfit as error:
        return str(error)
    except Trouble:
        pass
    return ""


def _require_new(run, texts: dict[str, str], repository: str, main: str, folder: str) -> None:
    """Refuse a text that would replace one its owner never saw replaced, or stand among the plans.
    What an earlier version of this plan wrote down may change."""
    was, (owner, _, name) = records.kept(run.folder / "before"), repository.partition("/")
    for path, text in texts.items():
        if folder == "." or f"{path}/".casefold().startswith(f"{folder}/".casefold()):
            raise Unfit(f"{path}: that folder is for plans; choose where decisions stand")
        asks = {"owner": owner, "name": name, "at": f"{main}:{path}"}
        said = _gh("api", "graphql", "--input", "-", given={"query": HELD, "variables": asks})
        held = json.loads(said)["data"]["repository"]["object"]
        if held and held.get("text") not in (text, was.get(path)):
            raise Unfit(f"{path}: it exists already; only a new file can be written down")


@_guarded
def publish(run) -> None:
    """Put a whole plan in its pull request: a new one, or that of the plan it was written for."""
    if place := _place(run):
        _publish(run, *place)


@_guarded
def approve(run) -> None:
    """Merge the pull request of a plan the operator approved, as they saw it and nothing else."""
    if not (place := _place(run)):
        return
    if not run.proposal:
        _publish(run, *place)
    seen = _pull(run.proposal)
    if seen["state"] == "MERGED":
        return
    if seen["state"] != "OPEN":
        raise Trouble("the plan's pull request was closed, so it was not merged")
    if seen["headRefOid"] != run.proposed:
        raise Trouble("the plan's pull request was changed on GitHub, so it was not merged")
    _gh("pr", "edit", run.proposal, "--body-file", "-", given=_body(run))  # with the last answers
    for left in reversed(range(3)):
        try:
            _gh("pr", "merge", run.proposal, "--squash", "--match-head-commit", run.proposed)
            break
        except Trouble:  # just after a change, GitHub does not know yet whether it can
            if not left:
                raise
            time.sleep(PAUSE_SECONDS)
    _keep(run, publish="")
    _gh("api", "-X", "DELETE", f"repos/{place[0]}/git/refs/heads/{seen['headRefName']}")


@_guarded
def withdraw(run) -> None:
    """Close the pull request of a plan that was set aside, unless a newer plan goes on in it, or
    somebody else committed to it."""
    from . import planning

    others = [each for each in planning.runs() if each.id != run.id and each.phase != "set aside"]
    if not run.proposal or run.proposal in [each.proposal for each in others]:
        return
    seen = _pull(run.proposal)
    if seen["state"] == "OPEN" and seen["headRefOid"] == run.proposed:
        _gh("pr", "close", run.proposal)


@_guarded
def move(run, *only: str) -> None:
    """Give the run's issue the status label that is true of it now, in place of the one it has;
    with `only`, where it has one of those, and nobody gave it another."""
    if not _place(run):
        return
    wanted, issue = status(run), f"repos/{run.repository}/issues/{run.number}"
    said = json.loads(_gh("api", issue))
    had = [each["name"] for each in said["labels"] if each["name"].startswith("status:")]
    kept = AFTER in had and wanted != AFTER  # with both, one of them could not be taken off
    if said["state"] != "open" or kept or (only and not set(had) & set(only)):
        return
    if run.label != wanted:
        run.label = wanted
        _keep(run)
    if had == [wanted]:
        return
    if wanted not in _labels(run.repository):
        raise Trouble(f"{run.repository} has no label {wanted}")
    if wanted not in had:
        _gh("api", "-X", "POST", f"{issue}/labels", "--input", "-", given={"labels": [wanted]})
    for each in had:
        if each != wanted:
            _gh("api", "-X", "DELETE", f"{issue}/labels/{quote(each, safe='')}")
    now = [each["name"] for each in json.loads(_gh("api", issue))["labels"]]
    if [each for each in now if each.startswith("status:")] != [wanted]:
        raise Trouble(f"#{run.number} does not show {wanted} yet; check its labels")


def status(run) -> str:
    """How far the issue is, by the newest run that says so."""
    from . import building, planning

    every = [*planning.runs(), *planning.runs("building")]
    for each in sorted(every, key=lambda each: -each.began):
        if (each.repository, each.number) != (run.repository, run.number):
            continue
        if isinstance(each, building.Build) and (
            each.phase != "set aside" or (each.id == run.id and each.after.get("owes"))
        ):
            if each.renews:  # it is built, and only brought up to date
                return FINISHED
            if each.became == "merged":  # which moves an issue only where the rules let it
                return AFTER if each.after.get("allowed") else FINISHED
            return {"ready": FINISHED, "failed": BUILT, "stopped": BUILT}.get(each.phase, BUILDING)
        if each.phase == "ready":
            return REVIEW
        if each.phase not in planning.OVER:
            return PLANNED
    return PLANNED


def _place(run) -> tuple[str, str, str] | None:
    """Where its plans are published: the repository, its default branch and the folder in it. None
    where they are not on GitHub, or the issue's repository does not have these labels."""
    from . import planning

    checkout = Path((run.folder / "checkout").read_text(encoding="utf-8"))
    plans = config.load(checkout).plans_dir.resolve()
    top = planning._top(plans).resolve()
    remote = REMOTE.fullmatch(
        planning._git("config", "--get", "remote.origin.url", cwd=top).strip()
    )
    if not remote or REVIEW not in _labels(run.repository):
        return None
    view = _gh("repo", "view", remote[1], "--json", "nameWithOwner,visibility,defaultBranchRef")
    said = json.loads(view)
    if said["visibility"] == "PUBLIC":
        raise Unfit(f"{said['nameWithOwner']} is public, so the plan was not published there")
    return (
        said["nameWithOwner"],
        said["defaultBranchRef"]["name"],
        plans.relative_to(top).as_posix(),
    )


def _publish(run, repository: str, main: str, folder: str) -> None:
    from . import planning

    body, title = _body(run), _title(run)
    files = {f"{_in(folder, run.plan)}/{each}": (run.folder / each).read_bytes() for each in FILES}
    written = records.kept(run.folder)
    _require_new(run, written, repository, main, folder)
    files |= {path: text.encode() for path, text in written.items()}
    before = planning.load(run.instead) if run.instead else None
    pull = run.proposal or (before.proposal if before else "")
    seen = _pull(pull) if pull else {"state": ""}
    gone, ours = [], (run.proposed, before.proposed if before else "")
    # One that anybody else committed to is left to them: its merge would take what nobody saw here.
    if seen["state"] == "OPEN" and seen["headRefOid"] in ours:
        branch, head = seen["headRefName"], seen["headRefOid"]
        there = {f"{_in(folder, before.plan)}/{x}" for x in FILES} if before else set()
        there |= set(records.kept(before.folder)) if before else set()
        if there := there - set(files):
            held = json.loads(_gh("pr", "view", pull, "--json", "files"))["files"]
            gone = [each["path"] for each in held if each["path"] in there]
    else:
        pull, branch = "", f"plan/{run.number}-{run.id[-6:]}"
        head = _branched(repository, main, branch)
    given = {
        "branch": {"repositoryNameWithOwner": repository, "branchName": branch},
        "message": {"headline": title},
        "expectedHeadOid": head,
        "fileChanges": {
            "additions": [
                {"path": path, "contents": base64.b64encode(text).decode()}
                for path, text in files.items()
            ],
            "deletions": [{"path": path} for path in gone],
        },
    }
    said = _gh(
        "api", "graphql", "--input", "-", given={"query": COMMIT, "variables": {"input": given}}
    )
    run.proposed = json.loads(said)["data"]["createCommitOnBranch"]["commit"]["oid"]
    if pull:
        _gh("pr", "edit", pull, "--title", title, "--body-file", "-", given=body)
    else:
        into = ("-R", repository, "--base", main, "--head", branch)
        made = _gh("pr", "create", *into, "--title", title, "--body-file", "-", given=body)
        pull = made.strip().splitlines()[-1]
    run.proposal = pull
    _keep(run)


def _branched(repository: str, main: str, branch: str) -> str:
    """The tip of the run's own branch, which a try that was cut short may have made already."""
    refs = f"repos/{repository}/git"
    there = json.loads(_gh("api", f"{refs}/matching-refs/heads/{branch}"))
    if there:
        return there[0]["object"]["sha"]
    tip = json.loads(_gh("api", f"{refs}/ref/heads/{main}"))["object"]["sha"]
    _gh("api", f"{refs}/refs", "--input", "-", given={"ref": f"refs/heads/{branch}", "sha": tip})
    return tip


def _in(folder: str, name: str) -> str:
    return name if folder == "." else f"{folder}/{name}"


# What the pull request says ---------------------------------------------------------------------


def _title(run) -> str:
    """The issue's title, which becomes the commit's: code marks would not hold GitHub back there."""
    line = " ".join(run.title.replace("`", "").split())
    line = line if len(line) <= 90 else f"{line[:89]}…"
    line = POINTS.sub(lambda found: NUMBER.sub("\\1\u200b", found[0]), line)
    return f"docs(plans): {AT.sub(APART, line)}"


def _body(run) -> str:
    """What the operator decides by: the plan's card with their answers, and what was raised."""
    said, board = plan_card.kept(run.folder), team_board.read(run.id) or {}
    lines = [f"**{_inert(said['change'] if said else run.goal)}**", ""]
    if said:
        for name in ("today", "after", "affects"):
            lines += [f"**{name.capitalize()}:** {_inert(said[name])}", ""]
    count = f"{run.tickets} ticket{'' if run.tickets == 1 else 's'}"
    lines += [
        f"For {run.repository}#{run.number}, in {count}. Each decision has its reason in `brief.md`."
    ]
    if also := records.titles(run.folder):
        lines += ["", f"Merging it also writes down: {_inert('; '.join(also))}."]
    if run.unvalidated:
        lines += ["", prompts.SAID]
    if said and said["asks"]:
        lines += ["", "## Questions", "", *(_asked(each, said["answers"]) for each in said["asks"])]
    if words := _remarks(run):
        lines += ["", "## What the owner asked to change", "", *(f"> {_inert(x)}" for x in words)]
    if concerns := plan_concerns.rows(run.folder, board) if board else []:
        lines += ["", "## The reviewer's concerns", ""]
        for each in concerns:
            about, concern, better = (_inert(each[x]) for x in ("about", "concern", "suggestion"))
            came = each["came"] or {}
            how = f" Settled: {_inert(came['how'])}" if plan_concerns.settled(each) else ""
            still = " **Still open.**" if came and not how else ""
            still = " **A note.**" if plan_concerns.noted(each) else still
            lines.append(f"- **{about}** {concern} Suggested: {better}{how}{still}")
    body = "\n".join([*lines, ""])
    if triage_evidence.SENSITIVE_TEXT.search(body):
        raise Trouble("the plan's summary may hold a secret, so it was not published")
    return body


def _asked(each: dict, answers: dict[str, int | str]) -> str:
    answer, options = answers.get(each["id"]), each["options"]
    if answer is None:
        said = f"As planned: {options[0]['says']}"
    elif isinstance(answer, int):
        said = f"Answer: {options[answer]['says']}"
    else:
        said = f"Answer: {answer}"
    left = " (not in this plan)" if answer not in (None, 0) else ""
    case = " · ".join([*each["example"], each["question"]])
    return f"- **{_inert(each['title'])}.** {_inert(case)} {_inert(said)}{left}"


def _remarks(run) -> list[str]:
    """What the owner said of the plan that this one was written for."""
    file = run.folder / "before" / "remarks.md"
    if not file.is_file():
        return []
    said = file.read_text(encoding="utf-8").partition("\n# The reviewer's concerns")[0]
    return [line for line in said.splitlines()[1:] if line.strip()]


def _inert(text: str) -> str:
    """One line in which GitHub names nobody, and links and closes nothing."""
    line, said, at = " ".join(text.replace("`", "").split()), "", 0
    for found in POINTS.finditer(line):
        said += _escaped(line[at : found.start()]) + f"`{found[0]}`"
        at = found.end()
    return said + _escaped(line[at:])


def _escaped(text: str) -> str:
    for sign, plain in (("\\", "\\\\"), ("&", "&amp;"), ("<", "&lt;"), ("[", "\\[")):
        text = text.replace(sign, plain)
    return AT.sub(APART, text)


# GitHub -----------------------------------------------------------------------------------------


def _pull(url: str) -> dict:
    return json.loads(_gh("pr", "view", url, "--json", "state,headRefName,headRefOid"))


def _labels(repository: str) -> set[str]:
    said = _gh("label", "list", "-R", repository, "--limit", "500", "--json", "name")
    return {each["name"] for each in json.loads(said)}


def _gh(*args: str, given: dict | str | None = None) -> str:
    text = json.dumps(given) if isinstance(given, dict) else given
    try:
        said = subprocess.run(
            ["gh", *args], input=text or "", capture_output=True, text=True, timeout=SECONDS
        )
    except subprocess.TimeoutExpired as error:
        raise Trouble(f"GitHub did not answer {' '.join(args[:2])}") from error
    if said.returncode:
        raise Trouble(f"GitHub refused {' '.join(args[:2])}: {said.stderr.strip()[-200:]}")
    return said.stdout
