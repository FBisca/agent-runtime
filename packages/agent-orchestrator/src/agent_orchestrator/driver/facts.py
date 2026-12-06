"""The facts a run states about its units: a unit's machine time, its agents' context and its iteration.

A fact is a reading, not a recommendation: it names what the run measured and asks the Lead for nothing, so the Lead
decides from its own instructions. Every number here is derived from the run's own record - `state` events for the
gates a unit spent machine time in and the review rounds it started, `usage` events for the tokens an agent's context
holds, `review` events for the findings a verdict raised and `escalation` events for the requests it opened - so a
restarted drive reads the same numbers, and `wake`'s key keeps each level to one line whatever the round.
"""

from datetime import datetime, timezone

from .. import events, timeutil
from .. import ledger as ledgers
from .records import context_verdict

MACHINE_LEVELS = (30, 45, 60, 90)  # minutes: the first four, then every MACHINE_STEP past the last
MACHINE_STEP = 30
CONTEXT_LEVELS = (50, 75, 100)  # percent of an agent's effective window
REVIEW_FACTS_FROM = 3  # the review round a unit's rounds are stated from, and every round after it
REQUEST_FACTS_FROM = 3  # the Lead request a unit's count is stated from, and every one after it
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


def _entered(row, gate):
    """Whether a `state` event entered `gate`: it carries [the gate before, the gate after]."""
    gates = row.get("gate")
    return isinstance(gates, list) and len(gates) == 2 and gates[1] == gate and gates[0] != gate


def review_starts(rows, unit):
    """(round, the findings the last verdict raised) for each review the unit started, oldest first.

    A review round is one review of the unit's change, so the round a review starts is the verdicts accepted before
    it plus one: a hand-in the driver refused ends no round, and the fix round that comes back for another review
    starts the next one.
    """
    starts, raised = [], []
    for row in rows:
        if row.get("unit") != unit:
            continue
        if row.get("kind") == "review":
            raised.append(row.get("findings") or [])
        elif row.get("kind") == "state" and _entered(row, "reviewing"):
            starts.append((len(raised) + 1, raised[-1] if raised else []))
    return starts


def findings_text(findings):
    """The findings a verdict raised on one line, each as where it is and what breaks there, or `none`."""
    lines = [
        "%s:%s %s" % (found.get("file"), found.get("line"), found.get("claim"))
        for found in findings or []
        if isinstance(found, dict)
    ]
    return "; ".join(lines) or "none"


def round_text(unit, number, minutes, findings):
    """The line a review-round fact carries: which round, the machine time behind it and what the last verdict raised."""
    return "%s · review round %d · machine %d min · last verdict: %s" % (
        unit,
        number,
        int(minutes),
        findings_text(findings),
    )


def request_kinds(rows, unit):
    """The kinds of the Lead requests the unit opened, in the order they opened, over all its attempts."""
    return tuple(
        row.get("cause") or "unknown"
        for row in rows
        if row.get("kind") == "escalation" and row.get("unit") == unit
    )


def requests_text(unit, count, kinds, minutes):
    """The line a request-count fact carries: how many the unit opened, of what, and the machine time behind them."""
    return "%s · requests %d · machine %d min · %s" % (
        unit,
        count,
        int(minutes),
        ", ".join(kinds),
    )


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
    repeats one: what the run has already told the Lead is read from the wake log, not from a process's memory. A
    unit's machine time is read once for the facts that carry it, so one round states one moment's figures.
    """
    moment = moment or timeutil.now()
    data = ledgers.snapshot(driver.ledger_path) or {}
    units = _open_units(data)
    if not units:  # nothing open to state, and no reason to read the log
        return 0
    rows = events.read(driver.run_dir / "events.jsonl")
    written = 0
    for unit in units:
        minutes = machine_minutes(rows, unit, moment)
        written += _time_facts(driver, data, rows, unit, minutes)
        written += _round_facts(driver, rows, unit, minutes)
        written += _request_facts(driver, rows, unit, minutes)
        written += _context_facts(driver, data, rows, unit)
    return written


def _time_facts(driver, data, rows, unit, minutes):
    """One line per level of the unit's machine time that no earlier round reported."""
    rounds, context = review_rounds(rows, unit), agents_context(data, unit)
    written = 0
    for level in machine_levels(minutes):
        if driver.wake(
            "fact",
            unit,
            time_text(unit, level, minutes, rounds, context),
            key="%s:time:%d" % (unit, level),
            measure="time",
            level=level,
        ):
            written += 1
    return written


def _round_facts(driver, rows, unit, minutes):
    """One line per review round the unit started from its third on: each round is its own fact, with no cap."""
    written = 0
    for number, findings in review_starts(rows, unit):
        if number < REVIEW_FACTS_FROM:
            continue
        if driver.wake(
            "fact",
            unit,
            round_text(unit, number, minutes, findings),
            key="%s:review_round:%d" % (unit, number),
            measure="review_round",
            level=number,
        ):
            written += 1
    return written


def _request_facts(driver, rows, unit, minutes):
    """One line per Lead request the unit opened from its third on: the count, then the kinds that made it."""
    kinds = request_kinds(rows, unit)
    written = 0
    for count in range(REQUEST_FACTS_FROM, len(kinds) + 1):
        if driver.wake(
            "fact",
            unit,
            requests_text(unit, count, kinds[:count], minutes),
            key="%s:requests:%d" % (unit, count),
            measure="requests",
            level=count,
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
                measure="context",
                level=level,
            ):
                written += 1
        if previous is not None and used < previous:
            # A compaction has no level: the sample fell, so it happened once at that moment.
            if driver.wake(
                "fact",
                unit,
                compaction_text(unit, name, previous, used),
                key="%s:compact:%s:%s" % (unit, name, at),
                measure="compact",
                level=1,
            ):
                written += 1
    return written
