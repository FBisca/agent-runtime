"""Versioned local operator boundary for the shared managed-execution pool.

This store is independent of terminal/team stores: operator intent survives a
checkout or runtime restart. No action in this interface enables live dispatch.
"""

import os
import sqlite3
import stat
import time
from collections.abc import Generator
from contextlib import AbstractContextManager, closing, contextmanager
from pathlib import Path
from typing import Literal, overload

from .managed_quota import configure_quota as configure_quota
from .managed_samples import billed_organization as billed_organization
from .managed_samples import configure_sampling as configure_sampling
from .managed_samples import organization_evidence as organization_evidence
from .managed_samples import publish_observation as publish_observation
from .managed_samples import sampling_routes as sampling_routes

API_VERSION = 1
# Declares that every managed launch passes admission here; an installed caller refuses a runtime without it.
ADMISSION_VERSION = 1
SCHEMA_VERSION = 6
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
        version = db.execute("PRAGMA user_version").fetchone()[0]
        row = db.execute("SELECT intent, updated_at FROM pool WHERE singleton=1").fetchone()
    if row is None and version >= 2:
        return "stopped", None
    if row is None or row[0] not in INTENTS.values():
        raise ControlError("Managed control state is invalid; restore the local control database.")
    return row[0], row[1]


def check_schema(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA user_version").fetchone()[0] not in (1, 2, 3, 4, 5, SCHEMA_VERSION):
        raise ControlError(
            "Managed control schema is incompatible; upgrade agent-runtime and retry."
        )


def migrate(db: sqlite3.Connection) -> None:
    """Only a writer upgrades existing local state, inside its transaction."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        db.execute(
            "CREATE TABLE pool (singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
            "intent TEXT NOT NULL CHECK(intent IN ('paused','draining','running')), "
            "updated_at REAL NOT NULL)"
        )
    else:
        check_schema(db)
    if version < 2:
        db.execute(
            "CREATE TABLE sampling (route TEXT PRIMARY KEY, config TEXT NOT NULL, "
            "sample TEXT, last_started_at REAL, last_read_reason TEXT)"
        )
    if version < 3:
        db.execute(
            "CREATE TABLE quota (route TEXT PRIMARY KEY, config TEXT NOT NULL, history TEXT)"
        )
    if version < 4:
        db.execute("ALTER TABLE sampling ADD COLUMN conflict_at REAL")
    if version < 5:
        db.execute(
            "CREATE TABLE reservations (id TEXT PRIMARY KEY, host TEXT NOT NULL, "
            "repository TEXT NOT NULL, number INTEGER NOT NULL, step TEXT NOT NULL, "
            "attempt TEXT NOT NULL, owner TEXT NOT NULL, route TEXT NOT NULL, "
            "fingerprint TEXT NOT NULL, assignment_id TEXT NOT NULL, worker_id TEXT NOT NULL, "
            "state TEXT NOT NULL, created_at REAL NOT NULL, "
            "UNIQUE(host,repository,number,step,attempt))"
        )
    if version < 6:
        # Historical launches have no proven account identity. NULL deliberately
        # prevents their resume from inheriting today's subscription mapping.
        db.execute("ALTER TABLE reservations ADD COLUMN subscription TEXT")
    # How far a contained attempt got. Additive, so user_version stays and older builds still read
    # the pool.
    db.execute(
        "CREATE TABLE IF NOT EXISTS containment (reservation_id TEXT PRIMARY KEY, "
        "state TEXT NOT NULL CHECK(state IN ('unstarted','started','empty')), boot TEXT, "
        "container TEXT)"
    )
    # Which organization a route's readings have named, and since when. Additive for the same
    # reason, and apart from the sample so that no status prints the name.
    db.execute(
        "CREATE TABLE IF NOT EXISTS billing (route TEXT PRIMARY KEY, organization TEXT, "
        "since REAL NOT NULL, latest REAL NOT NULL)"
    )
    # Only the time of a discarded sample survives removal of both mapping and policy.
    db.execute(
        "CREATE TABLE IF NOT EXISTS sampling_reset (route TEXT PRIMARY KEY, observed_at REAL NOT NULL)"
    )
    # Every name and id a route's readings gave, and when last. Additive, like billing.
    db.execute(
        "CREATE TABLE IF NOT EXISTS organization_seen (route TEXT NOT NULL, field TEXT NOT NULL, "
        "value TEXT NOT NULL, latest REAL NOT NULL, PRIMARY KEY (route, field, value))"
    )
    # Each contained attempt's claim: what it ran, for whom, and how far a readiness check got.
    # `seq` ranks the checks by when each began, and the index is what allows one private pilot for
    # good. Additive, like the tables above.
    db.execute(
        "CREATE TABLE IF NOT EXISTS pilot (seq INTEGER PRIMARY KEY, "
        "reservation_id TEXT NOT NULL UNIQUE, "
        "private INTEGER NOT NULL, binding TEXT NOT NULL, "
        "state TEXT NOT NULL CHECK(state IN ('claimed','succeeded','verified')))"
    )
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS one_private_pilot ON pilot(private) WHERE private"
    )
    # A digest of the login each readiness check's guest reported, which the private pilot's guest
    # has to report too. Additive, like the tables above.
    db.execute(
        "CREATE TABLE IF NOT EXISTS attested (reservation_id TEXT PRIMARY KEY, login TEXT NOT NULL)"
    )
    # The one claim of the attended exception, kept for good. Additive, like the tables above.
    db.execute(
        "CREATE TABLE IF NOT EXISTS attended_exception "
        "(day TEXT PRIMARY KEY, reservation_id TEXT NOT NULL)"
    )
    # The interactive routes' own proof and claim, apart from the pilot's so that neither borrows
    # or spends the other's. `seq` ranks each route's readiness checks; the one row of
    # interactive_trial is the private trial, spent for good. Additive, like the tables above.
    db.execute(
        "CREATE TABLE IF NOT EXISTS interactive_check (seq INTEGER PRIMARY KEY, "
        "reservation_id TEXT NOT NULL UNIQUE, route TEXT NOT NULL, binding TEXT NOT NULL, "
        "state TEXT NOT NULL CHECK(state IN ('claimed','succeeded','verified')))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS interactive_trial "
        "(singleton INTEGER PRIMARY KEY CHECK(singleton=1), reservation_id TEXT NOT NULL)"
    )
    # Each session of the interactive Pi check's test budget, kept for good. Additive, like the
    # tables above. A pool can also hold interactive_exception, the row of the dated exception this
    # replaced: it stays as it is and nothing reads it.
    db.execute(
        "CREATE TABLE IF NOT EXISTS interactive_budget "
        "(session INTEGER PRIMARY KEY CHECK(session IN (1,2)), reservation_id TEXT NOT NULL UNIQUE)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS interactive_jobs (assignment_id TEXT PRIMARY KEY, "
        "repository TEXT NOT NULL, number INTEGER NOT NULL, route TEXT NOT NULL, "
        "child TEXT NOT NULL, address TEXT, phase TEXT NOT NULL, request TEXT, "
        "result INTEGER DEFAULT 0, cancelled INTEGER DEFAULT 0)"
    )
    db.execute("PRAGMA user_version=6")


@overload
def control_database(
    path: Path | None = None, *, write: Literal[True]
) -> AbstractContextManager[sqlite3.Connection]: ...


@overload
def control_database(
    path: Path | None = None, *, write: Literal[False] = False
) -> AbstractContextManager[sqlite3.Connection | None]: ...


def control_database(
    path: Path | None = None, *, write: bool = False
) -> AbstractContextManager[sqlite3.Connection | None]:
    """Short local transactions only: provider I/O must happen outside this context."""
    return _control_database(path, write=write)


@contextmanager
def _control_database(
    path: Path | None = None, *, write: bool = False
) -> Generator[sqlite3.Connection | None, None, None]:
    try:
        path = path or state_path()
        if not write and not path.exists():
            yield None
            return
        if write:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            check_private(path.parent, 0o700)
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            os.close(fd)
        check_private(path.parent, 0o700)
        check_private(path, 0o600)
        uri = path.as_uri() + ("?mode=rw" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True)) as db, db:
            if write:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("PRAGMA user_version").fetchone()[0]:
                    # A new pool keeps its schema even when its first request is refused: rolled
                    # back to an empty file, it would read as incompatible from then on.
                    migrate(db)
                    db.commit()
                    db.execute("BEGIN IMMEDIATE")
                migrate(db)
            else:
                db.execute("BEGIN")
                check_schema(db)
            yield db
    except (OSError, sqlite3.Error) as error:
        raise ControlError(
            "Managed control storage is unavailable; check the private local state directory and retry."
        ) from error


def dispatch_available() -> bool:
    """Installed live execution is unavailable; operator intent never enables it."""
    return False


def triage_available() -> bool:
    """A live triage route exists only where the operator prepared its guest on an approved Mac.

    Every attempt is still the operator's own and passes each check of managed_triage; the general
    switch never grants one.
    """
    from . import pilot_guest

    return pilot_guest.ready()


def rehearsal_available() -> bool:
    """No installed build runs an uncontained rehearsal, whatever else it may open."""
    return False


def write_intent(path: Path, intent: str) -> tuple[str, float]:
    with control_database(path, write=True) as db:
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
    from . import interactive_jobs
    from .managed_admission import status as admission_status
    from .managed_samples import provider_status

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
        **admission_status(),
        **interactive_jobs.status(),
        "providers": provider_status(),
    }
