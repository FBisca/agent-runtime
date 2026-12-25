"""Trusted managed-root identity at the runtime dispatch boundary.

Binding commits update the dispatch namespace and independent ownership authority
atomically, so operational state loss cannot turn a managed caller into a manual
one. No task, environment opt-in or model tool can create or replace a binding.
"""

import os
import re
import sqlite3
from contextlib import closing, contextmanager

from . import agent_runtime as runtime
from . import dispatch_store, managed_controls, managed_exclusion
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


def process_generation(pid):
    """A process incarnation is independent of terminal scope hints."""
    exists, stamp = runtime.process_start_stamp(pid)
    if not exists or not stamp:
        raise IdentityError(
            "Caller process ownership is unreadable; restore process evidence before starting or binding work."
        )
    return "%s:%s" % (pid, stamp)


def verify_generation(address, generation):
    """Prove the exact process incarnation belongs to the dedicated terminal, on the processes of now."""
    with runtime.one_look():
        return _verified_generation(address, generation)


def _verified_generation(address, generation):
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
            return process_generation(pid)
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


def require_unused_terminal(address):
    """Legacy manual workers have live hc ownership but no structured store rows."""
    terminals = runtime.live_terminal_addresses()
    if terminals is None or address not in terminals:
        raise IdentityError(
            "Cannot verify a live managed terminal; restore hc visibility and bind a fresh live caller."
        )
    for child in terminals:
        if child == address:
            continue
        identity = runtime.terminal_identity(child)
        if identity is None:
            raise IdentityError(
                "Cannot verify live child ownership; restore hc visibility before binding a fresh caller."
            )
        if identity.get("parent") == address:
            raise IdentityError(
                "Managed terminal is occupied by a live manual child; leave its team unchanged and bind a fresh terminal."
            )


def authority_path(env):
    """Ownership survives loss or recreation of the operational dispatch database."""
    return dispatch_store.store_path(env).with_name("managed-identity.sqlite3")


def attach_authority(db, path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    managed_controls.check_private(path, 0o600)
    db.execute("ATTACH DATABASE ? AS authority", (str(path),))
    version = db.execute("PRAGMA authority.user_version").fetchone()[0]
    if version not in (0, 1):
        raise IdentityError(
            "Managed identity schema is incompatible; upgrade the runtime before retrying."
        )
    db.execute(
        "CREATE TABLE IF NOT EXISTS authority.managed_roots (scope TEXT, address TEXT, generation TEXT, "
        "host TEXT NOT NULL, repository TEXT NOT NULL, number INTEGER NOT NULL, PRIMARY KEY(scope,address))"
    )
    db.execute("PRAGMA authority.user_version=1")


@contextmanager
def ownership_interlock(env, *, binding=False, owner=None):
    """Exclude only the independently proven terminal process incarnation."""
    if owner is None:
        info = runtime.resolve(env)
        if info["runtime"] != "hc" and not bindings(env):
            yield  # Native worker tools refuse without terminal effects.
            return
        owner = caller_evidence(env, info)["owner"]
        if owner is None:
            raise IdentityError(
                "Managed caller ownership cannot be resolved; restore verified terminal process evidence before starting work."
            )
    try:
        with managed_exclusion.hold(owner, binding=binding):
            yield
    except managed_exclusion.ExclusionError as error:
        raise IdentityError(str(error)) from error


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
    owner = verify_generation(address, generation)
    with ownership_interlock(env, binding=True, owner=owner):
        return bind_unused(env, scope, address, generation, issue, owner=owner)


def bind_unused(env, scope, address, generation, issue, *, owner):
    """Recheck live ownership under exclusion, before the SQLite write lock."""
    if verify_generation(address, generation) != owner:
        raise IdentityError(
            "Managed terminal incarnation changed; retry with a fresh dedicated caller."
        )
    require_unused_terminal(address)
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
                    "SELECT 1 FROM manual_callers WHERE scope=? AND address=?", (scope, address)
                ).fetchone()
                or db.execute(
                    "SELECT 1 FROM manual_processes WHERE generation=?", (owner,)
                ).fetchone()
                or db.execute(
                    "SELECT 1 FROM workers w JOIN teams t ON t.id=w.team WHERE t.scope=? AND w.address=?",
                    (scope, address),
                ).fetchone()
            ):
                raise IdentityError(
                    "Managed terminal is occupied by a manual team; leave it unchanged and bind a fresh dedicated caller."
                )
            attach_authority(db, authority_path(env))
            if db.execute(
                "SELECT 1 FROM authority.managed_roots WHERE scope=? AND address=?",
                (scope, address),
            ).fetchone():
                raise IdentityError(
                    "Managed caller is already bound; restore its dispatch state rather than reusing it."
                )
            values = (
                scope,
                address,
                generation,
                issue["host"],
                issue["repository"],
                issue["number"],
            )
            # DELETE journaling makes the attached databases one atomic binding commit.
            db.execute("INSERT INTO authority.managed_roots VALUES (?,?,?,?,?,?)", values)
            db.execute("INSERT INTO managed_roots VALUES (?,?,?,?,?,?)", values)
    except (OSError, sqlite3.Error, dispatch_store.StorageError) as error:
        raise IdentityError(
            "Managed binding could not be stored; inspect the private runtime store and use a fresh dedicated caller."
        ) from error
    return {"version": API_VERSION, "issue": issue}


def read_bindings(path):
    """Read one independent source without creating or repairing it."""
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


def bindings(env):
    """Either durable source keeps a caller managed after loss of the other."""
    rows = {}
    for path in (dispatch_store.store_path(env), authority_path(env)):
        for row in read_bindings(path):
            key = (row["scope"], row["address"])
            if key in rows and rows[key] != row:
                raise IdentityError(
                    "Managed ownership sources disagree; restore authoritative state before retrying."
                )
            rows[key] = row
    return list(rows.values())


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


def hc_lineage(terminal):
    """The parents hc recorded above this terminal, and whether they reach a top-level one.

    hc records a parent when it opens the terminal, before the child can run, so a
    child inherits from this and never from an environment variable it carries.
    """
    parents = []
    for _ in range(runtime.MAX_ANCESTOR_HOPS):
        if terminal is None:
            break
        parent = terminal["parent"]
        if parent is None:
            return parents, True
        if parent in parents:
            break
        parents.append(parent)
        terminal = runtime.terminal_identity(parent)
    return parents, False


def caller_evidence(env, info=None):
    """Collect process/hc observations before taking any dispatch write lock.

    Snapshot every ancestor incarnation, not just already-bound ones: an operator
    may bind an ancestor while these probes run or before the manual claim commits.
    """
    info = runtime.resolve(env) if info is None else info
    caller = runtime.caller_identity(env, info)
    # The lock's verified caller must also be the parent used by terminal effects.
    if caller.get("verified") is True and caller.get("terminal") != env.get("HC_TERMINAL_ID"):
        raise IdentityError(
            "Caller terminal does not match HC_TERMINAL_ID; managed ownership cannot be verified. Restore the verified terminal's environment before retrying."
        )
    ancestors, whole = runtime.ancestry()
    owner = None
    address = (
        caller.get("terminal") if caller.get("verified") is True else env.get("HC_TERMINAL_ID")
    )
    terminal = runtime.terminal_identity(address) if address else None
    if terminal and terminal.get("address") == address:
        # An unrelated silent terminal does not erase this terminal's process
        # proof. Plain CLI callers can also prove it beyond the discovery walk.
        if terminal["pid"] in ancestors or runtime.call_ancestry_refusal(terminal["pid"]) is None:
            owner = process_generation(terminal["pid"])
    elif caller.get("verified") is True:
        raise IdentityError(
            "Caller terminal ownership is unreadable; restore verified terminal evidence before retrying."
        )
    lineage, traced = hc_lineage(
        terminal if terminal and terminal.get("address") == address else None
    )
    return {
        "lineage": lineage,
        "traced": traced,
        "located": bool(env.get("HC_TERMINAL_SOCKET")),
        "info": info,
        "caller": caller,
        "scope": hc_server(env),
        "addresses": {env.get("HC_TERMINAL_ID"), caller.get("terminal")},
        "generation": runtime.cli_generation(allow_override=False),
        "ancestors": {pid: runtime.process_start_stamp(pid) for pid in ancestors},
        "whole": whole,
        "owner": owner,
    }


def ancestor_bindings(rows, evidence):
    """Compare bindings with captured process incarnations, without probing."""
    found = []
    for row in rows:
        match = re.fullmatch(r"([0-9]+):(.+)", row["generation"])
        if match and int(match[1]) in evidence["ancestors"]:
            exists, stamp = evidence["ancestors"][int(match[1])]
            if stamp is None:
                raise IdentityError(
                    "Managed process ancestry is unreadable; restore process evidence before retrying."
                )
            if exists and stamp == match[2]:
                found.append(row)
    return found


def claim_manual(env, ctx, evidence):
    """Commit prior delegation, not a structured team, against current bindings.

    Only store reads/comparisons and claim writes belong under the lock. Captured
    verified ownership fences a competing bind even if the scope hint was lost.
    """
    if evidence["info"]["runtime"] != "hc" or not env.get("HC_TERMINAL_ID"):
        return
    if not evidence["owner"]:
        raise IdentityError(
            "Caller ownership cannot be resolved; restore verified caller evidence before starting work."
        )
    scope, address = evidence["scope"], env["HC_TERMINAL_ID"]
    try:
        store = dispatch_store.Store(env)
        with store.transaction() as db:
            if managed_caller(bindings(env), evidence, ctx.session.get("managed")) is not None:
                raise IdentityError(
                    "Managed ownership changed during the manual claim; retry identity resolution, never reuse the previous launch decision."
                )
            db.execute("INSERT OR IGNORE INTO manual_processes VALUES (?)", (evidence["owner"],))
            db.execute("INSERT OR IGNORE INTO manual_callers VALUES (?,?)", (scope, address))
    except (OSError, sqlite3.Error, dispatch_store.StorageError) as error:
        raise IdentityError(
            "Cannot establish launch ownership; restore the private runtime store before retrying."
        ) from error


def managed_caller(rows, evidence, known):
    """Purely resolve this caller against current authority and captured evidence."""
    if not rows:
        if known:
            raise IdentityError(
                "Managed authority is missing; restore its binding before retrying, never fall back to manual work."
            )
        return None
    scope, caller = evidence["scope"], evidence["caller"]
    generation, addresses = evidence["generation"], evidence["addresses"]
    inherited = ancestor_bindings(rows, evidence)
    row = next(
        (
            row
            for row in rows
            if (row["scope"] == scope and row["address"] in addresses)
            or row["generation"] == generation
            or row in inherited
        ),
        None,
    )
    # Without the socket the scope is only a hint, so it cannot clear a child of a bound address.
    row = row or next(
        (
            row
            for row in rows
            if row["address"] in evidence["lineage"]
            and (row["scope"] == scope or not evidence["located"])
        ),
        None,
    )
    if row is None:
        if (
            known
            or caller.get("verified") is not True
            or caller.get("unread")
            or not evidence["whole"]
            or not evidence["traced"]
        ):
            raise IdentityError(
                "Managed identity cannot be resolved; restore verified caller evidence before retrying."
            )
        return None
    if generation is None and row in inherited:
        generation = row["generation"]
    return row, caller, generation


def restore_dispatch_binding(env, row):
    """Replicate already verified authority before admitting work that stop must reconcile."""
    keys = ("scope", "address", "generation", "host", "repository", "number")
    values = tuple(row[key] for key in keys)
    store = dispatch_store.Store(env)
    with store.transaction() as db:
        previous = db.execute(
            "SELECT generation,host,repository,number FROM managed_roots WHERE scope=? AND address=?",
            values[:2],
        ).fetchone()
        if previous is not None and tuple(previous) != values[2:]:
            raise IdentityError(
                "Managed ownership sources disagree; restore authoritative state before retrying."
            )
        db.execute("INSERT OR IGNORE INTO managed_roots VALUES (?,?,?,?,?,?)", values)


def require_launch(arguments, env, ctx, *, launches=True):
    """Resolve recorded ownership before dispatch mode, registration or any effect.

    A remembered binding is only a fail-closed hint: it never authorizes a start.
    Generation is read afresh, not from task arguments or the manual identity cache.
    """
    rows = bindings(env)
    info = runtime.resolve(env)
    if not rows and not ctx.session.get("managed") and info["runtime"] != "hc":
        return  # Native worker tools refuse without reaching hc or opening a terminal.
    from .operations import operation_owner, same_operation_owner

    try:
        server_owner = operation_owner(env, "")
    except OSError:
        server_owner = None
    evidence = caller_evidence(env, info)
    identity = managed_caller(rows, evidence, ctx.session.get("managed"))
    if identity is None:
        if env.get("AGENT_RUNTIME_DISPATCH") == "1":
            claim_manual(env, ctx, evidence)
        return
    row, caller, generation = identity
    scope = hc_server(env)
    ctx.session["managed"] = public_scope(row)
    descendant = row["address"] in evidence["lineage"]
    if (
        caller.get("verified") is not True
        or caller.get("unread")
        or scope != row["scope"]
        # A descendant has its own terminal and generation; its authority is the root's.
        or not descendant
        and (caller.get("terminal") != row["address"] or generation != row["generation"])
    ):
        raise IdentityError(
            "Managed caller identity or generation is unverified; restore the dedicated caller's verified ownership before retrying."
        )
    verify_generation(row["address"], row["generation"])
    if descendant and not launches:
        return public_scope(row)
    if arguments.get("kind") == "lead" and server_owner is None:
        raise IdentityError(
            "Managed sub-lead inheritance cannot be verified: the hc server instance is unidentified, so the child could not prove its lineage; restore HC_TERMINAL_SOCKET before retrying."
        )
    try:
        control = managed_controls.operator_request("status")
    except ControlError as error:
        raise IdentityError(
            "Managed policy authority is unreadable; restore local operator controls before retrying."
        ) from error
    if not managed_controls.dispatch_available():
        raise IdentityError(
            "Managed launch denied: %s; live dispatch is unavailable, use read-only preview."
            % control["blocked_reason"]
        )
    if env.get("AGENT_RUNTIME_DISPATCH") != "1":
        raise IdentityError(
            "Managed work requires structured dispatch; restore the verified runtime dispatch boundary."
        )
    if server_owner is None or not same_operation_owner(server_owner, env, ""):
        raise IdentityError(
            "Managed server identity changed or is unverifiable; inspect and reconcile the original operation before using a verified server."
        )
    ctx.managed_server = server_owner
    restore_dispatch_binding(env, row)
    return public_scope(row)
