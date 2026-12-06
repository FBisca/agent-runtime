"""The facts a run states about its units: a unit's machine time, and its agents' context.

A fact is a reading, not a recommendation: it names what the run measured and asks the Lead for nothing, so the Lead
decides from its own instructions. Every number here is derived from the run's own record - `state` events for the
gates a unit spent machine time in, `usage` events for the tokens an agent's context holds - so a restarted drive
reads the same numbers, and `wake`'s key keeps each level to one line whatever the round.
"""

from datetime import datetime, timezone

from .. import events, timeutil
from .. import ledger as ledgers
from .records import context_verdict

MACHINE_LEVELS = (30, 45, 60, 90)  # minutes: the first four, then every MACHINE_STEP past the last
MACHINE_STEP = 30
CONTEXT_LEVELS = (50, 75, 100)  # percent of an agent's effective window
# A gate where the unit waits on a person or on a merge: no work runs, so no machine time passes.
WAITING = ("awaiting-merge", "requested", "blocked", "decided")
OPEN = ("COMPLETE", "RELEASED")


def machine_minutes(rows, unit, moment):
    """The minutes the unit spent as machine time, summed over all its attempts.

    Each interval between the unit's `state` events counts when the gate it was left in is one where work runs, and
    so does the open interval to `moment`. A `state` event is the unit's own claim of what it was doing: the first
    one starts its clock, so no attempt is credited with time before the record names it.
    """
    total, gate, since = 0.0, None, None
    for row in rows:
        if row.get("kind") != "state" or row.get("unit") != unit:
            continue
        found = _written_at(row)
        if found is None:
            continue
        if since is not None:
            total += _counted(since, found, gate)
        gate, since = _left_in(row), found
    if since is not None:
        total += _counted(since, moment, gate)
    return total / 60


def _written_at(row):
    """When the row was written, or None for an `at` that does not parse: a hand-edited log states no time."""
    try:
        found = datetime.fromisoformat(str(row.get("at")))
    except (TypeError, ValueError):
        return None
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)


def _left_in(row):
    """The gate a `state` event leaves the unit in: it carries [the gate before, the gate after]."""
    gates = row.get("gate")
    return gates[1] if isinstance(gates, list) and len(gates) == 2 else None


def _counted(start, end, gate):
    """The seconds between two moments that count as machine time: none in a gate where the unit waits."""
    if gate in WAITING or end <= start:
        return 0.0
    return (end - start).total_seconds()


def machine_levels(minutes):
    """The levels a machine time has crossed, lowest first: 30, 45, 60 and 90 minutes at first, then every 30."""
    levels = [level for level in MACHINE_LEVELS if minutes >= level]
    beyond = MACHINE_LEVELS[-1] + MACHINE_STEP
    while minutes >= beyond:
        levels.append(beyond)
        beyond += MACHINE_STEP
    return tuple(levels)


def review_rounds(rows, unit):
    """How many review rounds the unit's work has been through: one `review` event per verdict it was reviewed on."""
    return sum(1 for row in rows if row.get("kind") == "review" and row.get("unit") == unit)


def _agent_names(data, unit):
    """{assignment id: agent name} for the unit's agents: a sample names its assignment, a fact names the agent."""
    return {
        agent["assignment_id"]: name
        for name, agent in (data.get("agents") or {}).items()
        if agent.get("unit") == unit and agent.get("assignment_id")
    }


def agents_context(data, unit):
    """The context a time fact carries: every agent of the unit with the percentage its sample shows, or `unknown`.

    A unit with no readable sample states nothing it did not measure: the line says `unknown` rather than inventing a
    percentage, and a sample the driver does not trust is left out of it.
    """
    usage = data.get("usage") or {}
    shown = []
    for assignment, name in _agent_names(data, unit).items():
        found = _reading(_context_of(usage.get(assignment)))
        if found is not None:
            shown.append("%s %d%%" % (name, _percent(*found)))
    return ", ".join(sorted(shown)) or "unknown"


def time_text(unit, level, minutes, rounds, context):
    """The line a machine-time fact carries: the level crossed, the time run, the review rounds and the agents."""
    return "%s · time %d min · machine %d min · review round %d · context %s" % (
        unit,
        level,
        int(minutes),
        rounds,
        context,
    )


def context_levels(used, window):
    """The levels a context sample has crossed, lowest first."""
    return tuple(level for level in CONTEXT_LEVELS if _percent(used, window) >= level)


def _percent(used, window):
    """The share of the effective window a sample has used, floored: a full window is 100 percent, never past it."""
    return 100 * used // window if window else 100


def _context_of(usage):
    """The context sample a usage record carries: the runtime attaches it as `context`, or as the record itself."""
    if not isinstance(usage, dict):
        return None
    sample = usage.get("context")
    return sample if isinstance(sample, dict) else usage


def _reading(sample):
    """(tokens used, effective window) of a sample the driver trusts, or None.

    A missing, stale or malformed sample states nothing, so no fact is written from it, and the driver asks the same
    question of a sample here that it asks before a swap: `context_verdict` is the one judge of a usable sample.
    """
    if not isinstance(sample, dict) or context_verdict(sample, 0)["status"] == "unknown":
        return None
    return sample["context_tokens"], sample["effective_window"]


def context_text(unit, level, name, used, window):
    """The line a context fact carries: the agent, its unit, the percentage crossed and the tokens it holds."""
    return "%s · context %d%% · %s · %d of %d tokens" % (unit, level, name, used, window)


def compaction_text(unit, name, previous, used):
    """The line a compaction fact carries: from how many tokens to how many."""
    return "%s · compact · %s · %d -> %d tokens" % (unit, name, previous, used)


def context_samples(rows, unit, names):
    """(agent, used, window, previous used, at) for each sample the unit's agents reported, oldest first.

    `names` maps an assignment id to the agent it belongs to, and `previous` is the last usable sample's tokens for
    that same assignment: a sample below it is the agent's compaction. A sample the driver cannot trust is never
    read, so it also never becomes the baseline the next one is compared with.
    """
    previous, found = {}, []
    for row in rows:
        if row.get("kind") != "usage" or row.get("unit") != unit:
            continue
        measured = _reading(_context_of(row.get("usage")))
        if measured is None:
            continue
        assignment = row.get("assignment_id")
        found.append(
            (
                names.get(assignment) or assignment,
                *measured,
                previous.get(assignment),
                row.get("at"),
            )
        )
        previous[assignment] = measured[0]
    return found


def _open_units(data):
    """The units whose newest attempt is still open: a finished unit's facts are its history, not the Lead's news."""
    return sorted(
        {
            (task.get("packet") or {}).get("unit") or task_id
            for task_id, task in (data.get("tasks") or {}).items()
            if task.get("status") not in OPEN
        }
    )


def report_facts(driver, moment=None):
    """State this round's facts, and return how many lines were written.

    Each level is written once, keyed by the unit and the level, so neither a later round nor a restarted drive
    repeats one: what the run has already told the Lead is read from the wake log, not from a process's memory.
    """
    moment = moment or timeutil.now()
    data = ledgers.snapshot(driver.ledger_path) or {}
    units = _open_units(data)
    if not units:  # nothing open to state, and no reason to read the log
        return 0
    rows = events.read(driver.run_dir / "events.jsonl")
    written = 0
    for unit in units:
        written += _time_facts(driver, data, rows, unit, moment)
        written += _context_facts(driver, data, rows, unit)
    return written


def _time_facts(driver, data, rows, unit, moment):
    """One line per level of the unit's machine time that no earlier round reported."""
    minutes = machine_minutes(rows, unit, moment)
    rounds, context = review_rounds(rows, unit), agents_context(data, unit)
    written = 0
    for level in machine_levels(minutes):
        if driver.wake(
            "fact",
            unit,
            time_text(unit, level, minutes, rounds, context),
            key="%s:time:%d" % (unit, level),
        ):
            written += 1
    return written


def _context_facts(driver, data, rows, unit):
    """One line per context level one of the unit's agents crossed, and one per compaction it made.

    The key names the agent as well as the unit: a unit's worker and its reviewer are two agents, and each crossing
    its own window is its own fact, not the other's already stated.
    """
    names = _agent_names(data, unit)
    written = 0
    for name, used, window, previous, at in context_samples(rows, unit, names):
        for level in context_levels(used, window):
            if driver.wake(
                "fact",
                unit,
                context_text(unit, level, name, used, window),
                key="%s:context:%s:%d" % (unit, name, level),
            ):
                written += 1
        if previous is not None and used < previous:
            if driver.wake(
                "fact",
                unit,
                compaction_text(unit, name, previous, used),
                key="%s:compact:%s:%s" % (unit, name, at),
            ):
                written += 1
    return written
