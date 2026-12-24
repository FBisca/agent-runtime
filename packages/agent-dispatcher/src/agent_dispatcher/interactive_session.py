"""The attended commands of interactive triage: prepare Pi's guest and run its readiness check.

`--check` opens a verified child of the operator's terminal and returns. The child, its own
command, asks for the approval, holds the synthetic session and asks whether it was right.

No private issue has a command: nothing yet carries its evidence into a conversation or its
proposal back, so it is refused before anything is read or claimed.
"""

import sys

from . import controls, triage_routes, triage_terminal
from .discovery import PreviewError

PROVIDERS = ("claude-code", "pi-openai")
NO_PRIVATE = (
    "private interactive triage is not available: nothing yet carries an approved issue's "
    "evidence into a conversation or its proposal back. Nothing was read, claimed or sent — use "
    "agent-dispatcher triage-one --evidence-only"
)
INSTRUCTIONS = (
    "Approve the readiness check in the dialog. Once Pi has answered, press Enter for the one "
    "follow-up; once it has answered that, press Ctrl+C twice."
)


def command(args) -> int:
    if not (args.prepare_pi or args.sign_in_pi or args.check or args.attend):
        print(f"agent-dispatcher: {NO_PRIVATE}", file=sys.stderr)
        return 2
    try:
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
            else:
                _attend(args, launcher)
        except (*refusals, OSError) as error:
            raise controls.ControlError(str(error)) from error
    except (PreviewError, controls.ControlError) as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    return 0


def _open_check(args, launcher) -> None:
    """Open the readiness check's child, only where its route can be launched now."""
    controls.runtime_boundary().require_operator()
    closed = {name: launcher.unavailable(name) for name in PROVIDERS}
    route = triage_routes.resolve(args.difficulty, args.route, closed)
    interactive = controls.interactive_boundary()
    assignment = interactive.check_id()
    job = {
        "assignment_id": assignment,
        "repository": interactive.CHECK_REPOSITORY,
        "number": 1,
        "route": route["provider"],
        "phase": "preparing",
    }
    attend = ["triage-interactive", "--attend", assignment, "--difficulty", route["tier"]]
    program = [sys.executable, "-P", "-m", "agent_dispatcher.cli", *attend]
    opened = triage_terminal.launch(job, [*program, "--route", triage_routes.name_of(route)])
    print(
        f"Readiness check opened in {opened['child']} at {opened['address']}: approve it and hold "
        "the conversation there."
    )


def _attend(args, launcher) -> None:
    """Approve, hold and vouch for the readiness check at this terminal."""
    interactive = controls.interactive_boundary()
    route = triage_routes.approved_route(args.difficulty, args.route)
    grant = interactive.review_check(
        route["provider"], route["model"], route["effort"], args.attend
    )
    print(INSTRUCTIONS, flush=True)
    reservation = triage_terminal.attend(lambda terminal: launcher.check(grant, terminal=terminal))
    interactive.verify_check(reservation)
    print("Readiness recorded for this installation, route and account.", flush=True)
