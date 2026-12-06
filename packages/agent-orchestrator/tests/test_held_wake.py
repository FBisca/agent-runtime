"""A worker message held behind an open request reaches the Lead before the decision.

A blocked or decision message that arrives while its unit waits for the Lead used to sit on the task until
the next decision, so the Lead answered the request blind. The hold now wakes the Lead with the message and
lists it in the open request; the task keeps it, so the replay after the decision still acts on it.
"""

import fcntl
import json
import os
import threading
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace

import pytest
from agent_orchestrator import contracts, events
from fixtures import load_script

pytestmark = [
    pytest.mark.integration,
    pytest.mark.spec("A message held behind an open request reaches the Lead"),
]

UNIT = TASK = "t4"
ASSIGNMENT = "a-t4-2"
WORKER = "demo-t4"
MESSAGE = "the checkout has no push credentials"
REASON = "the unit showed nothing new"


def request_at(unit_dir, number, status="open", decision=None):
    """One request the driver wrote, as the file on disk: `request.json` is #1, `request.2.json` is #2."""
    document = contracts.make_request(UNIT, TASK, "idle", REASON, [])
    path = unit_dir / ("request.json" if number == 1 else "request.%d.json" % number)
    path.parent.mkdir(parents=True, exist_ok=True)
    document.update(status=status, decision=decision)
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return path


def held_driver(root):
    """A driver whose unit waits on the Lead's answer to its second request: the first one was decided."""
    plan = root / "plan.yaml"
    plan.write_text("schema: plan/2\n", encoding="utf-8")
    run = root / "run"
    run.mkdir()
    driver = load_script().Driver(SimpleNamespace(plan=str(plan), repo=str(root)))
    driver.slug, driver.run_dir, driver.ledger_path = "demo", run, root / "demo.json"
    unit_dir = run / UNIT
    request_at(unit_dir, 1, "resolved", str(unit_dir / "decision.json"))
    open_request = request_at(unit_dir, 2)
    with driver.book() as data:
        data["tasks"][TASK] = {
            "packet": {"task_id": TASK, "worker": WORKER, "unit": UNIT, "backend": "claude"},
            "status": "ACTIVE",
            "assignment_id": ASSIGNMENT,
            "gate": "requested",
            "event": {"at": "2026-12-06T09:00:00+00:00", "kind": "idle", "reason": REASON},
            "request": {"path": str(open_request), "kind": "idle", "from_gate": "reported"},
        }
    return driver, open_request


def held_wakes(driver):
    return [row for row in events.read(driver.run_dir / "wakes.jsonl") if row["kind"] == "held"]


def test_a_blocked_message_behind_an_open_request_wakes_the_lead(tmp_path):
    driver, _ = held_driver(tmp_path)

    driver.on_agent_attention(ASSIGNMENT, "blocked", MESSAGE)

    wakes = held_wakes(driver)
    assert len(wakes) == 1, wakes
    wake = wakes[0]
    assert wake["unit"] == UNIT
    assert "t4 sent blocked while request #2 is open" in wake["text"]
    assert MESSAGE in wake["text"]
    # Beside the wake, the message stays where the replay after the decision reads it.
    assert [(h["kind"], h["assignment_id"]) for h in driver.task(TASK)["held"]] == [
        ("blocked", ASSIGNMENT)
    ]


def test_the_open_request_lists_the_message_it_held(tmp_path):
    driver, open_request = held_driver(tmp_path)

    driver.on_agent_attention(ASSIGNMENT, "decision", MESSAGE)

    document = contracts.load(open_request, contracts.validate_request)
    held = document.get("held") or []
    assert [h["kind"] for h in held] == ["decision"]
    assert MESSAGE in held[0]["text"]
    assert datetime.fromisoformat(held[0]["at"]), "the held message names when it arrived"


WRITERS = {
    "held": lambda driver, request: driver.on_agent_attention(ASSIGNMENT, "decision", MESSAGE),
    "closed": lambda driver, request: driver.close_request(
        TASK, "the pull request was merged before the unit finished"
    ),
    "repaired": lambda driver, request: driver.write_request(TASK),
}


@contextmanager
def decide_lock(request):
    """The unit's decision lock, as `decide` holds it while it answers the request."""
    fd = os.open(request.parent / ".decide.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield lock


def answer_the_request(request, decision, driver):
    """What `decide` writes inside its lock: the decision, and the request it answers marked resolved."""
    decision.write_text(
        json.dumps({"contract": 3, "action": "retry", "reason": "because"}), encoding="utf-8"
    )
    document = contracts.make_request(UNIT, TASK, "idle", REASON, [])
    document.update(status="resolved", decision=str(decision))
    request.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize("writer", list(WRITERS), ids=list(WRITERS))
def test_no_driver_write_puts_an_answered_request_back_to_open(tmp_path, writer):
    """Every write the driver makes to a request file - the hold's listing, a close, a repair after a crash - waits
    for the unit's decision lock, so a request the Lead has just answered stays answered."""
    driver, open_request = held_driver(tmp_path)
    if writer == "repaired":
        open_request.write_text(
            "", encoding="utf-8"
        )  # a crash left the request empty: the repair path
    decision = open_request.with_name("lead-decision.json")

    with decide_lock(open_request):
        holder = threading.Thread(target=WRITERS[writer], args=(driver, open_request))
        holder.start()
        holder.join(0.5)
        assert holder.is_alive(), (
            "the write waited for decide() instead of rewriting the request under it"
        )
        answer_the_request(open_request, decision, driver)

    holder.join(10)
    assert not holder.is_alive(), "the write finished once the decision was on disk"
    after = contracts.load(open_request, contracts.validate_request)
    assert after["status"] == "resolved", "the write keeps the decision that landed beside it"
    assert after["decision"] == str(decision)


@pytest.mark.parametrize("broken", ["missing", "empty"])
def test_a_hold_repairs_a_broken_request_inside_the_lock_it_already_holds(tmp_path, broken):
    """A crash left the open request missing or empty: the hold repairs it with its own lock in hand, so the repair
    must not ask for that lock a second time - flock belongs to the open file description and the same process
    blocks against itself for ever."""
    driver, open_request = held_driver(tmp_path)
    if broken == "missing":
        open_request.unlink()
    else:
        open_request.write_text("", encoding="utf-8")

    worker = threading.Thread(
        target=driver.on_agent_attention, args=(ASSIGNMENT, "decision", MESSAGE), daemon=True
    )
    worker.start()
    worker.join(2)
    assert not worker.is_alive(), (
        "the hold waited for the lock it already holds instead of using it"
    )

    document = contracts.load(open_request, contracts.validate_request)
    assert document["status"] == "open", "the request a crash lost is written again"
    assert [h["kind"] for h in document["held"]] == ["decision"]
    assert MESSAGE in document["held"][0]["text"]
