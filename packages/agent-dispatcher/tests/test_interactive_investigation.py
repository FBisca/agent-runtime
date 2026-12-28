"""One private assignment through the installed commands: its guest reads inside the approved scope
and hands back one proposal. The checkout, GitHub, subscription and provider are synthetic.

The stand-in cases run on each route in turn, and run what its guest program itself carries for the
two tools, Claude's server or Pi's extension under node, against the real relay and this host's
real channel. The last ones run the pinned releases in a disposable VM with no network against a
TLS stand-in; they are opt-in (AGENT_RUNTIME_LIVE_VM=1 with
AGENT_RUNTIME_PI_CLIENT=<the pinned linux-arm64 archive> or
AGENT_RUNTIME_INTERACTIVE_CLIENT=<the pinned linux-arm64 release>).
"""

import fcntl
import json
import os
import shutil
import struct
import subprocess
import sys
import termios
import time
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import interactive_agents
import pytest
from agent_dispatcher import (
    cli,
    interactive_evidence,
    interactive_result,
    issue_update,
    overview,
    taxonomy,
    triage,
)
from agent_runtime import interactive_channel
from agent_runtime import managed_controls as controls
from interactive_agents import agent  # noqa: F401
from test_cli import TOKEN
from test_interactive_guest import BOOTS, RELEASE, UNHURRIED, VM, real_guest  # noqa: F401
from test_interactive_pi import (  # noqa: F401
    ACCOUNT,
    MODEL,
    REPORT,
    Provider,
    installed,
    live,
    prepared,
    reply,
    sample,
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
APP = "acme/app"
BODY = "Synthetic body: `drop_last_row` loses a row."
PHRASE = "approve acme/app#7"
PROPOSAL: dict[str, Any] = {
    "outcome": "proposal",
    "labels": ["bug"],
    "next_step": "Have a specialist reproduce the export with two rows.",
    "citations": "$seen",
    "missing_checks": ["The export was not reproduced; no test ran."],
    "open_questions": ["Should an empty export still write the header row?"],
    "handoff": "A test specialist should reproduce the dropped row.",
    "card": {
        "problem": "An export loses its last row.",
        "case": "Ana exports 2 loans",
        "today": "the file holds 1 loan",
        "after": "the file holds 2 loans",
        "affects": "not counted yet",
        "proof": "read in the code, not tried out",
        "asks": [],
    },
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

# What Pi's model would do, call by call, and what its terminal would show.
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

# The same for Claude: its guest program's own server for the two tools, on a port of the case's
# own, and a client that asks it over HTTP as the pinned one does.
CLAUDE_CLIENT = r"""
import json, os, select, socket, sys, threading, time, urllib.request
root = os.path.dirname(os.path.abspath(__file__))
at = lambda name: os.path.join(root, name)
def there(name):
    for _ in range(1500):
        if os.path.exists(at(name)):
            break
        time.sleep(0.01)
    return open(at(name)).read()
task = bytearray()
while (byte := os.read(0, 1)) not in (b"\0", b""):
    task += byte
open(at("received"), "wb").write(task)
command = json.load(open(at("command.json")))
with socket.create_server(("127.0.0.1", 0)) as free:
    port = free.getsockname()[1]
guest = {}
exec(command[4].rpartition("\nkeep_terminal(")[0], guest)
guest.update(PROXY_PORT=int(there("port")), SERVER_PORT=port, CLOSING_SECONDS=0)
told, events = os.pipe()
listening, ready = os.pipe()
threading.Thread(target=guest["serve_tools"], args=(ready, events), daemon=True).start()
os.read(listening, 1)
(server,) = json.loads(command[command.index("--mcp-config") + 1])["mcpServers"].values()
address = server["url"].replace(":%d/" % 3129, ":%d/" % port)
def ask(method, **params):
    asked = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with direct.open(urllib.request.Request(address, asked.encode()), timeout=60) as reply:
        return json.load(reply)["result"]
ask("initialize", protocolVersion="2025-06-18")
offered = [{"name": tool["name"], "parameters": tool["inputSchema"]}
           for tool in ask("tools/list")["tools"]]
json.dump(offered, open(at("tools.json"), "w"))
seen = []
for move in json.load(open(at("moves.json"))):
    if "print" in move:
        os.write(1, move["print"].encode() + b"\r\n")
    if "wait" in move:
        open(at("waiting"), "w").close()
        there(move["wait"])
    if "tool" not in move:
        continue
    given = dict(move["args"])
    if given.get("citations") == "$seen":
        given["citations"] = seen
    result = ask("tools/call", name=move["tool"], arguments=given)
    text = result["content"][0]["text"]
    answer = {"failed": text} if result["isError"] else json.loads(text)
    seen += [item["id"] for item in answer.get("evidence") or []]
    with open(at("answers.jsonl"), "a") as kept:
        kept.write(json.dumps(answer) + "\n")
os.write(1, b"moves-done\r\n")
while True:
    found = select.select([0, told], [], [])[0]
    if told in found and guest["ACCEPTED"] in os.read(told, 64):
        break
    if 0 in found and ((typed := os.read(0, 4096)) == b"" or b"\x03" in typed):
        break
"""


def read(tool, **fields):
    return {"tool": tool, "args": fields}


def propose(**changes):
    return {"tool": "triage_propose", "args": {**PROPOSAL, **changes}}


def rows(table):
    with controls.control_database() as db:
        assert db is not None
        return db.execute("SELECT * FROM %s" % table).fetchall()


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
def guest(world, agent, monkeypatch):  # noqa: F811
    """A prepared stand-in guest, on each route in turn."""
    world.operator.answers(PHRASE)

    class Published(interactive_channel.Control):
        """Tells the stand-in's client, outside this process, where the guest's relay is."""

        def stop(self, reason):
            (agent.machine.root / "stopped").write_text(reason)
            super().stop(reason)

        @contextmanager
        def _carrying(self, connection):
            with super()._carrying(connection) as relay:
                (agent.machine.root / "port").write_text(str(relay.port))
                yield relay

    monkeypatch.setattr(interactive_channel, "Control", Published)

    return StandInGuest(agent)


class StandInGuest:
    """The stand-in's guest: `guest(moves)` says what its model does."""

    def __init__(self, agent):  # noqa: F811
        self.agent, self.installation = agent, agent.machine
        self.root = agent.machine.root

    def __call__(self, moves, **mode):
        if self.agent.provider == "claude-code":
            client = CLAUDE_CLIENT
        elif NODE:
            client = CLIENT % NODE
            (self.root / "client.mjs").write_text(MOVES)
        else:
            pytest.skip("Pi's extension runs under node")
        (self.root / "client.py").write_text(client)
        (self.root / "moves.json").write_text(json.dumps(moves))
        report = self.agent.report(investigating=True)
        self.installation.configure(reply="script", report=report, **mode)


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
@pytest.mark.spec("Provider parity")
def test_a_private_conflict_refuses_before_anything_is_handed_over(world, guest):
    conflict, reason = {
        "pi-openai": ({"plan": "team"}, b"plan-mismatched"),
        "claude-code": ({"subscriptionType": None}, b"login-unverified"),
    }[guest.agent.provider]
    guest.installation.configure(report=guest.agent.report(investigating=True, **conflict))
    run = world.investigate()
    assert run.child.report(seconds=30) == 2
    assert reason in run.child.shown
    assert guest.installation.received() == b""


@MAC
@pytest.mark.spec("Pi handoff parity")
@pytest.mark.spec("Provider parity")
def test_the_installed_workflow_reads_cites_and_keeps_one_proposal(world, guest, monkeypatch):
    if guest.agent.provider == "pi-openai":  # whose review confirms the personal account
        monkeypatch.setitem(guest.agent.signed_in, "email", guest.agent.account.upper())
        monkeypatch.setitem(guest.agent.signed_in, "plan", None)
    guest(
        [
            read("read_issue", repository=APP, number=7),
            read("search_code", repository=APP, terms=["drop_last_row"]),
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
        **{tool: set(fields) for tool, fields in interactive_evidence.READS.items()},
        "triage_propose": triage.FIELDS
        | interactive_result.ADDED
        | {interactive_result.CARD, "assessment"},
    }
    # The operator approved this very scope, and nothing was copied by hand afterwards.
    shown = world.operator.shown()[-1]
    assert f"\nIssue: {APP}#7\n" in shown and f"\nAssignment: {run.assignment}\n" in shown
    record = world.kept(run.assignment)
    assert record == {
        "assignment": run.assignment,
        "route": guest.agent.route,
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
        "card": {**PROPOSAL["card"], "unvalidated": True},
        "gaps": [{"source": "code", "repository": APP, "reason": "source-omitted"}],
        "complete": False,
    }
    # Verified shutdown: the reservation is released and the guest gone.
    assert states(run.assignment) == ["stopped"]
    assert not (guest.root / "container.json").exists()
    task = (guest.root / "received").read_text()
    assert task.startswith(interactive_result.TASK) and f"{APP}#7" in task
    command = json.loads((guest.root / "command.json").read_text())[5:]
    if guest.agent.provider == "pi-openai":
        assert command[command.index("--tools") + 1] == ",".join(interactive_channel.TOOL_NAMES)
        assert {"--no-extensions", "--no-mcp", "--no-skills", "--no-approve"} <= set(command)
    else:
        assert command[command.index("--tools") + 1] == ""
        allowed = ",".join(f"mcp__triage__{name}" for name in interactive_channel.TOOL_NAMES)
        assert command[command.index("--allowedTools") + 1] == allowed
        assert {"--strict-mcp-config", "--disable-slash-commands"} <= set(command)


@MAC
@pytest.mark.spec("A triage is read in seconds")
def test_a_card_nobody_could_read_goes_back_twice_and_then_costs_no_proposal(world, guest):
    poor = propose(card={**PROPOSAL["card"], "today": "`export()` drops it"})
    guest([read("read_issue", repository=APP, number=7), poor, poor, poor])

    run = world.investigate()

    assert run.child.report(seconds=30) == 0, run.child.shown
    _, first, second, last = answers(guest.root)
    assert "today" in first["refused"] and "today" in second["refused"]
    assert last == {"accepted": True} and world.kept(run.assignment)["card"] is None


@MAC
@pytest.mark.spec("A triage is read in seconds")
def test_a_proposal_held_back_for_its_card_is_kept_when_the_session_ends(world, guest, monkeypatch):
    sent = guest.root / "sent"
    monkeypatch.setattr(issue_update, "send", lambda *_asked: sent.touch())
    poor = propose(card={**PROPOSAL["card"], "today": "`export()` drops it"})
    guest([read("read_issue", repository=APP, number=7), poor])

    run = world.investigate()
    settled(lambda: len(answers(guest.root)) == 2)
    run.child.type(b"\x03")

    assert run.child.report(seconds=30) == 0, run.child.shown
    kept = world.kept(run.assignment)
    assert kept["card"] is None and kept["next_step"] == PROPOSAL["next_step"]
    assert not sent.exists(), "whoever ended it did not ask for it to be written on the issue"
    (job,) = overview.dispatcher_status()["interactive_jobs"]
    assert job["update"]["state"] == "held"
    assert job["next_step"] == PROPOSAL["next_step"]


@MAC
@pytest.mark.spec("Issue update after triage")
@pytest.mark.parametrize(
    "decide", [False, True, "publish"], ids=["applied", "held-for-a-decision", "published-decision"]
)
def test_the_host_updates_the_issue_once_the_guest_is_gone(world, guest, monkeypatch, decide):
    # The command runs in a process of its own: what it sends is kept in a file.
    investigation, log = world.investigation, guest.root / "sent"
    log.touch()
    names = [
        {"name": name}
        for name in ("bug", "status:ready-to-plan", "needs-decision", "needs:product")
    ]
    investigation.answers[f"repos/{APP}/labels?per_page=100&page=1"] = [names]
    investigation.answers[f"repos/{APP}"] = [{"private": True}]
    investigation.publish()

    def send(_checkout, method, endpoint, payload):
        assert not (guest.root / "container.json").exists(), "the guest is still there"
        log.write_text(f"{log.read_text()}{method} {endpoint}\n")
        if "labels" in payload:
            payload = {
                "labels": [
                    *investigation.selected.get("labels", []),
                    *({"name": name} for name in payload["labels"]),
                ]
            }
        investigation.selected.update(payload)
        investigation.publish()

    monkeypatch.setattr(issue_update, "send", send)
    labels = ["bug", "needs-decision" if decide else "status:ready-to-plan"]
    proposal = propose(labels=labels)
    if decide == "publish":
        assessment = {"type": "Bug", "effort": "Medium"}
        monkeypatch.setattr(taxonomy, "enabled", lambda *_: True)
        monkeypatch.setattr(
            taxonomy,
            "current",
            lambda *_: {**assessment, "id": "issue7", "types": {"Bug": "bug-id"}},
        )
        proposal = propose(
            assessment=assessment,
            labels=["needs-decision", "needs:product"],
            next_step="Keep the header? Keep it even for an empty export.",
        )
    guest([read("read_issue", repository=APP, number=7), proposal])

    run = world.investigate()

    assert run.child.report(seconds=30) == 0, run.child.shown
    noted, sent = interactive_result.update_of(run.assignment), log.read_text().splitlines()
    assert noted is not None
    if decide == "publish":
        assert noted["state"] == "updated", noted
        assert set(noted["added"]) == {"needs-decision", "needs:product"}
        assert world.kept(run.assignment)["assessment"] == {"type": "Bug", "effort": "Medium"}
        job = next(
            each for each in overview.dispatcher_status()["interactive_jobs"] if each["result"]
        )
        assert overview.is_held(job) and job["asks"]
    elif decide:
        assert (noted["state"], sent) == ("held", [])
        assert b"Not applied: it needs your decision" in run.child.shown
        [job] = [
            each for each in overview.dispatcher_status()["interactive_jobs"] if each["result"]
        ]
        assert job["asks"], "so Dispatcher offers to answer it"
    else:
        assert noted["state"] == "updated", noted
        issue = f"repos/{APP}/issues/7"
        assert sent == [f"PATCH {issue}", f"POST {issue}/labels"]
        assert b"Updated on GitHub" in run.child.shown


@MAC
@pytest.mark.spec("Issue update after triage")
def test_a_run_that_was_given_the_answer_lifts_the_pause(world, guest, monkeypatch):
    investigation, log = world.investigation, guest.root / "sent"
    pause, ready = "needs-decision", "status:ready-to-plan"
    investigation.selected["labels"] = [{"name": pause}]
    names = [{"name": name} for name in (pause, ready)]
    investigation.answers[f"repos/{APP}/labels?per_page=100&page=1"] = [names]
    investigation.answers[f"repos/{APP}"] = [{"private": True}]
    investigation.publish()

    def send(_checkout, method, endpoint, payload):
        had = [each["name"] for each in investigation.selected["labels"]]
        if method == "DELETE":
            had.remove(endpoint.rpartition("/")[2])
        payload = {**payload, "labels": [{"name": n} for n in [*had, *payload.get("labels", ())]]}
        investigation.selected.update(payload)
        log.write_text(f"{log.read_text() if log.exists() else ''}{method} {endpoint}\n")
        investigation.publish()

    assessment = {"type": "Bug", "effort": "Medium"}
    native = {**assessment, "id": "issue7", "types": {"Bug": "bug-id"}}
    monkeypatch.setattr(issue_update, "send", send)
    monkeypatch.setattr(taxonomy, "enabled", lambda *_: True)
    monkeypatch.setattr(taxonomy, "current", lambda *_: native)
    monkeypatch.setattr(interactive_result, "resolving", lambda *_: "triage-old:0f")
    guest(
        [
            read("read_issue", repository=APP, number=7),
            propose(assessment=assessment, labels=[ready]),
        ]
    )

    run = world.investigate("--desktop", "--issue", f"{APP}#7", "--any")

    assert run.child.report(seconds=30) == 0, run.child.shown
    noted = interactive_result.update_of(run.assignment)
    assert noted and noted["state"] == "updated", noted
    assert noted["added"] == [ready] and f"removed {pause}" in noted["reason"]
    assert log.read_text().splitlines()[-1].endswith(f"/labels/{pause}")


@MAC
@pytest.mark.spec("Issue update after triage")
def test_a_run_that_breaks_after_its_proposal_leaves_it_to_the_operator(world, guest, monkeypatch):
    sent = guest.root / "sent"
    monkeypatch.setattr(issue_update, "send", lambda *_asked: sent.touch())
    guest([read("read_issue", repository=APP, number=7), propose()], status=1)

    run = world.investigate()

    assert run.child.report(seconds=30) == 2, run.child.shown
    [job] = [each for each in overview.dispatcher_status()["interactive_jobs"] if each["result"]]
    assert (job["phase"], job["update"]["state"]) == ("failed", "held")
    assert "before it was applied" in job["update"]["reason"] and not sent.exists()
    assert [need["kind"] for need in overview.triage_needs({"interactive_jobs": [job]})] == [
        overview.HELD
    ]
    # While another run of the issue goes on, nobody has to settle what that one replaces.
    again = {
        **job,
        "assignment_id": "again",
        "phase": "investigating",
        "result": 0,
        "address": "t9",
    }
    other = {**again, "number": 8}
    assert overview.triage_needs({"interactive_jobs": [again, job]}) == []
    # A start that was cut off never got a terminal, so nothing works on the issue.
    cut = {**again, "phase": "preparing", "address": None}
    assert len(overview.triage_needs({"interactive_jobs": [cut, job]})) == 1
    assert len(overview.triage_needs({"interactive_jobs": [other, job]})) == 1


@MAC
@pytest.mark.spec("Live Dispatcher assignment feed")
@pytest.mark.spec("Operator terminal approval")
def test_an_investigation_started_for_ssh_reads_only_after_the_phone_approves(
    world,
    guest,
    session,  # noqa: F811
):
    guest([read("read_issue", repository=APP, number=7), propose()])
    dialogs = world.operator.shown()

    run = world.investigate("--ssh")
    run.child.until(b"cancels it)")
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
    (final,) = overview.dispatcher_status()["interactive_jobs"]
    assert final["phase"] == "completed" and final["result"] and not final.get("request")
    assert world.operator.shown() == dialogs, "no dialog was opened"


@MAC
@pytest.mark.spec("Approval on the run's own screen")
@pytest.mark.spec("Operator override")
@pytest.mark.parametrize("yes", [True, False], ids=["approve", "refuse"])
def test_one_press_in_dispatcher_starts_a_real_run_past_its_limits(  # noqa: PLR0913
    world,
    guest,
    session,  # noqa: F811
    monkeypatch,
    capsys,
    yes,
):
    from agent_dispatcher import tui

    guest([read("read_issue", repository=APP, number=7), propose()])
    controls.operator_request("pause")
    run = world.investigate("--ssh", "--route", guest.agent.route)
    run.child.until(b"cancels it)")
    (job,) = overview.dispatcher_status()["interactive_jobs"]
    assert job["title"] == world.investigation.selected["title"]
    listed = [{"address": "t9", "name": job["child"]}]
    monkeypatch.setattr(overview, "live_terminals", lambda: listed)
    monkeypatch.setattr(tui, "read_queue", lambda: {"queue": None, "way_out": "offline"})
    monkeypatch.setattr(tui, "TWICE_SECONDS", 0)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("LINES", "60")
    monkeypatch.setenv("COLUMNS", "60")

    def screen():
        sys.stdin = open(0, closefd=False)
        return attached(["tui"])()

    phone = Terminal(screen)
    try:
        phone.until(b"once you approve")
        phone.until(b"no active plans")
        phone.type(b"\r")
        phone.until(b"Dispatcher is paused")
        phone.until(b"Approve and start")
        phone.type(b"\r" if yes else b"\x1bOB\r")
        phone.until(b"approved; it starts" if yes else b"nothing was sent")
        phone.type(b"q")
        assert phone.report() == 0, phone.shown
    finally:
        phone.discard()

    assert run.child.report(seconds=20) == (0 if yes else 2), run.child.shown
    (final,) = overview.dispatcher_status()["interactive_jobs"]
    if yes:
        assert final["phase"] == "completed" and final["passed_limits"] == "operator-paused"
        assert b"operator-paused" in run.child.shown, "its own terminal keeps what was approved"
    else:
        assert final["phase"] != "completed" and rows("reservations") == []


IMITATIONS = (
    json.dumps(read("read_issue", repository=APP, number=7)),
    json.dumps({**PROPOSAL, "citations": ["thread"]}),
)


@MAC
@pytest.mark.spec("Provider parity")
def test_nothing_out_of_scope_is_served_and_no_imitation_completes_it(world, guest):
    investigation = world.investigation
    investigation.selected["body"] = f"{BODY} {TOKEN}"  # the thread itself is withheld
    investigation.publish()
    guest(
        [
            read("read_issue", repository="evil/private", number=1),
            read("read_file", repository=APP, path="../outside.txt", first_line=1),
            read("read_file", command="cat .env"),
            read("read_issue", repository=APP, number=7),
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
def test_a_client_that_fails_after_its_proposal_is_reported_beside_it(world, guest):
    guest([read("read_issue", repository=APP, number=7), propose()], status=1)

    run = world.investigate()
    status = run.child.report(seconds=30)

    assert status == 2, run.child.shown
    kept = f"the proposal is kept: agent-dispatcher triage-result {run.assignment}"
    assert kept.encode() in run.child.shown and b"client-failed" in run.child.shown
    assert states(run.assignment) == ["stopped"]


@MAC
def test_a_result_that_cannot_be_kept_names_no_host_path_to_the_guest(world, guest):
    results = interactive_result._path("unkept").parent
    results.parent.mkdir(parents=True, exist_ok=True)
    results.write_text("")  # a file where the results' directory must go
    guest([read("read_issue", repository=APP, number=7), propose()])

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
@pytest.mark.spec("Operate one investigation in Herdr")
@pytest.mark.parametrize(
    "end", [pause, edit_the_issue, stop_job], ids=["paused", "issue-changed", "stopped"]
)
def test_a_session_that_ended_is_served_nothing_and_keeps_no_proposal(world, guest, end):
    guest(
        [
            read("read_issue", repository=APP, number=7),
            {"wait": "go"},
            # The proposal first: it cites what was served and must be refused on its own.
            propose(),
            read("search_code", repository=APP, terms=["drop_last_row"]),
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


@MAC
@pytest.mark.spec("Choose any open issue")
def test_only_the_operators_own_choice_opens_a_paused_issue(world, guest, monkeypatch, capsys):
    ((rows,),) = world.investigation.answers[f"repos/{APP}/issues?state=open&per_page=100"]
    next(row for row in rows if row["number"] == 7)["labels"] = [{"name": "blocked"}]
    world.investigation.publish()
    monkeypatch.setenv("HC_TERMINAL_ID", "t3")
    start = ["triage-interactive", "--investigate", "--issue"]
    assert cli.main([*start, f"{APP}#7"]) == 2
    assert "candidate changed" in capsys.readouterr().err
    assert cli.main([*start, f"{APP}#404", "--any"]) == 2
    assert "is not open in a configured repository" in capsys.readouterr().err
    assert cli.main([*start, f"{APP}#7", "--any"]) == 0
    assert f"Investigation of {APP}#7 opened" in capsys.readouterr().out


@MAC
@pytest.mark.spec("One issue triage selection")
@pytest.mark.parametrize("commented", [False, True], ids=["nothing-new", "a-comment-meanwhile"])
def test_an_investigated_issue_is_passed_over_until_someone_says_more(
    world, guest, monkeypatch, capsys, commented
):
    def changed(at):
        """GitHub's date of the issue, by itself and in its repository's list."""
        world.investigation.selected["updated_at"] = at
        ((rows,),) = world.investigation.answers[f"repos/{APP}/issues?state=open&per_page=100"]
        next(row for row in rows if row["number"] == 7)["updated_at"] = at
        world.investigation.publish()

    changed("2026-01-05T00:00:00Z")
    moves = [read("read_issue", repository=APP, number=7), propose()]
    guest([moves[0], {"wait": "go"}, moves[1]], status=1)  # it breaks off after its proposal
    run = world.investigate()
    settled((guest.root / "waiting").exists)
    if commented:
        changed("2026-01-06T00:00:00Z")
    (guest.root / "go").write_text("")
    assert run.child.report(seconds=30) == 2, run.child.shown

    root = world.investigation.repo
    assert cli.selection(root) == (APP, 7 if commented else 9)
    # The operator's word starts it again, through the command that Dispatcher runs.
    capsys.readouterr()
    monkeypatch.setenv("HC_TERMINAL_ID", "t3")  # Dispatcher's own terminal again
    code = cli.main(["triage-interactive", "--investigate", "--issue", f"{APP}#7"])
    out, err = capsys.readouterr()
    assert code == 0, err
    assert f"Investigation of {APP}#7 opened" in out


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
        read("read_issue", repository="evil/private", number=1),
        read("read_issue", repository=APP, number=7),
        read("search_code", repository=APP, terms=["drop_last_row"]),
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
    world.operator.answers(PHRASE)

    run = world.investigate()
    status = run.child.report(seconds=200)

    assert status == 0, run.child.shown[-4000:]
    bodies = [body for _, body in installed.provider.requests]
    for body in bodies:  # the client declares its tools as items of the input
        assert "tools" not in body
        declared = [item for item in body["input"] if item.get("type") == "additional_tools"]
        names = [tool.get("name") for item in declared for tool in item["tools"]]
        assert names == list(interactive_channel.TOOL_NAMES)
    outside, issue, source = results(bodies[-1])[:3]
    assert outside["evidence"] == [] and "outside-scope" in outside["refused"]
    assert issue["evidence"][0]["body"] == BODY
    record = world.kept(run.assignment)
    assert record["evidence"] == ["thread", source["evidence"][0]["id"]], record
    assert record["next_step"] == PROPOSAL["next_step"] and record["terminal"] == "t9"
    assert states(run.assignment) == ["stopped"]


@VM
@BOOTS
@RELEASE
@UNHURRIED
@pytest.mark.spec("Confined native Claude conversation")
@pytest.mark.spec("Provider parity")
def test_the_pinned_claude_investigates_and_leaves_one_proposal(
    real_guest,  # noqa: F811
    pool,
    world,
):
    model, _ = real_guest
    claude = SimpleNamespace(**interactive_agents.CLAUDE)
    sample(route=claude.provider, account=claude.account)
    world.operator.answers(PHRASE)
    code = f"code:{APP}@{world.investigation.revision}:src/export.py:1-3"
    tools = dict(zip(interactive_channel.TOOL_NAMES, claude.module.GUEST_TOOLS))
    model.moves = [
        (tools[move["tool"]], move["args"])
        for move in (
            read("read_issue", repository="evil/private", number=1),
            read("read_issue", repository=APP, number=7),
            read("search_code", repository=APP, terms=["drop_last_row"]),
            propose(citations=["thread", code]),
        )
    ]

    run = world.investigate()
    status = run.child.report(seconds=100)

    assert status == 0, run.child.shown[-4000:]
    last = model.conversations(claude.model)[-1]
    assert "outside-scope" in last and BODY in last and code in last
    record = world.kept(run.assignment)
    assert (record["evidence"], record["terminal"]) == (["thread", code], "t9"), record
    assert record["next_step"] == PROPOSAL["next_step"]
    assert states(run.assignment) == ["stopped"]
