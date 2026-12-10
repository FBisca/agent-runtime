"""The read path `receive_events` uses: the starting snapshot, the unfinished count it reports and the
team-state digest that decides whether anything changed since the last wait.

The queries are literals, so the reader sees the whole rule; the digest is pure and accepts a
read-only connection without a Store, so the hooks can ask the same question the CLI does."""

import hashlib
import json
import os
import time
from typing import Any

# What `receive_events` watches (D26): the current turn of every active unfinished worker, plus every
# assignment whose result is not acknowledged yet.
SNAPSHOT_SQL = (
    "SELECT a.id AS assignment_id,d.turn,d.mode,w.name,w.address,t.lead FROM assignments a "
    "LEFT JOIN dispatch_turns d ON d.assignment=a.id "
    "JOIN workers w ON w.id=a.worker JOIN teams t ON t.id=a.team "
    "WHERE a.team=? AND (a.current=1 OR EXISTS "
    "(SELECT 1 FROM messages m WHERE m.assignment=a.id AND m.acked=0)) "
    "AND ((w.active=1 AND a.state NOT IN ('complete','failed')) "
    "OR EXISTS (SELECT 1 FROM messages m WHERE m.assignment=a.id AND m.acked=0)) ORDER BY a.rowid"
)


# The liveness rule, written where it runs: the query is a literal, so the reader sees the whole rule.
# A team holds work its lead is still serving when it has an unfinished assignment of an active worker or a
# result that is not acknowledged yet. This is the rule the published lead-conflict requirement states
# ("that team has unfinished assignments"), so a superseded turn of an active worker still keeps the
# terminal. The CLI's own live-lead check reads the snapshot's "all" branch instead, which asks about the
# current turn of every worker: it is looser, so a call it lets through is refused here, with the message
# that names the terminal, the owner and the way out. The two readers answer different questions on
# purpose; the store's answer is the one that decides the terminal, and the CLI's check should read this
# rule (it lives in agent_runtime.py, outside this ticket's paths).
READ_MEMBERS_SQL = (
    "SELECT a.id AS assignment_id,a.worker AS worker_id,CASE WHEN a.state='complete' THEN 'complete' "
    "WHEN a.current=0 OR w.active=0 THEN 'failed' ELSE a.state END AS state,w.name,d.turn,d.mode,w.address,t.lead "
    "FROM assignments a LEFT JOIN dispatch_turns d ON d.assignment=a.id "
    "JOIN workers w ON w.id=a.worker JOIN teams t ON t.id=a.team WHERE a.team=? AND {selection} ORDER BY a.rowid"
)
READ_MESSAGES_SQL = "SELECT body FROM messages WHERE team=? AND recipient=? AND acked=0"
# A progress report is never delivered by a read, so this is where a Lead finds it: the reports of the
# worker's current assignment, oldest first. `status` takes a name or a terminal address, so either finds it.
PROGRESS_SQL = (
    "SELECT m.body FROM messages m JOIN assignments a ON a.id=m.assignment "
    "JOIN workers w ON w.id=a.worker WHERE a.team=? AND ? IN (w.name,w.address) AND a.current=1 "
    "AND json_extract(m.body,'$.kind')='progress' ORDER BY m.seq"
)


def attention_marks(db, assignment):
    """{source: state} a wait has already returned as attention for this assignment."""
    return {
        row[0]: row[1]
        for row in db.execute(
            "SELECT source,state FROM attention_marks WHERE assignment=?", (assignment,)
        )
    }


def mark_attention(db, assignment, marked, current, delivered):
    """Keep the marks of one assignment in step with what a wait's read found.

    `current` maps each source (the worker's report, the observed runtime) to the state it holds, "" for
    none and None when this read could not tell. A state that differs from its mark has left that episode,
    so the mark goes at once; the new state is marked only when the result is delivered. A wake line's
    record of the state it left goes with it, so that state is a new event when it comes back.
    """
    for source, state in current.items():
        if state is None:
            continue
        db.execute(
            "DELETE FROM announced WHERE subject=? AND source=? AND state<>?",
            (assignment, source, state),
        )
        if state == marked.get(source):
            continue
        db.execute(
            "DELETE FROM attention_marks WHERE assignment=? AND source=?", (assignment, source)
        )
        if state and delivered:
            db.execute("INSERT INTO attention_marks VALUES (?,?,?)", (assignment, source, state))


def with_progress(record, reports, budget):
    """`record` with the newest `reports` that keep its compact JSON within `budget` bytes, listed oldest
    first; `progress_omitted` counts the older ones left out."""

    def size(value):
        return len(json.dumps(value, separators=(",", ":")))  # ASCII, so characters are bytes

    used = size(dict(record, progress=[], progress_omitted=len(reports)))
    kept = 0
    for report in reversed(reports):
        used += size(report) + (1 if kept else 0)
        if used > budget:
            break
        kept += 1
    omitted = len(reports) - kept
    record = dict(record, progress=reports[omitted:])
    if omitted:
        record["progress_omitted"] = omitted
    return record


# A watcher beats every few seconds; one silent this long has stopped, whatever its process is doing.
WATCHER_STALE_MS = 30_000

# Every message no read has handed `recipient` yet, oldest first, with the worker whose report it is.
UNDELIVERED_MAIL_SQL = (
    "SELECT m.id,m.body,w.name FROM messages m LEFT JOIN assignments a ON a.id=m.assignment "
    "LEFT JOIN workers w ON w.id=a.worker WHERE m.team=? AND m.recipient=? AND m.acked=0 "
    "AND NOT EXISTS (SELECT 1 FROM receipts r, json_each(r.ids) j WHERE r.team=m.team "
    "AND r.recipient=m.recipient AND j.value=m.id) ORDER BY m.seq"
)
# The sub-Leads a wait of this team observes: the live ones, and those whose exit it has not heard.
WATCHED_LEADS_SQL = (
    "SELECT 1 FROM sub_leads s LEFT JOIN lost_leads l ON l.edge=s.rowid "
    "WHERE s.starter=? AND (s.active=1 OR l.edge IS NOT NULL)"
)


def process_exists(pid):
    try:
        os.kill(pid, 0)  # signal 0 delivers nothing: it only asks whether the process is there
    except OSError:
        return False
    return True


def watcher_running(db, team, now_ms=None):
    """Whether an MCP server is watching for `team`'s Lead: a recent heartbeat of a process that still
    exists, so a killed server reads as gone at once and a hung one when its heartbeat grows stale.

    Reads only, and accepts a read-only connection without a Store; an older store has no watcher."""
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='watchers'"
    ).fetchone():
        return False
    since = (int(time.time() * 1000) if now_ms is None else now_ms) - WATCHER_STALE_MS
    rows = db.execute("SELECT pid FROM watchers WHERE team=? AND beat_ms>?", (team, since))
    return any(process_exists(row[0]) for row in rows.fetchall())


def wait_fingerprint(db, team):
    """Pure team-state digest; accepts a read-only sqlite connection without a Store.

    One SELECT captures assignment states/dispatch turns and the lead inbox's
    message high-water mark in one SQLite snapshot. IDs and current flags include pending
    registrations and assignment replacement; acknowledgements never change it.
    """
    # "Stall reported and unchanged" (see "Stop guard") is part of the digest so a worker's recovery reads as new work;
    # raw progress times and turns stay out, or every turn would flip "seen". Older stores lack stall_progress.
    has_stall = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stall_progress'"
    ).fetchone()
    rows = db.execute(
        "SELECT a.id,a.state,a.current,d.turn,d.mode,"
        "(SELECT MAX(seq) FROM messages WHERE team=?1 "
        "AND recipient=(SELECT lead FROM teams WHERE id=?1)),"
        + (
            "COALESCE(sp.stall_reported_for IS NOT NULL AND sp.stall_reported_for=sp.last_progress_ms,0)"
            if has_stall
            else "0"
        )
        + " FROM teams t LEFT JOIN assignments a ON a.team=t.id "
        "LEFT JOIN dispatch_turns d ON d.assignment=a.id "
        + ("LEFT JOIN stall_progress sp ON sp.assignment=a.id " if has_stall else "")
        + "WHERE t.id=?1 ORDER BY a.id",
        (team,),
    )
    payload = json.dumps([tuple(row) for row in rows], separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def last_wait_state(db, team):
    """Return (reason, attention, stored fingerprint, current fingerprint), or None.

    Both reads share one read transaction, including on mode=ro connections.
    Preserve a caller's existing transaction; never initialize an older store.
    """
    own_transaction = not db.in_transaction
    if own_transaction:
        db.execute("BEGIN")
    try:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='last_wait'"
        ).fetchone():
            return None
        row = db.execute(
            "SELECT reason,attention,fingerprint FROM last_wait WHERE team=?", (team,)
        ).fetchone()
        return (*row, wait_fingerprint(db, team)) if row else None
    finally:
        if own_transaction:
            db.rollback()


class Reads:
    def __getattr__(self, name) -> Any:
        """The store behind this mixin: the schema, the transactions and the other families are the
        Store's own, and only what this module owns lives here."""
        raise AttributeError(name)

    def snapshot(self, team, recipient, receipt=None, ack=None):
        """Acknowledge the previous result and take the membership a wait starts from before listening."""
        with self.transaction() as db:
            self.acknowledge(db, *(ack or (team, recipient, receipt)))
            return [dict(row) for row in db.execute(SNAPSHOT_SQL, (team,))]

    def unfinished_ids(self, team):
        """Unfinished members of the snapshot a wait takes, read without acknowledging anything."""
        with self.transaction() as db:
            return [
                row[0]
                for row in db.execute(
                    "SELECT id FROM assignments WHERE state!='complete' AND id IN "
                    "(SELECT assignment_id FROM (%s)) ORDER BY rowid" % SNAPSHOT_SQL,
                    (team,),
                )
            ]

    def unfinished_count(self, team):
        return len(self.unfinished_ids(team))

    def beat_watcher(self, team, pid):
        with self.transaction() as db:
            db.execute("INSERT OR REPLACE INTO watchers VALUES (?,?,?)", (team, pid, self.now_ms()))

    def end_watcher(self, team, pid):
        with self.transaction() as db:
            db.execute("DELETE FROM watchers WHERE team=? AND pid=?", (team, pid))

    def watched(self, team):
        """(the members a wait of `team` observes, whether it observes any sub-Lead), read without
        acknowledging anything."""
        with self.reading() as db:
            members = [dict(row) for row in db.execute(SNAPSHOT_SQL, (team,))]
            return members, db.execute(WATCHED_LEADS_SQL, (team,)).fetchone() is not None

    def undelivered_mail(self, team, recipient):
        """(message ID, envelope, the reporting worker's name or None) of each undelivered message."""
        with self.reading() as db:
            return [
                (row[0], json.loads(row[1]), row[2])
                for row in db.execute(UNDELIVERED_MAIL_SQL, (team, recipient))
            ]

    def claim_wakes(self, events):
        """Those of `events`, (subject, source, state), that no wake line has named, now recorded as
        named. One transaction, so of two watchers of a Lead only one gets each."""
        with self.transaction() as db:
            return [
                event
                for event in events
                if db.execute("INSERT OR IGNORE INTO announced VALUES (?,?,?)", event).rowcount
            ]

    def release_wakes(self, events):
        """Give back claimed `events` whose line was not typed, for a later look to claim."""
        with self.transaction() as db:
            db.executemany("DELETE FROM announced WHERE subject=? AND source=? AND state=?", events)

    def progress_reports(self, team, name):
        """The progress reports of the current assignment of `team`'s worker `name` (or terminal address), oldest
        first."""
        with self.reading() as db:
            envelopes = [json.loads(row[0]) for row in db.execute(PROGRESS_SQL, (team, name))]
        return [
            {key: envelope[key] for key in ("message_id", "assignment_id", "text")}
            for envelope in envelopes
        ]
