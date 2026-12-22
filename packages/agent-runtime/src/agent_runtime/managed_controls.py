"""Versioned local operator boundary for the shared managed-execution pool.

This store is independent of terminal/team stores: operator intent survives a
checkout or runtime restart. No action in this interface enables live dispatch.
"""

import os
import sqlite3
import stat
import time
from contextlib import closing
from pathlib import Path

API_VERSION = 1
SCHEMA_VERSION = 1
INTENTS = {"pause": "paused", "drain": "draining", "resume": "running"}


class ControlError(Exception):
    """An operator request could not be completed safely."""


def state_path() -> Path:
    """The same local-user pool for every checkout; never relative to a repository."""
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    if not root.is_absolute():
        raise ControlError(
            "XDG_STATE_HOME must be absolute; set it to a private local state directory."
        )
    return root / "agent-runtime" / "managed-controls.sqlite3"


def check_private(path: Path, mode: int) -> None:
    info = path.lstat()
    if (
        stat.S_ISLNK(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != mode
    ):
        raise ControlError(
            "Managed control storage is not private to this user; restore its ownership and "
            "permissions (directory 0700, database 0600) before retrying."
        )


def read_intent(path: Path) -> tuple[str, float | None]:
    if not path.exists():
        return "stopped", None
    check_private(path.parent, 0o700)
    check_private(path, 0o600)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        check_schema(db)
        row = db.execute("SELECT intent, updated_at FROM pool WHERE singleton=1").fetchone()
    if row is None or row[0] not in INTENTS.values():
        raise ControlError("Managed control state is invalid; restore the local control database.")
    return row[0], row[1]


def check_schema(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
        raise ControlError(
            "Managed control schema is incompatible; upgrade agent-runtime and retry."
        )


def write_intent(path: Path, intent: str) -> tuple[str, float]:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    check_private(path.parent, 0o700)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    check_private(path, 0o600)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            db.execute(
                "CREATE TABLE pool (singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
                "intent TEXT NOT NULL CHECK(intent IN ('paused','draining','running')), "
                "updated_at REAL NOT NULL)"
            )
            db.execute("PRAGMA user_version=1")
        else:
            check_schema(db)
        updated_at = time.time()
        db.execute(
            "INSERT INTO pool VALUES (1, ?, ?) ON CONFLICT(singleton) DO UPDATE SET "
            "intent=excluded.intent, updated_at=excluded.updated_at",
            (intent, updated_at),
        )
    return intent, updated_at


def require_operator() -> None:
    """Prove a plain-terminal ancestry, not an inherited environment claim."""
    from . import agent_runtime as runtime

    remedy = "Run operator controls yourself from a plain terminal outside an agent session."
    deadline = time.monotonic() + runtime.CALL_ANCESTRY_BUDGET_SECONDS
    pid, seen = os.getppid(), set()
    for _ in range(runtime.MAX_CALL_ANCESTOR_HOPS):
        if pid <= 1 or pid in seen or time.monotonic() > deadline:
            break
        seen.add(pid)
        entry = (
            runtime.real_ps_entry(pid, runtime.CALL_PS_TIMEOUT_SECONDS)
            if runtime.ps_entry is runtime.real_ps_entry
            else runtime.ps_entry(pid)
        )
        if not entry:
            break
        parent, args = entry
        if runtime.cli_of_args(args):
            raise ControlError("Agent sessions cannot change operator intent. " + remedy)
        if parent == 1:
            return
        pid = parent
    raise ControlError("Cannot verify operator process ancestry. " + remedy)


def operator_request(action: str, *, version: int = API_VERSION) -> dict:
    """Read status or change local operator intent; never start work."""
    if type(version) is not int or version != API_VERSION:
        raise ControlError(
            "Managed control API is incompatible; upgrade agent-runtime and agent-dispatcher."
        )
    if action not in ("status", *INTENTS):
        raise ControlError(
            "Unknown control action; use status, pause, drain or resume in a local terminal."
        )
    if action != "status":
        require_operator()
    try:
        path = state_path()
        intent, updated_at = (
            read_intent(path) if action == "status" else write_intent(path, INTENTS[action])
        )
    except (OSError, sqlite3.Error) as error:
        raise ControlError(
            "Managed control storage is unavailable; check the private local state directory and retry."
        ) from error
    return {
        "version": API_VERSION,
        "mode": "disabled",
        "dispatch_enabled": False,
        "operator_intent": intent,
        "operator_updated_at": updated_at,
        "blocked_reason": "operator-paused" if intent == "paused" else "pool-disabled",
        "remedy": "Live dispatch is unavailable; use agent-dispatcher run-once --dry-run.",
        "active_issue": None,
        "slots_held": 0,
        "unresolved_operations": [],
        "providers": {},
    }
