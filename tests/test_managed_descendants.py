"""Nested managed work: ownership follows the hc lineage the server records at launch."""

import json
import os
import sqlite3

import pytest
from agent_runtime import agent_runtime as runtime
from agent_runtime import hc_tools
from agent_runtime import managed_admission as admission
from agent_runtime.dispatch_store import Store
from test_managed_admission import ISSUE
from tools_harness import raw

pytest_plugins = ["test_managed_admission"]
pytestmark = pytest.mark.integration

# name -> (address, the pid of the terminal's root process, hc parent)
TERMINALS = {
    "controller": ("t0", 42, None),
    "sub": ("t5", 45, "t0"),
    "w1": ("t9", 49, "t0"),
    "w2": ("t8", 48, "t0"),
    "rev": ("t7", 47, "t5"),
    "third": ("t6", 46, "t9"),
}
GONE = {"rc": 1, "err": '{"error":{"kind":"not_found"}}'}


class Tree:
    """One fake hc server holding the managed root and everything started under it."""

    def __init__(self, managed_start, monkeypatch):
        self.harness, self.session, self.arguments = managed_start
        self.monkeypatch = monkeypatch
        self.unreadable = set()
        self.assignments = {}
        self.current = "controller"
        self.show()
        by_address = {address: (pid, parent) for address, pid, parent in TERMINALS.values()}
        monkeypatch.setattr(
            runtime,
            "terminal_identity",
            lambda address: (
                None
                if address in self.unreadable
                else {
                    "address": address,
                    "pid": by_address[address][0],
                    "parent": by_address[address][1],
                }
            ),
        )

    def show(self, **overrides):
        """What `hc get` answers, by name and by address."""
        path = self.harness.dir / "replies"
        replies = json.loads(path.read_text())
        for name, (address, _pid, parent) in TERMINALS.items():
            reply = {"out": raw(name, parent, address=address)}
            replies["get:" + name] = overrides.get(name, reply)
            replies["get:" + address] = overrides.get(name, reply)
        replies["run"] = overrides.get("run", {"out": '{"first_message":{"sent":true}}'})
        path.write_text(json.dumps(replies))

    def become(self, name):
        """The next calls come from the CLI session inside `name`'s terminal."""
        address, pid, _parent = TERMINALS[name]
        process, generation = pid + 100, "%s:root-stamp" % (pid + 100)
        if name == "controller":
            process, generation = 101, "42:root-stamp"
        patch = self.monkeypatch.setattr
        patch(os, "getppid", lambda: process)
        patch(runtime, "ps_entry", lambda asked: (pid if asked == process else 1, "/bin/sh"))
        patch(runtime, "cli_generation", lambda **_options: generation)
        patch(
            runtime,
            "caller_identity",
            lambda _env, _info: {"verified": True, "terminal": address, "kind": "lead"},
        )
        self.session.env["HC_TERMINAL_ID"] = address
        self.session.state.clear()
        self.current = name

    def call(self, tool, **arguments):
        # A worker proves its session with its assignment on its first call.
        if self.current in self.assignments:
            arguments["assignment_id"] = self.assignments.pop(self.current)
        return self.harness.call(self.session, tool, arguments)

    def start(self, name, *, kind="worker", step=None):
        arguments = dict(
            kind=kind,
            cli="claude",
            name=name,
            task="work on " + name,
            cwd=self.arguments["cwd"],
            operation_id="build:%s:1" % (step or name),
        )
        response, text = self.call("spawn", **arguments)
        if not response["isError"] and kind == "worker":
            self.assignments[name] = response["structuredContent"]["assignment_id"]
        return response, text

    def started(self, name, **options):
        response, text = self.start(name, **options)
        assert not response["isError"], "%s must start: %s" % (name, text)
        return response["structuredContent"]

    def launched(self):
        return [argv[argv.index("--name") + 1] for argv in self.harness.runs("run")]


@pytest.fixture
def tree(managed_start, monkeypatch):
    return Tree(managed_start, monkeypatch)


@pytest.mark.spec("Managed descendants")
def test_an_admitted_sub_lead_and_its_reviewer_share_the_two_worker_allowance(tree):
    response, text = tree.start("sub", kind="lead")
    assert not response["isError"], "an admitted sub-lead must start: " + text
    assert admission.status()["slots_held"] == 1, "the sub-lead itself is a counted AI worker"
    tree.become("sub")
    tree.started("rev")
    status = admission.status()
    assert status["slots_held"] == 2, "the reviewer counts against the same allowance"
    assert status["active_issue"] == ISSUE, "the reviewer inherits the root's issue"


@pytest.mark.spec("Managed descendants")
@pytest.mark.parametrize("nested", ["w1", "sub"], ids=["worker-as-lead", "sub-lead"])
def test_a_nested_lead_in_another_team_cannot_start_a_third_worker(tree, nested):
    tree.started(nested, kind="lead" if nested == "sub" else "worker")
    tree.started("w2")
    tree.become(nested)
    response, text = tree.start("third")
    assert "third" not in tree.launched(), "a third concurrent managed worker must not launch"
    assert response["isError"] and "worker-slots-held" in text, text
    assert admission.status()["slots_held"] == 2


@pytest.mark.spec("Managed descendants")
@pytest.mark.parametrize(
    "cause", ["unidentified-server", "unreadable-lineage", "root-replaced", "lost-server-hint"]
)
def test_a_child_that_cannot_inherit_ownership_is_refused_not_launched(tree, cause):
    before = []
    if cause == "unidentified-server":
        # Without a server instance the child's hc lineage cannot be pinned to this launch.
        os.unlink(tree.session.env["HC_TERMINAL_SOCKET"])
        response, text = tree.start("sub", kind="lead")
        assert "inheritance" in text.lower(), text
    else:
        tree.started("w1")
        before = tree.launched()
        tree.become("w1")
        if cause == "unreadable-lineage":
            tree.unreadable.add("t0")
        elif cause == "lost-server-hint":
            # Legacy dispatch has no store actor to stop a child that reads as manual.
            tree.session.env.pop("HC_TERMINAL_SOCKET")
            tree.session.env["AGENT_RUNTIME_DISPATCH"] = "0"
        else:
            tree.monkeypatch.setattr(
                runtime,
                "process_start_stamp",
                lambda pid: (True, "next" if pid == 42 else "root-stamp"),
            )
        response, text = (
            tree.call(
                "spawn",
                kind="worker",
                cli="claude",
                name="third",
                task="t",
                cwd=tree.arguments["cwd"],
            )
            if cause == "lost-server-hint"
            else tree.start("third")
        )
    assert tree.launched() == before, "no unmanaged launch may reach the terminal"
    assert response["isError"] and "managed" in text.lower(), text


@pytest.mark.spec("Managed descendants")
def test_a_managed_child_in_legacy_mode_can_still_report_but_not_delegate(tree):
    tree.started("w1")
    tree.become("w1")
    tree.session.env["AGENT_RUNTIME_DISPATCH"] = "0"
    response, text = tree.harness.call(tree.session, "report", {"text": "done", "kind": "complete"})
    assert "managed" not in text.lower(), "a report starts no AI, so inheritance must not block it"
    response, text = tree.harness.call(
        tree.session,
        "spawn",
        {"kind": "worker", "cli": "claude", "name": "third", "task": "t", "cwd": "/tmp"},
    )
    assert "third" not in tree.launched() and response["isError"], text


@pytest.mark.spec("Safe capacity release")
@pytest.mark.parametrize("survivor", [False, True], ids=["tree-gone", "reviewer-still-running"])
def test_stopping_a_sub_lead_releases_only_the_work_confirmed_gone(tree, survivor):
    tree.started("sub", kind="lead")
    tree.become("sub")
    tree.started("rev")
    tree.become("controller")
    response, text = tree.call("stop", name="sub")
    assert not response["isError"], text
    assert ["kill", "t5"] in tree.harness.runs(), "a managed stop targets the captured address"
    assert admission.status()["slots_held"] == 1, "the reviewer is not yet confirmed gone"
    if not survivor:
        tree.show(sub=GONE, rev=GONE)
    response, text = tree.call("stop", name="sub")
    assert not response["isError"], "a retried stop reconciles: " + text
    assert admission.status()["slots_held"] == int(survivor)
    unconfirmed = [row["assignment_id"] for row in admission.status()["unresolved_operations"]]
    assert all(assignment in text for assignment in unconfirmed), "name the held work: " + text
    assert ("stop name=sub" in text) is survivor, "say how to recheck: " + text
    found = ended_or_live(tree, "t0", "build:sub:1")
    assert found["state"] == "failed", "a confirmed stop ends the sub-lead: %r" % found
    nested = ended_or_live(tree, "t5", "build:rev:1")
    assert nested["state"] == ("bound" if survivor else "failed"), nested
    if not survivor:
        replay, text = tree.start("sub", kind="lead")
        assert not replay["isError"], text
        assert replay["structuredContent"]["state"] == "failed", text
        assert not replay["structuredContent"]["address"], "a stopped address is dead: " + text


def ended_or_live(tree, caller, operation_id):
    owner = hc_tools.operation_owner(tree.session.env, caller)
    return Store(tree.session.env).operation(owner, operation_id)


@pytest.mark.spec("Safe capacity release")
def test_a_nested_lead_releases_its_own_reviewer_on_stop(tree):
    tree.started("sub", kind="lead")
    tree.become("sub")
    tree.started("rev")
    response, text = tree.call("stop", name="rev")
    assert not response["isError"], text
    assert admission.status()["slots_held"] == 1


@pytest.mark.spec("Idempotent recovery")
@pytest.mark.parametrize(
    "launch,held,state",
    [
        ({"out": '{"first_message":{"sent":true}}'}, 1, "bound"),
        ({"rc": 1, "err": '{"error":{"kind":"name_taken"}}'}, 0, "failed"),
        ({"rc": 1, "err": "connection lost"}, 1, "pending"),
    ],
    ids=["launched", "never-started", "uncertain"],
)
def test_a_retried_sub_lead_start_replays_without_another_launch(tree, launch, held, state):
    tree.show(run=launch)
    tree.start("sub", kind="lead")
    effects = len(tree.launched())
    assert admission.status()["slots_held"] == held
    response, text = tree.start("sub", kind="lead")
    assert not response["isError"], "a lost-response retry must replay: " + text
    replay = response["structuredContent"]
    assert replay["replayed"] is True and replay["state"] == state
    found = Store(tree.session.env).operation(
        hc_tools.operation_owner(tree.session.env, "t0"), "build:sub:1"
    )
    assert found["state"] == state, "an operation lookup must answer for a sub-lead: %r" % found
    assert len(tree.launched()) == effects
    assert admission.status()["slots_held"] == held


@pytest.mark.spec("Safe capacity release")
@pytest.mark.parametrize(
    "record,launches,held", [("launch_lead", 0, 0), ("lead_opened", 1, 1)], ids=["before", "after"]
)
def test_a_sub_lead_the_store_cannot_record_leaves_no_unreleasable_terminal(
    tree, monkeypatch, record, launches, held
):
    def fail(*_args, **_kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(Store, record, fail)
    response, text = tree.start("sub", kind="lead")
    assert response["isError"], text
    assert len(tree.launched()) == launches
    removed = ["rm", "sub"] in tree.harness.runs("rm")
    assert removed == bool(launches), "an opened terminal the store cannot record is removed"
    assert admission.status()["slots_held"] == held, "only work that never started is released"
