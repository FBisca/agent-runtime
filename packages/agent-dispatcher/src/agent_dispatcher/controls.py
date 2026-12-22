"""Dispatcher access to the runtime's public, versioned operator boundary."""


class ControlError(Exception):
    """The installed runtime could not service an operator request."""


def request(action: str) -> dict:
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
    try:
        return managed_controls.operator_request(action, version=1)
    except managed_controls.ControlError as error:
        raise ControlError(str(error)) from error


def render_text(status: dict) -> str:
    return "\n".join(
        [
            f"Mode: {status['mode']}",
            f"Operator intent: {status['operator_intent']}",
            f"Blocked reason: {status['blocked_reason']}",
            f"Active issue: {status['active_issue'] or 'none'}",
            f"Worker slots held: {status['slots_held']}",
            f"Unresolved operations: {len(status['unresolved_operations'])}",
            status["remedy"],
        ]
    )
