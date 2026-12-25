"""Tool implementations for the agent-runtime MCP server. Each tool resolves the runtime and runs
the runtime's command itself. Terminal mutations go through hc; durable reports use the private store.

The names the split moved - and the standard library modules they took with them - are still bound
here: a caller or a test reads `hc_tools.<name>`, so each is re-exported explicitly rather than left
as an unused import.
"""

import functools
import hashlib as hashlib
import json
import os
import re as re
import sqlite3
import stat as stat
import subprocess as subprocess
import threading as threading
import time as time
from pathlib import Path as Path

from . import agent_runtime as lib
from . import dispatch_store as dispatch
from . import (
    dispatch_wait,
    host_policy,
    managed_admission,
    managed_identity,
    pi_mcp,
    place,
    profiles,
    usage,
)
from .dispatch_guards import (
    MUTATING,
    WAIT_NUDGE,
    lead_unfinished,
    refuse_unread,
    require_dispatch,
)
from .dispatch_guards import (
    undelivered_reports as undelivered_reports,
)
from .hc_boundary import (
    CommandNotStarted,
    discard,
    hc,
    launch_refused,
    legacy_wait,
    message,
    require_child,
    run,
    send,
    terminal_gone,
)
from .observation import (
    COLLECT_LINES as COLLECT_LINES,
)
from .observation import (
    HISTORY_LINES as HISTORY_LINES,
)
from .observation import (
    attach_usage,
    collect,
    list_agents,
    status,
    status_progress,
)
from .operations import (
    OPERATION_ID as OPERATION_ID,
)
from .operations import (
    SERVER_CHANGED,
    disputed,
    held_guidance,
    linked_task,
    operation,
    operation_fingerprint,
    operation_id,
    operation_owner,
    recorded_obstacle,
    replayed,
    same_operation_owner,
    stranded,
)
from .reports import legacy_report as legacy_report
from .reports import report, task
from .store_failures import STORE_DOWN, row_state, settle, store_down
from .team_session import (
    NATIVE_TOOLS as NATIVE_TOOLS,
)
from .team_session import (
    dispatch_identity,
    lead_store,
    require_hc,
)
from .team_session import (
    hc_server as hc_server,
)
from .team_session import (
    me as me,
)
from .tool_call import (
    DIAGNOSTICS,
    SHORT_SECONDS,
    WAIT_DEFAULT,
    DiagnosticUnavailable,
    ToolError,
    bounded,
    dispatch_enabled,
    gap,
    need,
    result,
    wait_seconds,
    worker_name,
)
from .tool_call import (
    NAME_RE as NAME_RE,
)
from .tool_call import (
    WAIT_MAX as WAIT_MAX,
)
from .tool_call import (
    Context as Context,
)
from .tool_call import (
    legacy_wait_seconds as legacy_wait_seconds,
)
from .worker_launch import (
    AGENT_CLAUDE as AGENT_CLAUDE,
)
from .worker_launch import (
    AGENT_CODEX as AGENT_CODEX,
)
from .worker_launch import (
    EFFORTS as EFFORTS,
)
from .worker_launch import (
    LEGACY_WORKER_PROTOCOL,
    ROLE_FILE_CLIS,
    WORKER_PROTOCOL,
    codex_instructions,
    owned_orphan,
    profile_launch_error,
    profile_launcher,
    proven_address,
    role_text,
    spawn_agent,
    spawn_effort,
    spawn_instructions,
    spawn_model,
)
from .worker_launch import (
    NO_AGENT as NO_AGENT,
)
from .worker_launch import (
    PROFILE_STARTUP_WINDOW_SECONDS as PROFILE_STARTUP_WINDOW_SECONDS,
)
from .worker_launch import (
    role_body as role_body,
)
from .worker_launch import (
    role_path as role_path,
)

KINDS = ("worker", "lookup", "lead")


CLIS = profiles.BUILTINS


SUBAGENT_TOOL = {"claude": "Claude's Agent tool", "codex": "Codex's MultiAgent V2 spawn tool"}


def unconfirmed_launch(store, identity, name, cause, owned):
    """A managed launch that may have started: no claim of removal, no invitation to retry. `owned` is
    whether the hc server it was launched on is still the one here."""
    assignment = identity["assignment_id"]
    obstacle = None if owned else SERVER_CHANGED
    try:
        address = store.recorded_address(assignment)
        obstacle = obstacle or disputed(store, assignment)
    except (dispatch.StoreError, sqlite3.Error) as error:
        # The guidance must still reach the caller; without the address it promises less.
        address, cause = None, "%s; store failure (%s) reading its terminal" % (cause, error)
    guidance = held_guidance(name, assignment, address, obstacle)
    return ToolError("%s; launch outcome is uncertain: %s" % (cause, guidance))


def stop_obstacle(store, row, env, lead):
    """Why a stop by the terminal `lead` cannot confirm this work gone, or None."""
    if not row["address"]:
        return "no recorded address"
    if not same_operation_owner(row["owner"], env, lead):
        return SERVER_CHANGED
    return recorded_obstacle(store, row["assignment_id"])


def confirmable(store, row, env, lead):
    """Whether this terminal's end, seen by `lead`, is evidence that this work stopped."""
    return same_operation_owner(row["owner"], env, lead) and not disputed(
        store, row["assignment_id"]
    )


def unconfirmed_slots(store, team, name, env, caller):
    """{assignment: (address, obstacle)} of the work still held under `name`, here or beneath it."""
    held = managed_admission.held_assignments()
    pending = [(row, caller, None) for row in store.managed_named(team, name)]
    walked, left = set(), {}
    while pending:
        row, lead, above = pending.pop()
        assignment, address = row["assignment_id"], row["address"]
        if assignment in walked:
            continue
        walked.add(assignment)
        obstacle = stop_obstacle(store, row, env, lead)
        # A stop reaches work beneath a terminal only through confirming that one.
        obstacle = obstacle or (above and "its Lead cannot be confirmed stopped")
        if assignment in held:
            left[assignment] = (address, obstacle)
        pending += [(child, address, obstacle) for child in store.managed_children(assignment)]
    return left


def held_summary(left, name, *, offer_stop=True):
    """What `unconfirmed_slots` found, and for each hold whether a stop can still settle it."""
    listed, recoverable, stuck = [], [], []
    for assignment, (address, obstacle) in sorted(left.items()):
        if not address:
            where = "no recorded address"
        elif obstacle:
            where = "terminal %s, %s" % (address, obstacle)
        else:
            where = "terminal " + address
        listed.append("%s (%s)" % (assignment, where))
        (recoverable if offer_stop and not obstacle else stuck).append(assignment)
    if not listed:
        return ""
    advice = []
    if recoverable:
        advice.append(
            "run stop name=%s to recheck %s: a slot is released once hc reports its terminal gone"
            % (name, ", ".join(recoverable))
        )
    if stuck:
        advice.append(
            "stop cannot confirm %s, so report it to the operator for inspection" % ", ".join(stuck)
        )
    return "; still held and unconfirmed: %s. Do not start replacement work; %s" % (
        ", ".join(listed),
        "; ".join(advice),
    )


def settle_failure(store, identity, reservation=None, **kwargs):
    """Settle local work even when cleanup of a proven unused reservation cannot run."""
    if reservation is not None:
        kwargs["release_evidence"] = "never-started"
    stuck = settle(store, identity["assignment_id"], **kwargs)
    if reservation is not None:
        try:
            if stuck is None:
                store.reconcile_managed_release(identity["assignment_id"])
            else:
                managed_admission.release(
                    identity["assignment_id"],
                    identity["worker_id"],
                    evidence="never-started",
                    require_authority=True,
                )
        except managed_admission.ControlError as error:
            local = (
                "local assignment and task settled"
                if stuck is None
                else "local settlement failed (%s)" % stuck
            )
            raise ToolError(
                "%s; managed reservation retained: %s; restore controls and retry this operation"
                % (local, error)
            ) from error
    return stuck


class LaunchUncertain(ToolError):
    """`hc run` failed without proof that nothing was started."""


# What managed work says of such a failure: hc's own words can repeat the launch arguments.
UNPROVEN_EXIT = (
    "hc run failed without proof that nothing was started (its output is withheld: it can repeat "
    "the launch arguments)"
)


ADMISSION_REFUSALS = (managed_admission.ControlError, profiles.ProfileError, sqlite3.Error)


def spawn(arguments, env, ctx):  # noqa: PLR0912, PLR0915
    kind = arguments.get("kind")
    cli = arguments.get("cli") or "claude"
    if kind == "lookup":
        raise ToolError(
            "lookup is the CLI's own subagent tool, not a spawn: use %s (named workers only through spawn kind=worker)"
            % SUBAGENT_TOOL.get(cli, "the CLI's subagent tool")
        )
    if kind not in ("worker", "lead"):
        raise gap("spawn kind=%s" % kind, "hc run --bg ...")
    if kind == "lead" and not dispatch_enabled(env):
        raise ToolError(
            "spawn kind=lead records the sub-Lead in the dispatch store: start the MCP server with "
            "AGENT_RUNTIME_DISPATCH=1"
        )
    profile = None
    configured = {}
    if cli not in CLIS:
        profile = cli
        try:
            configured = profiles.load(env)
        except profiles.ProfileError as error:
            raise ToolError(str(error)) from error
        if cli not in configured:
            raise gap("unknown profile %r" % cli, "configure a profile")
        cli = configured[cli]["cli"]
        if cli not in CLIS:
            raise ToolError("profile %r has unsupported CLI family %r" % (profile, cli))
    name, task, cwd = need(arguments, "name", "task", "cwd")
    worker_name(name)
    task_id = linked_task(arguments, env)
    key = operation_id(arguments, env, required=bool(getattr(ctx, "managed", None)))
    model = spawn_model(arguments) + spawn_effort(arguments, cli)
    agent = spawn_agent(arguments, cli)
    instructions = spawn_instructions(arguments, env)
    if instructions is not None:
        if cli in ROLE_FILE_CLIS:
            raise ToolError(
                "instructions_file applies to a backend with no role file of its own; the %s family "
                "loads the role itself" % cli
            )
        if arguments.get("agent") is not None:
            raise ToolError("agent and instructions_file are mutually exclusive")
    launch_args = []
    if cli == "claude":
        try:
            launch_args = profiles.claude_launch_args(configured[profile] if profile else None, env)
        except profiles.ProfileError as error:
            raise ToolError("profile %r: %s" % (profile, error)) from error
    _, caller = require_hc(env)
    if not caller:
        raise ToolError("HC_TERMINAL_ID is not set; cannot address the report")
    store = None
    team = None
    scope = None
    identity = {}
    reservation = None
    earlier = None
    owner = ""  # the server and terminal this operation belongs to; a managed one always has it
    # A sub-Lead owes no report, so it gets no report protocol. Its place travels in its task, since
    # only Claude runs the Lead context hook that repeats it.
    worker = kind == "worker"
    message = (
        "%s\n\nWhen done or stuck, call the agent-runtime report tool with your result." % task
        if worker
        else "%s\n\n%s" % (task, SUB_LEAD_LINE % (name, caller))
    )
    protocol = WORKER_PROTOCOL if dispatch_enabled(env) else LEGACY_WORKER_PROTOCOL
    if cli == "pi":
        protocol = protocol.replace(
            "the agent-runtime report tool as report(",
            "the agent-runtime report tool `mcp__agent_runtime__report` as ",
        )
        # Pi has no role file: the role's content and the dispatch contract travel in the task itself.
        if instructions is not None:
            message = "%s\n\n%s" % (instructions, message)
        elif agent:
            message = "Role: %s\n\n%s\n\n%s" % (agent, role_text(agent, env), message)
        if worker:
            message += "\n\n" + protocol
    elif worker and (agent is None or instructions is not None):
        # No role file supplies the dispatch contract, so the runtime states it.
        message += "\n\n" + protocol
    if dispatch_enabled(env):
        # D4: identity and inputs are resolved before hc run, so nothing is started on an invalid spawn.
        scope, _ = dispatch_identity(env, ctx)
        store, team = lead_store(env, ctx)
    codex_profile = None
    if cli == "claude":
        program = (
            ["claude"] + (["--agent", agent] if agent else []) + launch_args + model + [message]
        )
    elif cli == "pi":
        # A Pi worker finds the report tool in Pi's own configuration: the runtime owns that entry,
        # so the path in it is the running runtime's and a moved checkout does not leave it quiet.
        try:
            pi_mcp.ensure(env)
        except pi_mcp.PiMcpError as error:
            raise ToolError(str(error)) from None
        # Interactive Pi stays available for follow-up assignments, and --approve keeps the worker
        # from stopping at a trust prompt in a folder nobody can answer in.
        program = ["pi", "--approve"] + model + [message]
    else:
        # The worker profile names the policy Codex actually runs; without it the worker runs the
        # CLI's defaults, so the profile is only passed when it is usable.
        codex_profile = usage.resolve_codex_profile(env)
        program = ["codex", "--no-daemon"]
        if codex_profile.applied:
            program += ["-p", codex_profile.name]
        preamble = (
            instructions
            if instructions is not None
            else (codex_instructions(agent) if agent else "")
        )
        program += model + ["%s\n\n%s" % (preamble, message) if preamble else message]
    # Innermost, so that it decides last: no profile, startup file or option can open the place again.
    try:
        program = place.within(program, cli, env)
    except place.PlaceError as error:
        raise ToolError(str(error)) from error
    expected_profile = None
    if profile:
        guard = []
        if getattr(ctx, "managed", None):
            expected_profile = profiles.profile_fingerprint(configured[profile])
            guard = ["--expect-profile", expected_profile]
        program = (
            [profile_launcher(), profile, str(profiles.config_path(env))] + guard + ["--"] + program
        )
    else:
        program = profiles.scrub_prefix(env, cli) + program

    def fingerprint(**extra):
        return operation_fingerprint(
            "spawn",
            name=name,
            cli=cli,
            profile=profile,
            task=task,
            cwd=os.path.normpath(cwd),
            model=arguments.get("model"),
            effort=arguments.get("effort"),
            agent=agent,
            instructions=instructions,
            **extra,
        )

    def admit(ledger, identity):
        """Reserve against the route this launch resolves to now, not the one selected earlier."""
        if profile and profiles.profile_fingerprint(profiles.load(env).get(profile)) != (
            expected_profile
        ):
            raise managed_admission.AdmissionError(
                "Managed profile-changed; select the current subscription and obtain a new admission."
            )
        route = managed_admission.resolved_route(
            cli, configured.get(profile, {}), arguments.get("model")
        )
        return ledger.admit_managed(identity, ctx.managed, route)

    if not worker:
        program = profiles.login_shell(env, program)
        if not getattr(ctx, "managed", None):
            return start_lead(name, cwd, program, profile, caller, env, ctx)
        operation = (operation_owner(env, caller), key, fingerprint(kind="lead"))
        return start_managed_lead(name, cwd, program, profile, caller, env, ctx, operation, admit)
    if store:
        earlier = store.worker_address(
            team, name
        )  # a fast report may bind the new address before we look
        keyed = None
        if key:
            owner = operation_owner(env, caller)
            keyed = (owner, key, fingerprint(task_id=task_id))
        identity = store.register(team, name, task_id, operation=keyed)
        if identity.pop("_replay", None):
            return replayed(store, identity, name, caller)
        identity.pop("_prior", None)
        suffix = (
            " Include assignment_id=%s and kind=progress|complete|blocked|decision."
            % identity["assignment_id"]
        )
        suffix += " Include assignment_id on your first runtime call to prove your session; later non-report calls may omit it."
        program[-1] += suffix
    program = profiles.login_shell(env, program)
    # Capture the checkout and time before startup can create a log or change the commit.
    base = usage.base_commit(cwd, env) if store else None
    spawned_ms = usage.now_ms() if store else None
    if getattr(ctx, "managed", None):
        if store is None:
            raise ToolError(
                "Managed dispatch store is unavailable; restore structured dispatch before retrying."
            )
        try:
            reservation = admit(store, identity)
        except ADMISSION_REFUSALS as error:
            stuck = settle(store, identity["assignment_id"])
            if stuck:
                raise ToolError(
                    "%s; store failure left the assignment pending; reconcile it before retrying."
                    % error
                ) from stuck
            raise ToolError(str(error)) from error

    def unchanged():
        return same_operation_owner(owner, env, caller)

    def record():
        """The worker's own record: the assignment it belongs to and the profile it ran under."""
        if not store:
            return
        usage.write_worker_metadata(
            env,
            name,
            assignment_id=identity["assignment_id"],
            cli=cli,
            cwd=cwd,
            base_commit=base,
            spawned_ms=spawned_ms,
            profile_applied=None if codex_profile is None else bool(codex_profile.applied),
            profile_reason=codex_profile.reason if codex_profile else None,
            profile_name=codex_profile.name if codex_profile else None,
            session_id=None,
        )

    try:
        code, out, err = run(
            [
                "hc",
                "run",
                "--bg",
                "--name",
                name,
                "--cwd",
                cwd,
                "--parent",
                caller,
                "--json",
                "--no-notify",
            ]
            + program,
            env,
            ctx,
            SHORT_SECONDS,
        )
        if (
            code != 0 and ctx.cancelled.is_set()
        ):  # cancel killed hc run mid-flight: not an hc refusal
            raise ToolError("cancelled")
    except ToolError as error:
        if reservation is not None and not isinstance(error, CommandNotStarted):
            # Left pending, as for a lost reply: a report from the worker still binds it.
            record()
            raise unconfirmed_launch(store, identity, name, error, unchanged()) from error
        # Cancel/timeout may leave a terminal behind; a missing binary cannot.
        if store:
            mine = identity["assignment_id"]
            try:
                orphan = not isinstance(error, CommandNotStarted) and owned_orphan(
                    name,
                    caller,
                    env,
                    earlier,
                    lambda address: store.started_by_other(mine, address),
                )
            except (dispatch.StoreError, sqlite3.Error):
                orphan = False  # keep the original error; fail below still runs
            # Without an orphan the terminal is not removed (hc get failed, the worker exited, or another spawn owns
            # it), so a report that landed first stands until a later wait observes the exit.
            unused = reservation if isinstance(error, CommandNotStarted) else None
            stuck = settle_failure(store, identity, unused, inactive=orphan)
            if orphan:
                discard(name, env)
            if stuck:
                raise ToolError(
                    "%s; store failure (%s) left assignment %s pending%s"
                    % (error, stuck, mine, "; the terminal was removed" if orphan else "")
                ) from stuck
            if not orphan and not isinstance(error, CommandNotStarted):
                record()  # the terminal was not discarded: the worker may still be running
            try:
                landed = store.assignment_state(mine) == "complete"
            except (dispatch.StoreError, sqlite3.Error):
                landed = False
            if landed:
                raise ToolError("%s; the worker's result had already landed" % error)
        elif ctx.cancelled.is_set():
            discard(name, env)
        raise
    if code != 0:
        refusal = err.strip() or out.strip() or "hc run failed"
        if getattr(ctx, "managed", None):
            if not launch_refused(code, out, err):
                raise unconfirmed_launch(store, identity, name, UNPROVEN_EXIT, unchanged())
        if store:
            stuck = settle_failure(store, identity, reservation)
            if stuck:
                raise ToolError(
                    "%s; store failure (%s) left assignment %s pending; nothing was started"
                    % (refusal, stuck, identity["assignment_id"])
                ) from stuck
        raise ToolError(refusal)
    try:
        started = json.loads(out.strip())
    except ValueError:
        started = {}
    if not isinstance(started, dict):
        started = {}
    # The terminal a managed launch is proven to have started: only it is ever read, bound or removed.
    proven = None

    def uncertain(cause):
        """Leave a managed launch pending and its terminal alone: nothing proves what either is."""
        record()  # the worker may still be running
        raise unconfirmed_launch(store, identity, name, cause, unchanged())

    def abandon(error):
        """A failed managed launch ends only its proven terminal, on the server that started it, and
        keeps the slot for a stop to confirm."""
        if not unchanged():
            uncertain("%s; %s, so no terminal was touched" % (error, SERVER_CHANGED))
        stuck = settle(store, identity["assignment_id"], inactive=True)
        discard(proven, env, unchanged)  # even when the store cannot fail the assignment
        cause = error
        if stuck:
            cause = "%s; store failure (%s) left the assignment pending" % (error, stuck)
        raise unconfirmed_launch(store, identity, name, cause, unchanged()) from error

    def undo(error):
        """Every failure after a successful hc run ends the terminal, fails the assignment, leaves the worker inactive."""
        if reservation is not None:
            abandon(error)
        stuck = settle(store, identity["assignment_id"], inactive=True) if store else None
        discard(name, env)  # even when the store cannot fail the assignment
        removed = "worker %s's terminal was removed" % name
        if stuck:
            raise ToolError(
                "%s; %s, but store failure (%s) left assignment %s pending"
                % (error, removed, stuck, identity["assignment_id"])
            ) from error
        if isinstance(error, sqlite3.Error):
            raise ToolError(
                "store failure (%s): %s and its assignment was failed; spawn it again"
                % (error, removed)
            ) from error
        if isinstance(error, dispatch.StoreError):
            raise dispatch.StoreError(
                "%s; %s and its assignment was failed; spawn it again" % (error, removed)
            ) from error
        raise error

    if store and reservation is not None:
        proven = proven_address(started, name, caller)
        if proven is None:
            uncertain("hc run's reply does not prove which terminal is worker %s's" % name)
        if not unchanged():
            uncertain(SERVER_CHANGED)
        try:
            recorded = store.record_launch(identity["assignment_id"], proven)
        except (dispatch.StoreError, sqlite3.Error) as error:
            undo(ToolError("store failure (%s) while recording terminal %s" % (error, proven)))
        if recorded != proven:
            uncertain(
                "worker %s already reported from terminal %s, not %s" % (name, recorded, proven)
            )
    if store and ctx.cancelled.is_set():
        undo(ToolError("cancelled"))
    target = proven or name
    sent = (started.get("first_message") or {}).get("sent")
    if profile:
        error = profile_launch_error(name, env, ctx, target)
        if error:
            if store:
                undo(error)
            discard(name, env)
            raise error
    if sent is False:
        if not store:
            raise ToolError(
                "worker %s started but its task was not sent: hc read %s; no blind resend"
                % (name, name)
            )
        unsent = "worker %s started but its task was not sent" % name
        if reservation is None:
            unsent += " and was removed; spawn it again"
        undo(ToolError(unsent))
    info = {"name": name, "address": None, "parent": caller}
    turn, mode = None, "fresh"
    try:
        raw = json.loads(hc(["get", target, "--json"], env, ctx))
        info.update(address=raw.get("address"), parent=raw.get("parent") or caller)
        turn = raw.get("turn")
    except (ToolError, ValueError, AttributeError):
        pass
    else:
        if proven and proven_address(raw, name, caller) != proven:
            uncertain("hc now reports another worker at terminal %s" % proven)
    if not store:
        return result(info)
    if ctx.cancelled.is_set():
        undo(ToolError("cancelled"))
    address = info.get("address")
    if not address:
        undo(ToolError("worker started but address unavailable; assignment cannot accept reports"))
    if proven and not unchanged():
        uncertain(SERVER_CHANGED)
    try:
        store.bind(identity["assignment_id"], address, scope, getattr(ctx, "ack", None), turn, mode)
    except (dispatch.StoreError, sqlite3.Error) as error:
        undo(error)
    record()  # the worker is live and bound: only now does its record describe a running worker
    return result(dict(info, **identity), structured=True)


SUB_LEAD_LINE = (
    "agent-runtime: you are sub-Lead %s, started by Lead %s. Act on your own; you owe no report; "
    "send a decision you cannot settle alone with message to=lead."
)


def start_managed_lead(  # noqa: PLR0913
    name, cwd, program, profile, caller, env, ctx, operation, admit
):
    """A managed sub-Lead is a counted AI worker: reserved before its terminal opens, and held until
    its terminal is confirmed gone."""
    store, team = lead_store(env, ctx)
    identity = store.register_lead(team, name, operation)
    assignment = identity["assignment_id"]
    if identity.pop("_replay", None):
        return replayed(store, identity, name, caller)
    try:
        admit(store, identity)
    except ADMISSION_REFUSALS as error:
        store.lead_failed(assignment)
        raise ToolError(str(error)) from error
    try:
        return start_lead(
            name,
            cwd,
            program,
            profile,
            caller,
            env,
            ctx,
            managed=(operation[0], lambda address: store.lead_opened(assignment, address)),
        )
    except (ToolError, dispatch.StoreError, sqlite3.Error) as error:
        # start_lead answers for every store failure after `hc run` with a ToolError, so a bare one
        # came before any terminal was opened.
        if not isinstance(error, (CommandNotStarted, dispatch.StoreError, sqlite3.Error)):
            cause = UNPROVEN_EXIT if isinstance(error, LaunchUncertain) else error
            owned = same_operation_owner(operation[0], env, caller)
            raise unconfirmed_launch(store, identity, name, cause, owned) from error
        store.lead_failed(assignment, release_evidence="never-started")
        try:
            store.reconcile_managed_release(assignment)
        except managed_admission.ControlError as stuck:
            raise ToolError(
                "%s; managed reservation retained: %s; restore controls and retry this operation"
                % (error, stuck)
            ) from stuck
        raise


def start_lead(name, cwd, program, profile, caller, env, ctx, *, managed=None):  # noqa: PLR0913
    """Start a sub-Lead as a child of the caller's terminal, so Herdr shows it in the starter's tab and
    it ends when the starter's program ends. The store keeps the start edge, which is what makes the
    parented terminal resolve as a Lead with its own team, not the caller's worker.

    The launch is recorded before hc starts the terminal, since the sub-Lead's first call may come
    before its edge is recorded. A failure after `hc run` removes the terminal: a sub-Lead the store
    never recorded is one its starter can neither list nor stop. `managed` is a counted sub-Lead's
    (operation owner, record(address)), which narrows that removal to the terminal its launch proved."""
    store, team = lead_store(env, ctx)
    mark = store.team_mark()  # before the launch: a team registered after it may be the sub-Lead's
    store.launch_lead(team, name)
    try:
        if managed:
            address, abandon = proven_lead(name, cwd, program, profile, caller, env, ctx, *managed)
        else:
            address, abandon = named_lead(name, cwd, program, profile, caller, env, ctx)
        try:
            store.start_lead(team, name, address, mark)
        except (dispatch.StoreError, sqlite3.Error) as error:
            abandon(ToolError("store failure (%s) while recording sub-Lead %s" % (error, name)))
    except BaseException as error:
        try:
            store.end_launch(team, name)
        except (dispatch.StoreError, sqlite3.Error) as stuck:
            # This wrapper drops the class that tells start_managed_lead to withhold hc's words.
            cause = UNPROVEN_EXIT if managed and isinstance(error, LaunchUncertain) else error
            raise ToolError(
                "%s; store failure (%s) left the launch of sub-Lead %s recorded"
                % (cause, stuck, name)
            ) from error
        raise
    return result({"name": name, "address": address}, structured=True)


def named_lead(name, cwd, program, profile, caller, env, ctx):  # noqa: PLR0913
    """Launch an ordinary sub-Lead and return (its address, how to give it up after a failure). Every
    failure after `hc run` removes the terminal by name."""

    def remove(error):
        discard(name, env)
        raise ToolError("%s; its terminal was removed; spawn it again" % error) from error

    started = launch_lead(name, cwd, program, caller, env, ctx, remove)
    if profile:
        error = profile_launch_error(name, env, ctx)
        if error:
            discard(name, env)
            raise error
    if (started.get("first_message") or {}).get("sent") is False:
        remove(ToolError("sub-Lead %s started but its task was not sent" % name))
    if ctx.cancelled.is_set():
        remove(ToolError("cancelled"))
    address = terminal_address(name, env, ctx)
    if not address:
        remove(ToolError("sub-Lead %s started but its address is unavailable" % name))
    return address, remove


def proven_lead(name, cwd, program, profile, caller, env, ctx, owner, record):  # noqa: PLR0913
    """`named_lead` for a managed sub-Lead: only the terminal the launch reply proves is recorded, read
    or removed, and only on the server that started it. Without that proof the terminal is left alone."""

    def leave(error):
        raise error

    started = launch_lead(name, cwd, program, caller, env, ctx, leave)
    proven = proven_address(started, name, caller)
    if proven is None:
        raise ToolError("hc run's reply does not prove which terminal is sub-Lead %s's" % name)

    def unchanged():
        return same_operation_owner(owner, env, caller)

    def remove(error):
        if not unchanged():
            raise ToolError(
                "%s; %s, so no terminal was touched" % (error, SERVER_CHANGED)
            ) from error
        discard(proven, env, unchanged)
        raise error

    if not unchanged():
        raise ToolError(SERVER_CHANGED)
    try:
        record(proven)  # before any check can remove it: a later stop needs it
    except (dispatch.StoreError, sqlite3.Error) as error:
        remove(ToolError("store failure (%s) while recording terminal %s" % (error, proven)))
    if profile:
        error = profile_launch_error(name, env, ctx, proven)
        if error:
            remove(error)
    if (started.get("first_message") or {}).get("sent") is False:
        remove(ToolError("sub-Lead %s started but its task was not sent" % name))
    try:
        raw = json.loads(hc(["get", proven, "--json"], env, ctx))
    except (ToolError, ValueError):
        raw = None
    if raw is not None and proven_address(raw, name, caller) != proven:
        raise ToolError("hc now reports another terminal at address %s" % proven)
    if ctx.cancelled.is_set():
        remove(ToolError("cancelled"))
    if raw is None:
        remove(ToolError("sub-Lead %s started but its address is unavailable" % name))
    if not unchanged():
        raise ToolError(SERVER_CHANGED)
    return proven, remove


def launch_lead(name, cwd, program, caller, env, ctx, lost):  # noqa: PLR0913
    """`hc run` under the caller's terminal, ending with it; return hc's record of the launch, empty
    when unreadable. An unparented terminal has no Herdr location, so Herdr would not show it.
    `lost(error)` raises for a timeout or a cancel, which may have left the terminal behind."""
    argv = ["hc", "run", "--bg", "--name", name, "--cwd", cwd, "--parent", caller]
    argv += ["--json", "--no-notify"]
    try:
        code, out, err = run(argv + program, env, ctx, SHORT_SECONDS)
    except ToolError as error:
        if isinstance(error, CommandNotStarted):
            raise  # nothing was started
        lost(error)
    if code != 0 and ctx.cancelled.is_set():  # cancel killed hc run mid-flight: not an hc refusal
        lost(ToolError("cancelled"))
    if code != 0:  # hc refused (name_taken, ...): nothing was started, so nothing is removed
        refused = CommandNotStarted if launch_refused(code, out, err) else LaunchUncertain
        raise refused(err.strip() or out.strip() or "hc run failed")
    try:
        started = json.loads(out)
    except ValueError:
        return {}
    return started if isinstance(started, dict) else {}


def terminal_address(name, env, ctx):
    """The address hc gives the terminal `name`, or None when it cannot be read."""
    try:
        raw = json.loads(hc(["get", name, "--json"], env, ctx))
    except (ToolError, ValueError):
        return None
    return raw.get("address") if isinstance(raw, dict) else None


def resume(arguments, env, ctx):  # noqa: PLR0912, PLR0915
    name, task = need(arguments, "name", "task")
    task_id = linked_task(arguments, env)
    key = operation_id(arguments, env, required=bool(getattr(ctx, "managed", None)))
    if dispatch_enabled(env):
        worker_name(name)
        managed_owner = None
        if getattr(ctx, "managed", None):
            if not same_operation_owner(getattr(ctx, "managed_server", None), env, ""):
                raise ToolError(
                    "Managed server identity changed or is unverifiable; inspect and reconcile the original operation before using a verified server."
                )
            try:
                managed_owner = operation_owner(env, require_hc(env)[1])
            except OSError as error:
                raise ToolError(str(error)) from error
        raw = require_child(name, env, ctx)
        if not raw.get("address"):
            raise ToolError("worker address unavailable")
        store, team = lead_store(env, ctx)
        keyed = None
        if key:
            keyed = (
                managed_owner or operation_owner(env, require_hc(env)[1]),
                key,
                operation_fingerprint("resume", name=name, task=task, task_id=task_id),
            )
        identity = store.register(team, name, task_id, transfer=True, operation=keyed)
        if identity.pop("_replay", None):
            return replayed(store, identity, name, raw["parent"], raw["address"])
        prior = identity.pop("_prior", None)
        prompt = (
            "%s\n\nUse assignment_id=%s for report(kind=progress|complete|blocked|decision)."
            % (task, identity["assignment_id"])
        )
        prompt += " Include assignment_id on your first runtime call to prove your session; later non-report calls may omit it."
        assignment = identity["assignment_id"]
        effect = "not-sent"  # Entering send is irreversible until transport proves otherwise.
        reservation = None
        try:
            if getattr(ctx, "managed", None):
                continuation = store.managed_continuation(identity, raw["address"])
                route = managed_admission.worker_route(
                    identity["worker_id"], assignment_id=continuation
                )
                reservation = store.admit_managed(
                    identity, ctx.managed, route, continuation=continuation
                )
            mode = "ended" if row_state(raw) in ("done", "idle") else "working"
            store.mark_resume(assignment, raw.get("turn"), mode, address=raw["address"])
            # This detects observed replacement, not a reconnect after the final check.
            if managed_owner is not None and not same_operation_owner(ctx.managed_server, env, ""):
                raise ToolError(
                    "Managed server identity changed or is unverifiable; the task was not sent. "
                    "Reconcile the original operation before using a verified server."
                )
            effect = "uncertain"
            # A reused name must never redirect managed work to the replacement.
            target = raw["address"] if managed_owner is not None else name
            out = hc(["send", target, prompt], env, ctx)
            try:
                sent = json.loads(out)
            except ValueError:
                sent = None
            if isinstance(sent, dict) and (
                sent.get("sent") is False or (sent.get("first_message") or {}).get("sent") is False
            ):
                effect = "not-sent"
                raise ToolError("resume task was not sent; no blind resend")
            effect = "sent"
            if ctx.cancelled.is_set():
                raise ToolError("cancelled")
            store.bind(
                assignment,
                raw["address"],
                ctx.actor["scope"],
                ctx.ack,
                raw.get("turn"),
                mode,
            )
        except sqlite3.Error as error:
            if effect == "sent":
                # Failing it would refuse the report of a worker that is already working on it; left pending,
                # that report binds it.
                raise ToolError(
                    "the resume task was sent to %s but store failure (%s) stopped binding assignment %s: "
                    "it is left pending and binds when %s reports; wait for that report, or stop %s and "
                    "resume it again" % (name, error, assignment, name, name)
                ) from error
            unused = reservation if effect == "not-sent" else None
            stuck = settle_failure(store, identity, unused, restore=prior)
            if stuck:
                raise ToolError(
                    "store failure (%s) before the task was sent, and store failure (%s) left assignment %s "
                    "pending; nothing was sent; retry the resume" % (error, stuck, assignment)
                ) from error
            raise ToolError(
                "store failure (%s) before the task was sent: the pending assignment was failed and its "
                "task released; nothing was sent; retry the resume" % error
            ) from error
        except (ToolError, dispatch.StoreError, managed_admission.ControlError) as error:
            unused = (
                reservation
                if effect == "not-sent" or isinstance(error, CommandNotStarted)
                else None
            )
            stuck = settle_failure(store, identity, unused, restore=prior)
            if stuck:
                raise ToolError(
                    "%s; store failure (%s) left assignment %s pending" % (error, stuck, assignment)
                ) from error
            if effect == "sent" and isinstance(error, dispatch.StoreError):
                raise dispatch.StoreError(
                    "%s; the task was already sent to %s and its assignment was failed"
                    % (error, name)
                ) from error
            if isinstance(error, managed_admission.ControlError):
                raise ToolError(str(error)) from error
            raise
        return result(
            dict(identity, name=name, address=raw["address"], parent=raw["parent"]), structured=True
        )
    out = send(["--wait", "--timeout", str(WAIT_DEFAULT)], name, task, env, ctx, WAIT_DEFAULT + 10)
    return result(out or "turn ended")


NO_TARGET = (
    "receive_events takes no target: call it without one and it returns every undelivered event, "
    "or blocks until the next one"
)


def wait_boxes(env, ctx):
    """(store, the team the caller leads or None, a worker's own inbox or None)."""
    actor = getattr(ctx, "actor", None)
    if not (actor and actor.get("worker_id")):
        return (*lead_store(env, ctx), None)
    # A wait must not make a worker a Lead: only a team it already leads is watched.
    team = ctx.store.owned_team(actor["scope"], actor["address"], ctx.generation)
    return ctx.store, team, (actor["team_id"], actor["recipient"])


def sub_lead_state(terminals, edge, starter):
    """(state, turn) of the terminal a start edge names, as `hc ls` lists it. hc reuses addresses, so a
    terminal of another name or parent at that address means the sub-Lead's own is gone."""
    row = next(
        (r for r in terminals if isinstance(r, dict) and r.get("address") == edge["address"]), None
    )
    if row is None or (row.get("name"), row.get("parent") or starter) != (edge["name"], starter):
        return "exited", None
    status, turn = row.get("status"), row.get("turn")
    if isinstance(status, dict):
        status, turn = status.get("state"), status.get("turn") if turn is None else turn
    if {row.get("state"), status} & {"exited", "finished", "interrupted"}:
        return "exited", None
    return status if status in ("working", "idle", "done", "blocked", "error") else None, turn


def terminal_status(row):
    status = row.get("status")
    return status.get("state") if isinstance(status, dict) else status


def observer(store, team, recipient, env, ctx):
    """`observe(members, timeout)` for the Lead on `recipient`, shared by its wait and its watcher: what
    `hc ls` shows of the members, of the sub-Leads and, under ("self", "status"), of the Lead's own
    terminal; {} when hc did not answer."""
    reported = set()  # addresses that ever reported: their null status is never a silent worker

    def observe(members, timeout):  # noqa: PLR0912
        # Edges are read before hc is asked: a sub-Lead started in between is not taken for a gone one.
        edges = [edge for edge in store.sub_leads(team) if edge["active"]] if team else []
        try:
            code, out, _ = run(["hc", "ls", "--all", "--json"], env, ctx, timeout)
            raw = json.loads(out) if code == 0 else None
            if not isinstance(raw, dict) or not isinstance(raw.get("terminals"), list):
                return {}
        except (ToolError, ValueError):
            return {}
        own = next(
            (r for r in raw["terminals"] if isinstance(r, dict) and r.get("address") == recipient),
            None,
        )
        observations = {("self", "status"): terminal_status(own) if own else None}
        observations.update(
            (("lead", edge["edge"]), sub_lead_state(raw["terminals"], edge, recipient))
            for edge in edges
        )
        for member in members:
            row = next(
                (
                    r
                    for r in raw["terminals"]
                    if isinstance(r, dict) and r.get("address") == member["address"]
                ),
                None,
            )
            state = "exited"
            if row:
                state = terminal_status(row)
                if row.get("state") in ("exited", "finished", "interrupted"):
                    state = row["state"]
                if (row.get("name"), row.get("parent")) != (member["name"], member["lead"]):
                    state = "replaced"
            if row and state is not None:
                reported.add(member["address"])
            if (
                row
                and state is None
                and row.get("state") == "live"
                and member["address"] not in reported
            ):
                # ls lacks created_ms/reported: read the one terminal, only for silent live members.
                try:
                    code, out, _ = run(
                        ["hc", "get", member["address"], "--json"], env, ctx, timeout
                    )
                    detail = json.loads(out) if code == 0 else None
                except (ToolError, ValueError):
                    detail = None
                if isinstance(detail, dict) and lib.never_reported(detail):
                    state = "unreported"
                elif isinstance(detail, dict) and (
                    detail.get("reported") is True or detail.get("status_ms") is not None
                ):
                    reported.add(member["address"])
            if state not in (
                "working",
                "idle",
                "done",
                "blocked",
                "error",
                "unreported",
                "exited",
                "finished",
                "interrupted",
                "replaced",
            ):
                state = "unknown"
            observations[member["assignment_id"]] = state
            if row:
                turn = row.get("turn")
                status = row.get("status")
                turn = status.get("turn") if turn is None and isinstance(status, dict) else turn
                observations[(member["assignment_id"], "turn")] = turn
        return observations

    return observe


def wait(arguments, env, ctx):
    if not dispatch_enabled(env):
        return legacy_wait(arguments, env, ctx)
    seconds = wait_seconds(arguments)
    store, team, above = wait_boxes(env, ctx)
    recipient = env["HC_TERMINAL_ID"]
    observe = observer(store, team, recipient, env, ctx)

    try:
        batch = dispatch_wait.wait(
            store, team, recipient, seconds, arguments.get("receipt"), ctx, observe, above=above
        )
    except InterruptedError:
        raise ToolError("cancelled")
    attach_usage(batch, env)
    return result(batch, structured=True)


def ownership(raw, caller, edge):
    """(sub_lead, ours) for the terminal hc describes as `raw`. It is the caller's sub-Lead when it
    sits at the address the live start edge recorded, under the caller's terminal or under none (a
    sub-Lead started before sub-Leads were parented). Any other terminal with an hc parent is a
    worker, whatever start edge the name still has: the worker rule decides it, by its parent."""
    if not isinstance(raw, dict):
        return edge, False
    if edge and raw.get("address") == edge and raw.get("parent") in (None, caller):
        return edge, True
    if raw.get("parent"):
        return None, bool(caller) and raw["parent"] == caller
    return edge, False


def absent_reserved_address(reservations, env, ctx):
    """A missing name alone cannot prove its original terminal address has gone."""
    addresses = {row["address"] for row in reservations if row["address"]}
    if len(addresses) != 1:
        return None
    address = addresses.pop()
    try:
        hc(["get", address, "--json"], env, ctx)
    except ToolError as error:
        if terminal_gone(error, address):
            return address
    return None


def confirmed_stop_addresses(reservations, reason, address, env, ctx):
    """An exited incarnation can be settled even when a reused name has older history."""
    if address:
        return {address}
    confirmed = set()
    if reason == "terminal already gone":
        for candidate in {row["address"] for row in reservations if row["address"]}:
            try:
                hc(["get", candidate, "--json"], env, ctx)
            except ToolError as error:
                if terminal_gone(error, candidate):
                    confirmed.add(candidate)
    return confirmed


def stop_reservations(store, team, name, sub_lead):
    """(managed, held): whether this stop must go by address, and the reservations it could settle."""
    held = store.managed_lead_snapshot(team, name)
    managed = bool(held) or (not sub_lead and store.managed_team(team))
    if managed and not sub_lead:
        held = held + store.managed_stop_snapshot(team, name)
    return managed, held


def release_stopped(store, confirmed, env, ctx):
    """Release the work confirmed stopped, then what hc confirms gone beneath it, since a stopped
    terminal takes the ones under it. The rest stays held, and a repeated stop looks again."""
    pending, walked = list(confirmed), set()
    while pending:
        row = pending.pop()
        store.confirm_stopped(row["assignment_id"], row["worker_id"])
        store.reconcile_managed_release(row["assignment_id"])
        assignment, lead = row["assignment_id"], row["address"]
        if assignment in walked:
            continue
        walked.add(assignment)
        pending += [
            child
            for child in store.managed_children(assignment)
            if confirmable(store, child, env, lead) and absent_reserved_address([child], env, ctx)
        ]


def stop_destination(managed, address, name, *, reservations=(), env=None, caller=None):
    """Every destructive effect must still target its captured assignment and server."""
    if managed and not address:
        raise ToolError("Managed stop address is unverified")
    if managed and not any(
        row["address"] == address and same_operation_owner(row["owner"], env, caller)
        for row in reservations
    ):
        raise ToolError(
            "Managed stop target does not match a captured assignment and server incarnation"
        )
    return address if managed else name


def end_terminal(name, address, managed, reservations, env, caller, ctx, refuse):  # noqa: PLR0913
    """Kill and remove the terminal a stop resolved. `refuse(error, effect)` raises when a managed one
    can no longer be shown to be the captured terminal."""

    def destination(effect):
        try:
            return stop_destination(
                managed, address, name, reservations=reservations, env=env, caller=caller
            )
        except ToolError as error:
            refuse(error, effect)

    # A delayed stop belongs to this terminal, not the next holder of its name.
    target = destination("no terminal was touched")
    note = ""
    try:
        hc(["kill", target], env, ctx)
    except ToolError as error:
        note = " (kill: %s)" % error  # an exited terminal still needs removing
    try:
        hc(["rm", destination("kill was already sent and nothing was removed")], env, ctx)
    except ToolError as error:
        if not terminal_gone(error, target):
            raise
        note += " (rm: %s)" % error
    return note


def stop_target(name, caller, sub_lead, reservations, env, ctx):
    """Resolve terminal ownership and the address whose stop could settle a reservation."""
    try:
        raw = json.loads(hc(["get", name, "--json"], env, ctx))
        sub_lead, ours = ownership(raw, caller, sub_lead)
        return sub_lead, None if ours else "not your child", raw.get("address") if ours else None
    except ToolError as error:
        if not terminal_gone(error, name):
            raise
        return sub_lead, "terminal already gone", absent_reserved_address(reservations, env, ctx)
    except ValueError:
        raise ToolError("cannot read %s" % name)


def refuse_stop(store, team, name, env, caller, error, effect):  # noqa: PLR0913
    """A managed stop that ends here names what it leaves held, and promises no retry."""
    fallback = "; ask the operator to inspect %s" % name
    try:
        left = unconfirmed_slots(store, team, name, env, caller)
        summary = held_summary(left, name, offer_stop=False) or fallback
    except (managed_admission.ControlError, sqlite3.Error, dispatch.StoreError) as stuck:
        summary = "; held work could not be listed (%s)%s" % (stuck, fallback)
    raise ToolError("%s; %s%s" % (error, effect, summary)) from error


def stop(arguments, env, ctx):  # noqa: PLR0912
    (name,) = need(arguments, "name")
    worker_name(name)
    if not dispatch_enabled(env):
        require_child(name, env, ctx)
        note = ""
        try:
            hc(["kill", name], env, ctx)
        except ToolError as error:
            note = " (kill: %s)" % error  # an exited terminal still needs removing
        hc(["rm", name], env, ctx)
        return result("stopped %s%s" % (name, note))
    _, caller = require_hc(env)
    store, team = lead_store(env, ctx)
    # hc parents a sub-Lead like a worker: the start edge in the store is what makes it a sub-Lead.
    sub_lead = store.sub_lead(team, name)
    managed, reservations = stop_reservations(store, team, name, sub_lead)

    refuse = functools.partial(refuse_stop, store, team, name, env, caller)
    # D1/D13: a terminal that is gone or now belongs to another lead is never touched; our record is still stopped.
    try:
        sub_lead, reason, stopped_address = stop_target(
            name, caller, sub_lead, reservations, env, ctx
        )
    except ToolError as error:
        if managed:
            refuse(error, "no terminal was touched")
        raise
    if reason is None:
        note = end_terminal(name, stopped_address, managed, reservations, env, caller, ctx, refuse)
    else:
        note = " (%s; terminal untouched)" % reason
    addresses = confirmed_stop_addresses(reservations, reason, stopped_address, env, ctx)
    confirmed = [
        reserved
        for reserved in reservations
        if reserved["address"] in addresses and confirmable(store, reserved, env, caller)
    ]
    try:
        if sub_lead:
            store.stop_lead(team, name, ctx.ack)
        # A sub-Lead whose launch failed has no start edge and no worker row to stop.
        elif not reservations or store.team_worker(team, name):
            assignments = [row["assignment_id"] for row in confirmed] if managed else None
            store.stopped(team, name, ctx.ack, assignments=assignments)
    except (dispatch.StoreError, sqlite3.Error) as error:
        # Only an outage of the store can be retried. A refusal ("not registered", a foreign receipt) answers
        # the same every time, so it carries no retry advice.
        refused = isinstance(error, dispatch.StoreError) and not isinstance(
            error, dispatch.StorageError
        )
        if refused and reason == "not your child":
            raise ToolError("%s is not your child; refusing" % name)
        if refused:
            if reason is None:
                raise ToolError(
                    "stop %s: the terminal was killed and removed, but the store refused to record it: %s"
                    % (name, error)
                ) from error
            raise
        # The kill is irreversible; the record update was one transaction, so it is rolled back. A retry
        # finds the terminal gone and only reconciles the record.
        effect = (
            "the terminal was killed and removed"
            if reason is None
            else "the terminal was not touched (%s)" % reason
        )
        raise ToolError(
            "%s: %s, and the store failure (%s) left %s still recorded active; retry the stop"
            % ("stop %s" % name, effect, error, name)
        ) from error
    release_stopped(store, confirmed, env, ctx)
    if not managed:
        return result("stopped %s%s" % (name, note))
    return result(stopped_report(store, team, name, note, env, caller))


def stopped_report(store, team, name, note, env, caller):
    """What a managed stop says: "stopped" only when none of the name's own work is still held."""
    left = unconfirmed_slots(store, team, name, env, caller)
    own = {row["assignment_id"] for row in store.managed_named(team, name)}
    said = "stop of %s is unconfirmed" if own & left.keys() else "stopped %s"
    return said % name + note + held_summary(left, name)


HANDLERS = {
    "spawn": spawn,
    "message": message,
    "resume": resume,
    "receive_events": wait,
    "status": status,
    "list": list_agents,
    "collect": collect,
    "stop": stop,
    "report": report,
    "task": task,
    "operation": operation,  # a `call` verb only: the MCP tool list stays the ten tools
}


def diagnostic(name, arguments, env, ctx, error):
    """Storage is unavailable, or the terminal belongs to another session: return HC-only state/screen
    with an explicit delivery error.

    No store call happens, so nothing is acknowledged, pinned, adopted or completed.
    """
    # An unproven caller (the store failed before actor() succeeded) gets no wider than its own children.
    if name in ("status", "collect") and not getattr(ctx, "actor", None):
        (target,) = need(arguments, "name")
        worker_name(target)
        require_child(target, env, ctx)
    out = HANDLERS[name](arguments, env, ctx)
    out = bounded(out)
    body = out["content"][0]["text"]
    try:
        payload = out.get("structuredContent") or json.loads(body)
    except ValueError:
        payload = {"result": body}
    if not isinstance(payload, dict):
        payload = {"result": payload}
    reason = "refused" if isinstance(error, dispatch.TerminalRefused) else "dispatch unavailable"
    payload["delivery_error"] = (
        "%s (%s); diagnostic only, not an accepted report; "
        "any receipt was not processed" % (reason, error)
    )
    return result(payload, structured=True)


def call(name, arguments, env, ctx):
    # Refused before anything is resolved or acknowledged.
    if name == "receive_events" and "target" in arguments:
        return result(NO_TARGET, True)
    try:
        try:
            if name == "receive_events":  # it can wait for minutes, and what is above it can change
                return call_dispatch(name, arguments, env, ctx)
            with lib.one_look():
                return call_dispatch(name, arguments, env, ctx)
        except (
            sqlite3.Error,
            OSError,
            dispatch.StorageError,
            dispatch.TerminalRefused,
            DiagnosticUnavailable,
        ) as error:
            if name in DIAGNOSTICS and dispatch_enabled(env):
                return diagnostic(name, arguments, env, ctx, error)
            # A handler names a failure that came after its external effect itself; one that reaches this
            # point came before it, where the store already rolled the pending change back.
            if name in STORE_DOWN and dispatch_enabled(env) and isinstance(error, sqlite3.Error):
                raise store_down(name, error) from error
            raise
    except (ToolError, dispatch.StoreError) as error:
        return result(str(error), True)


def stranded_refusal(arguments, env):
    """The refusal for a spawn or resume whose operation left work held on an earlier hc server."""
    left = stranded(env, arguments.get("operation_id"))
    return left[1] if left else None


def handle(name, arguments, env, ctx):
    try:
        return HANDLERS[name](arguments, env, ctx)
    except dispatch.StoreError as error:
        # An old key advises a new one, which held managed work must not be given.
        refusal = str(error) == dispatch.HC_RESTARTED and stranded_refusal(arguments, env)
        if not refusal:
            raise
        raise ToolError(refusal) from error


def call_dispatch(name, arguments, env, ctx):  # noqa: PLR0912, PLR0915
    if not dispatch_enabled(env) and name in ("spawn", "resume", "message", "report"):
        try:
            # Keep authority checks and the complete effect under one nonpersistent
            # exclusion: a concurrent binder must not adopt a launching manual caller.
            with managed_identity.ownership_interlock(env):
                ctx.managed = managed_identity.require_launch(
                    arguments, env, ctx, launches=name != "report"
                )
                require_dispatch(env)
                return HANDLERS[name](arguments, env, ctx)
        except managed_identity.IdentityError as error:
            raise ToolError(str(error)) from error
    if name in ("spawn", "resume"):
        try:
            ctx.managed = managed_identity.require_launch(arguments, env, ctx)
        except managed_identity.IdentityError as error:
            raise ToolError(stranded_refusal(arguments, env) or str(error)) from error
    if not dispatch_enabled(env):
        require_dispatch(env)
        return HANDLERS[name](arguments, env, ctx)
    if name in ("status", "list", "collect") and lib.resolve(env)["runtime"] != "hc":
        return HANDLERS[name](arguments, env, ctx)
    if name == "operation":
        return operation(
            arguments, env, ctx
        )  # before the inbox: a lookup must not acknowledge anything
    info, caller = require_hc(env)
    diagnostic_call = name in DIAGNOSTICS
    # D15: read tools piggyback the inbox only when the call carries a receipt (subagents are denied receipts).
    gated_read = diagnostic_call or (name == "task" and arguments.get("action") == "list")
    if info["role"] not in ("lead", "worker"):
        if diagnostic_call:
            raise DiagnosticUnavailable("hc role lookup failed")
        raise ToolError("cannot establish dispatch caller")
    try:
        scope, generation = dispatch_identity(env, ctx)
    except ToolError as error:
        if diagnostic_call:
            raise DiagnosticUnavailable("caller identity unresolved: %s" % error)
        raise
    ctx.identity = (scope, generation)
    ctx.generation = generation
    ctx.store = dispatch.Store(env)
    raw_name = None
    if info["role"] == "worker" and name == "report":
        raw_name = json.loads(hc(["get", caller, "--json"], env, ctx)).get("name")
    ctx.actor = ctx.store.actor(
        scope,
        caller,
        info.get("parent"),
        generation,
        arguments.get("assignment_id"),
        raw_name,
        defer_pin=gated_read,
    )
    if not ctx.actor["worker_id"]:
        ctx.owned_team = ctx.actor["team_id"]
        serve_lead = ctx.session.get(
            "serve_lead"
        )  # only a server process lives to watch for a Lead
        if serve_lead:
            serve_lead(ctx.owned_team, caller, info["cli"])
    # The host that owns this session decides what it may mutate; the server is the authority.
    try:
        host_policy.authorize(env, host_policy.host_of(env), info["role"], name, arguments, ctx)
    except host_policy.Refused as error:
        raise ToolError(str(error))
    if name in MUTATING:
        refuse_unread(ctx, scope, generation, caller, name)
    ctx.ack = None
    if arguments.get("receipt") is not None:
        ctx.ack = ctx.store.receipt_owner(arguments["receipt"])
        if ctx.ack[:2] != (ctx.actor["team_id"], ctx.actor["recipient"]):
            _, own_team = lead_store(env, ctx)
            if ctx.ack[:2] != (own_team, caller):
                raise ToolError("foreign receipt")
    outcome = handle(name, arguments, env, ctx)
    if name == "receive_events":
        return outcome
    outcome = bounded(outcome)
    payload = outcome.get("structuredContent")
    if payload is None:
        try:
            payload = json.loads(outcome["content"][0]["text"])
        except ValueError:
            payload = outcome["content"][0]["text"]
    if not isinstance(payload, dict):
        payload = {"result": payload}
    if name == "status" and not outcome.get("isError"):
        reported = status_progress(payload, arguments["name"], ctx)
        if reported:
            payload, outcome = reported, result(reported, structured=True)
    if name in ("spawn", "resume", "message") and not outcome.get("isError"):
        pending = lead_unfinished(name, arguments, ctx, scope, generation, caller)
        if pending:
            payload = dict(payload, unfinished=pending, next=WAIT_NUDGE)
            outcome = result(payload, structured=True)
    if gated_read and arguments.get("receipt") is None:
        if ctx.actor.get("pin"):  # session state, not inbox state: first contact still pins
            ctx.store.pin(ctx.actor["pin"])
        return outcome  # no inbox read, ack or receipt row
    # The inbox page budgets against the already-bounded base, then receipt/pin/ack commit together.
    reserve = len(json.dumps(payload, separators=(",", ":")).encode()) + len(',"inbox":')
    try:
        inbox = ctx.store.read(
            ctx.actor["team_id"],
            ctx.actor["recipient"],
            assignment_ids=[],
            inbox=True,
            ack=ctx.ack,
            pin=ctx.actor.get("pin"),
            reserve=reserve,
        )
    except (sqlite3.Error, dispatch.StoreError):
        if name not in STORE_DOWN:
            raise
        # The handler's effect is committed (a report, a task, a message, a started worker): the inbox only
        # piggybacks, and unread messages wait for the next call. An error here would make the caller redo it.
        return outcome
    if inbox["messages"] or inbox["more"]:
        return result(dict(payload, inbox=inbox), structured=True)
    return outcome
