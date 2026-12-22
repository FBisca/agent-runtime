"""The operation ledger: what an operation_id already started, so a retry replays an assignment instead
of starting a second one.

The keys live in a side table the first keyed call creates, so a store whose lead never uses an
operation_id keeps exactly the tables it had and `user_version` stays 2."""

from typing import Any

from .dispatch_errors import StoreError
from .dispatch_ids import uid
from .dispatch_limits import HC_RESTARTED

# Every keyed assignment beside the terminal recorded for it. `seq` is the order of registration,
# which holds across teams and restarts where an address does not: hc gives it to another terminal.
KEYED_WORK = (
    "WITH work AS (SELECT o.rowid AS seq,o.owner,t.scope,t.lead,w.* FROM ("
    "SELECT a.team,a.id AS assignment_id,a.worker AS worker_id,b.address "
    "FROM assignments a LEFT JOIN assignment_terminals b ON b.assignment=a.id "
    "UNION ALL SELECT team,assignment,worker,address FROM managed_leads) w "
    "JOIN operations o ON o.assignment_id=w.assignment_id JOIN teams t ON t.id=w.team) "
)
# A later worker recorded on the address `p` holds: the address has passed on from `p`.
PASSED_ON = (
    "SELECT 1 FROM work q WHERE q.scope=p.scope AND q.address=p.address "
    "AND q.worker_id<>p.worker_id AND q.seq>p.seq"
)


class Operations:
    def __getattr__(self, name) -> Any:
        """The store behind this mixin: the schema, the transactions and the other families are the
        Store's own, and only what this module owns lives here."""
        raise AttributeError(name)

    # Operation keys live in a side table that the first keyed call creates: a store whose lead never uses an
    # operation_id keeps exactly the tables it had, older servers neither read nor write it, and user_version
    # stays 2. The owner is never NULL, so the primary key really is unique per owner.
    OPERATIONS = (
        "CREATE TABLE IF NOT EXISTS operations (team TEXT NOT NULL, owner TEXT NOT NULL, "
        "operation_id TEXT NOT NULL, fingerprint TEXT NOT NULL, assignment_id TEXT NOT NULL, "
        "PRIMARY KEY(owner,operation_id))"
    )

    @staticmethod
    def previous_operation(db, owner, operation_id):
        """A prior socket's key, including legacy owners whose instance was never recorded.

        Keep the terminal prefix to distinguish lost provenance from an unused key: absent
        would invite a resend. Bound parameters and substr avoid SQL wildcard path matching.
        """
        terminal, marker, _ = owner.rpartition("\nsocket:")
        if not marker:
            return False
        prefix = terminal + "\nsocket:"
        return bool(
            db.execute(
                "SELECT 1 FROM operations WHERE operation_id=? AND owner<>? "
                "AND (owner=? OR substr(owner,1,?)=?) LIMIT 1",
                (operation_id, owner, terminal, len(prefix), prefix),
            ).fetchone()
        )

    def used_operation(self, db, operation):
        """The identity an earlier call with this key registered, or None for an unused key."""
        owner, operation_id, fingerprint = operation
        db.execute(self.OPERATIONS)
        if self.previous_operation(db, owner, operation_id):
            raise StoreError(HC_RESTARTED)
        used = db.execute(
            "SELECT o.team,o.fingerprint,o.assignment_id,COALESCE(a.worker,l.worker) AS worker "
            "FROM operations o LEFT JOIN assignments a ON a.id=o.assignment_id "
            "LEFT JOIN managed_leads l ON l.assignment=o.assignment_id "
            "WHERE o.owner=? AND o.operation_id=?",
            (owner, operation_id),
        ).fetchone()
        if not used:
            return None
        if used["fingerprint"] != fingerprint:
            raise StoreError(
                "operation_id %s conflicts with an earlier call that carried other arguments: "
                "use a new operation_id (or repeat the original call exactly); nothing was started"
                % operation_id
            )
        return {
            "team_id": used["team"],
            "worker_id": used["worker"],
            "assignment_id": used["assignment_id"],
            "_replay": True,
        }

    def register_lead(self, team, name, operation):
        """Give a managed sub-Lead the operation and reservation identity a worker would have."""
        owner, operation_id, fingerprint = operation
        with self.transaction() as db:
            replay = self.used_operation(db, operation)
            if replay:
                return replay
            identity = {"team_id": team, "worker_id": uid(), "assignment_id": uid()}
            db.execute(
                "INSERT INTO operations VALUES (?,?,?,?,?)",
                (team, owner, operation_id, fingerprint, identity["assignment_id"]),
            )
            db.execute(
                "INSERT INTO managed_leads(assignment,worker,team,name) VALUES (?,?,?,?)",
                (identity["assignment_id"], identity["worker_id"], team, name),
            )
        return identity

    def lead_opened(self, assignment, address):
        """The address a stop must confirm gone before this sub-Lead's work is released."""
        with self.transaction() as db:
            db.execute(
                "UPDATE managed_leads SET address=COALESCE(?,address) WHERE assignment=?",
                (address, assignment),
            )

    def lead_failed(self, assignment, *, release_evidence=None):
        with self.transaction() as db:
            db.execute("UPDATE managed_leads SET failed=1 WHERE assignment=?", (assignment,))
            if release_evidence is not None:
                (worker,) = db.execute(
                    "SELECT worker FROM managed_leads WHERE assignment=?", (assignment,)
                ).fetchone()
                self.remember_managed_release(db, assignment, worker, release_evidence)

    def confirm_stopped(self, assignment, worker):
        with self.transaction() as db:
            self.remember_managed_release(db, assignment, worker, "stopped")

    def admit_managed(self, identity, managed, route, *, continuation=None):
        """Bind the shared-pool reservation to the registered operation before its effect."""
        from . import managed_admission

        with self.transaction() as db:
            keyed = db.execute(
                "SELECT team,owner,operation_id,fingerprint FROM operations WHERE assignment_id=?",
                (identity["assignment_id"],),
            ).fetchone()
            if keyed:
                db.execute("INSERT OR IGNORE INTO managed_teams VALUES (?)", (keyed["team"],))
        if not keyed:
            raise managed_admission.AdmissionError(
                "Managed work requires an operation_id; supply stable logical work identity before retrying."
            )
        parts = keyed["operation_id"].split(":")
        if len(parts) != 3 or not all(parts):
            raise managed_admission.AdmissionError(
                "Managed operation_id must be step:logical-assignment:attempt; reuse that identity across owners and teams."
            )
        step, assignment, attempt = parts
        return managed_admission.reserve(
            issue=managed["issue"],
            step=step,
            attempt=assignment + ":" + attempt,
            owner=keyed["owner"],
            route=route,
            fingerprint=keyed["fingerprint"],
            assignment_id=identity["assignment_id"],
            worker_id=identity["worker_id"],
            continuation=continuation,
        )

    @staticmethod
    def remember_managed_release(db, assignment, worker, evidence):
        """Keep the proof in the same transaction that settles local work."""
        if evidence not in ("never-started", "stopped"):
            raise ValueError("managed release requires positive no-effect or stop evidence")
        db.execute(
            "INSERT OR IGNORE INTO managed_releases(assignment,worker,evidence) VALUES (?,?,?)",
            (assignment, worker, evidence),
        )

    def reconcile_managed_release(self, assignment):
        """Retry only durable positive evidence; replay never infers a failed launch."""
        from . import managed_admission

        with self.reading() as db:
            proof = db.execute(
                "SELECT worker,evidence FROM managed_releases WHERE assignment=? AND settled=0",
                (assignment,),
            ).fetchone()
        if proof is None:
            return
        managed_admission.release(
            assignment, proof["worker"], evidence=proof["evidence"], require_authority=True
        )
        with self.transaction() as db:
            db.execute("UPDATE managed_releases SET settled=1 WHERE assignment=?", (assignment,))

    def managed_continuation(self, identity, address):
        """The bound generation at the actual resume target, never all history for a reused name."""
        from .managed_admission import AdmissionError

        with self.transaction() as db:
            row = db.execute(
                "SELECT a.id FROM assignments a JOIN workers w ON w.id=a.worker "
                "JOIN assignment_terminals b ON b.assignment=a.id "
                "WHERE w.id=? AND w.active=1 AND a.current=1 AND a.state NOT IN ('pending','failed') "
                "AND b.address=? ORDER BY a.rowid DESC LIMIT 1",
                (identity["worker_id"], address),
            ).fetchone()
        if not row:
            raise AdmissionError(
                "Managed continuation terminal is unverified; reconcile the original assignment and stop it before a fresh spawn."
            )
        return row[0]

    def managed_team(self, team):
        """Identify trusted managed ownership without opening the independent control pool."""
        with self.transaction() as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM managed_teams WHERE team=? UNION ALL "
                    "SELECT 1 FROM teams t JOIN managed_roots m "
                    "ON (m.scope,m.address,m.generation)=(t.scope,t.lead,t.generation) WHERE t.id=?",
                    (team, team),
                ).fetchone()
            )

    def managed_stop_snapshot(self, team, name):
        """Capture generations before a terminal effect; a later generation is never released by it."""
        with self.transaction() as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='operations'"
            ).fetchone():
                return []
            return [
                dict(row)
                for row in db.execute(
                    "SELECT a.id AS assignment_id,w.id AS worker_id,b.address,o.owner "
                    "FROM workers w JOIN assignments a ON a.worker=w.id "
                    "JOIN operations o ON o.assignment_id=a.id "
                    "JOIN assignment_terminals b ON b.assignment=a.id "
                    "WHERE w.team=? AND w.name=?",
                    (team, name),
                )
            ]

    def managed_assignment(self, assignment):
        """Whether this assignment was admitted through the shared pool, read without opening it."""
        with self.transaction() as db:
            return self.admitted(db, assignment)

    def admitted(self, db, assignment):
        return self.has_operations(db) and bool(
            db.execute(
                "SELECT 1 FROM operations o JOIN managed_teams m ON m.team=o.team "
                "WHERE o.assignment_id=?",
                (assignment,),
            ).fetchone()
        )

    def recorded_address(self, assignment):
        """The terminal a stop can confirm gone for this assignment, or None."""
        with self.transaction() as db:
            row = db.execute(
                "SELECT address FROM assignment_terminals WHERE assignment=? "
                "UNION ALL SELECT address FROM managed_leads WHERE assignment=?",
                (assignment, assignment),
            ).fetchone()
        return row[0] if row else None

    def managed_named(self, team, name):
        """Everything this team started under `name`, with or without a recorded terminal."""
        with self.transaction() as db:
            if not self.has_operations(db):
                return []
            return [
                dict(row)
                for row in db.execute(
                    "SELECT a.id AS assignment_id,b.address,o.owner FROM workers w "
                    "JOIN assignments a ON a.worker=w.id "
                    "LEFT JOIN assignment_terminals b ON b.assignment=a.id "
                    "LEFT JOIN operations o ON o.assignment_id=a.id "
                    "WHERE w.team=? AND w.name=? "
                    "UNION ALL SELECT l.assignment,l.address,o.owner FROM managed_leads l "
                    "LEFT JOIN operations o ON o.assignment_id=l.assignment "
                    "WHERE l.team=? AND l.name=?",
                    (team, name, team, name),
                )
            ]

    def managed_lead_snapshot(self, team, name):
        """The reservations of the sub-Leads this team started under `name`."""
        with self.transaction() as db:
            return (
                [
                    dict(row)
                    for row in db.execute(
                        "SELECT l.assignment AS assignment_id,l.worker AS worker_id,l.address,o.owner "
                        "FROM managed_leads l JOIN operations o ON o.assignment_id=l.assignment "
                        "WHERE l.team=? AND l.name=?",
                        (team, name),
                    )
                ]
                if self.has_operations(db)
                else []
            )

    def managed_children(self, assignment):
        """The reservations of everything the managed teams led at this assignment's terminal started
        while the address was still its own."""
        with self.transaction() as db:
            if not self.has_operations(db):
                return []
            return [
                dict(row)
                for row in db.execute(
                    KEYED_WORK + "SELECT c.assignment_id,c.worker_id,c.address,c.owner FROM work p "
                    "JOIN work c ON c.scope=p.scope AND c.lead=p.address AND c.seq>p.seq "
                    "JOIN managed_teams m ON m.team=c.team "
                    "WHERE p.assignment_id=? AND NOT EXISTS (" + PASSED_ON + " AND q.seq<c.seq)",
                    (assignment,),
                )
            ]

    def address_passed_on(self, assignment):
        """Whether later work was recorded on this assignment's terminal address."""
        with self.transaction() as db:
            return self.has_operations(db) and bool(
                db.execute(
                    KEYED_WORK + "SELECT 1 FROM work p "
                    "WHERE p.assignment_id=? AND EXISTS (" + PASSED_ON + ")",
                    (assignment,),
                ).fetchone()
            )

    def terminal_operations(self, terminal, operation_id):
        """(assignment, owner) of what `terminal` registered as `operation_id`, on any hc socket."""
        prefix = terminal + "\nsocket:"
        with self.transaction() as db:
            if not self.has_operations(db):
                return []
            return [
                tuple(row)
                for row in db.execute(
                    "SELECT assignment_id,owner FROM operations WHERE operation_id=? "
                    "AND (owner=? OR substr(owner,1,?)=?)",
                    (operation_id, terminal, len(prefix), prefix),
                )
            ]

    @staticmethod
    def has_operations(db):
        return bool(
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='operations'"
            ).fetchone()
        )

    def operation(self, owner, operation_id):
        """What this owner's operation_id stands for, read-only: {state, assignment_id, worker_id, name} with state
        absent, pending, bound, working, blocked, decision, complete, failed or unknown (then `reason` says what
        to do). Reads never acknowledge or change anything."""
        with self.transaction() as db:
            used = None
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='operations'"
            ).fetchone():
                used = db.execute(
                    "SELECT assignment_id FROM operations WHERE owner=? AND operation_id=?",
                    (owner, operation_id),
                ).fetchone()
                if not used and self.previous_operation(db, owner, operation_id):
                    return {"state": "unknown", "assignment_id": None, "reason": HC_RESTARTED}
            if not used:
                return {"state": "absent", "assignment_id": None}
            return self.assignment_view(db, used["assignment_id"])
