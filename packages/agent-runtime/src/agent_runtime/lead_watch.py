"""One watcher per Lead an MCP server serves, from the Lead's first runtime call until the server exits.

It keeps the heartbeat the Stop hook reads, and gives an idle Lead one line when events land that no
wait has returned: typed into the terminal of a Claude or Codex Lead, and left on disk for a pi Lead,
whose agent-runtime extension sends it as a custom message. The line is a signal only: how many events,
and the agent and kind of each; `receive_events` returns the events themselves.

Each event is named by one line at most: the store records what a line names before it is sent, so a
restarted or second server of the same Lead leaves it alone. A server killed with its line still on the
way keeps that record: its events are not announced again, and the next `receive_events` returns them.
"""

import fcntl
import os
import sys
import threading
import time
from contextlib import contextmanager

from . import dispatch_store, dispatch_wait
from .hc_boundary import type_wake
from .hc_tools import observer
from .tool_call import Context

INTERVAL = 2.0
NAMED = 5  # headlines a line spells out before it only counts them
TYPED_CLIS = ("claude", "codex")
PI_WAKES = "pi-lead-wakes"  # beside the store, a directory per Lead; the pi extension reads it
IDLE = ("idle", "done")  # hc's words for a program at its prompt
# The headline of a level-triggered state, by what its episode holds before the turn.
STATE_KINDS = {
    "blocked": "blocked",
    "error": "error",
    "exited": "exited",
    "unreported": "unreported",
    "ended": "unreported",
    "not_started": "stalled",
}


def log(message):
    print("agent-runtime: %s" % message, file=sys.stderr, flush=True)


def wake_line(events):
    """The one line for `events`, (agent, kind) pairs."""
    heads = ["%s %s" % event for event in events[:NAMED]]
    if len(events) > NAMED:
        heads.append("+%d more" % (len(events) - NAMED))
    return "agent-runtime: %d event%s: %s; call receive_events" % (
        len(events),
        "" if len(events) == 1 else "s",
        " · ".join(heads),
    )


def post_wake(box, line):
    """Leave `line` in `box` for the pi extension, which takes each `.wake` file once. Every line has
    its own file, renamed into place: none replaces another and none is read half written."""
    box.mkdir(mode=0o700, parents=True, exist_ok=True)
    draft = box / ("%020d-%d" % (time.time_ns(), os.getpid()))
    draft.write_text(line, encoding="utf-8")
    draft.rename(draft.with_suffix(".wake"))


def state_events(batch):
    """{(subject, source, state): (agent, kind)} of the states in a wait's read that no wait has
    returned. A worker's report is not one of them: it is already a message."""
    held = [(a["assignment_id"], a) for a in batch["assignments"]] + [
        (dispatch_store.lead_mark(lead["edge"]), lead) for lead in batch["_leads"]
    ]
    events = {}
    for subject, member in held:
        state = member["_episode"]["runtime"]
        if state and state != member["_marked"].get("runtime"):
            kind = STATE_KINDS[state.partition(":")[0]]
            events[subject, "runtime", state] = (member["name"], kind)
        if member.get("_stalled"):
            since = str(member["_stalled_since"])
            events[subject, "stalled", since] = (member["name"], "stalled")
    return events


class LeadWatch:
    """The watcher of the Lead of `team`, whose terminal is `lead`. `tick` is one look."""

    def __init__(self, env, team, lead, cli):
        self.env, self.team, self.lead = env, team, lead
        self.pi = cli == "pi"
        self.wakes = self.pi or cli in TYPED_CLIS
        self.store = dispatch_store.Store(env)
        self.ctx = Context()  # cancelling it ends the watcher and the hc call in flight
        self.observe = observer(self.store, team, lead, env, self.ctx)
        self.sending = None  # (process, claimed events) of a line hc has not finished typing
        self.thread = None

    def start(self):
        # The first beat is the caller's: the watcher reads as running once the Lead's call returns.
        self.store.beat_watcher(self.team, os.getpid())
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        failure = None
        while not self.ctx.cancelled.wait(INTERVAL):
            try:
                self.tick()
                failure = None
            except Exception as error:  # one failed look must not end the watcher
                if str(error) != failure:
                    failure = str(error)
                    log("lead watch failed, retrying: %s" % failure)

    def stop(self):
        self.ctx.cancel()
        if self.thread:
            self.thread.join(timeout=10)
        if self.sending:
            self.sending[0].kill()  # a finished one ignores it
            self.sending[0].wait()
            self.settle()
        self.store.end_watcher(self.team, os.getpid())

    def tick(self):
        self.store.beat_watcher(self.team, os.getpid())
        if not self.settle() or not self.wakes:
            return
        with self.only_look() as ours:
            # Asked before the events are read: a wait that ends in between has already receipted them.
            if not ours or dispatch_wait.pending(self.store, self.team, self.lead):
                return
            seen = self.look()
            if seen is None:
                return
            status, events = seen
            if status not in IDLE:
                return
            claimed = self.store.claim_wakes(list(events))
            if claimed:
                self.send(wake_line([events[event] for event in claimed]), claimed, status)

    @contextmanager
    def only_look(self):
        """Whether this is the only look at the Lead under way, among every server's. Of two that
        overlap, the one that observed first could read the newer one's state as already left and so
        make it a new event again."""
        with open(self.store.directory / ("watch-%s.lock" % self.team), "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield True

    def send(self, line, claimed, status):
        try:
            if self.pi:  # never typed: the extension in the Lead's session sends it
                post_wake(self.store.directory / PI_WAKES / self.lead, line)
            else:
                self.sending = type_wake(self.lead, line, status, self.env), claimed
        except OSError:
            self.store.release_wakes(claimed)
            raise

    def settle(self):
        """Whether no line is on its way any more. One hc did not type keeps its events held."""
        if self.sending is None:
            return True
        process, claimed = self.sending
        if process.poll() is None:
            return False
        if process.returncode:
            self.store.release_wakes(claimed)  # first: a failed release is retried whole
        _, err = process.communicate()
        if process.returncode:
            log("wake not typed, held for the next idle: %s" % err.strip())
        self.sending = None
        return True

    def look(self):
        """(the Lead terminal's status, {(subject, source, state): (agent, kind)} of every event no
        wait has returned), or None when hc did not answer."""
        members, leads = self.store.watched(self.team)
        if not (members or leads or self.store.undelivered_mail(self.team, self.lead)):
            return None, {}  # nothing to tell, so hc is not asked
        observations = self.observe(members, dispatch_wait.OBSERVE_TIMEOUT)
        if not observations:
            return None
        dispatch_wait.persist_failures(self.store, observations)
        states = {}

        def collect(batch):
            dispatch_wait.reason(batch, observations)
            states.update(state_events(batch))
            return None  # never final: nothing is receipted or marked as returned

        self.store.read(
            self.team,
            self.lead,
            assignment_ids=[member["assignment_id"] for member in members],
            ready=collect,
        )
        events = {}
        for message_id, envelope, worker in self.store.undelivered_mail(self.team, self.lead):
            kind = "exited" if envelope["kind"] == "failed" else envelope["kind"]
            events[message_id, "message", ""] = (worker or envelope.get("from"), kind)
        events.update(states)
        return observations["self", "status"], events


class Watchers:
    """The watchers of one server process, one for each Lead it serves."""

    def __init__(self, env):
        self.env = env
        self.lock = threading.Lock()
        self.watches = {}
        self.closed = False

    def serve(self, team, lead, cli):
        with self.lock:
            if self.closed or team in self.watches:
                return
            try:
                watch = LeadWatch(self.env, team, lead, cli)
                watch.start()
            except Exception as error:  # the Lead's call goes on; its next call tries again
                log("lead watch not started: %s" % error)
                return
            self.watches[team] = watch

    def close(self):
        with self.lock:
            self.closed = True
            watches, self.watches = list(self.watches.values()), {}
        for watch in watches:
            try:
                watch.stop()
            except Exception as error:  # its heartbeat reads as gone with this process anyway
                log("lead watch not ended: %s" % error)
