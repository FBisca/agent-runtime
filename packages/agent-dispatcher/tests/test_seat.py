"""A terminal of an agent's own under the run's."""

import json
import os
import subprocess
import sys
import threading
import time

import pytest
from agent_dispatcher import controls, drive, planning, seat
from agent_dispatcher.planning import Failed

pytestmark = [
    pytest.mark.integration,  # each test starts real programs
    pytest.mark.spec("Every step in the agent's own session"),
]
CLIENT = (
    "import json,os,sys,time; json.dump(dict(os.environ), open(sys.argv[1],'w')); time.sleep(60)"
)


@pytest.fixture
def beside(tmp_path, monkeypatch):
    """A seat whose terminal is a plain process with surroundings of its own."""
    opened = []

    def beneath(name, program, cwd):
        env = {**os.environ, "HC_TERMINAL_ID": "t9", "THEIRS": "1"}
        started = subprocess.Popen(program, cwd=cwd, env=env, start_new_session=True)
        threading.Thread(target=started.wait, daemon=True).start()  # as a terminal does
        opened.append((name, started))
        return "t9"

    monkeypatch.setattr(seat.triage_terminal, "beside", beneath)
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
    def refused(*_given):
        raise controls.ControlError("no such terminal")

    monkeypatch.setattr(seat.triage_terminal, "beside", refused)
    with pytest.raises(Failed, match="did not open: no such terminal"):
        beside[0].open(["true"], tmp_path, {})


def test_one_that_is_closed_before_it_began_never_begins(beside, tmp_path, monkeypatch):
    given = []
    monkeypatch.setattr(
        seat.triage_terminal, "beside", lambda _name, program, _cwd: given.append(program) or "t9"
    )
    at, _ = beside
    at.open(["touch", str(tmp_path / "ran")], tmp_path, {"PATH": os.environ["PATH"]})
    at.close()
    assert subprocess.run(given[0], capture_output=True).returncode
    assert not (tmp_path / "ran").exists() and not (tmp_path / "seat/start.json").exists()


def test_closing_ends_what_the_client_started_too(beside, tmp_path, monkeypatch):
    monkeypatch.setattr(planning, "END_SECONDS", 0.5)
    at, _ = beside
    deaf = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
    client = (
        "import subprocess,sys,time;"
        "p=subprocess.Popen([sys.executable,'-c',sys.argv[2]]);"
        "time.sleep(.3);open(sys.argv[1],'w').write(str(p.pid)+'.');time.sleep(60)"
    )
    pid = tmp_path / "pid"
    env = {"PATH": os.environ["PATH"]}
    at.open([sys.executable, "-c", client, str(pid), deaf], tmp_path, env)
    until(lambda: pid.exists() and pid.read_text().endswith("."))
    at.close()
    until(lambda: not drive.began(int(pid.read_text()[:-1])))


def test_a_look_that_fails_does_not_count_as_the_end(beside, tmp_path, monkeypatch):
    at, _ = beside
    env = {"PATH": os.environ["PATH"]}
    at.open([sys.executable, "-c", "import time; time.sleep(60)"], tmp_path, env)
    until((tmp_path / "seat/began.json").exists)

    def slow(_pid):
        raise subprocess.TimeoutExpired("ps", 15)

    with monkeypatch.context() as now:
        now.setattr(seat.drive, "began", slow)
        assert at.ended() is None
        now.setattr(seat.drive, "began", lambda _pid: "")
        assert at.ended() is None, "it is there, and ps said nothing"
    at.close()
    assert at.ended() == 0


# The planner in the run's terminal, as the runtime knows it: its team is that of its own process.
PLANNER = """
import os, sys
from agent_runtime import agent_runtime, dispatch_store
from agent_runtime.team_session import hc_server
stamp = agent_runtime.process_start_stamp(os.getpid())[1]
store = dispatch_store.Store(os.environ)
for line in sys.stdin:
    try:
        team = store.actor(hc_server(os.environ), "t1", None, f"{os.getpid()}:{stamp}")
        if line.strip() == "starts":
            store.register(team["team_id"], "gather")
        print("ok", flush=True)
    except Exception as error:
        print(type(error).__name__, error, flush=True)
"""


@pytest.mark.parametrize("before", [[], ["calls"], ["starts"]], ids=["new", "used", "unfinished"])
def test_the_planner_still_leads_its_agents_once_its_reviewer_is_open(
    tmp_path, monkeypatch, before
):
    hc = tmp_path / "hc"
    said = json.dumps({"address": "t9", "parent": "t1", "name": "review-app-7"})
    hc.write_text(f"#!/bin/sh\necho '{said}'\n")
    hc.chmod(0o700)
    for name, value in (
        ("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}"),
        ("XDG_STATE_HOME", str(tmp_path / "state")),
        ("HC_TERMINAL_ID", "t1"),
        ("HC_TERMINAL_SOCKET", str(tmp_path / "socket")),
    ):
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    monkeypatch.setattr(planning, "free", lambda _name: None)
    with subprocess.Popen(
        [sys.executable, "-c", PLANNER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as planner:
        asks, tells = planner.stdin, planner.stdout
        assert asks and tells

        def says(word):
            asks.write(word + "\n")
            asks.flush()
            return tells.readline().strip()

        assert [says(each) for each in before] == ["ok"] * len(before)
        at = seat.Beside(tmp_path / "seat", "review-app-7")
        at.open(["true"], tmp_path, dict(os.environ))
        assert (at.address, says("calls")) == ("t9", "ok")
        asks.close()
