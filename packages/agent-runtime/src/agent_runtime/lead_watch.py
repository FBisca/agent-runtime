"""One watcher per Lead an MCP server serves, from the Lead's first runtime call until the server exits.

It keeps the heartbeat the Stop hook reads, and types one line into the terminal of an idle Claude or
Codex Lead when events land that no wait has returned. The line is a signal only: how many events, and
the agent and kind of each; `wait` returns the events themselves.
"""

import os
import sys
import threading

from . import dispatch_store, dispatch_wait
from .hc_boundary import type_wake
from .hc_tools import observer
from .tool_call import Context

INTERVAL = 2.0
NAMED = 5  # headlines a line spells out before it only counts them
TYPED_CLIS = ("claude", "codex")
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
    return "agent-runtime: %d event%s: %s; call wait" % (
        len(events),
        "" if len(events) == 1 else "s",
        " · ".join(heads),
    )


def state_events(batch):
    """{key: (agent, kind)} of the states in a wait's read that no wait has returned. A worker's report
    is not one of them: it is already a message."""
    held = [(a["assignment_id"], a) for a in batch["assignments"]] + [
        (("lead", lead["edge"]), lead) for lead in batch["_leads"]
    ]
    events = {}
    for key, member in held:
        state = member["_episode"]["runtime"]
        if state and state != member["_marked"].get("runtime"):
            events[key, state] = (member["name"], STATE_KINDS[state.partition(":")[0]])
        if member.get("_stalled"):
            events[key, "stalled"] = (member["name"], "stalled")
    return events


class LeadWatch:
    """The watcher of the Lead of `team`, whose terminal is `lead`. `tick` is one look."""

    def __init__(self, env, team, lead, cli):
        self.env, self.team, self.lead = env, team, lead
        self.types = cli in TYPED_CLIS
        self.store = dispatch_store.Store(env)
        self.ctx = Context()  # cancelling it ends the watcher and the hc call in flight
        self.observe = observer(self.store, team, lead, env, self.ctx)
        self.announced = set()  # keys of the events a typed line already covered
        self.sending = None  # (process, keys) of a line hc has not finished typing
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
        if self.sending and self.sending[0].poll() is None:
            self.sending[0].kill()
        self.store.end_watcher(self.team, os.getpid())

    def tick(self):
        self.store.beat_watcher(self.team, os.getpid())
        if not self.settle():
            return
        # Asked before the events are read: a wait that ends in between has already receipted them.
        if not self.types or dispatch_wait.pending(self.store, self.team, self.lead):
            return
        seen = self.look()
        if seen is None:
            return
        status, events = seen
        self.announced.intersection_update(events)  # a state that left may come back as a new event
        fresh = [key for key in events if key not in self.announced]
        if fresh and status in IDLE:
            line = wake_line([events[key] for key in fresh])
            self.sending = type_wake(self.lead, line, status, self.env), fresh
            self.announced.update(fresh)

    def settle(self):
        """Whether no line is on its way any more. One hc did not type keeps its events held."""
        if self.sending is None:
            return True
        process, keys = self.sending
        if process.poll() is None:
            return False
        _, err = process.communicate()
        if process.returncode:
            self.announced.difference_update(keys)
            log("wake not typed, held for the next idle: %s" % err.strip())
        self.sending = None
        return True

    def look(self):
        """(the Lead terminal's status, {key: (agent, kind)} of every event no wait has returned), or
        None when hc did not answer."""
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
            events[message_id] = (worker or envelope.get("from"), kind)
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
