"""A worker message held behind an open request reaches the Lead before the decision.

A blocked or decision message that arrives while its unit waits for the Lead used to sit on the task until
the next decision, so the Lead answered the request blind. The hold now wakes the Lead with the message and
lists it in the open request; the task keeps it, so the replay after the decision still acts on it.
"""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from agent_orchestrator import contracts, events
from fixtures import load_script

pytestmark = pytest.mark.integration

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
