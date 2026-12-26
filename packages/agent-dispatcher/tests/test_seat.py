"""A terminal of an agent's own under the run's."""

import json
import os
import subprocess
import sys
import time

import pytest
from agent_dispatcher import planning, seat
from agent_dispatcher.planning import Failed

pytestmark = pytest.mark.spec("Every step in the agent's own session")
CLIENT = (
    "import json,os,sys,time; json.dump(dict(os.environ), open(sys.argv[1],'w')); time.sleep(60)"
)


@pytest.fixture
def beside(tmp_path, monkeypatch):
    """A seat whose terminal is a plain process with surroundings of its own."""
    opened = []

    def lead(name, program, cwd):
        env = {**os.environ, "HC_TERMINAL_ID": "t9", "THEIRS": "1"}
        opened.append((name, subprocess.Popen(program, cwd=cwd, env=env)))
        return "t9"

    monkeypatch.setattr(seat.triage_terminal, "lead", lead)
    monkeypatch.setattr(planning, "free", lambda _name: None)
    yield seat.Beside(tmp_path / "seat", "review-app-7"), opened
    for _, program in opened:
        program.kill()
        program.wait()


def until(holds):
    for _ in range(200):
        if holds():
            return
        time.sleep(0.05)
    raise AssertionError("it did not happen")


def test_the_client_has_the_runs_surroundings_and_its_own_terminal(beside, tmp_path):
    at, opened = beside
    said = tmp_path / "said.json"
    env = {"PATH": os.environ["PATH"], "OURS": "1", "HC_TERMINAL_ID": "t1"}
    at.open([sys.executable, "-c", CLIENT, str(said)], tmp_path, env)
    until(lambda: said.exists() and said.read_text().endswith("}"))
    found = json.loads(said.read_text())
    assert (found["OURS"], found["HC_TERMINAL_ID"]) == ("1", "t9") and "THEIRS" not in found
    assert at.address == "t9" and at.ended() is None
    assert not (tmp_path / "seat/start.json").exists(), "what it was given is gone"
    ((name, program),) = opened
    assert name == "review-app-7"
    at.close()
    program.wait(5)
    assert at.ended() == 0


def test_a_terminal_that_cannot_open_says_so(beside, tmp_path, monkeypatch):
    monkeypatch.setattr(seat.triage_terminal, "lead", lambda *_: "")
    with pytest.raises(Failed, match="no terminal to stand under"):
        beside[0].open(["true"], tmp_path, {})
