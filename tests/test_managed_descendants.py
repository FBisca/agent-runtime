"""Nested managed work: ownership follows the hc lineage the server records at launch."""

import json
import os
import socket
import sqlite3
from pathlib import Path

import pytest
from agent_runtime import agent_runtime as runtime
from agent_runtime import hc_boundary, hc_tools, worker_launch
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
        self.by_address = by_address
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

    def answer(self, **replies):
        """Change single replies, leaving what the other lookups answer."""
        path = self.harness.dir / "replies"
        path.write_text(json.dumps({**json.loads(path.read_text()), **replies}))

    def effects(self):
        return [argv for argv in self.harness.runs() if argv[0] in ("kill", "rm")]

    def become(self, name, *, at=None):
        """The next calls come from the CLI session inside `name`'s terminal, or the one `name`
        took over from `at`."""
        address, pid, _parent = TERMINALS[at or name]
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

    def start(self, name, *, kind="worker", step=None, attempt=1, cli="claude"):
        arguments = dict(
            kind=kind,
            cli=cli,
            name=name,
            task="work on " + name,
            cwd=self.arguments["cwd"],
            operation_id="build:%s:%s" % (step or name, attempt),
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
    removed = ["rm", "t5"] in tree.harness.runs("rm")
    assert removed == bool(launches), "an opened terminal the store cannot record is removed"
    assert admission.status()["slots_held"] == held, "only work that never started is released"


def around_launch(monkeypatch, client):
    """`client(launch, ctx)` answers the client for `hc run`; `launch()` lets the fake server handle it."""
    real_run = hc_tools.run

    def run(argv, env, ctx, *args, **kwargs):
        if argv[:2] != ["hc", "run"]:
            return real_run(argv, env, ctx, *args, **kwargs)
        return client(lambda: real_run(argv, env, ctx, *args, **kwargs), ctx)

    monkeypatch.setattr(hc_tools, "run", run)


def launched_assignment():
    (held,) = admission.status()["unresolved_operations"]
    return held["assignment_id"]


def held_sub_lead(tree):
    """(recorded terminal, assignment view) of the one reservation the failed sub-lead launch holds."""
    store, assignment = Store(tree.session.env), launched_assignment()
    return store.recorded_address(assignment), store.assignment_info(assignment)


@pytest.mark.spec("Managed sub-lead launch evidence")
@pytest.mark.parametrize("failure", ["cancelled", "unsent", "profile", "registration"])
def test_a_failed_sub_lead_launch_is_cleaned_up_and_stopped_only_at_its_proven_terminal(
    tree, monkeypatch, failure
):
    cli = "claude"
    with monkeypatch.context() as patch:
        if failure == "cancelled":

            def cancel(launch, ctx):
                answer = launch()
                ctx.cancel()
                return answer

            around_launch(patch, cancel)
        elif failure == "unsent":
            tree.show(run={"out": '{"first_message":{"sent":false}}'})
        elif failure == "profile":
            patch.setattr(worker_launch, "PROFILE_STARTUP_WINDOW_SECONDS", 0.2)
            config = tree.harness.dir / "profiles.json"
            config.write_text(
                json.dumps({"profiles": {"subscription": {"cli": "claude", "env": {}}}})
            )
            tree.session.env["AGENT_RUNTIME_PROFILES"] = str(config)
            tree.answer(read={"out": "agent-runtime-profile: missing variable"})
            cli = "subscription"
        else:

            def locked(*_args, **_kwargs):
                raise sqlite3.OperationalError("database is locked")

            patch.setattr(Store, "start_lead", locked)
        response, text = tree.start("sub", kind="lead", cli=cli)
    assert response["isError"], text
    assert tree.effects() == [["kill", "t5"], ["rm", "t5"]], (
        "%s cleanup must target the proven terminal, never the name" % failure
    )
    assert "stop name=sub" in text and "t5" in text, text
    tree.session.state.clear()  # a restarted server keeps only what is durable
    recorded, found = held_sub_lead(tree)
    assert (recorded, found["state"]) == ("t5", "pending"), found
    # Another terminal takes the name: it is not the one to clean up.
    tree.answer(**{"get:sub": {"out": raw("sub", "t0", address="t14")}, "get:t5": GONE})
    response, text = tree.call("stop", name="sub")
    assert response["isError"] and len(tree.effects()) == 2, text
    assert admission.status()["slots_held"] == 1, text
    tree.answer(**{"get:sub": GONE})
    response, text = tree.call("stop", name="sub")
    assert not response["isError"], text
    assert admission.status()["slots_held"] == 0, "the proven terminal is confirmed gone: " + text
    assert ended_or_live(tree, "t0", "build:sub:1")["state"] == "failed"


def sub_reply(**fields):
    """An `hc run` reply about `sub`, sent as written."""
    body = {"address": "t5", "name": "sub", "parent": "t0", "first_message": {"sent": True}}
    return {"raw": True, "out": json.dumps({**body, **fields})}


UNPROVEN_SUB_REPLIES = {
    "malformed": {"raw": True, "out": "started sub"},
    "no-address": sub_reply(address=None),
    "remote-address": sub_reply(address="builder/t5"),
    "other-name": sub_reply(name="w2"),
    "other-parent": sub_reply(parent="t3"),
}
BOTH = [["kill", "t5"], ["rm", "t5"]]


def break_sub_lead_launch(failure, tree, patch, replace_server):
    """Arrange for `failure` to happen during the next sub-lead launch."""
    if failure in UNPROVEN_SUB_REPLIES:
        tree.show(run=UNPROVEN_SUB_REPLIES[failure])
    elif failure in ("lost-reply", "cancelled-before-receipt"):

        def lose(launch, ctx):
            if failure == "cancelled-before-receipt":
                ctx.cancel()  # the client gives up while `hc run` is in flight
                return launch()
            launch()
            raise hc_tools.ToolError("hc run timed out after 30s")

        around_launch(patch, lose)
    elif failure == "unrecordable":

        def full(*_args, **_kwargs):
            raise sqlite3.OperationalError("disk I/O error")

        patch.setattr(Store, "lead_opened", full)
    elif failure == "conflicting-address":
        tree.answer(**{"get:t5": {"out": raw("intruder", "t0", address="t5")}})
    elif failure == "server-replaced-before-reply":

        def replaced(launch, _ctx):
            answer = launch()
            replace_server()
            return answer

        around_launch(patch, replaced)
    elif failure == "server-replaced-after-record":
        real_hc, replaced_once = hc_tools.hc, []

        def replaced_during_lookup(argv, *args, **kwargs):
            if argv[0] == "get" and argv[1] in ("sub", "t5") and not replaced_once:
                if Store(tree.session.env).recorded_address(launched_assignment()):
                    replaced_once.append(replace_server())
            return real_hc(argv, *args, **kwargs)

        patch.setattr(hc_tools, "hc", replaced_during_lookup)
    else:
        tree.show(run={"out": '{"first_message":{"sent":false}}'})
        real_discard_hc = hc_boundary.hc

        def replaced_after_kill(argv, *args, **kwargs):
            answer = real_discard_hc(argv, *args, **kwargs)
            if argv[0] == "kill":
                replace_server()
            return answer

        patch.setattr(hc_boundary, "hc", replaced_after_kill)


@pytest.mark.spec("Managed sub-lead launch evidence")
@pytest.mark.spec("Truthful managed recovery guidance")
@pytest.mark.parametrize(
    "failure,effects,recorded",
    [(failure, [], None) for failure in UNPROVEN_SUB_REPLIES]
    + [
        ("lost-reply", [], None),
        ("cancelled-before-receipt", [], None),
        ("unrecordable", BOTH, None),
        ("conflicting-address", [], "t5"),
        ("server-replaced-before-reply", [], None),
        ("server-replaced-after-record", [], "t5"),
        ("server-replaced-between-kill-and-remove", [["kill", "t5"]], "t5"),
    ],
)
def test_an_unproven_or_conflicting_sub_lead_launch_stays_held_and_untouched(
    tree, monkeypatch, failure, effects, recorded
):
    with socket.socket(socket.AF_UNIX) as restarted:

        def replace_server():
            Path(tree.session.env["HC_TERMINAL_SOCKET"]).unlink()
            restarted.bind(tree.session.env["HC_TERMINAL_SOCKET"])

        with monkeypatch.context() as patch:
            break_sub_lead_launch(failure, tree, patch, replace_server)
            response, text = tree.start("sub", kind="lead")
        assert response["isError"], "%s leaves the launch uncertain: %s" % (failure, text)
        assert tree.effects() == effects, "%s: only a proven terminal is touched" % failure
        assert "stays held" in text and "Do not retry" in text, text
        if failure.startswith("server"):
            assert launched_assignment() in text and "operator" in text, text
            assert "stop name=" not in text, "another server cannot confirm the stop: " + text
        address, found = held_sub_lead(tree)
        assert address == recorded, "%s: %s" % (failure, text)
        assert found["state"] == "pending", "nothing adopts the sub-lead: %r" % found
        response, text = tree.start("sub", kind="lead", attempt=2)
        assert response["isError"] and len(tree.launched()) == 1, (
            "the uncertain slot blocks a replacement: " + text
        )
        # The name still resolves, to a terminal this launch gives no authority over.
        holder = "t5" if recorded is None or failure.startswith("server") else "t14"
        tree.answer(**{"get:sub": {"out": raw("sub", "t0", address=holder)}})
        response, text = tree.call("stop", name="sub")
        assert response["isError"] and tree.effects() == effects, text
        tree.answer(**{"get:sub": GONE})
        tree.call("stop", name="sub")
        assert tree.effects() == effects, "a vanished name targets nothing"
        assert admission.status()["slots_held"] == 1, "a vanished name confirms nothing"


def take_address(tree, name, previous):
    """Let hc give the address of `previous`, which is gone, to a new terminal `name` of the root."""
    address, pid, _parent = TERMINALS[previous]
    reply = {"out": raw(name, "t0", address=address)}
    tree.answer(**{"get:" + name: reply, "get:" + address: reply, "get:" + previous: GONE})
    tree.by_address[address] = (pid, "t0")
    return tree.started(name, step="other")["assignment_id"]


def held():
    return sorted(row["assignment_id"] for row in admission.status()["unresolved_operations"])


@pytest.mark.spec("Truthful managed recovery guidance")
def test_a_stop_leaves_alone_what_a_new_occupant_of_a_descendant_address_started(tree):
    tree.started("sub", kind="lead")
    tree.become("sub")
    tree.started("rev")
    tree.become("controller")
    tree.show(sub=GONE, rev=GONE)
    response, text = tree.call("stop", name="sub")
    assert not response["isError"] and not held(), text
    tree.show()
    occupant = take_address(tree, "w2", "rev")
    tree.become("w2", at="rev")
    third = {"out": raw("third", "t7", address="t6")}
    tree.answer(**{"get:third": third, "get:t6": third})
    unrelated = sorted([occupant, tree.started("third")["assignment_id"]])
    assert held() == unrelated
    tree.become("controller")
    tree.answer(**{"get:sub": GONE, "get:t5": GONE})
    response, text = tree.call("stop", name="sub")
    assert not response["isError"], text
    assert not [other for other in unrelated if other in text], "only the original tree: " + text
    gone = {key: GONE for key in ("get:w2", "get:t7", "get:third", "get:t6")}
    tree.answer(**gone)
    effects = tree.effects()
    response, text = tree.call("stop", name="sub")
    assert not response["isError"], text
    assert held() == unrelated, "their absence is not for this stop to settle: " + text
    assert tree.effects() == effects


@pytest.mark.spec("Truthful managed recovery guidance")
@pytest.mark.parametrize(
    "reused_by,reason",
    [("generation", "reused"), ("owner", "hc server")],
    ids=["generation", "owner"],
)
def test_a_stop_is_not_advised_for_a_hold_whose_address_passed_on(tree, reused_by, reason):
    tree.started("sub", kind="lead")
    tree.become("sub")
    reviewer = tree.started("rev")["assignment_id"]
    tree.become("controller")
    response, text = tree.call("stop", name="sub")
    assert not response["isError"], text
    assert held() == [reviewer] and "stop name=sub" in text, "recoverable by its owner: " + text
    with socket.socket(socket.AF_UNIX) as replacement:
        if reused_by == "owner":
            path = Path(tree.session.env["HC_TERMINAL_SOCKET"])
            path.unlink()
            replacement.bind(str(path))
        occupant = take_address(tree, "w2", "rev")
        effects = tree.effects()
        tree.answer(**{"get:sub": GONE, "get:t5": GONE})
        response, text = tree.call("stop", name="sub")
    assert not response["isError"], text
    assert reviewer in text and reason in text and "operator" in text, text
    assert occupant not in text and "stop name=" not in text, text
    assert held() == sorted([reviewer, occupant]) and tree.effects() == effects


@pytest.mark.spec("Truthful managed recovery guidance")
def test_examining_a_hold_whose_address_passed_on_advises_no_stop(tree):
    tree.show(run={"out": '{"first_message":{"sent":false}}'})
    response, text = tree.start("w1")
    assert response["isError"], text
    original = launched_assignment()
    tree.show()
    occupant = take_address(tree, "w2", "w1")
    effects = tree.effects()
    response, text = tree.start("w1")
    assert not response["isError"], text
    reason = response["structuredContent"]["reason"]
    assert original in reason and "reused" in reason and "operator" in reason, reason
    assert "stop name=" not in reason and occupant not in reason, reason
    assert tree.effects() == effects
