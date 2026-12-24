"""`run --publish`: the driver pushes the workers' branches and opens their pull requests.

A worker in a sandbox holds no login, so it only commits. Its hand-in is published once verify passed
it: the driver pushes the commit the report names to the ticket's own branch, and opens the draft pull
request the later gates read. A push replaces only what the driver itself published before, so a commit
somebody else put on the branch stops the unit instead of being lost.
"""

import re
import subprocess

from .runtime import TREE_TIMEOUT, run

PUBLISHED_PREFIX = "feat/"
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


def open_words(driver):
    base = driver.args.base.partition("/")[2]
    if publishes(driver):
        return "Then commit: the driver opens the draft pull request against %s." % base
    return "Then open a draft pull request against %s." % base


def _git(driver, *args, timeout=60):
    return run(["git", "-C", str(driver.repo), *args], timeout=timeout)


def _names(driver, task):
    """The remote, the unit's branch, and the ref that holds what the driver last published on it."""
    remote, branch = driver.args.base.partition("/")[0], task["checkout_at_claim"]["branch"]
    if not branch.startswith(PUBLISHED_PREFIX):
        raise ValueError("only a %s branch is published, not %r" % (PUBLISHED_PREFIX, branch))
    return remote, branch, "refs/remotes/%s/%s" % (remote, branch)


def publish(driver, task_id, report):
    """The report with the pull request its commit is now on."""
    task, head = driver.task(task_id), report["head"]
    remote, branch, held = _names(driver, task)
    before = _git(driver, "for-each-ref", "--format=%(objectname)", held)
    if before != head:
        lease = "--force-with-lease=refs/heads/%s:%s" % (branch, before)
        target = "%s:refs/heads/%s" % (head, branch)
        _git(driver, "push", "-q", lease, remote, target, timeout=TREE_TIMEOUT)
        _git(driver, "update-ref", held, head)
    return dict(report, pr=_opened(driver, task, branch, report))


def _opened(driver, task, branch, report):
    """The unit's open pull request, or a new draft."""
    known = driver.pr_of(task["packet"]["task_id"])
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


def refresh_branch(driver, task):
    """Bring what GitHub has to a worker that cannot fetch: the base, for a rebase, and what GitHub
    added to the branch, such as the update the driver asked it for. A branch that went another way
    is left as it is, so that the next push is refused."""
    remote, branch, held = _names(driver, task)
    base = driver.args.base.partition("/")[2]
    spec = "+refs/heads/%s:refs/remotes/%s/%s" % (base, remote, base)
    _git(driver, "fetch", "-q", remote, spec, timeout=TREE_TIMEOUT)
    before = _git(driver, "for-each-ref", "--format=%(objectname)", held)
    if not before:
        return
    _git(driver, "fetch", "-q", "--no-tags", remote, "refs/heads/" + branch, timeout=TREE_TIMEOUT)
    there = _git(driver, "rev-parse", "FETCH_HEAD")
    if there == before:
        return
    checkout = ["git", "-C", task["packet"]["checkout"]]
    joined = subprocess.run(
        [*checkout, "merge", "-q", "--ff-only", there],
        capture_output=True,
        text=True,
        timeout=TREE_TIMEOUT,
    )
    if joined.returncode == 0 and run([*checkout, "rev-parse", "HEAD"]) == there:
        _git(driver, "update-ref", held, there)
