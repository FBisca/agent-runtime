"""Read-only issue previews, evidence reviews and local operator controls, and attended attempts.

Only the two pilot commands and triage-interactive can start anything, and only where the operator
has prepared their guest, and an interactive investigation only with their approval.
"""

import argparse
import json
import subprocess as subprocess
import sys
from pathlib import Path

from . import (
    controls,
    monitor,
    queue_report,
    quota,
    triage_consent,
    triage_evidence,
    triage_routes,
    triage_sources,
)
from .discovery import PreviewError, read_snapshot
from .discovery import read as read
from .queue import preview as preview

# How long the worker of a readiness check or of the private pilot may run.
ATTEMPT_SECONDS = 120


def render_text(proposal: dict) -> str:
    lines = ["REPOSITORY NUMBER STEP REASON"]
    for row in proposal["rows"]:
        lines.append(f"{row['repository']} #{row['number']} {row['step']} {row['reason']}")
    first = proposal["first_candidate"]
    lines.append(
        f"First candidate: {first['repository']}#{first['number']} {first['step']} {first['reason']}"
        if first is not None
        else "First candidate: none"
    )
    return "\n".join(lines)


def selection(
    root: Path, named: str | None = None, any_open: bool = False
) -> tuple[str, int] | None:
    """The one issue the queue picks for triage, as (repository, number). With `named`, that issue,
    if it is the one picked, or one that waits for triage and was already investigated. With
    `any_open` too, whatever its state: the operator chose it among all of them."""
    from . import interactive_result  # which imports modules that import this one

    snapshot, investigated = read_snapshot(root), interactive_result.investigated()
    proposal = preview(snapshot, "triage", investigated)
    first = proposal["first_candidate"]
    if named:
        rows = [first] if first else []
        rows += [
            row
            for row in proposal["rows"]
            if any_open
            or (row["repository"].casefold(), row["number"]) in investigated
            and row["reason"] in ("investigated", "no-status")
        ]
        first = next((r for r in rows if f"{r['repository']}#{r['number']}" == named), None)
    return None if first is None else (first["repository"], first["number"])


def investigation(root: Path, picked=lambda selected: None) -> triage_evidence.Packet | None:
    """Select once and investigate that issue; a stale investigation is discarded, never replaced.

    `picked` hears which issue it is before the long read of its evidence starts."""
    selected = selection(root)
    if selected is None:
        return None
    picked(selected)
    evidence, code = triage_sources.investigate(root, *selected)
    return triage_evidence.packet(*selected, evidence, code)


def investigate(root: Path, picked=lambda selected: None) -> dict:
    built = investigation(root, picked)
    return {"candidate": None} if built is None else triage_evidence.report(built)


def render_report(report: dict) -> str:
    candidate = report["candidate"]
    if candidate is None:
        return "Candidate: none"
    lines = [
        f"Candidate: {candidate['repository']}#{candidate['number']}",
        f"Thread: {report['thread']}",
    ]
    lines += [
        f"Possible duplicate: {row['repository']}#{row['number']} {row['state']} {row['reason']}"
        for row in report["duplicates"]
    ]
    lines += [
        f"Code: {row['repository']}@{row['revision']} "
        f"{row['path']}:{row['first_line']}-{row['last_line']}"
        for row in report["code"]
    ]
    lines.append(f"Coverage: {'complete' if report['complete'] else 'incomplete'}")
    lines += [f"Gap: {gap['source']} {gap['repository']} {gap['reason']}" for gap in report["gaps"]]
    return "\n".join(lines)


def queue_command(args: argparse.Namespace) -> int:
    try:
        result = queue_report.report(Path.cwd())
    except PreviewError as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


def quota_command(args: argparse.Namespace) -> int:
    try:
        if args.quota_command == "configure":
            result = quota.configure(args.file)
            print(json.dumps(result) if args.json else controls.render_text(result))
            return 0
        failed = False
        for result in quota.refresh(args.provider):
            print(
                json.dumps(result)
                if args.json
                else f"{result['route']}: {result['attempt_reason']} (evidence: {result['reason']})",
                flush=True,
            )
            if not args.json and result["attempt_reason"] != "ok":
                print(result["remedy"], flush=True)
            failed = failed or result["attempt_reason"] != "ok"
        return 2 if failed else 0
    except controls.ControlError as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2


def pilot_command(args: argparse.Namespace) -> int:
    """Review one transmission, approve it once and, where a live route exists, make one attempt."""
    if args.json:
        print(
            "agent-dispatcher: --pilot shows a private review on your terminal and has no JSON "
            "output — drop --json",
            file=sys.stderr,
        )
        return 2
    from . import triage  # which imports this module

    root, live = Path.cwd(), False
    try:

        def reviewed():
            nonlocal live
            # Asked once the terminal is proven the operator's, since it reads this Mac's
            # installation. A runtime that cannot say has no route.
            live = getattr(controls.runtime_boundary(), "triage_available", bool)()
            if not live:
                print(
                    "No live triage route is installed: you can approve, but nothing will be sent."
                )
            selected = selection(root)
            if selected is None:
                return None
            built = triage_consent.prepare(root, *selected)
            if live:  # no approval is asked for what could not be sent
                triage.require_private_route(built)
            return built

        def approval(built):  # a live attempt needs the runtime's own record of the approval
            return (triage.approve_private if live else triage_consent.approved)(built)

        grant = triage_consent.ask(reviewed, approval=approval)
        if grant is None:
            print("Candidate: none")
            return 0
        if live:
            result = triage.exchange(grant, root, timeout=ATTEMPT_SECONDS)
        else:
            grant.redeem(root)
    except (PreviewError, controls.ControlError) as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    if not live:
        print(
            "agent-dispatcher: approved and unchanged, but nothing was sent: no live triage route "
            "is installed, so the approval is discarded — use agent-dispatcher triage-one "
            "--evidence-only",
            file=sys.stderr,
        )
        return 2
    print(triage.render(result))
    print(
        "The one private pilot is spent. Check the proposal against the evidence above and confirm "
        "that agent-dispatcher status shows no hold."
    )
    return 0


def check_command(args: argparse.Namespace) -> int:
    """Try the pilot's route once on a synthetic example, then ask the operator to vouch for it."""
    if args.json:
        print(
            "agent-dispatcher: --check-pilot shows its review on your terminal and has no JSON "
            "output — drop --json",
            file=sys.stderr,
        )
        return 2
    from . import triage  # which imports this module

    try:
        result = triage.check_readiness(timeout=ATTEMPT_SECONDS)
        recipient = result["recipient"]
        print(triage.render(result))
        print(
            triage_consent.inert(
                f"Synthetic attempt completed on account {recipient['account']}, organization "
                f"{recipient['organization'] or 'unverified'}, model {result['model']}."
            )
        )
        recorded = triage.verify_readiness(result["reservation"])
    except (PreviewError, controls.ControlError) as error:
        print(
            f"agent-dispatcher: readiness unproven, so no private evidence may be sent: {error}",
            file=sys.stderr,
        )
        return 2
    print(
        "Readiness recorded for this installation, model, account and organization; "
        "agent-dispatcher triage-one --pilot may now make its one attempt."
        if recorded
        else "Nothing was recorded; private evidence stays refused."
    )
    return 0


def reconcile_command(args: argparse.Namespace) -> int:
    try:
        result = controls.reconcile(args.reservation)
    except controls.ControlError as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result))
        return 0
    action = "Released" if result["released"] else "Already released, nothing changed"
    print(f"{action}: {result['reservation_id']} ({result['state']})")
    if result["container"]:
        print(
            f"If `container list --all` still shows {result['container']}, remove it with "
            f"`container delete {result['container']}`: it can hold what the worker printed."
        )
    return 0


def route_command(args: argparse.Namespace) -> int:
    try:
        route = triage_routes.resolve(args.difficulty, args.route)
    except (PreviewError, controls.ControlError) as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    print(json.dumps(route) if args.json else triage_routes.render(route))
    return 0


def places_command(args: argparse.Namespace) -> int:
    from . import place_check, places, run_place

    try:
        if args.check:
            said = place_check.check(args.check)
            print(json.dumps(said) if args.json else place_check.render(said))
            return 0 if place_check.held(said) else 1
        if args.prepare:
            print(f"The sandbox is installed: {run_place.prepare()}")
            return 0
        said = places.report()
    except PreviewError as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    print(json.dumps(said) if args.json else places.render(said))
    return 0


def plan_command(args: argparse.Namespace) -> int:
    from . import planning, queue_report, triage_evidence

    try:
        if args.run:
            return planning.hold(args.run)
        if args.again:
            run = planning.again(args.again, args.say)
            print(f"Planning again as {run.id}. Watch it: hc attach {planning._terminal(run)}")
            return 0
        if args.go_on:
            run = planning.go_on(args.go_on)
            print(f"Going on with {run.id}. Watch it: hc attach {planning._terminal(run)}")
            return 0
        if not args.issue:
            for run in planning.runs():
                print(f"{run.id}  {run.phase:<10} {run.repository}#{run.number} {run.title}")
            return 0
        repository, _, number = args.issue.partition("#")
        workspace, refusals = queue_report.find_workspace(Path.cwd())
        if workspace is None:
            raise PreviewError(queue_report.way_out(refusals))
        known = triage_evidence.configured_repositories(workspace)
        repository, checkout = triage_evidence.selected_repository(known, repository)
        run = planning.start(checkout, repository, int(number), args.agent, args.triage)
    except (PreviewError, controls.ControlError, ValueError) as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    print(f"Planning {args.issue} as {run.id}. Watch it: hc attach {planning._terminal(run)}")
    return 0


def build_command(args: argparse.Namespace) -> int:
    from . import building, checking, planning

    try:
        if args.setup:
            return building.setup(args.setup)
        if args.run:
            return planning.hold(args.run)
        if not args.plan:
            for run in planning.runs("building"):
                print(f"{run.id}  {run.phase:<10} {run.repository}#{run.number} {run.title}")
            return 0
        begin = building.again if args.plan.startswith("building-") else building.start
        begin = building.renew if args.renew else checking.start if args.check else begin
        run = begin(args.plan)
    except (PreviewError, controls.ControlError, ValueError) as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    print(f"Building {run.plan} as {run.id}. Watch it: hc attach {planning._terminal(run)}")
    return 0


def answer_command(args: argparse.Namespace) -> int:
    from . import team_board

    try:
        team_board.answer_as_agent(args.run, args.question, args.text)
    except (PreviewError, controls.ControlError, ValueError) as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    print(f"Answered {args.question} of {args.run}, as an agent of the operator's.")
    return 0


def overview_command(_args: argparse.Namespace) -> int:
    from . import overview  # loads the orchestrator, which no other command needs

    print(json.dumps(overview.overview()))
    return 0


def tui_command(args: argparse.Namespace) -> int:
    from . import tui  # loads the orchestrator, like the overview it draws

    return tui.run(debug=args.debug, pick=args.pick)


def interactive_command(args: argparse.Namespace) -> int:
    from . import interactive_session  # reaches the runtime's guests, which no other command needs

    return interactive_session.command(args)


def approve_command(args: argparse.Namespace) -> int:
    from . import interactive_session

    return interactive_session.approve(args)


def stop_command(args: argparse.Namespace) -> int:
    try:
        print(controls.stop_job(args.assignment))
    except controls.ControlError as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    return 0


def result_command(args: argparse.Namespace) -> int:
    if args.read:
        from . import tui

        return tui.read_run(args.assignment)
    from . import interactive_result  # which imports modules that import this one

    try:
        result = interactive_result.reopen(args.assignment)
    except PreviewError as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result) if args.json else interactive_result.render(result))
    return 0


PARSED_COMMANDS = {
    "approve": approve_command,
    "triage-interactive": interactive_command,
    "triage-result": result_command,
    "triage-stop": stop_command,
    "overview": overview_command,
    "places": places_command,
    "plan": plan_command,
    "build": build_command,
    "answer": answer_command,
    "queue": queue_command,
    "quota": quota_command,
    "reconcile": reconcile_command,
    "triage-route": route_command,
    "tui": tui_command,
}


def _interactive_parsers(commands) -> None:
    interactive = commands.add_parser(
        "triage-interactive",
        help="prepare Claude's or Pi's guest, run its readiness check or investigate one issue",
        allow_abbrev=False,
    )
    step = interactive.add_mutually_exclusive_group()
    for agent in ("Claude", "Pi"):
        step.add_argument(
            f"--prepare-{agent.lower()}",
            nargs="?",
            const="",
            metavar="VERSION",
            help=f"install or update {agent} in its guest: this version, or the newest",
        )
        step.add_argument(
            f"--sign-in-{agent.lower()}",
            action="store_true",
            help=f"sign the guest's {agent} in at your own terminal",
        )
    step.add_argument(
        "--check",
        action="store_true",
        help="open a child terminal that tries one synthetic conversation",
    )
    step.add_argument("--attend", metavar="ASSIGNMENT", help=argparse.SUPPRESS)
    step.add_argument(
        "--investigate",
        action="store_true",
        help="open a child terminal that investigates the queue's triage pick, once approved",
    )
    interactive.add_argument("--issue", help=argparse.SUPPRESS)  # the attending child's
    interactive.add_argument("--any", action="store_true", help=argparse.SUPPRESS)  # Dispatcher's
    interactive.add_argument(
        "--difficulty", choices=tuple(triage_routes.APPROVED), default=triage_routes.DEFAULT_TIER
    )
    interactive.add_argument("--route", metavar="PROVIDER/MODEL@EFFORT")
    approval = interactive.add_mutually_exclusive_group()
    approval.add_argument("--ssh", action="store_true", help=argparse.SUPPRESS)
    approval.add_argument(
        "--desktop", action="store_true", help="use a Mac dialog instead of terminal approval"
    )
    approve = commands.add_parser(
        "approve",
        help="review a pending decision in Herdr, a local shell or SSH",
        allow_abbrev=False,
    )
    approve.add_argument(
        "request", nargs="?", help="which one, when several wait: the request its terminal shows"
    )
    stop = commands.add_parser(
        "triage-stop", help="ask the assignment's supervisor to stop its guest", allow_abbrev=False
    )
    stop.add_argument("assignment")
    result = commands.add_parser(
        "triage-result",
        help="reopen the proposal an interactive assignment kept, or read what its run left",
        allow_abbrev=False,
    )
    result.add_argument("assignment", help="the assignment id the proposal was kept under")
    shape = result.add_mutually_exclusive_group()
    shape.add_argument("--json", action="store_true", help="print the record as JSON")
    shape.add_argument(
        "--read",
        action="store_true",
        help="open it in the reader; without a proposal, why the run ended and its conversation",
    )


def _team_parsers(commands) -> None:
    """The steps a team of agents takes: a plan, and the build of one."""
    plan = commands.add_parser(
        "plan",
        help="let a team of agents plan one issue in the sandbox, up to your approval",
        allow_abbrev=False,
    )
    plan.add_argument("issue", nargs="?", metavar="OWNER/NAME#NUMBER", help="none lists the runs")
    plan.add_argument("--agent", choices=("claude", "pi"), default="claude")
    plan.add_argument(
        "--triage",
        default="",
        metavar="RUN",
        help="the triage run whose findings the plan starts from",
    )
    plan.add_argument(
        "--again", metavar="RUN", help="send this plan, which waits for you, back with --say"
    )
    plan.add_argument("--go-on", metavar="RUN", help="go on with a plan that failed or was stopped")
    plan.add_argument("--say", default="", metavar="TEXT", help="what the new plan must follow")
    plan.add_argument("--run", help=argparse.SUPPRESS)
    build = commands.add_parser(
        "build",
        help="approve a plan and let a team build it in the sandbox, up to one pull request for you",
        allow_abbrev=False,
    )
    build.add_argument(
        "plan", nargs="?", metavar="RUN", help="a planning run, or a build to go on with"
    )
    build.add_argument(
        "--renew", action="store_true",
        help="bring what the default branch has now into this build's pull request, before you merge",
    )  # fmt: skip
    build.add_argument(
        "--check", action="store_true",
        help="have an agent look whether this merged build works in the version people use",
    )  # fmt: skip
    build.add_argument("--run", help=argparse.SUPPRESS)
    build.add_argument("--setup", help=argparse.SUPPRESS)
    answer = commands.add_parser(
        "answer",
        help="answer what a build asks, as an agent that its operator lets do so",
        allow_abbrev=False,
    )
    answer.add_argument("run", metavar="BUILD")
    answer.add_argument("question", metavar="QUESTION", help="its id, such as Q1")
    answer.add_argument("text", metavar="TEXT")


def command_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent-dispatcher", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    once = commands.add_parser(
        "run-once", help="preview issues without changing work", allow_abbrev=False
    )
    once.add_argument("--dry-run", action="store_true", help="required: explicitly preview only")
    once.add_argument("--step", choices=("triage",), help="select only a candidate for this step")
    once.add_argument("--json", action="store_true", help="print the proposal as JSON")
    overview = commands.add_parser(
        "overview",
        help="report the dispatcher and every project's active plans",
        allow_abbrev=False,
    )
    overview.add_argument("--json", action="store_true", required=True, help="the only output")
    screen = commands.add_parser(
        "tui",
        help="show that report on a narrow terminal screen with the operator's keys",
        allow_abbrev=False,
    )
    screen.add_argument(
        "--debug", action="store_true", help="also offer each agent's synthetic readiness check"
    )
    screen.add_argument(
        "--pick",
        action="store_true",
        help="only choose an open issue, then close: for a Herdr popup",
    )
    triage = commands.add_parser(
        "triage-one", help="report local evidence for one triage candidate", allow_abbrev=False
    )
    mode = triage.add_mutually_exclusive_group()
    mode.add_argument(
        "--evidence-only", action="store_true", help="collect and report, nothing else"
    )
    mode.add_argument(
        "--pilot",
        action="store_true",
        help="review on your terminal what Claude would receive and approve it once",
    )
    mode.add_argument(
        "--check-pilot",
        action="store_true",
        help="approve and try one attempt on a fixed synthetic example",
    )
    triage.add_argument("--json", action="store_true", help="print the report as JSON")
    where = commands.add_parser(
        "places",
        help="show where each step runs and what its sandbox opens",
        allow_abbrev=False,
    )
    where.add_argument("--json", action="store_true", help="print it as JSON")
    mode = where.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        metavar="REPOSITORY",
        help="let Claude and Pi try to leave its sandbox, with made-up secrets and no login",
    )
    mode.add_argument("--prepare", action="store_true", help="install the pinned sandbox")
    _team_parsers(commands)
    route = commands.add_parser(
        "triage-route",
        help="preview which model would investigate, without reserving or spending",
        allow_abbrev=False,
    )
    route.add_argument(
        "--difficulty",
        choices=tuple(triage_routes.APPROVED),
        default=triage_routes.DEFAULT_TIER,
        help="regular (Sonnet or Sol, the default) or simple (Haiku or Terra)",
    )
    route.add_argument(
        "--route",
        metavar="PROVIDER/MODEL@EFFORT",
        help="use this approved route for this run instead of ranking the defaults",
    )
    route.add_argument("--json", action="store_true", help="print the route as JSON")
    _interactive_parsers(commands)
    for action in ("status", "pause", "drain", "resume"):
        control = commands.add_parser(action, help=f"{action} local automation", allow_abbrev=False)
        control.add_argument("--json", action="store_true", help="print status as JSON")
    reconcile = commands.add_parser(
        "reconcile",
        help="release a triage attempt proven never started or ended",
        allow_abbrev=False,
    )
    reconcile.add_argument("reservation", help="the reservation id that status shows as held")
    reconcile.add_argument("--json", action="store_true", help="print the outcome as JSON")
    for action in ("start", "stop"):
        commands.add_parser(
            action, help=f"{action} background quota refresh only (macOS)", allow_abbrev=False
        )
    queue = commands.add_parser(
        "queue", help="print this workspace's next issue and its count per step", allow_abbrev=False
    )
    queue.add_argument("--json", action="store_true", help="print the queue as JSON")
    quota_parser = commands.add_parser(
        "quota", help="configure or refresh local observations", allow_abbrev=False
    )
    quota_commands = quota_parser.add_subparsers(dest="quota_command", required=True)
    configure = quota_commands.add_parser("configure", allow_abbrev=False)
    configure.add_argument(
        "--file", required=True, type=Path, help="absolute local operator JSON policy"
    )
    configure.add_argument("--json", action="store_true")
    refresh = quota_commands.add_parser("refresh", allow_abbrev=False)
    refresh.add_argument("--provider", required=True, choices=("claude-code", "pi-openai", "all"))
    refresh.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = command_parser()
    args, _ = parser.parse_known_args(argv)
    if args.command in PARSED_COMMANDS:
        parser.parse_args(argv)
        return PARSED_COMMANDS[args.command](args)
    if args.command == "triage-one" and (args.pilot or args.check_pilot):
        parser.parse_args(argv)
        return pilot_command(args) if args.pilot else check_command(args)
    if args.command not in ("run-once", "triage-one"):
        parser.parse_args(argv)
        try:
            if args.command in ("start", "stop"):
                print(monitor.change(args.command))
                return 0
            result = controls.request(args.command)
        except controls.ControlError as error:
            print(f"agent-dispatcher: {error}", file=sys.stderr)
            return 2
        print(json.dumps(result) if args.json else controls.render_text(result))
        if args.command == "status" and not args.json and sys.platform == "darwin":
            print(f"Quota monitor: {monitor.status()}")
        return 0
    safety = "--dry-run" if args.command == "run-once" else "--evidence-only"
    if not (args.dry_run if args.command == "run-once" else args.evidence_only):
        safe = f"agent-dispatcher {args.command} {safety}"
        if args.command == "run-once" and args.step:
            safe += f" --step {args.step}"
        safe += " --json" if args.json else ""
        print(
            f"agent-dispatcher: {args.command} requires {safety}; execution is not supported "
            f"— use {safe}",
            file=sys.stderr,
        )
        return 2
    # The safety refusal names the remedy; the full parse still rejects every unknown option.
    parser.parse_args(argv)
    try:
        if args.command == "triage-one":
            result, render = investigate(Path.cwd()), render_report
        else:
            from . import interactive_result  # which imports modules that import this one

            snapshot, investigated = read_snapshot(Path.cwd()), interactive_result.investigated()
            result, render = preview(snapshot, args.step, investigated), render_text
    except PreviewError as error:
        print(f"agent-dispatcher: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result) if args.json else render(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
