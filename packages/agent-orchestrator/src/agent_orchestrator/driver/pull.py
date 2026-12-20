"""The pull request lane: one non-blocking poll, its checks, its conflicts, its merge and what a merge settles.

A worker opens a draft pull request with its report. `Pull` keeps it a draft while the review runs, polls
its checks once a round (nothing waits, no fix round is raised for checks that are not there yet), marks it
ready once the last review passed on green checks, brings it up to date with a base that moved, and takes a
conflict to a fix round of its own. The checks it saw are the evidence a CI fix round quotes, and a merge -
by the driver or by hand - completes the unit, writes its status, defers the findings nobody settled and
keeps or removes its worktree.

It lives beside `__init__.py` rather than in it because no module of the package may pass a thousand lines,
and because everything the driver asks GitHub, and everything it writes down once GitHub answered, is one
lane with one home.
"""

import copy
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .. import config as repo_config
from .. import contracts, narrate, timeutil
from ..ci_log import FAILED_BUCKETS, PENDING_BUCKETS, logs_readable, placeholder, read_log
from ..invariants import PARKED, next_path
from .book import ARCHIVE, checkpoint
from .local_ci import LocalCi
from .records import last_verdict, merge_state, open_attempt, reported_attempt, unit_attempt
from .report import item_text
from .runtime import head_of


def _engine():
    """The package this module is split from, asked when GitHub is spoken to.

    `gh` goes through the one seam the suite answers (`driver.gh_process`) and a merge enters the plan's
    next state through `driver.enter_plan_state`; a test patches those names on the package. A name bound
    here at import time would answer the real one and ignore the seam the test installed, so the package is
    asked each time, the way `Gates` and `Spawning` ask it.
    """
    return sys.modules[__name__.rpartition(".")[0]]


# What a fix round shows of a failing step: the last lines of its log, never the start; the full log is at log_path.
CI_STEP_LINES = 50
CI_EXCERPT_CHARS = 8192


def failed_steps(run_log, job):
    """{step: its lines} of one job in a `gh run view --log-failed` log, whose lines are `job<TAB>step<TAB>text`. A log
    that names no such job is taken whole; an empty log has no failed step at all: the runner broke, not the code."""
    steps = {}
    for line in run_log.splitlines():
        name, _, rest = line.partition("\t")
        if name == job:
            step, _, text = rest.partition("\t")
            steps.setdefault(step, []).append(text)
    if not steps and run_log.strip():
        steps[""] = run_log.splitlines()
    return steps


def log_tail(text, limit=CI_EXCERPT_CHARS):
    """The last `limit` characters of a log, starting at a whole line."""
    if len(text) <= limit:
        return text
    tail = text[-limit:]
    return tail.split("\n", 1)[1] if "\n" in tail else tail


def _checks_state(drive, code, rows):
    """What one `gh pr checks` read says: green, pending, none, failed or error, from the buckets it printed.

    A failed check whose run's logs are still a placeholder is `pending`: there is no evidence to quote yet. The
    exit codes `gh pr checks` uses are 0 (all passed), 1 (some failed) and 8 (still running); anything else is an
    error rather than a verdict.
    """
    buckets = {str(row.get("bucket") or "").lower() for row in rows}
    if buckets & FAILED_BUCKETS:
        return "failed" if logs_readable(drive, rows) else "pending"
    if buckets & PENDING_BUCKETS:
        return "pending"
    if code == 0 and rows:
        return "green"
    if code in (0, 1, 8) and not rows:
        return "none"
    if code in (0, 1, 8):
        return "pending"
    return "error"


class Pull:  # noqa: PLR0904
    """The run's pull request lane, held by the Driver: one method per way GitHub is asked or answered.

    A member asks the driver it belongs to for everything else - the record, the plan, the log, the gate a
    fix round is handed - so the lane reads as the one thing it asks, and a member added here carries no
    second copy of a rule the engine already owns.
    """

    def __init__(self, driver):
        self.driver = driver
        self._waits_logged = set()

    def __getattr__(self, name):
        """The engine behind the lane: the record, the log and the report are the Driver's own, and only
        what the driver asks GitHub lives here."""
        return getattr(self.driver, name)

    # ---- PR, CI and merge: one non-blocking poll in the loop -----------------------------------------------
    # The worker opens a draft pull request with its report. The driver keeps it a draft while the review runs,
    # polls its checks on every round (nothing waits, no fix round is raised for checks that are not there yet), and
    # marks it ready (`gh pr ready`) once the last review passed with green checks. From then on the unit waits for
    # the merge: it holds no worker slot and the driver only polls `gh` for it.

    def gh(self, argv, timeout=60, cwd=None):
        """Run `gh` and return (exit code, stdout, stderr). A `gh` that cannot run is an error, not a guess."""
        try:
            result = _engine().gh_process(argv, timeout=timeout, **({"cwd": cwd} if cwd else {}))
        except subprocess.TimeoutExpired:
            return 1, "", "gh timed out"
        except OSError as error:
            return 1, "", str(error)
        return result.returncode, result.stdout, result.stderr

    @property
    def local(self):
        """The local CI lane when the run says `--local-ci`, else None. It holds the runs this driver started, so
        one is made on the first ask and kept."""
        if not getattr(self.driver.args, "local_ci", False):
            return None
        held = self.driver.__dict__.get("_local_ci")
        if held is None:
            held = self.driver.__dict__["_local_ci"] = LocalCi(self.driver, CI_STEP_LINES)
        return held

    def closed_prs(self, unit):
        """The pull requests this unit's gate has already seen closed: recorded when it happened, never guessed."""
        with self.book() as data:
            return {
                task["pr_closed"]
                for task in data["tasks"].values()
                if task.get("packet", {}).get("unit") == unit and task.get("pr_closed")
            }

    def pr_url(self, task_id):
        """The unit's pull request: a fix round opens none, so fall back to an earlier attempt's report."""
        task = self.task(task_id)
        with self.book() as data:
            reports = [
                t["report"]
                for t in data["tasks"].values()
                if t["packet"].get("unit") == task["packet"]["unit"] and t.get("report")
            ]
        named = [r["pr"] for r in reports if r.get("pr")]
        # A pull request the merge gate has already seen closed is not this unit's: the Lead closed it to send the
        # work back, so a later attempt's branch needs one of its own. The ledger records it (`pr_closed`), so this
        # fallback answers without spending another `gh` call.
        closed = self.closed_prs(task["packet"]["unit"])
        url = next((u for u in named if u not in closed), None)
        if url is None and named:
            raise ValueError(
                "every pull request this unit's reports name was closed (%s): open a new one for this branch's "
                "head and report it as `pr`" % ", ".join(named)
            )
        match = re.fullmatch(r"https?://[^/]+/([^/]+/[^/]+)/pull/(\d+)/?", url or "")
        if match is None:
            raise ValueError("the report names no pull request URL to check (pr: %r)" % url)
        return url, "%s#%s" % match.groups()

    def pr_of(self, task_id):
        """The unit's pull request URL, or None when no report names one."""
        try:
            return self.pr_url(task_id)[0]
        except (contracts.ContractError, ValueError):
            return None

    def pr_view(self, url) -> dict[str, Any]:
        """The pull request as `gh` sees it: {state, isDraft, mergeStateStatus, mergeable, headRefOid}. A `gh` that
        fails is no state at all: the driver polls again rather than guessing."""
        code, out, err = self.gh(
            [
                "pr",
                "view",
                url,
                "--json",
                "state,isDraft,mergeStateStatus,mergeable,mergeCommit,headRefOid",
            ]
        )
        if code != 0:
            return {"error": (err or out).strip()[:200]}
        try:
            state = json.loads(out)
        except ValueError:
            return {"error": "gh pr view printed no JSON"}
        return state if isinstance(state, dict) else {"error": "gh pr view printed no object"}

    def pr_checks(self, url):
        """The pull request's checks as (state, rows): green, pending, none or failed. `gh` prints one JSON row per
        check; a bucket says how it went. A check that failed while its run's logs are still a placeholder is pending,
        not a verdict: there is no evidence to quote yet. An exit code `gh` does not use for checks is an error. A row
        the repo's `ci.ignore` names is dropped before the verdict, so it is in no state and no fix round's evidence."""
        code, out, _err = self.gh(["pr", "checks", url, "--json", "name,bucket,link,description"])
        try:
            rows = json.loads(out or "[]")
        except ValueError:
            rows = []
        rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
        ignored = set(repo_config.load(self.driver.repo).ci_ignore)
        kept = [r for r in rows if r.get("name") not in ignored]
        if len(kept) != len(rows) and kept and code in (1, 8):
            # `gh` exits 1 or 8 for the rows the repo ignores too: the verdict is the kept rows' buckets alone.
            code = 0
        return _checks_state(self.driver, code, kept), kept

    def units(self):
        """Every unit of the run with the task that is still open for it."""
        with self.book() as data:
            units = {t["packet"].get("unit") or tid for tid, t in data["tasks"].items()}
            return {
                unit: copy.deepcopy(task) for unit in units if (task := open_attempt(data, unit))
            }

    def unit_flag(self, unit, key):
        """True when any attempt of the unit carries the flag: the pull request belongs to the unit, not to a task."""
        with self.book() as data:
            return any(
                task["packet"].get("unit") == unit and task.get(key)
                for task in data["tasks"].values()
            )

    def poll(self):
        """One non-blocking look at every unit's pull request: was it merged by hand, is it still a draft, how are
        its checks. A unit with no checks yet, or with checks still running, is looked at again on a later round: no
        fix round is raised and no other unit waits. The view taken here is the one `step_ci` acts on this round."""
        # The per-round cache is the Driver's: `gates.step_ci` reads the view taken here, and `ci_log` keeps the
        # failed-step logs beside it, so both live on the object the gate steps and the log helper are given.
        self.driver.views, self.driver.run_logs = {}, {}
        for unit, task in self.units().items():
            task_id = task["packet"]["task_id"]
            gate = task.get("gate")
            if (
                task["status"] in ("COMPLETE", "RELEASED")
                or gate in PARKED
                or gate in ("cleanup", "done")
            ):
                continue
            url = self.pr_of(task_id)
            if not url:
                continue
            if gate == "awaiting-merge":
                # main moves after the PR is ready: red checks there are a fix round (`step_merge` reads the view)
                self.poll_checks(task_id, url)
                continue
            state = self.pr_view(url)
            if state.get("error"):
                continue
            self.driver.views[url] = state
            if state.get("state") == "MERGED":
                self.merged_early(task_id, state)
                continue
            if gate in ("converged", "reviewing", "reviewed") and not self.unit_flag(
                unit, "pr_ready"
            ):
                self.ensure_draft(task_id, url, state)
            if gate in ("converged", "reviewing", "reviewed", "ready-for-ci"):
                self.poll_checks(task_id, url, state.get("headRefOid"))

    def ensure_draft(self, task_id, url, state):
        """The pull request is a draft while the review runs: a worker that opened it ready is put back."""
        unit = self.unit_of(task_id)
        if self.unit_flag(unit, "draft_done"):
            return
        if not state.get("isDraft"):
            code, _out, _err = self.gh(["pr", "ready", url, "--undo"])
            self.log(
                "draft", unit=unit, task=task_id, pr=url, outcome="draft" if code == 0 else "failed"
            )
            narrate.say("info", "fix", "%s back to draft while it is fixed" % url, task=task_id)
        self.mark(task_id, draft_done=True)

    def undraft(self, task_id, url):
        """The pull request goes back to draft before its code changes again, so nobody merges it half-fixed. On
        success readiness is cleared across the unit: `gh pr ready` runs again when the unit is back at ready-for-ci.
        False when `gh` refused; the caller holds the round and tries again on a later round."""
        unit = self.unit_of(task_id)
        code, out, err = self.gh(["pr", "ready", url, "--undo"])
        self.log(
            "draft", unit=unit, task=task_id, pr=url, outcome="draft" if code == 0 else "failed"
        )
        if code != 0:
            narrate.say(
                "warn",
                "fix",
                "could not put %s back to draft (%s); trying again next round"
                % (url, (err or out).strip()),
                task=task_id,
            )
            return False
        self.unready(unit)
        narrate.say("info", "fix", "%s back to draft while it is fixed" % url, task=task_id)
        return True

    def unready(self, unit):
        """Forget that the unit's pull request was readied: `unit_flag` ORs every attempt, so every one is cleared."""
        with self.book() as data:
            for task in data["tasks"].values():
                if task["packet"].get("unit") == unit:
                    task.pop("pr_ready", None)
                    task.pop("draft_done", None)

    def poll_checks(self, task_id, url, head=None):
        """The pull request's checks, once per round, and the head they were read on. The state is kept on the task;
        nothing waits for it."""
        local = self.local
        if (
            local
        ):  # GitHub is never asked for a ticket's checks: the run on this machine is the verdict
            head = head or self.pr_view(url).get("headRefOid")
            state, rows = local.checks(task_id, url, head)
        else:
            state, rows = self.pr_checks(url)
        task = self.task(task_id)
        if (
            task.get("ci_state") != state
            or task.get("ci_rows") != rows
            or task.get("ci_head") != head
        ):
            self.mark(task_id, ci_state=state, ci_rows=rows, ci_head=head)
        self.log(
            "ci",
            unit=self.unit_of(task_id),
            task=task_id,
            gate=task.get("gate"),
            state=state,
            pr=url,
        )
        return state

    def merge_moved(self, task_id, url, view):
        """What an open pull request's merge state asks for: a conflict round, an update, or another poll. None when
        it can merge as it is and the caller goes on; True when the gate moved, False when nothing moves yet."""
        kind = merge_state(view)
        if kind == "conflict":
            return self.conflict(task_id, url, view) is not False
        if kind == "unknown":
            if view.get("error"):
                narrate.say(
                    "warn",
                    "merge",
                    "could not read whether %s can merge: %s; trying again" % (url, view["error"]),
                    task=task_id,
                )
            else:
                narrate.say(
                    "wait",
                    "merge",
                    "waiting for GitHub to compute whether %s can merge" % url,
                    task=task_id,
                )
            return False
        if kind == "behind":
            return self.update_branch(task_id, url, view) is not False
        return None

    def update_branch(self, task_id, url, view):
        """The pull request is behind its base: `gh pr update-branch` brings it up to date. A clean update needs no
        review (nobody wrote code): the unit is back at ready-for-ci, its checks run again and the PR stays ready. A
        failed update is a conflict round only when the PR now conflicts; any other failure goes to the Lead, since no
        rebase fixes an access or network error."""
        before = view.get("headRefOid")
        code, out, err = self.gh(["pr", "update-branch", url])
        unit = self.unit_of(task_id)
        if code == 0:
            self.log("update-branch", unit=unit, task=task_id, pr=url, outcome="updated")
            narrate.say(
                "info",
                "merge",
                "%s was behind its base; branch updated, CI runs again (no new review)" % url,
                task=task_id,
            )
            self.mark(
                task_id,
                gate="ready-for-ci",
                ci_state=None,
                ci_rows=None,
                ci_head=None,
                updated_from=before,
            )
            return False  # the new commits run CI again: polled on a later round
        excerpt = (err or out).strip()[:1500] or "gh pr update-branch exited %d" % code
        fresh = self.pr_view(url)
        if merge_state(fresh) == "conflict":
            self.log("update-branch", unit=unit, task=task_id, pr=url, outcome="conflict")
            evidence = ("update-branch", "gh pr update-branch %s" % url, code, excerpt)
            return self.conflict(task_id, url, fresh, evidence)
        self.log("update-branch", unit=unit, task=task_id, pr=url, outcome="failed")
        return self.request(
            task_id,
            "ci",
            "gh pr update-branch failed for %s and the pull request does not conflict: %s. Fix the access or "
            "update the branch by hand, then decide how the unit goes on." % (url, excerpt[:300]),
        )

    def conflict(self, task_id, url, view, evidence=None):
        """The pull request conflicts with its base: a fix round of its own, where a fresh worker rebases and the
        result goes to a delta re-review. The evidence is what `gh` said: the merge state, or the failed update."""
        unit = self.unit_of(task_id)
        blocker = self._conflicting_ticket(task_id, url)
        if blocker:  # a rebase now would be redone when that ticket merges
            if (unit, blocker) not in self._waits_logged:  # once, not on every poll
                self._waits_logged.add((unit, blocker))
                self.log("conflict-wait", unit=unit, task=task_id, pr=url, waits_for=blocker)
            narrate.say(
                "wait",
                "merge",
                "%s conflicts with %s's files; waiting for it to merge" % (url, blocker),
                task=task_id,
            )
            return False
        status = "mergeStateStatus %s, mergeable %s" % (
            view.get("mergeStateStatus"),
            view.get("mergeable"),
        )
        check, command, code, excerpt = evidence or (
            "merge-state",
            "gh pr view %s --json mergeStateStatus,mergeable" % url,
            0,
            "the pull request conflicts with its base: %s" % status,
        )
        if evidence:
            excerpt = "%s (%s)" % (excerpt, status)
        log = next_path(self.run_dir / task_id, check, ".log")[0]
        log.write_text(excerpt + "\n", encoding="utf-8")
        self.log("conflict", unit=unit, task=task_id, pr=url, state=status)
        report = self.task(task_id)["report"]
        item = {
            "id": "BR1",
            "kind": "blocking",
            "source": "conflict",
            "check": check,
            "command": command,
            "exit": code,
            "excerpt": excerpt,
            "log_path": str(log),
        }
        with self.book() as data:
            verdict, judged = last_verdict(data, unit)
        # The findings of a verdict on the head being rebased are still open; a verdict on an older head judged code
        # that has since changed.
        found = contracts.review_items(verdict) if verdict and judged == report["head"] else []
        return self.fail_gate(task_id, report, "conflict", [item, *found], rebase=True)

    def _pr_files(self, url):
        """The paths a pull request changes, or None when `gh` cannot say."""
        code, out, _ = self.gh(["pr", "view", url, "--json", "files"])
        try:
            return {f["path"] for f in json.loads(out)["files"]} if code == 0 else None
        except (ValueError, LookupError, TypeError):
            return None

    def _conflicting_ticket(self, task_id, url):
        """The unit of another open ticket whose pull request changes a file this one changes, or None: that ticket
        merges first, and the rebase follows it. When that pull request conflicts too, it waits as well, and two
        tickets waiting on each other never move: the ticket earlier in the plan rebases now and the later one
        waits for it."""
        mine = self._pr_files(url)
        if not mine:
            return None
        own = self.unit_of(task_id)
        rank = self._plan_rank()
        for unit, task in self.units().items():
            other = self.pr_of(task["packet"]["task_id"]) if unit != own else None
            if not other or other == url or not mine & (self._pr_files(other) or set()):
                continue
            if rank(unit) > rank(own) and self._pr_conflicts(other):
                continue
            return unit
        return None

    def _plan_rank(self):
        """A unit's place in the plan's ticket order, the unit id breaking ties: a strict order between any two."""
        model = getattr(self, "model", None)
        order = {t.id.lower(): n for n, t in enumerate(model.tickets)} if model else {}
        return lambda unit: (order.get(unit, len(order)), unit)

    def _pr_conflicts(self, url):
        """True when `gh` says the pull request conflicts with its base."""
        code, out, _ = self.gh(["pr", "view", url, "--json", "mergeable"])
        try:
            return code == 0 and json.loads(out).get("mergeable") == "CONFLICTING"
        except (ValueError, AttributeError):
            return False

    def ci_items(self, task_id, url, rows):
        """The failing CI checks as evidence items: the job, the run id and the last lines of each failed step (`gh run
        view --log-failed`, fetched once per run); the job's whole log is written to its `log_path`."""
        failing = [row for row in rows if str(row.get("bucket") or "").lower() in FAILED_BUCKETS]
        items = []
        for number, row in enumerate(failing, 1):
            if self.local and self.local.is_local(row):
                items.append(self.local.item(number, row))
                continue
            name = row.get("name") or "ci"
            text = str(row.get("description") or "").strip()
            excerpt = text
            run = re.search(r"/runs/(\d+)", str(row.get("link") or ""))
            if run:
                logged = read_log(self.driver, run.group(1))
                steps = failed_steps(logged, name)
                if placeholder(logged):
                    pass
                elif steps:
                    text = "\n".join(ln for lns in steps.values() for ln in lns)
                    excerpt = "\n".join(
                        "%s%s (run %s):\n%s"
                        % (
                            name,
                            " / " + step if step else "",
                            run.group(1),
                            "\n".join(lns[-CI_STEP_LINES:]),
                        )
                        for step, lns in steps.items()
                    )
                else:
                    excerpt = "%s (run %s) failed with no failed step in its log: %s" % (
                        name,
                        run.group(1),
                        text or "no description",
                    )
            items.append(
                self._ci_item(
                    task_id,
                    "CI%d" % number,
                    name,
                    text,
                    excerpt,
                    run.group(1) if run else None,
                    url,
                )
            )
        if not items:
            items.append(self._ci_item(task_id, "CI1", "ci", "the checks failed", "", None, url))
        return items

    def _ci_item(self, task_id, item_id, check, text, excerpt, run, url):
        """One CI finding: the job's full text at `log_path`, the tail of each failed step as the excerpt."""
        log = next_path(self.run_dir / task_id, "ci", ".log")[0]
        log.write_text(text + "\n", encoding="utf-8")
        return {
            "id": item_id,
            "kind": "blocking",
            "source": "ci",
            "check": check,
            "command": "gh run view %s --log-failed" % run if run else "gh pr checks %s" % url,
            "exit": 1,
            "excerpt": log_tail(excerpt or text) or "the check failed",
            "log_path": str(log),
        }

    def reviewed_ci(self, task):
        """green, failed or error for the commit that was reviewed, else pending: GitHub can still show the previous
        head's checks."""
        state, head = task.get("ci_state"), task.get("ci_head")
        if state not in ("green", "failed", "error"):
            return "pending"
        return "pending" if head and not head.startswith(task["report"]["head"][:7]) else state

    def blocked(self, task_id, url, task, found):
        """A verdict with merge blockers: one fix round now, with the CI failures already known for that head. A local
        run still going on it is killed, so the next head gets the slot; a local failure does not wait for the base
        branch's run either, since the fix is checked again anyway."""
        state, items = self.reviewed_ci(task), list(found)
        if state == "failed":
            if not self.local or self.driver.main_failed is not None:
                return self.ci_failed(task_id, url, task, found)
            items += self.ci_items(task_id, url, task.get("ci_rows") or [])
        moved = self.fail_gate(task_id, task["report"], "review", items)
        if state == "pending" and self.local:
            self.local.stop(task_id)
        return moved

    def ci_failed(self, task_id, url, task, review_items=()):
        """What a pull request whose checks failed asks for, in order: the Lead once per run when the same checks fail
        on the base branch; else a fix round carrying each failed step's last lines. The driver never re-runs a check:
        the worker reads the failure and decides whether it is a real one. False while it waits."""
        rows = task.get("ci_rows") or []
        failing = [r for r in rows if str(r.get("bucket") or "").lower() in FAILED_BUCKETS]
        names = sorted({r.get("name") or "ci" for r in failing})
        if self.local and self.local.base_verdict() == "pending":
            narrate.say(
                "wait",
                "ci",
                "local CI failed; running it on %s to see whether it fails there too"
                % self.args.base,
                task=task_id,
            )
            return False
        on_main = sorted(set(names) & self.main_failures())
        if on_main:
            return self._main_red(task_id, on_main)
        items = self.ci_items(task_id, url, rows)
        # A review that was waiting for CI hands its findings over in the same round: the worker hears once.
        return self.fail_gate(
            task_id, task["report"], "review" if review_items else "ci", [*review_items, *items]
        )

    def main_failures(self):
        """The checks failing in the base branch's latest completed run, asked once per run: a check that fails there
        is not the ticket's to fix. Empty when `gh` cannot say. A local run never reads GitHub's runs, which are stale
        or refused: the base branch's own local run answers."""
        if self.local:
            return {"local-ci"} if self.local.base_verdict() == "failed" else set()
        if self.driver.main_failed is None:
            branch = self.args.base.partition("/")[2]
            names = set()
            code, out, _ = self.gh(
                [
                    "run",
                    "list",
                    "--branch",
                    branch,
                    "--status",
                    "completed",
                    "--limit",
                    "1",
                    "--json",
                    "databaseId",
                ]
            )
            try:
                run = json.loads(out)[0]["databaseId"] if code == 0 else None
                code, out, _ = (
                    self.gh(["run", "view", str(run), "--json", "jobs"]) if run else (1, "", "")
                )
                jobs = json.loads(out)["jobs"] if code == 0 else []
                names = {j["name"] for j in jobs if j.get("conclusion") in ("failure", "timed_out")}
            except (ValueError, LookupError, TypeError):
                pass
            self.driver.main_failed = names
        return self.driver.main_failed

    def _main_red(self, task_id, names):
        """The base branch fails what this ticket's CI fails: one Lead request for the whole run, the other tickets
        wait on it."""
        with self.book() as data:
            asked = data.get("main_red")
            if not asked:
                data["main_red"] = {"task": task_id, "checks": names}
        if asked:
            narrate.say(
                "wait",
                "ci",
                "%s also fail on main; waiting for the Lead" % ", ".join(names),
                task=task_id,
            )
            return False
        return self.request(
            task_id,
            "ci",
            "main is red: %s also fail(s) on %s, so no ticket can pass them. Fix main, then decide `retry`; "
            "the other tickets wait on this request." % (", ".join(names), self.args.base),
        )

    def put_status(self, task_id, status):
        """The ticket's Status cell; the archive unit has no row."""
        if self.task(task_id)["packet"]["unit"] != ARCHIVE:
            self.write_status(self.ticket_name(task_id), status)

    def ticket_name(self, task_id):
        return self.task(task_id)["packet"]["unit"].upper()

    def mark_merged(self, task_id, **fields):
        """The unit's cleanup gate, and for the archive unit the plan's ARCHIVED, in one transaction: a crash between
        them cannot leave a merged archive with an ACCEPTED plan."""
        with self.book() as data:
            data["tasks"][task_id].update(fields, gate="cleanup", updated_at=timeutil.iso())
            if data["tasks"][task_id]["packet"]["unit"] == ARCHIVE:
                _engine().enter_plan_state(data, "ARCHIVED")

    def complete_merged(self, task_id, report):
        """The ledger's COMPLETE for a merged unit. A merge is final, so a checkout that is gone does not hold it
        back. False when the ledger refuses (a closed task); the Lead is asked then."""
        gone = self.task(task_id)["packet"]["checkout"]
        if not Path(gone).exists():
            self.log("merged-checkout-missing", task=task_id, checkout=gone)
            narrate.say("warn", "merge", "merged, but its checkout %s is gone" % gone, task=task_id)
        try:
            with self.book() as data:
                checkpoint(data, task_id, report, merged=True)
        except ValueError as error:
            self.request(task_id, "merge", "merged, but the ledger rejected COMPLETE: %s" % error)
            return False
        return True

    def merged_early(self, task_id, state):
        """The pull request was merged while the unit was still working: a merge is final. The unit is complete, its
        agents stop, and the findings it never settled go to deferred.md tagged merged-early."""
        task = self.task(task_id)
        unit = task["packet"]["unit"]
        url = task.get("pr") or self.pr_of(task_id)
        items = self._open_findings(unit)
        if items:
            self._defer_merged(unit, items, self.run_dir / unit)
        self.log("merged-early", unit=unit, task=task_id, pr=url, findings=len(items))
        self.close_request(task_id, "the pull request was merged before the unit finished")
        if not self.complete_merged(task_id, self.merged_report(task_id, url)):
            return
        commit = (state.get("mergeCommit") or {}).get("oid", "")
        self.put_status(
            task_id,
            "COMPLETE %s · merged %s%s"
            % (timeutil.iso()[:10], url, " (%s)" % commit[:7] if commit else ""),
        )
        self.mark_merged(task_id, pr=url, merge_commit=commit)
        self.stop_unit_agents(unit, "merged")
        narrate.say("done", "merge", "merged early: %s" % url, task=task_id)

    def _reported_checks(self, task_id):
        """The unit's newest report's checks, or [] when no attempt has reported."""
        with self.book() as data:
            unit = data["tasks"][task_id]["packet"].get("unit") or task_id
            task = reported_attempt(data, unit)
            return list(((task or {}).get("report") or {}).get("checks") or [])

    def merged_report(self, task_id, url):
        """The report a unit that was merged before it finished completes with: the merge settled it."""
        task = self.task(task_id)
        try:
            head = head_of(task["packet"]["checkout"])
        except (ValueError, OSError, subprocess.TimeoutExpired):
            head = "unknown"
        return {
            "contract": contracts.VERSION,
            "task_id": task_id,
            "status": "COMPLETE",
            "summary": "the pull request was merged before the unit finished",
            "acceptance_met": True,
            "files": [],
            "decisions": [],
            "interfaces": [],
            "checks": self._reported_checks(task_id),
            "review_rounds": 0,
            "usage": "unknown",
            "head": head,
            "pr": url,
        }

    def _open_findings(self, unit):
        """The findings a unit has not settled: the newest fix round's items, or the ones a fix round is about to
        get."""
        _, findings, _ = self.unit_trail(unit)
        if findings:
            try:
                document = json.loads(Path(findings).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                document = None
            if isinstance(document, dict) and document.get("items"):
                return list(document["items"])
        with self.book() as data:
            task = unit_attempt(data, unit)
            return list(((task or {}).get("fix") or {}).get("items") or [])

    def _deferred_file(self):
        """deferred.md, created with its header on first use."""
        deferred = self.run_dir / "deferred.md"
        if not deferred.exists():
            deferred.write_text(
                "# Deferred findings: %s (for human review)\n\n" % self.slug,
                encoding="utf-8",
            )
        return deferred

    def defer_review(self, unit, commit, findings):
        """Keep nonblocking reviewer judgments visible independently of early merges."""
        nonblocking = [f for f in findings if f.get("severity", "merge-blocker") != "merge-blocker"]
        if nonblocking:
            path = self._deferred_file()
            with path.open("a", encoding="utf-8") as stream:
                for finding in nonblocking:
                    stream.write(
                        "- %s %s [%s] %s:%s: %s\n"
                        % (
                            unit.upper(),
                            commit,
                            finding["severity"],
                            finding["file"],
                            finding["line"],
                            finding["claim"],
                        )
                    )
                    if finding.get("tracking"):
                        stream.write("  - Tracking: %s\n" % finding["tracking"])
                    if finding.get("unreachable"):
                        stream.write("  - Current path unreachable: %s\n" % finding["unreachable"])
                    stream.write("  - Quote: %s\n" % finding["quote"])
                    if finding.get("rule"):
                        stream.write("  - Rule: %s\n" % finding["rule"])
            narrate.say(
                "warn",
                "review",
                "%d nonblocking finding(s): %s" % (len(nonblocking), path),
                task=unit,
            )

    def _defer_merged(self, unit, items, source):
        """The findings a merged-early unit never settled: deferred, tagged with the merge that ended it."""
        with self._deferred_file().open("a", encoding="utf-8") as stream:
            for item in items:
                stream.write(
                    "- %s %s [merged-early]: %s (%s)\n"
                    % (unit.upper(), item.get("id", "?"), item_text(item), source)
                )

    def keep(self, task_id, reason):
        self.mark(task_id, gate="done", cleanup="kept: " + reason)
        narrate.say("warn", "cleanup", "worktree kept: %s" % reason, task=task_id)


class PullSurface:
    """The published surface of the pull request lane.

    Each name answers with the one `Pull` the Driver holds, so a gate step, the suite and the Lead's
    commands keep asking the Driver while the lane keeps one home.
    """

    def __getattr__(self, name) -> Any:
        """The engine behind this mixin: the record, the plan and the processes are the
        Driver's own, and only what this module owns lives here."""
        raise AttributeError(name)

    def gh(self, argv, timeout=60, cwd=None):
        """Run `gh` and return (exit code, stdout, stderr)."""
        return self.pull.gh(argv, timeout, cwd)

    def closed_prs(self, unit):
        """The pull requests this unit's gate has already seen closed."""
        return self.pull.closed_prs(unit)

    def pr_url(self, task_id):
        """The unit's pull request and its `owner/repo#number`, from the newest report that names one."""
        return self.pull.pr_url(task_id)

    def pr_of(self, task_id):
        """The unit's pull request URL, or None when no report names one."""
        return self.pull.pr_of(task_id)

    def pr_view(self, url) -> dict[str, Any]:
        """The pull request as `gh` sees it, or an `error` the next round polls again."""
        return self.pull.pr_view(url)

    def pr_checks(self, url):
        """The pull request's checks as (state, rows)."""
        return self.pull.pr_checks(url)

    def units(self):
        """Every unit of the run with the task that is still open for it."""
        return self.pull.units()

    def unit_flag(self, unit, key):
        """True when any attempt of the unit carries the flag."""
        return self.pull.unit_flag(unit, key)

    def poll(self):
        """One non-blocking look at every unit's pull request."""
        return self.pull.poll()

    def ensure_draft(self, task_id, url, state):
        """Put a pull request a worker opened ready back to draft while the review runs."""
        return self.pull.ensure_draft(task_id, url, state)

    def undraft(self, task_id, url):
        """Put the pull request back to draft before its code changes again."""
        return self.pull.undraft(task_id, url)

    def unready(self, unit):
        """Forget that the unit's pull request was readied."""
        return self.pull.unready(unit)

    def poll_checks(self, task_id, url, head=None):
        """The pull request's checks once per round, and the head they were read on."""
        return self.pull.poll_checks(task_id, url, head)

    def merge_moved(self, task_id, url, view):
        """What an open pull request's merge state asks for: a conflict round, an update, or another poll."""
        return self.pull.merge_moved(task_id, url, view)

    def update_branch(self, task_id, url, view):
        """The pull request is behind its base: `gh pr update-branch` brings it up to date."""
        return self.pull.update_branch(task_id, url, view)

    def conflict(self, task_id, url, view, evidence=None):
        """A pull request that conflicts with its base: a fix round of its own, rebased and re-reviewed."""
        return self.pull.conflict(task_id, url, view, evidence)

    def ci_items(self, task_id, url, rows):
        """The failing CI checks as evidence items, each with the last lines of its failed steps."""
        return self.pull.ci_items(task_id, url, rows)

    def put_status(self, task_id, status):
        """The ticket's Status cell; the archive unit has no row."""
        return self.pull.put_status(task_id, status)

    def ticket_name(self, task_id):
        """The ticket a task belongs to, as its Status cell names it."""
        return self.pull.ticket_name(task_id)

    def mark_merged(self, task_id, **fields):
        """The unit's cleanup gate, and for the archive unit the plan's ARCHIVED, in one transaction."""
        return self.pull.mark_merged(task_id, **fields)

    def complete_merged(self, task_id, report):
        """The ledger's COMPLETE for a merged unit: a merge is final."""
        return self.pull.complete_merged(task_id, report)

    def merged_early(self, task_id, state):
        """The pull request was merged while the unit was still working: a merge is final."""
        return self.pull.merged_early(task_id, state)

    def merged_report(self, task_id, url):
        """The report a unit that was merged before it finished completes with."""
        return self.pull.merged_report(task_id, url)

    def keep(self, task_id, reason):
        """The worktree stays, for the reason the reader is shown."""
        return self.pull.keep(task_id, reason)
