"""Dispatcher access to the runtime's public, versioned operator boundary."""

from contextlib import suppress


class ControlError(Exception):
    """The installed runtime could not service an operator request."""


def runtime_boundary():
    try:
        from agent_runtime import managed_controls
    except ImportError as error:
        raise ControlError(
            "Managed controls require a compatible runtime; install or upgrade agent-runtime "
            "alongside agent-dispatcher and retry."
        ) from error
    if managed_controls.API_VERSION != 1:
        raise ControlError(
            "Managed control API is incompatible; upgrade agent-runtime and agent-dispatcher."
        )
    if getattr(managed_controls, "ADMISSION_VERSION", None) != 1:
        raise ControlError(
            "The installed runtime lacks compatible managed admission, so it cannot enforce operator "
            "controls; upgrade agent-runtime and agent-dispatcher together and retry."
        )
    return managed_controls


def triage_boundary():
    """The runtime's triage launcher, for a rehearsal or to reconcile an attempt."""
    runtime_boundary()
    remedy = "upgrade agent-runtime and agent-dispatcher together and retry."
    try:
        from agent_runtime import managed_triage
    except ImportError as error:
        raise ControlError("The installed runtime has no managed triage; " + remedy) from error
    if getattr(managed_triage, "WORKER_VERSION", None) != 1:
        raise ControlError(
            "The installed runtime would hand a triage worker this process's environment and "
            "directory; " + remedy
        )
    return managed_triage


def rehearsal_boundary():
    """A triage launcher that keeps an uncontained worker apart from the pilot's authority."""
    runtime = triage_boundary()
    if not hasattr(runtime, "require_rehearsal"):
        raise ControlError(
            "The installed runtime would open the rehearsal with the pilot's authority; upgrade "
            "agent-runtime and agent-dispatcher together and retry."
        )
    return runtime


def pilot_boundary():
    """A triage launcher that binds what it sends, to whom, and allows one private attempt."""
    runtime = triage_boundary()
    needed = ("evidence_digest", "require_route", "require_pilot", "begin_check", "consent")
    if not all(hasattr(runtime, name) for name in needed):
        raise ControlError(
            "The installed runtime would not bind a triage attempt to the bytes it sends and the "
            "organization billed, or hold the private pilot to one attempt on the newest verified "
            "check; upgrade agent-runtime and agent-dispatcher together and retry."
        )
    return runtime


def interactive_boundary():
    """The runtime's one-use approval of an interactive assignment's scope."""
    runtime_boundary()
    try:
        from agent_runtime import interactive_triage
    except ImportError as error:
        raise ControlError(
            "The installed runtime cannot take an interactive approval; upgrade agent-runtime and "
            "agent-dispatcher together and retry."
        ) from error
    return interactive_triage


def stop_job(assignment: str) -> str:
    runtime = runtime_boundary()
    try:
        interactive_boundary().jobs.stop(assignment)
    except runtime.ControlError as error:
        raise ControlError(str(error)) from error
    return "stop requested; waiting for verified shutdown"


def ssh_boundary():
    """The runtime's question that the operator answers from their own foreground terminal."""
    runtime_boundary()
    try:
        from agent_runtime import ssh_approval
    except ImportError as error:
        raise ControlError(
            "The installed runtime cannot take a terminal approval; upgrade agent-runtime and "
            "agent-dispatcher together and retry."
        ) from error
    return ssh_approval


def launcher_boundary():
    """The runtime's interactive launcher, with each route's guest, and the errors it refuses with."""
    runtime = runtime_boundary()
    try:
        from agent_runtime import interactive_launch, triage_containment
    except ImportError as error:
        raise ControlError(
            "The installed runtime has no interactive launcher; upgrade agent-runtime and "
            "agent-dispatcher together and retry."
        ) from error
    refusals = (runtime.ControlError, triage_containment.ContainmentError)
    return interactive_launch, refusals


def newest_clients() -> dict[str, str]:
    """The newest version each guest's client has at its publisher; a route not read is left out."""
    runtime = runtime_boundary()
    from agent_runtime import guest_releases

    found = {}
    for route in guest_releases.CLIENTS:
        with suppress(runtime.ControlError):
            found[route] = guest_releases.latest(route)
    return found


def agents() -> dict[str, str | None]:
    """Why each agent's guest cannot start a conversation now, or None where it can."""
    launcher, _ = launcher_boundary()
    return {route: launcher.unavailable(route) for route in launcher.CLIENTS}


def newer(version: str, than: str) -> bool:
    from agent_runtime import guest_releases

    return guest_releases.newer(version, than)


def child_boundary():
    """The runtime's calls into hc for an interactive assignment's child, and their call types."""
    runtime_boundary()
    try:
        from agent_runtime import hc_boundary, tool_call
    except ImportError:
        hc_boundary = tool_call = None
    if not hasattr(hc_boundary, "open_child"):
        raise ControlError(
            "The installed runtime cannot open a verified child terminal; upgrade agent-runtime "
            "and agent-dispatcher together and retry."
        )
    return hc_boundary, tool_call


def request(action: str) -> dict:
    runtime = runtime_boundary()
    try:
        return runtime.operator_request(action, version=1)
    except runtime.ControlError as error:
        raise ControlError(str(error)) from error


def reconcile(reservation: str) -> dict:
    runtime = runtime_boundary()
    release = getattr(triage_boundary(), "reconcile", None)
    if release is None:
        raise ControlError(
            "The installed runtime cannot reconcile a triage attempt; upgrade agent-runtime and "
            "agent-dispatcher together and retry."
        )
    try:
        return release(reservation)
    except runtime.ControlError as error:
        raise ControlError(str(error)) from error


SAMPLING_ACTIONS = (
    "configure_sampling",
    "sampling_routes",
    "publish_observation",
    "billed_organization",
    "organization_evidence",
)


def sampling_request(action: str, *args, **kwargs):
    runtime = runtime_boundary()
    method = getattr(runtime, action, None) if action in SAMPLING_ACTIONS else None
    if not callable(method):
        raise ControlError(
            "Managed sampling requires a newer runtime; upgrade agent-runtime and retry."
        )
    try:
        return method(*args, **kwargs, version=1)
    except runtime.ControlError as error:
        raise ControlError(str(error)) from error


def observation_text(provider: dict) -> str:
    age = provider["age_seconds"]
    age_text = "unknown" if age is None else f"{age:.0f}s"
    text = f"observation age: {age_text}; last read: {provider['last_read_reason'] or 'none'}"
    if provider.get("available"):
        sample = provider["observation"]
        for window in ("short", "weekly"):
            if window in sample:
                text += f"; {window}: {100 - sample[window]['used_percent']:g}% remaining"
    return text


def render_text(status: dict) -> str:
    return "\n".join(
        [
            f"Mode: {status['mode']}",
            f"Operator intent: {status['operator_intent']}",
            f"Blocked reason: {status['blocked_reason']}",
            f"Active issue: {status['active_issue'] or 'none'}",
            f"Worker slots held: {status['slots_held']}",
            f"Unresolved operations: {len(status['unresolved_operations'])}",
            *[
                f"Hold: {hold['reservation_id']} {hold['assignment_id']} {hold['route']}"
                for hold in status["unresolved_operations"]
            ],
            *[
                f"Past a limit: {job['assignment_id']} {job['repository']}#{job['number']} ran past "
                f"{job['passed_limits']}, which the operator set aside for that run"
                for job in status.get("interactive_jobs", ())
                if job.get("passed_limits")
            ],
            status["remedy"],
            *[
                f"{route}: {provider['reason']} ({observation_text(provider)})"
                + (
                    f"; quota: {provider['quota']['state']} ({provider['quota']['reason']}); "
                    f"daily use: {provider['quota']['daily_used_percent']}; "
                    f"{provider['quota']['remedy']}"
                    if "quota" in provider
                    else ""
                )
                for route, provider in status["providers"].items()
            ],
            *[
                f"Guest client: {route} {version or 'unknown; prepare its guest again to see why'}"
                for route, version in status.get("guest_clients", {}).items()
            ],
        ]
    )
