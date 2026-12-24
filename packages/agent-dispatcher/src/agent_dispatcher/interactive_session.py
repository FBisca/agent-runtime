"""The attended commands of interactive triage: prepare Pi's guest, run its readiness check and
investigate the one issue the queue picks.

`--check` and `--investigate` open a verified child of the operator's terminal and return. The
child, its own command, asks for the approval and holds the session. Use a regular terminal for approval unless
--desktop was requested. An investigation's reads and its proposal pass between the guest's two tools and this host; nothing is
read from the terminal.
"""

import json
import os
import sys
import uuid
from pathlib import Path

from . import controls, interactive_consent, triage_routes, triage_terminal
from .discovery import PreviewError

PROVIDERS = ("claude-code", "pi-openai")
NO_STEP = (
    "private interactive triage starts only with --investigate; choose --prepare-pi, --sign-in-pi, "
    "--check or --investigate. Nothing was read, claimed or sent"
)
CHECK_SESSION = (
    "Once Pi has answered, press Enter for the one follow-up; once it has answered that, press "
    "Ctrl+C twice."
)
CHECK_INSTRUCTIONS = "Approve the readiness check in the dialog. " + CHECK_SESSION
SESSION = (
    "Pi investigates without asking you anything and its session ends once its proposal is kept; "
    "you may add context meanwhile. Ctrl+C twice ends it without one."
)
INSTRUCTIONS = "Approve the assignment in the dialog. " + SESSION
IN_TERMINAL = "run agent-dispatcher approve in an operator terminal"
# All the guest is told of a failure that is not about its proposal.
NOT_KEPT = (
    "not-retained: the host could not keep the proposal; nothing in it needs changing. The person "
    "at the terminal is told why when the session ends."
)


def command(args) -> int:
    if not (args.prepare_pi or args.sign_in_pi or args.check or args.investigate or args.attend):
        print(f"agent-dispatcher: {NO_STEP}", file=sys.stderr)
        return 2
    if args.ssh and (args.prepare_pi or args.sign_in_pi):
        print(
            "agent-dispatcher: --ssh goes with --check or --investigate, which ask for an "
            "approval; run this step without it",
            file=sys.stderr,
        )
        return 2
    args.ssh = not (args.desktop or args.prepare_pi or args.sign_in_pi)
    try:
        if args.ssh:
            controls.ssh_boundary()  # before anything is opened that could not be approved
        launcher, pi, refusals = controls.launcher_boundary()
        try:
            if args.prepare_pi:
                pi.prepare(args.prepare_pi)
                print(
                    "Installed the guest's Pi client; sign it in with agent-dispatcher "
                    "triage-interactive --sign-in-pi."
                )
            elif args.sign_in_pi:
                pi.sign_in()
                print("Signed in; run agent-dispatcher triage-interactive --check.")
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


def _route(args, launcher, excepted=lambda _: None) -> dict:
    """The eligible route among those that can be launched now, for the operator alone."""
    controls.runtime_boundary().require_operator()
    closed = {name: launcher.unavailable(name) for name in PROVIDERS}
    return triage_routes.resolve(args.difficulty, args.route, closed, excepted)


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
    # The runtime's test budget is a readiness check's alone, and approved in the child.
    offered = getattr(interactive, "budget_offered", lambda _: None)
    route = _route(args, launcher, offered)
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
    from . import cli  # which imports this module

    route = _route(args, launcher)
    selected = cli.selection(Path.cwd())
    if args.issue and (not selected or args.issue != f"{selected[0]}#{selected[1]}"):
        raise controls.ControlError(
            "The triage candidate changed. Refresh Dispatcher before starting."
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
    """Approve, hold and vouch for the readiness check at this terminal."""
    interactive = controls.interactive_boundary()
    route = triage_routes.approved_route(args.difficulty, args.route)
    grant = interactive.review_check(
        route["provider"], route["model"], route["effort"], args.attend, **_asked(args)
    )
    interactive.jobs.phase(args.attend, "investigating")
    print(CHECK_SESSION if args.ssh else CHECK_INSTRUCTIONS, flush=True)
    reservation = triage_terminal.attend(lambda terminal: launcher.check(grant, terminal=terminal))
    interactive.verify_check(reservation, **_asked(args))
    print("Readiness recorded for this installation, route and account.", flush=True)


def _investigate(args, launcher, refusals) -> None:
    """Approve the assignment and hold its investigation at this terminal."""
    from . import interactive_evidence, interactive_result, triage  # they import what imports cli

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
    grant = interactive_consent.review(
        root, args.attend, repository, int(number), route, **_asked(args)
    )
    scope = grant.approved()
    reader = interactive_evidence.Reader(grant, root, args.attend)
    kept, refused = [], []

    def serve(message):
        """Answer one tool call of the guest; its message is only data."""
        message = message if isinstance(message, dict) else {}
        tool, arguments = message.get("tool"), message.get("arguments")
        if tool != "triage_propose":
            return reader.serve(arguments if tool == "triage_read" else None)
        served = reader.served()
        grant.authorize(args.attend)  # a voided or ended approval completes nothing
        offered = json.dumps(arguments, ensure_ascii=False).encode("utf-8", "surrogatepass")
        try:
            interactive_result.retain(
                args.attend,
                offered,
                served,
                route=route,
                revisions=dict(scope["revisions"]),
                terminal=terminal,
            )
        except PreviewError as error:
            refused.append(str(error))
            # A check of the proposal says nothing of this Mac; any other error may name its paths.
            reason = str(error) if isinstance(error, triage.Refused) else NOT_KEPT
            return {"accepted": False, "refused": reason}
        kept.append(args.attend)
        jobs.retained(args.attend)
        return {"accepted": True}

    names = ", ".join(name for name, _ in scope["revisions"])
    task = (
        f"{interactive_result.TASK}\nThe issue is {scope['repository']}#{scope['number']}. "
        f"Repositories you may read: {names}."
    )
    reopen = f"the proposal is kept: agent-dispatcher triage-result {args.attend}"
    jobs.phase(args.attend, "investigating")
    print(SESSION if args.ssh else INSTRUCTIONS, flush=True)
    try:
        triage_terminal.attend(
            lambda ends: launcher.investigate(grant, task=task, serve=serve, terminal=ends)
        )
    except refusals as error:
        outcome = reopen if kept else "no proposal was kept"
        raise controls.ControlError(f"{outcome}. {error}") from error
    if not kept:
        last = f" Its last offer was refused: {refused[-1]}" if refused else ""
        raise controls.ControlError(
            f"no proposal was kept: the session ended without an accepted one.{last} The one "
            "private trial is spent; triage the issue by hand on GitHub."
        )
    print(reopen[0].upper() + reopen[1:], flush=True)
