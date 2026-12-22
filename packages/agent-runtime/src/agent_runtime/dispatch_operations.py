"""The operation ledger: what an operation_id already started, so a retry replays an assignment instead
of starting a second one.

The keys live in a side table the first keyed call creates, so a store whose lead never uses an
operation_id keeps exactly the tables it had and `user_version` stays 2."""

from typing import Any

from .dispatch_limits import HC_RESTARTED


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

    def admit_managed(self, identity, managed, route, *, continuation=None):
        """Bind the shared-pool reservation to the registered operation before its effect."""
        from . import managed_admission

        with self.transaction() as db:
            keyed = db.execute(
                "SELECT owner,operation_id,fingerprint FROM operations WHERE assignment_id=?",
                (identity["assignment_id"],),
            ).fetchone()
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
                    "SELECT 1 FROM teams t JOIN managed_roots m "
                    "ON (m.scope,m.address,m.generation)=(t.scope,t.lead,t.generation) WHERE t.id=?",
                    (team,),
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
                    "JOIN operations o ON o.assignment_id=a.id JOIN teams t ON t.id=a.team "
                    "JOIN assignment_terminals b ON b.assignment=a.id "
                    "JOIN managed_roots m ON (m.scope,m.address,m.generation)=(t.scope,t.lead,t.generation) "
                    "WHERE w.team=? AND w.name=?",
                    (team, name),
                )
            ]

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
