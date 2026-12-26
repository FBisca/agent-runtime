"""The attended commands of interactive triage: prepare an agent's guest, run its readiness check
and investigate the one issue the queue picks.

`--check` and `--investigate` open a verified child of the operator's terminal and return. The
child, its own command, asks for the approval and holds the session. Use a regular terminal for approval unless
--desktop was requested. An investigation's reads and its proposal pass between the guest's two tools and this host; nothing is
read from the terminal. Once the guest is gone, this host applies the proposal to the issue.
"""

import json
import os
import sys
import uuid
from pathlib import Path

from . import controls, interactive_consent, triage_routes, triage_terminal
from .discovery import PreviewError

PROVIDERS = ("claude-code", "pi-openai")
# The agent in each provider's guest: its name and the options that set the guest up.
AGENTS = {"claude-code": ("Claude", "claude"), "pi-openai": ("Pi", "pi")}
NO_STEP = (
    "private interactive triage starts only with --investigate; choose --prepare-claude, "
    "--sign-in-claude, --prepare-pi, --sign-in-pi, --check or --investigate. Nothing was read, "
    "claimed or sent"
)
CHECK_SESSION = (
    "Once %s has answered, press Enter for the one follow-up; once it has answered that, press "
    "Ctrl+C twice."
)
SESSION = (
    "%s investigates without asking you anything and its session ends once its proposal is kept; "
    "you may add context meanwhile. Ctrl+C twice ends it without one."
)
IN_TERMINAL = "run agent-dispatcher approve in an operator terminal"
# All the guest is told of a failure that is not about its proposal.
TRIES = 2  # how often a proposal is sent back for a card or a Next step nobody would read
NOT_KEPT = (
    "not-retained: the host could not keep the proposal; nothing in it needs changing. The person "
    "at the terminal is told why when the session ends."
)


def command(args) -> int:
    setup = _setup(args)
    if not (setup or args.check or args.investigate or args.attend):
        print(f"agent-dispatcher: {NO_STEP}", file=sys.stderr)
        return 2
    if args.ssh and setup:
        print(
            "agent-dispatcher: --ssh goes with --check or --investigate, which ask for an "
            "approval; run this step without it",
            file=sys.stderr,
        )
        return 2
    args.ssh = not (args.desktop or setup)
    try:
        if args.ssh:
            controls.ssh_boundary()  # before anything is opened that could not be approved
        launcher, refusals = controls.launcher_boundary()
        try:
            if setup:
                _set_up(launcher, *setup)
            elif args.check:
                _open_check(args, launcher)
            elif args.investigate:
                _open_investigation(args, launcher)
            else:
                with controls.interactive_boundary().jobs.attending(args.attend):
                    if args.issue:
                        _investigate(args, launcher, refusals)
                    else:
                        _attend(args, launcher)
        except (*refusals, OSError) as error:
            raise controls.ControlError(str(error)) from error
    except (PreviewError, controls.ControlError) as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    return 0


def _setup(args) -> tuple[str, str | None] | None:
    """Which provider's guest this sets up, and the version, "" for the newest; None signs it in."""
    for provider, (_, option) in AGENTS.items():
        if (version := getattr(args, f"prepare_{option}")) is not None:
            return provider, version
        if getattr(args, f"sign_in_{option}"):
            return provider, None
    return None


def _set_up(launcher, provider: str, version: str | None) -> None:
    name, option = AGENTS[provider]
    guest, command = launcher.CLIENTS[provider], "agent-dispatcher triage-interactive"
    if version is not None:
        print(f"Downloading {name} {version or '(newest version)'} for its guest…", flush=True)
        done = guest.prepare(version or None)
        print(
            f"Installed {name} {done}. If the guest is not signed in yet, run {command} "
            f"--sign-in-{option}."
        )
        return
    guest.sign_in()
    route = triage_routes.name_of(triage_routes.built_in(provider))
    print(
        f"Signed in; {name} can investigate from Dispatcher. To try it on synthetic data first, "
        f"run {command} --check --route {route}."
    )


def approve(args) -> int:
    """Answer the approval that waits for this terminal."""
    try:
        boundary = controls.ssh_boundary()
        try:
            print(boundary.approve(args.request))
        except (controls.runtime_boundary().ControlError, OSError) as error:
            raise controls.ControlError(str(error)) from error
    except controls.ControlError as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    return 0


def _asked(args) -> dict:
    """Where the runtime asks: nothing for its dialog, or who prints how to answer at the terminal."""
    return {"ssh": lambda line: print(line, flush=True)} if args.ssh else {}


def _route(args, launcher) -> dict:
    """The eligible route among those that can be launched now, for the operator alone.

    A route they name is opened though a limit holds it: its review in their own terminal names the
    limit and asks whether to run anyway.
    """
    controls.runtime_boundary().require_operator()
    closed = {name: launcher.unavailable(name) for name in PROVIDERS}
    return triage_routes.resolve(args.difficulty, args.route, closed, anyway=args.ssh)


def _open(route: dict, job: dict, *extra: str) -> dict:
    """Open the child that attends `job` on `route`."""
    attend = ["triage-interactive", "--attend", job["assignment_id"], "--difficulty", route["tier"]]
    program = [sys.executable, "-P", "-m", "agent_dispatcher.cli", *attend, *extra]
    jobs = controls.interactive_boundary().jobs
    jobs.register(job, triage_terminal.child_name(job))
    try:
        opened = triage_terminal.launch(job, [*program, "--route", triage_routes.name_of(route)])
    except Exception:
        jobs.phase(job["assignment_id"], "failed")
        raise
    jobs.opened(job["assignment_id"], opened["address"])
    return opened


def _open_check(args, launcher) -> None:
    """Open the readiness check's child, only where its route can be launched now."""
    interactive = controls.interactive_boundary()
    route = _route(args, launcher)
    job = {
        "assignment_id": interactive.check_id(),
        "repository": interactive.CHECK_REPOSITORY,
        "number": 1,
        "route": route["provider"],
        "phase": "preparing",
    }
    opened = _open(route, job, *([] if args.ssh else ["--desktop"]))
    how = f"{IN_TERMINAL}, and" if args.ssh else "approve it and"
    print(
        f"Readiness check opened in {opened['child']} at {opened['address']}: {how} hold the "
        "conversation there."
    )


def _open_investigation(args, launcher) -> None:
    """Open the child that investigates the issue the queue picks now."""
    from . import cli, overview  # which import this module

    route = _route(args, launcher)
    for container in overview.free_dead() or ():
        print(f"An earlier triage died: {overview.left_behind(container)}.")
    selected = cli.selection(Path.cwd(), args.issue, args.any)
    if args.any and not selected:
        raise controls.ControlError(
            f"{args.issue} is not open in a configured repository. Choose an issue again."
        )
    if args.issue and not selected:
        raise controls.ControlError(
            f"The triage candidate changed: {args.issue} is not next, or is closed or has a "
            "status by now. Refresh Dispatcher (g) before starting."
        )
    if selected is None:
        print("Candidate: none")
        return
    repository, number = selected
    job = {
        "assignment_id": "triage-" + uuid.uuid4().hex,
        "repository": repository,
        "number": number,
        "route": route["provider"],
        "phase": "preparing",
    }
    extra = [] if args.ssh else ["--desktop"]
    opened = _open(route, job, "--issue", f"{repository}#{number}", *extra)
    how = IN_TERMINAL if args.ssh else "approve it there"
    print(
        f"Investigation of {repository}#{number} opened in {opened['child']} at "
        f"{opened['address']}: {how}. Afterwards, agent-dispatcher triage-result "
        f"{job['assignment_id']} reopens its proposal."
    )


def _attend(args, launcher) -> None:
    """Approve and hold the readiness check at this terminal."""
    interactive = controls.interactive_boundary()
    route = triage_routes.approved_route(args.difficulty, args.route)
    grant = interactive.review_check(
        route["provider"], route["model"], route["effort"], args.attend, **_asked(args)
    )
    interactive.jobs.phase(args.attend, "investigating")
    asked = "" if args.ssh else "Approve the readiness check in the dialog. "
    print(asked + CHECK_SESSION % AGENTS[route["provider"]][0], flush=True)
    triage_terminal.attend(lambda terminal: launcher.check(grant, terminal=terminal))
    name = AGENTS[route["provider"]][0]
    print(f"{name} answered and its guest is gone: the check passed if the answer is right.")


class _Proposals:
    """What the agent of one session hands in: the one that is kept, and why another was not."""

    def __init__(self, keep):
        self.kept, self.refused = False, []
        self._keep, self._unread, self._spare = keep, 0, None

    def offer(self, arguments, served) -> dict:
        """Take one proposal, or say what to correct. What only makes it hard to read, its card or
        a long Next step, is sent back twice at most: the investigation is worth more."""
        from . import interactive_result

        unread = interactive_result.unreadable(arguments)
        wrong = "; ".join(filter(None, (unread, interactive_result.overlong(arguments))))
        if isinstance(arguments, dict) and wrong:
            if unread:
                arguments = {**arguments, interactive_result.CARD: None}
            if self._unread < TRIES:
                self._unread, self._spare = self._unread + 1, (arguments, served)
                self.refused.append(wrong)
                return {"accepted": False, "refused": f"{wrong}. Nothing else was checked yet."}
        return self._take(arguments, served)

    def end(self) -> bool:
        """Keep what only its card or its long Next step held back when the session ended, without
        a card nobody could read; whether it did. Its agent never heard that it was accepted, so it is the operator's to apply."""
        if self.kept or not self._spare:
            return False
        self._take(*self._spare)
        return self.kept

    def _take(self, arguments, served) -> dict:
        from . import triage

        offered = json.dumps(arguments, ensure_ascii=False).encode("utf-8", "surrogatepass")
        try:
            self._keep(offered, served)
        except PreviewError as error:
            self.refused.append(str(error))
            # A check of the proposal says nothing of this Mac; any other error may name its paths.
            reason = str(error) if isinstance(error, triage.Refused) else NOT_KEPT
            return {"accepted": False, "refused": reason}
        self.kept = True
        return {"accepted": True}


def _investigate(args, launcher, refusals) -> None:
    """Approve the assignment and hold its investigation at this terminal."""
    # They import what imports cli.
    from . import interactive_evidence, interactive_result, issue_update

    terminal = os.environ.get("HC_TERMINAL_ID")
    if not terminal:
        raise controls.ControlError(
            "Interactive triage denied: child-unverified; nothing names this terminal to keep "
            "with the proposal. Start it with agent-dispatcher triage-interactive --investigate."
        )
    route = triage_routes.approved_route(args.difficulty, args.route)
    repository, _, number = args.issue.rpartition("#")
    if not number.isdecimal():
        raise controls.ControlError("--issue takes owner/repository#number")
    root = Path.cwd()
    jobs = controls.interactive_boundary().jobs
    jobs.phase(args.attend, "collecting")
    # Before the review reads it, so that nothing said later counts as known to this run.
    seen = issue_update.last_change(root, repository, int(number))
    grant = interactive_consent.review(
        root, args.attend, repository, int(number), route, **_asked(args)
    )
    scope = grant.approved()
    reader = interactive_evidence.Reader(grant, root, args.attend)

    def keep(offered, served) -> None:
        # Stands until the run applies it: one that ends any other way leaves it to the operator.
        waits = issue_update.outcome_of("held", "the run ended before it was applied", seen=seen)
        interactive_result.note_update(args.attend, waits)
        interactive_result.retain(
            args.attend,
            offered,
            served,
            route=route,
            revisions=dict(scope["revisions"]),
            terminal=terminal,
            taxonomy="taxonomy" in scope["issue"],
        )
        jobs.retained(args.attend)

    proposals = _Proposals(keep)

    def serve(message):
        """Answer one tool call of the guest; its message is only data."""
        message = message if isinstance(message, dict) else {}
        tool, arguments = message.get("tool"), message.get("arguments")
        if tool != "triage_propose":
            return reader.serve(arguments if tool == "triage_read" else None)
        served = reader.served()
        grant.authorize(args.attend)  # a voided or ended approval completes nothing
        return proposals.offer(arguments, served)

    task = interactive_consent.task(root, scope)
    reopen = f"the proposal is kept: agent-dispatcher triage-result {args.attend}"
    jobs.phase(args.attend, "investigating")
    asked = "" if args.ssh else "Approve the assignment in the dialog. "
    print(asked + SESSION % AGENTS[route["provider"]][0], flush=True)
    try:
        triage_terminal.attend(
            lambda ends: launcher.investigate(grant, task=task, serve=serve, terminal=ends)
        )
    except refusals as error:
        proposals.end()
        outcome = reopen if proposals.kept else "no proposal was kept"
        raise controls.ControlError(f"{outcome}. {error}") from error
    spared = proposals.end()
    if not proposals.kept:
        refused = proposals.refused
        last = f" Its last offer was refused: {refused[-1]}" if refused else ""
        raise controls.ControlError(
            f"no proposal was kept: the session ended without an accepted one.{last} "
            "Investigate the issue again with a new approval, or triage it by hand on GitHub."
        )
    print(reopen[0].upper() + reopen[1:], flush=True)
    if spared:
        print("It was not applied: the session ended before its agent was done.", flush=True)
        return
    # The guest is gone, so nothing it does can meet what is written now.
    print(issue_update.first(root, args.attend, scope["issue"]), flush=True)
