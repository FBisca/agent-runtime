"""`run --publish`: the driver pushes the workers' branches and opens their pull requests.

A worker in a sandbox holds no login, so it only commits. Its hand-in is published once verify passed
it: the driver pushes the commit the report names to the ticket's own branch, and opens the draft pull
request the later gates read. A push replaces only what the driver itself published before, or what the
hand-in contains, so a commit somebody else put on the branch stops the unit instead of being lost.
"""

import json
import re
import subprocess

from .runtime import TREE_TIMEOUT, run

PUBLISHED_PREFIX = "feat/"
# What the driver last published on each branch. Only the driver writes here: a remote's own refs move with
# every fetch in this clone, and would take somebody else's commit for one of ours.
PUBLISHED_REFS = "refs/agent-orchestrator/published/"
PUSH_RULES = (  # what the contract tells a worker, and what it says when the driver publishes
    (
        "- When the host refuses a push, a pull request or an install, commit locally and hand in BLOCKED naming "
        "the command and the refusal.\n",
        "- You have no GitHub login: never push, fetch or call `gh`. The driver pushes your commits, opens the "
        'pull request and fetches the base before a rebase. Hand in `"pr": null`. When an install or a site is '
        "refused, commit locally and hand in BLOCKED naming the command and the refusal.\n",
    ),
    (
        "- Commit with Conventional Commits and push the branch.",
        "- Commit with Conventional Commits; only what is committed is published.",
    ),
)


class Unreachable(ValueError):
    """What a round needs from the remote could not be fetched."""


def publishes(driver):
    return bool(getattr(driver.args, "publish", False))


def published_contract(driver, text):
    """The contract the workers of this run read."""
    if publishes(driver):
        for usual, ours in PUSH_RULES:
            assert usual in text
            text = text.replace(usual, ours)
    return text


def commit_words(driver):
    return "Commit" if publishes(driver) else "Commit and push"


def ci_words(driver):
    """What a worker does about a failure that is not its own."""
    if publishes(driver):
        return "commit nothing for it and hand in BLOCKED, naming the check and its run id: you cannot re-run it."
    return (
        "re-run the failed jobs with `gh run rerun <run id> --failed`, wait for the run to finish, and when it is "
        "green hand in COMPLETE with a `notes` line naming the flaky check."
    )


def open_words(driver):
    base = driver.args.base.partition("/")[2]
    if publishes(driver):
        return "Then commit: the driver opens the draft pull request against %s." % base
    return "Then open a draft pull request against %s." % base


def _git(driver, *args, timeout=60):
    return run(["git", "-C", str(driver.repo), *args], timeout=timeout)


def _names(driver, task):
    """The remote, the ticket's own branch, and the ref that holds what the driver last published on it."""
    branch = PUBLISHED_PREFIX + task["packet"]["worker"]
    return driver.args.base.partition("/")[0], branch, PUBLISHED_REFS + branch


def _at_remote(driver, remote, branch):
    """The commit the remote has on the branch now, or nothing."""
    said = _git(driver, "ls-remote", remote, "refs/heads/" + branch, timeout=TREE_TIMEOUT)
    return said.partition("\t")[0]


def _published(driver, held):
    return _git(driver, "for-each-ref", "--format=%(objectname)", held)


def publish(driver, task_id, report):
    """The report with the pull request its commit is now on."""
    task, head = driver.task(task_id), report["head"]
    remote, branch, held = _names(driver, task)
    there = _at_remote(driver, remote, branch)
    if there and there not in (head, _published(driver, held)):
        _git(
            driver, "fetch", "-q", "--no-tags", remote, "refs/heads/" + branch, timeout=TREE_TIMEOUT
        )
        if _git(driver, "rev-list", "--max-count=1", there, "^" + head):
            raise ValueError(
                "%s on %s holds %s, which the driver did not publish and the hand-in does not contain; the commit "
                "is in this clone, so the worker can merge it" % (branch, remote, there[:12])
            )
    if there != head:
        lease = "--force-with-lease=refs/heads/%s:%s" % (branch, there)
        target = "%s:refs/heads/%s" % (head, branch)
        # Verify ran the checks in the ticket's checkout; a hook would run in this one, with the login.
        _git(driver, "push", "-q", "--no-verify", lease, remote, target, timeout=TREE_TIMEOUT)
    _git(driver, "update-ref", held, head)
    return dict(report, pr=_opened(driver, task, branch, report))


def _opened(driver, task, branch, report):
    """The unit's open pull request, or a new draft."""
    known = driver.pr_of(task["packet"]["task_id"]) or _found(driver, task, branch)
    if known:
        return known
    base = driver.args.base
    commits = "%s..%s" % (base, report["head"])
    subjects = _git(driver, "log", "--reverse", "--format=%s", commits).splitlines()
    body = [report["summary"]]
    for title, name in (("Decisions", "decisions"), ("Notes", "notes")):
        if said := report.get(name):
            body += ["", "## " + title, "", *("- " + " ".join(str(each).split()) for each in said)]
    argv = ["pr", "create", "--draft", "--base", base.partition("/")[2], "--head", branch]
    argv += ["--title", subjects[0] if subjects else task["packet"]["objective"]]
    code, out, err = driver.gh(
        [*argv, "--body", "\n".join(body)], timeout=120, cwd=task["packet"]["checkout"]
    )
    found = re.findall(r"https?://\S+/pull/\d+", out or "")
    if code != 0 or not found:
        raise ValueError("gh pr create failed: %s" % ((err or out).strip()[:300] or "no url"))
    return found[-1]


def _found(driver, task, branch):
    """An open pull request of the branch that no report names: its answer was lost when it was made."""
    argv = ["pr", "list", "--head", branch, "--base", driver.args.base.partition("/")[2]]
    code, out, err = driver.gh(
        [*argv, "--state", "open", "--json", "url"], timeout=60, cwd=task["packet"]["checkout"]
    )
    if code != 0:
        raise ValueError("gh pr list failed: %s" % ((err or out).strip()[:300] or "no answer"))
    closed = driver.closed_prs(task["packet"]["unit"])
    return next((row["url"] for row in json.loads(out or "[]") if row["url"] not in closed), None)


def refresh_branch(driver, task):
    """Bring what GitHub has to a worker that cannot fetch: the base, for a rebase, and what GitHub
    added to the branch, such as the update the driver asked it for. A branch that went another way
    is left as it is, so that the next push is refused."""
    try:
        _refresh(driver, task)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        raise Unreachable("the branch could not be brought up to date: %s" % error) from error


def _refresh(driver, task):
    remote, branch, held = _names(driver, task)
    base = driver.args.base.partition("/")[2]
    spec = "+refs/heads/%s:refs/remotes/%s/%s" % (base, remote, base)
    _git(driver, "fetch", "-q", remote, spec, timeout=TREE_TIMEOUT)
    before, there = _published(driver, held), _at_remote(driver, remote, branch)
    if not before or there in (
        "",
        before,
    ):  # nothing published yet, a deleted branch, or nothing new
        return
    _git(driver, "fetch", "-q", "--no-tags", remote, "refs/heads/" + branch, timeout=TREE_TIMEOUT)
    checkout = ["git", "-C", task["packet"]["checkout"]]
    joined = subprocess.run(
        [*checkout, "merge", "-q", "--ff-only", there],
        capture_output=True,
        text=True,
        timeout=TREE_TIMEOUT,
    )
    if joined.returncode == 0 and run([*checkout, "rev-parse", "HEAD"]) == there:
        _git(driver, "update-ref", held, there)
