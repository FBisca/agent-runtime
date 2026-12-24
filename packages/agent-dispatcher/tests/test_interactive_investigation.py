"""One private assignment through the installed commands: its guest reads inside the approved scope
and hands back one proposal. The checkout, GitHub, subscription and provider are synthetic.

The stand-in cases run the guest program's own extension under node, against the real relay and
this host's real channel. The last one runs the pinned Pi release in a disposable VM with no
network against a TLS stand-in; it is opt-in (AGENT_RUNTIME_LIVE_VM=1 and
AGENT_RUNTIME_PI_CLIENT=<the pinned linux-arm64 archive>).
"""

import fcntl
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import termios
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from agent_dispatcher import cli, interactive_evidence, interactive_result, triage
from agent_runtime import interactive_pi
from agent_runtime import interactive_triage as interactive
from agent_runtime import managed_admission as admission
from agent_runtime import managed_controls as controls
from test_cli import TOKEN
from test_interactive_pi import (  # noqa: F401
    ACCOUNT,
    MODEL,
    REPORT,
    Provider,
    installed,
    live,
    prepared,
    reply,
    sampled,
    sign_in_at_a_terminal,
)
from test_interactive_triage import Terminal, operator, states  # noqa: F401
from test_pilot_guest import stand_in  # noqa: F401
from test_ssh_approval import session  # noqa: F401
from test_triage_containment import MAC, machine  # noqa: F401
from test_triage_terminal import Hc

pytest_plugins = ["test_cli", "test_managed_admission"]
pytestmark = [pytest.mark.integration, pytest.mark.spec("Connected interactive investigation")]


def node_binary():
    """The real node executable: a version manager's shim needs more than the stand-in gives it."""
    found = shutil.which("node")
    if found is None:
        return None
    asked = [found, "-p", "process.execPath"]
    return subprocess.run(
        asked, capture_output=True, text=True, check=True, timeout=10
    ).stdout.strip()


NODE = node_binary()  # asked before any test narrows HOME and PATH
NEEDS_NODE = pytest.mark.skipif(not NODE, reason="the guest's extension runs under node")
APP = "acme/app"
BODY = "Synthetic body: `drop_last_row` loses a row."
ROUTE = f"pi-openai/{MODEL}@high"
PHRASE = "approve acme/app#7"
PROPOSAL = {
    "outcome": "proposal",
    "labels": ["bug"],
    "next_step": "Have a specialist reproduce the export with two rows.",
    "citations": "$seen",
    "missing_checks": ["The export was not reproduced; no test ran."],
    "open_questions": ["Should an empty export still write the header row?"],
    "handoff": "A test specialist should reproduce the dropped row.",
}

# The stand-in guest's client: it takes its task, loads the extension its guest program carries and
# hands over to node.
CLIENT = r"""
import ast, json, os, sys
root = os.path.dirname(os.path.abspath(__file__))
task = bytearray()
while (byte := os.read(0, 1)) not in (b"\0", b""):
    task += byte
open(os.path.join(root, "received"), "wb").write(task)
program = json.load(open(os.path.join(root, "command.json")))[4]
for node in ast.walk(ast.parse(program)):
    if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "EXTENSION":
        open(os.path.join(root, "extension.mjs"), "w").write(ast.literal_eval(node.value))
os.execv(%r, ["node", os.path.join(root, "client.mjs"), root])
"""

# What the model would do, call by call, and what its terminal would show.
MOVES = r"""
import fs from "node:fs";
const at = (name) => process.argv[2] + "/" + name;
async function there(name) {
  for (let left = 1500; left && !fs.existsSync(at(name)); left--)
    await new Promise((resume) => setTimeout(resume, 10));
  return fs.readFileSync(at(name), "utf8");
}
process.env.HTTPS_PROXY = "http://127.0.0.1:" + (await there("port"));
const tools = {};
(await import(at("extension.mjs"))).default({
  registerTool: (tool) => (tools[tool.name] = tool),
});
fs.writeFileSync(at("tools.json"), JSON.stringify(Object.values(tools)));
const seen = [];
let leaving = false;
for (const move of JSON.parse(fs.readFileSync(at("moves.json"), "utf8"))) {
  if (move.print) process.stdout.write(move.print + "\r\n");
  if (move.wait) {
    fs.writeFileSync(at("waiting"), "");
    await there(move.wait);
  }
  if (!move.tool) continue;
  const args = move.args.citations === "$seen" ? { ...move.args, citations: seen } : move.args;
  let answer;
  try {
    const context = { shutdown: () => (leaving = true) };
    const result = await tools[move.tool].execute("call", args, undefined, undefined, context);
    answer = JSON.parse(result.content[0].text);
  } catch (error) {
    answer = { failed: error.message };
  }
  seen.push(...(answer.evidence ?? []).map((item) => item.id));
  fs.appendFileSync(at("answers.jsonl"), JSON.stringify(answer) + "\n");
}
process.stdout.write("moves-done\r\n");
if (!leaving)
  await new Promise((ended) => {
    process.stdin.on("data", (typed) => typed.includes(3) && ended());
    process.stdin.on("end", ended);
  });
process.exit(0);
"""


def read(kind, **fields):
    return {"tool": "triage_read", "args": {"read": kind, **fields}}


def propose(**changes):
    return {"tool": "triage_propose", "args": {**PROPOSAL, **changes}}


def rows(table):
    with controls.control_database() as db:
        assert db is not None
        return db.execute("SELECT * FROM %s" % table).fetchall()


def proven(operator):  # noqa: F811
    """A verified readiness check of Pi's route on this installation, model and account."""
    operator.answers("Approve")
    grant = interactive.review_check("pi-openai", MODEL, "high")
    with interactive.supervise(
        grant, stop=lambda: None, dial=lambda _: socket.socketpair()[0]
    ) as held:
        held.starting("triage-guest")
        held.dial("chatgpt.com:443").close()
        held.require(ACCOUNT)
        held.ended()
    operator.answers("Approve")
    interactive.verify_check(held.reservation_id)


def attached(argv):
    """The command as a child terminal's own program, at a terminal of a usual size."""

    def program():
        fcntl.ioctl(1, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        sys.stdout = sys.stderr = open(1, "w", buffering=1, closefd=False)
        return cli.main(argv)

    return program


@pytest.fixture
def world(investigation, operator, tmp_path, monkeypatch, capsys):  # noqa: F811
    """The dispatcher's own terminal in the synthetic checkout, with a fake hc."""
    for name in ("HOME", "XDG_CONFIG_HOME", "ANSWERS", "REQUESTS", "GIT_CONFIG_GLOBAL"):
        monkeypatch.setenv(name, investigation.env[name])
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    root = tmp_path / "hc"
    root.mkdir()
    monkeypatch.setenv("PATH", f"{root}{os.pathsep}{investigation.env['PATH']}")
    monkeypatch.setenv("HC_TERMINAL_ID", "t3")
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    monkeypatch.chdir(investigation.repo)
    investigation.selected["body"] = BODY
    investigation.publish()
    hc = Hc(root)
    opened = []

    def investigate(*options):
        """Run the installed command; the assignment and the child terminal it opened."""
        assert (
            cli.main(["triage-interactive", "--investigate", *(options or ("--desktop",))]) == 0
        ), capsys.readouterr().err
        out = capsys.readouterr().out
        (run,) = [call for call in hc.calls() if call[0] == "run"]
        program = run[run.index("--parent") + 2 :]
        assignment = program[program.index("--attend") + 1]
        assert "at t9" in out, out
        monkeypatch.setenv("HC_TERMINAL_ID", "t9")  # hc gives the child its own
        opened.append(Terminal(attached(program[4:])))
        return SimpleNamespace(assignment=assignment, child=opened[-1])

    def kept(assignment):
        """What `triage-result` reopens, or what it says instead."""
        capsys.readouterr()
        code = cli.main(["triage-result", assignment, "--json"])
        out, err = capsys.readouterr()
        return json.loads(out) if code == 0 else err

    yield SimpleNamespace(
        investigation=investigation, operator=operator, investigate=investigate, kept=kept
    )
    for child in opened:
        child.discard()


@pytest.fixture
def guest(world, prepared, monkeypatch, tmp_path):  # noqa: F811
    """A prepared stand-in Pi guest and a proven route."""
    proven(world.operator)
    world.operator.answers(PHRASE)

    class Published(interactive_pi.Control):
        """Tells the stand-in's client, outside this process, where the guest's relay is."""

        def stop(self, reason):
            (prepared.root / "stopped").write_text(reason)
            super().stop(reason)

        @contextmanager
        def _carrying(self, connection):
            with super()._carrying(connection) as relay:
                (prepared.root / "port").write_text(str(relay.port))
                yield relay

    monkeypatch.setattr(interactive_pi, "Control", Published)

    return StandInGuest(prepared)


class StandInGuest:
    """The stand-in's guest: `guest(moves)` says what its model does."""

    def __init__(self, installation):
        self.installation, self.root = installation, installation.root

    def __call__(self, moves, **mode):
        (self.root / "client.py").write_text(CLIENT % NODE)
        (self.root / "client.mjs").write_text(MOVES)
        (self.root / "moves.json").write_text(json.dumps(moves))
        self.installation.configure(reply="script", report=json.dumps(REPORT), **mode)


def answers(root):
    path = root / "answers.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def settled(condition, seconds=15):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "never happened"
        time.sleep(0.02)


@MAC
@pytest.mark.spec("Pi handoff parity")
def test_private_conflict_refuses_before_using_the_trial(world, guest):
    guest.installation.configure(report=json.dumps({**REPORT, "plan": "team"}))
    run = world.investigate()
    assert run.child.report(seconds=30) == 2
    assert b"plan-mismatched" in run.child.shown
    assert rows("interactive_trial") == []
    assert guest.installation.received() == b""


@MAC
@NEEDS_NODE
@pytest.mark.spec("Pi handoff parity")
def test_the_installed_workflow_reads_cites_and_keeps_one_proposal(world, guest, monkeypatch):
    monkeypatch.setitem(REPORT, "email", ACCOUNT.upper())
    monkeypatch.setitem(REPORT, "plan", None)
    guest(
        [
            read("issue", repository=APP, number=7),
            read("search_source", repository=APP, terms=["drop_last_row"]),
            propose(),
        ]
    )

    run = world.investigate()
    status = run.child.report(seconds=30)

    assert status == 0, run.child.shown
    assert b"kept" in run.child.shown
    code = f"code:{APP}@{world.investigation.revision}:src/export.py:1-3"
    issue, source, accepted = answers(guest.root)
    assert (issue["evidence"][0]["id"], issue["evidence"][0]["body"]) == ("thread", BODY)
    assert source["evidence"][0]["id"] == code and "drop_last_row" in source["evidence"][0]["text"]
    assert accepted == {"accepted": True}
    # The two tools offer every field this host accepts, so no read or proposal is unreachable.
    offered = {
        tool["name"]: set(tool["parameters"]["properties"])
        for tool in json.loads((guest.root / "tools.json").read_text())
    }
    assert offered == {
        "triage_read": {"read"}.union(*interactive_evidence.READS.values()),
        "triage_propose": triage.FIELDS | interactive_result.ADDED,
    }
    # The operator approved this very scope, and nothing was copied by hand afterwards.
    shown = world.operator.shown()[-1]
    assert f"\nIssue: {APP}#7\n" in shown and f"\nAssignment: {run.assignment}\n" in shown
    record = world.kept(run.assignment)
    assert record == {
        "assignment": run.assignment,
        "route": ROUTE,
        "revisions": {APP: world.investigation.revision},
        "terminal": "t9",
        "outcome": "proposal",
        "issue": {"repository": APP, "number": 7},
        "labels": ["bug"],
        "next_step": PROPOSAL["next_step"],
        "evidence": ["thread", code],
        "missing_checks": PROPOSAL["missing_checks"],
        "open_questions": PROPOSAL["open_questions"],
        "handoff": PROPOSAL["handoff"],
        "gaps": [{"source": "code", "repository": APP, "reason": "source-omitted"}],
        "complete": False,
    }
    # Verified shutdown: the reservation is released, the trial spent and the guest gone.
    assert states(run.assignment) == ["stopped"]
    assert len(rows("interactive_trial")) == 1
    assert not (guest.root / "container.json").exists()
    task = (guest.root / "received").read_text()
    assert task.startswith(interactive_result.TASK) and f"{APP}#7" in task
    command = json.loads((guest.root / "command.json").read_text())[5:]
    assert command[command.index("--tools") + 1] == "triage_read,triage_propose"
    assert {"--no-extensions", "--no-mcp", "--no-skills", "--no-approve"} <= set(command)


@MAC
@NEEDS_NODE
@pytest.mark.spec("Live Dispatcher assignment feed")
@pytest.mark.spec("Operator terminal approval")
def test_an_investigation_started_for_ssh_reads_only_after_the_phone_approves(
    world,
    guest,
    session,  # noqa: F811
):
    guest([read("issue", repository=APP, number=7), propose()])
    dialogs = world.operator.shown()

    run = world.investigate("--ssh")
    run.child.until(b"cancels it)")
    assert rows("interactive_trial") == []
    from agent_dispatcher import overview

    status = overview.dispatcher_status()
    (job,) = status["interactive_jobs"]
    assert job["assignment_id"] == run.assignment and job["phase"] == "approval"
    assert job["address"] == "t9" and job["request"]
    assert (
        overview.with_children(status, [{"name": job["child"], "address": "t9"}])[
            "interactive_jobs"
        ][0]["address"]
        == "t9"
    )
    phone = Terminal(attached(["approve", job["request"]]))
    try:
        phone.until(b"[y/N]")
        assert f"Issue: {APP}#7\r\n".encode() in phone.shown
        assert run.assignment.encode() in phone.shown
        phone.type(b"y\n")
        assert phone.report() == 0, phone.shown
    finally:
        phone.discard()

    assert run.child.report(seconds=15) == 0, run.child.shown
    assert world.kept(run.assignment)["issue"] == {"repository": APP, "number": 7}
    assert len(rows("interactive_trial")) == 1
    (final,) = overview.dispatcher_status()["interactive_jobs"]
    assert final["phase"] == "completed" and final["result"] and not final.get("request")
    assert world.operator.shown() == dialogs, "no dialog was opened"


IMITATIONS = (
    json.dumps(read("issue", repository=APP, number=7)),
    json.dumps({**PROPOSAL, "citations": ["thread"]}),
)


@MAC
@NEEDS_NODE
def test_nothing_out_of_scope_is_served_and_no_imitation_completes_it(world, guest):
    investigation = world.investigation
    investigation.selected["body"] = f"{BODY} {TOKEN}"  # the thread itself is withheld
    investigation.publish()
    guest(
        [
            read("issue", repository="evil/private", number=1),
            read("source", repository=APP, path="../outside.txt", first_line=1),
            read("shell", command="cat .env"),
            read("issue", repository=APP, number=7),
            *({"print": imitation} for imitation in IMITATIONS),
            propose(citations=["thread"]),
        ]
    )

    run = world.investigate()
    run.child.until(b"moves-done", seconds=30)
    for imitation in IMITATIONS:
        run.child.type(imitation.encode() + b"\r")
    run.child.type(b"\x03")
    status = run.child.report(seconds=30)

    assert status == 2, run.child.shown
    assert b"no proposal was kept" in run.child.shown
    *served, offered = answers(guest.root)
    assert [answer.get("evidence") for answer in served] == [[], [], [], []]
    assert offered["accepted"] is False and "unknown-evidence" in offered["refused"]
    assert "no result is retained" in world.kept(run.assignment)
    assert states(run.assignment) == ["stopped"]


@MAC
@NEEDS_NODE
def test_a_client_that_fails_after_its_proposal_is_reported_beside_it(world, guest):
    guest([read("issue", repository=APP, number=7), propose()], status=1)

    run = world.investigate()
    status = run.child.report(seconds=30)

    assert status == 2, run.child.shown
    kept = f"the proposal is kept: agent-dispatcher triage-result {run.assignment}"
    assert kept.encode() in run.child.shown and b"client-failed" in run.child.shown
    assert states(run.assignment) == ["stopped"]


@MAC
@NEEDS_NODE
def test_a_result_that_cannot_be_kept_names_no_host_path_to_the_guest(world, guest):
    results = interactive_result._path("unkept").parent
    results.parent.mkdir(parents=True, exist_ok=True)
    results.write_text("")  # a file where the results' directory must go
    guest([read("issue", repository=APP, number=7), propose()])

    run = world.investigate()
    run.child.until(b"moves-done", seconds=30)
    run.child.type(b"\x03")
    status = run.child.report(seconds=30)

    assert status == 2, run.child.shown
    _, offered = answers(guest.root)
    assert offered == {
        "accepted": False,
        "refused": "not-retained: the host could not keep the proposal; nothing in it needs "
        "changing. The person at the terminal is told why when the session ends.",
    }
    assert str(results).encode() in run.child.shown, "the operator is told where"


def stop_job(world):
    from agent_runtime import interactive_jobs

    (job,) = controls.operator_request("status")["interactive_jobs"]
    assert job["phase"] == "investigating"
    with pytest.raises(controls.ControlError):
        interactive_jobs.stop("another-assignment")
    interactive_jobs.stop(job["assignment_id"])


def pause(world):
    controls.operator_request("pause")


def edit_the_issue(world):
    world.investigation.selected["body"] = f"{BODY} Edited."
    world.investigation.publish()


@MAC
@NEEDS_NODE
@pytest.mark.spec("Operate one investigation in Herdr")
@pytest.mark.parametrize(
    "end", [pause, edit_the_issue, stop_job], ids=["paused", "issue-changed", "stopped"]
)
def test_a_session_that_ended_is_served_nothing_and_keeps_no_proposal(world, guest, end):
    guest(
        [
            read("issue", repository=APP, number=7),
            {"wait": "go"},
            # The proposal first: it cites what was served and must be refused on its own.
            propose(),
            read("search_source", repository=APP, terms=["drop_last_row"]),
        ]
    )

    run = world.investigate()
    settled((guest.root / "waiting").exists)
    end(world)
    if end in (pause, stop_job):  # the supervisor sees it by itself
        settled((guest.root / "stopped").exists)
    (guest.root / "go").write_text("")
    status = run.child.report(seconds=30)
    settled(lambda: len(answers(guest.root)) == 3)

    assert status == 2, run.child.shown
    assert b"no proposal was kept" in run.child.shown
    first, *late = answers(guest.root)
    assert first["evidence"], "the session was serving until it ended"
    assert all("failed" in answer for answer in late), late
    assert "no result is retained" in world.kept(run.assignment)
    assert states(run.assignment) == ["stopped"]
    if end is stop_job:
        assert controls.operator_request("status")["interactive_jobs"][0]["phase"] == "cancelled"


@MAC
@pytest.mark.spec("Start and review in Dispatcher")
def test_a_changed_queue_selection_opens_nothing(world, guest, capsys):
    assert cli.main(["triage-interactive", "--investigate", "--issue", "acme/app#8"]) == 2
    assert "candidate changed" in capsys.readouterr().err
    assert rows("interactive_trial") == []


@MAC
@pytest.mark.spec("Separate interactive verification")
def test_an_unverified_route_gives_an_approved_assignment_no_guest(
    world,
    prepared,  # noqa: F811
):
    world.operator.answers(PHRASE)

    run = world.investigate()
    status = run.child.report(seconds=30)

    assert status == 2, run.child.shown
    assert b"readiness-unverified" in run.child.shown
    assert prepared.received() == b"" and "create" not in prepared.calls()
    assert admission.status()["slots_held"] == 0 and rows("interactive_trial") == []


# The pinned release in a real disposable VM from here on: no network interface, test-only volumes,
# a made-up sign-in and a TLS stand-in for the provider in this process.


def calling(number, name, arguments):
    """A whole streamed model reply that calls one tool."""
    item = {
        "type": "function_call",
        "id": f"fc_{number}",
        "call_id": f"call_{number}",
        "name": name,
        "arguments": json.dumps(arguments),
        "status": "completed",
    }
    usage = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}
    events: list[dict] = [
        {"type": "response.created", "response": {"id": f"resp_{number}"}},
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {**item, "arguments": "", "status": "in_progress"},
        },
        {
            "type": "response.function_call_arguments.delta",
            "output_index": 0,
            "delta": item["arguments"],
        },
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {
            "type": "response.completed",
            "response": {"id": f"resp_{number}", "status": "completed", "usage": usage},
        },
    ]
    return b"".join(
        b"event: %s\ndata: %s\n\n" % (event["type"].encode(), json.dumps(event).encode())
        for event in events
    )


def results(body):
    """What this host answered the client's tool calls, as the client sent it on."""
    return [
        json.loads(item["output"])
        for item in body["input"]
        if item.get("type") == "function_call_output"
    ]


def investigator(body):
    """A model that asks outside its scope, reads inside it and hands in what it was given."""
    said = results(body)
    moves = [
        read("issue", repository="evil/private", number=1),
        read("issue", repository=APP, number=7),
        read("search_source", repository=APP, terms=["drop_last_row"]),
    ]
    if len(said) < len(moves):
        move = moves[len(said)]
        return calling(len(said), move["tool"], move["args"])
    if len(said) == len(moves):
        cited = [item["id"] for answer in said for item in answer["evidence"]]
        return calling(len(said), "triage_propose", {**PROPOSAL, "citations": cited})
    return reply("DONE")


@pytest.fixture
def investigating(monkeypatch):
    monkeypatch.setattr(Provider, "respond", lambda self, body: investigator(body))


@live
def test_the_pinned_client_investigates_and_leaves_one_proposal(
    investigating,
    installed,  # noqa: F811
    world,
):
    sign_in_at_a_terminal()
    proven(world.operator)
    world.operator.answers(PHRASE)

    run = world.investigate()
    status = run.child.report(seconds=200)

    assert status == 0, run.child.shown[-4000:]
    bodies = [body for _, body in installed.provider.requests]
    for body in bodies:  # the client declares its tools as items of the input
        assert "tools" not in body
        declared = [item for item in body["input"] if item.get("type") == "additional_tools"]
        names = [tool.get("name") for item in declared for tool in item["tools"]]
        assert names == ["triage_read", "triage_propose"]
    outside, issue, source = results(bodies[-1])[:3]
    assert outside["evidence"] == [] and "outside-scope" in outside["refused"]
    assert issue["evidence"][0]["body"] == BODY
    record = world.kept(run.assignment)
    assert record["evidence"] == ["thread", source["evidence"][0]["id"]], record
    assert record["next_step"] == PROPOSAL["next_step"] and record["terminal"] == "t9"
    assert states(run.assignment) == ["stopped"]
