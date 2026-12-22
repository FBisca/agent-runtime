"""Trusted managed-root identity at the runtime dispatch boundary.

Bindings live beside teams so an operator can claim an unused caller atomically.
No task, environment opt-in or model tool can create or replace a binding.
"""

import re
import sqlite3
from contextlib import closing

from . import agent_runtime as runtime
from . import dispatch_store, managed_controls
from .managed_controls import ControlError
from .team_session import hc_server

API_VERSION = 1


class IdentityError(ControlError):
    """Managed ownership cannot be established safely."""


def issue_identity(issue):
    """Canonical repository-qualified identity, not a URL or task-text claim."""
    if (
        not isinstance(issue, dict)
        or set(issue) != {"host", "repository", "number"}
        or not isinstance(issue["host"], str)
        or not re.fullmatch(r"[a-zA-Z0-9]+(?:[.-][a-zA-Z0-9]+)*", issue["host"])
        or not isinstance(issue["repository"], str)
        or not re.fullmatch(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+", issue["repository"])
        or any(part in (".", "..") for part in issue["repository"].split("/"))
        or type(issue["number"]) is not int
        or not 0 < issue["number"] <= 2**63 - 1
    ):
        raise IdentityError(
            "Invalid managed issue; supply canonical host, owner/repository and a positive issue number."
        )
    return dict(
        host=issue["host"].lower(), repository=issue["repository"].lower(), number=issue["number"]
    )


def verify_generation(address, generation):
    """Prove the exact process incarnation belongs to the dedicated terminal."""
    match = re.fullmatch(r"([0-9]+):(.+)", generation) if isinstance(generation, str) else None
    terminal = runtime.terminal_identity(address)
    if (
        not match
        or not terminal
        or terminal.get("address") != address
        or terminal.get("parent") is not None
    ):
        raise IdentityError(
            "Cannot verify a dedicated managed root; use a fresh top-level terminal and its process generation."
        )
    pid = int(match[1])
    exists, stamp = runtime.process_start_stamp(pid)
    if not exists or stamp != match[2]:
        raise IdentityError(
            "Stale managed caller generation; bind a fresh dedicated terminal before starting work."
        )
    seen = set()
    for _ in range(runtime.MAX_ANCESTOR_HOPS):
        if pid <= 1 or pid in seen:
            break
        if pid == terminal["pid"]:
            return
        seen.add(pid)
        entry = runtime.ps_entry(pid)
        if not entry:
            break
        pid = entry[0]
    raise IdentityError(
        "Managed generation does not belong to its terminal; bind a fresh dedicated caller."
    )


def public_scope(row):
    return {
        "version": API_VERSION,
        "issue": {key: row[key] for key in ("host", "repository", "number")},
    }


def bind_root(env, *, scope, address, generation, issue, version=API_VERSION):
    """Bind an unused dedicated caller through the local operator boundary."""
    if type(version) is not int or version != API_VERSION:
        raise IdentityError(
            "Managed identity API is incompatible; upgrade agent-runtime and the dispatcher."
        )
    managed_controls.require_operator()
    issue = issue_identity(issue)
    if (
        not isinstance(scope, str)
        or not scope.strip()
        or not isinstance(address, str)
        or not address.strip()
    ):
        raise IdentityError(
            "Missing managed caller identity; supply the verified server scope and terminal address."
        )
    if scope != hc_server(env):
        raise IdentityError(
            "Managed server scope does not match the runtime; use the dedicated terminal's actual server scope."
        )
    verify_generation(address, generation)
    try:
        store = dispatch_store.Store(env)
        with store.transaction() as db:
            if db.execute(
                "SELECT 1 FROM managed_roots WHERE scope=? AND address=?", (scope, address)
            ).fetchone():
                raise IdentityError(
                    "Managed caller is already bound; never reuse it, bind a fresh dedicated caller."
                )
            if (
                db.execute(
                    "SELECT 1 FROM teams WHERE scope=? AND lead=?", (scope, address)
                ).fetchone()
                or db.execute(
                    "SELECT 1 FROM workers w JOIN teams t ON t.id=w.team WHERE t.scope=? AND w.address=?",
                    (scope, address),
                ).fetchone()
            ):
                raise IdentityError(
                    "Managed terminal is occupied by a manual team; leave it unchanged and bind a fresh dedicated caller."
                )
            db.execute(
                "INSERT INTO managed_roots VALUES (?,?,?,?,?,?)",
                (scope, address, generation, issue["host"], issue["repository"], issue["number"]),
            )
    except (OSError, sqlite3.Error, dispatch_store.StorageError) as error:
        raise IdentityError(
            "Managed binding could not be stored; inspect the private runtime store and use a fresh dedicated caller."
        ) from error
    return {"version": API_VERSION, "issue": issue}


def bindings(env):
    """Read authority without creating, repairing or changing its permissions."""
    path = dispatch_store.store_path(env)
    try:
        if not path.exists() and not path.is_symlink():
            return []
        managed_controls.check_private(path.parent, 0o700)
        managed_controls.check_private(path, 0o600)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='managed_roots'"
            ).fetchone():
                return []
            return [
                dict(row)
                for row in db.execute(
                    "SELECT scope,address,generation,host,repository,number FROM managed_roots"
                )
            ]
    except (OSError, ValueError, sqlite3.Error, ControlError) as error:
        raise IdentityError(
            "Managed authority is unreadable; restore the private runtime store before starting or resuming work."
        ) from error


def lookup(env, scope, address, generation=None):
    """Read the recorded managed scope without issuing a credential or creating state.

    Omitting generation is a status read, never authority to launch. Supplying a
    stale generation is an explicit refusal rather than an unmanaged result.
    """
    row = next(
        (row for row in bindings(env) if row["scope"] == scope and row["address"] == address), None
    )
    if row and generation is not None and row["generation"] != generation:
        raise IdentityError(
            "Stale managed binding; use a fresh dedicated caller, never adopt the previous generation."
        )
    return public_scope(row) if row else None


def require_launch(arguments, env, ctx):
    """Resolve recorded ownership before dispatch mode, registration or any effect.

    A remembered binding is only a fail-closed hint: it never authorizes a start.
    Generation is read afresh, not from task arguments or the manual identity cache.
    """
    rows = bindings(env)
    known = ctx.session.get("managed")
    if not rows:
        if known:
            raise IdentityError(
                "Managed authority is missing; restore its binding before retrying, never fall back to manual work."
            )
        return
    scope = hc_server(env)
    info = runtime.resolve(env)
    caller = runtime.caller_identity(env, info)
    generation = runtime.cli_generation(allow_override=False)
    addresses = {env.get("HC_TERMINAL_ID"), caller.get("terminal")}
    row = next(
        (
            row
            for row in rows
            if (row["scope"] == scope and row["address"] in addresses)
            or row["generation"] == generation
        ),
        None,
    )
    if row is None:
        if known or (
            (caller.get("verified") is not True or caller.get("unread"))
            and any(row["scope"] == scope for row in rows)
        ):
            raise IdentityError(
                "Managed identity cannot be resolved; restore verified caller evidence before retrying."
            )
        return
    ctx.session["managed"] = public_scope(row)
    if (
        caller.get("verified") is not True
        or caller.get("unread")
        or caller.get("terminal") != row["address"]
        or scope != row["scope"]
        or not generation
        or generation != row["generation"]
    ):
        raise IdentityError(
            "Managed caller identity or generation is unverified; restore the dedicated caller's verified ownership before retrying."
        )
    verify_generation(row["address"], generation)
    if arguments.get("kind") == "lead":
        raise IdentityError(
            "Managed sub-lead inheritance is not verified on this host; use read-only preview until the runtime supports verified inherited ownership."
        )
    try:
        control = managed_controls.operator_request("status")
    except ControlError as error:
        raise IdentityError(
            "Managed policy authority is unreadable; restore local operator controls before retrying."
        ) from error
    raise IdentityError(
        "Managed launch denied: %s; live dispatch is unavailable, use read-only preview."
        % control["blocked_reason"]
    )
