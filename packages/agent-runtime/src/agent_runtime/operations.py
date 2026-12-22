"""The operation_id books: the key a caller reuses, the socket owner it is bound to, the fingerprint a
replay has to match, and where a repeated spawn or resume already stands."""

import hashlib
import json
import os
import re
import sqlite3
import stat

from . import dispatch_store as dispatch
from . import managed_admission
from .managed_controls import ControlError
from .team_session import hc_server, require_hc
from .tool_call import ToolError, dispatch_enabled, result


def linked_task(arguments, env):
    task_id = arguments.get("task_id")
    if task_id is not None and (not isinstance(task_id, str) or not task_id.strip()):
        raise ToolError("task_id must be a task ID")
    if task_id is not None and not dispatch_enabled(env):
        raise ToolError("task_id requires AGENT_RUNTIME_DISPATCH=1")
    return task_id


OPERATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


def operation_id(arguments, env, required=False):
    """The caller's idempotency key, or None. It lives in the durable store, so it needs dispatch."""
    key = arguments.get("operation_id")
    if key is None and not required:
        return None
    if not isinstance(key, str) or not OPERATION_ID.fullmatch(key):
        raise ToolError(
            "operation_id must be 1-128 characters of A-Z a-z 0-9 . _ : - starting with a letter or digit"
        )
    if not dispatch_enabled(env):
        raise ToolError("operation_id requires AGENT_RUNTIME_DISPATCH=1")
    return key


def operation_owner(env, caller):
    """The terminal on one bound hc socket, independent of orchestrator generations.

    Path and terminal addresses can both be reused after restart. Device/inode/ctime identify
    the socket incarnation; no session marker or path-only fallback can prove that identity.
    """
    socket = env.get("HC_TERMINAL_SOCKET")
    if not socket:
        raise OSError(
            "cannot identify the hc server instance; restore HC_TERMINAL_SOCKET and retry"
        )
    info = os.stat(socket)
    if not stat.S_ISSOCK(info.st_mode):
        raise OSError("cannot identify the hc server instance; restore its Unix socket and retry")
    return "%s\n%s\nsocket:%s:%s:%s" % (
        hc_server(env),
        caller,
        info.st_dev,
        info.st_ino,
        info.st_ctime_ns,
    )


def same_operation_owner(owner, env, caller):
    """A stop on a recycled socket is not evidence about the original operation."""
    try:
        return owner == operation_owner(env, caller)
    except OSError:
        # Missing incarnation evidence is an unknown outcome, never permission to release.
        return False


def operation_fingerprint(verb, **fields):
    """Every argument that changes what a spawn or resume does, normalized; a replay must match it exactly."""
    body = json.dumps(dict(fields, verb=verb), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def held_guidance(name, address):
    """What to tell a caller about work whose start or stop nothing has confirmed."""
    if address:
        way_out = "run stop name=%s to confirm terminal %s gone, which releases the slot" % (
            name,
            address,
        )
    else:
        way_out = (
            "no terminal address is recorded, so neither stop nor a retry can release it: "
            "check hc ls for %s and report this operation to the operator" % name
        )
    return (
        "%s is not confirmed started or stopped, so its worker slot stays held. "
        "Do not retry or start replacement work; %s." % (name, way_out)
    )


def while_held(store, view):
    """A start or send is never reported settled while its managed slot is held."""
    assignment = view.get("assignment_id")
    if view["state"] not in ("failed", "pending"):
        return view
    # A superseded assignment reads as failed but keeps its working state: it did start.
    if store.assignment_state(assignment) not in (None, "failed", "pending"):
        return view
    if not store.managed_assignment(assignment):
        return view
    if assignment not in managed_admission.held_assignments():
        return view
    return dict(
        view,
        state="unknown" if view["state"] == "failed" else "pending",
        reason=held_guidance(view["name"], store.recorded_address(assignment)),
    )


def replayed(store, identity, name, caller, address=None):
    """The answer to a repeated operation_id: the first call's assignment and where it stands now. Nothing is sent."""
    try:
        store.reconcile_managed_release(identity["assignment_id"])
        view = while_held(store, store.assignment_info(identity["assignment_id"]))
    except ControlError as error:
        raise ToolError(str(error)) from error
    payload: dict = dict(
        identity,
        name=view.get("name") or name,
        # A view that names the address, even as None, is not second-guessed by worker name.
        address=address
        or (
            view["address"]
            if "address" in view
            else store.worker_address(identity["team_id"], view.get("name") or name)
        ),
        parent=caller,
        state=view["state"],
        replayed=True,
    )
    if view["state"] == "failed":
        payload["reason"] = (
            "this operation_id already failed: start the work again with a new operation_id"
        )
    elif view.get("reason"):
        payload["reason"] = view["reason"]
    return result(payload, structured=True)


def operation(arguments, env, ctx):
    """Where a spawn or resume with this operation_id stands, for the lead that made it. Read-only: it never
    acknowledges a report, so it takes no receipt and returns no inbox."""
    key = operation_id(arguments, env, required=True)
    _, caller = require_hc(env)
    try:
        store = getattr(ctx, "store", None) or dispatch.Store(env)
        found = while_held(store, store.operation(operation_owner(env, caller), key))
    except (sqlite3.Error, OSError, ControlError, dispatch.StoreError) as error:
        found = {
            "state": "unknown",
            "assignment_id": None,
            "reason": "the store could not be read (%s); restore access to the store and retry the lookup"
            % error,
        }
    return result(dict(found, operation_id=key), structured=True)
