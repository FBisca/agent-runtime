"""A sub-Lead and the Lead that started it exchange messages, and a Lead with no pending wait gets one
line in its terminal when a message lands for it; a Lead inside a wait gets the message there instead."""

import json
import sys
import threading
import time

import pytest
from test_event_wait import AsyncRPC
from test_mcp_server import InProcessSession
from test_sub_leads import SubLeadCase
from tools_harness import RUNTIME_SRC

sys.path.insert(0, str(RUNTIME_SRC))
from agent_runtime.dispatch_events import endpoints  # noqa: E402
from agent_runtime.dispatch_store import Store  # noqa: E402

pytestmark = pytest.mark.integration

# The wait's own deadline, far beyond the message that ends it: a wait that answers "timeout" missed it.
WAIT_DEADLINE = 8

NUDGE = "agent-runtime: message from sub; call wait(target=inbox)"


class SubLeadMessageCase(SubLeadCase):
    """The starter on t0 has started `sub` on t5, and the sub-Lead's first runtime call registered its team."""

    def setUp(self):
        super().setUp()
        self.spawn_sub()
        self.sub = InProcessSession(
            self.full_env(HC_TERMINAL_ID="t5", CODEX_THREAD_ID="sub-session")
        )
        self.sub.handshake()
        self.inbox(self.sub)

    def inbox(self, session):
        result, text = self.call(session, "wait", {"target": "inbox", "timeout": 0})
        self.assertFalse(result["isError"], text)
        return result["structuredContent"]["messages"]

    def message(self, session, to, text):
        result, body = self.call(session, "message", {"to": to, "text": text})
        self.assertFalse(result["isError"], body)
        return result["structuredContent"]


class SubLeadMessageTests(SubLeadMessageCase):
    @pytest.mark.spec("Sub-Lead messages")
    def test_a_sub_lead_and_its_starter_read_each_other_s_messages_with_the_true_sender(self):
        self.message(self.sub, "lead", "which schema?")
        self.assertEqual(
            self.seen(self.inbox(self.starter)), [("which schema?", "sub", self.team_of("t5"))]
        )
        self.message(self.starter, "sub", "use v2")
        self.assertEqual(self.seen(self.inbox(self.sub)), [("use v2", "lead", self.team_of("t0"))])

    @staticmethod
    def seen(messages):
        """Each message as its recipient reads it: the text, the name to answer and the sender's identity."""
        return [(m["text"], m.get("from"), m["sender"]) for m in messages]


class IdleNudgeTests(SubLeadMessageCase):
    @pytest.mark.spec("Idle Lead nudge")
    def test_a_lead_with_no_pending_wait_gets_one_line_and_keeps_the_message(self):
        self.message(self.sub, "lead", "which schema?")
        self.assertEqual(self.runs("send"), [["send", "t0", NUDGE]])
        self.assertEqual([m["text"] for m in self.inbox(self.starter)], ["which schema?"])


class WaitingLeadTests(SubLeadMessageCase):
    """The starter's wait runs in its own server process, so the sub-Lead's message lands while it waits."""

    def begin_inbox_wait(self, rpc, timeout):
        """Start the starter's wait(target=inbox) and return its request id once the wait is listening.

        The barrier is the wait's own listener socket: a socket name that was not there before means the
        wait is inside its listener."""
        directory = endpoints(Store(self.full_env()).directory)
        before = {path.name for path in directory.glob("*.sock")}
        request_id = rpc.tool("wait", {"target": "inbox", "timeout": timeout})
        deadline = time.monotonic() + timeout
        while not ({path.name for path in directory.glob("*.sock")} - before):
            self.assertNotIn(request_id, rpc.counts, "wait returned before entering its listener")
            self.assertLess(time.monotonic(), deadline, "wait never entered its listener")
            threading.Event().wait(0.005)
        return request_id

    @pytest.mark.spec("Idle Lead nudge")
    def test_a_lead_inside_a_wait_gets_the_message_there_and_nothing_is_typed(self):
        replies = json.loads((self.dir / "replies").read_text())
        waiting = self.start(
            replies, self.full_env(CODEX_THREAD_ID="starter-session"), process=True
        )
        rpc = AsyncRPC(waiting)
        self.addCleanup(rpc.close)
        request_id = self.begin_inbox_wait(rpc, WAIT_DEADLINE)
        self.message(self.sub, "lead", "which schema?")
        result = rpc.get(request_id)["result"]
        self.assertFalse(result["isError"], result)
        self.assertEqual(
            [m["text"] for m in result["structuredContent"]["messages"]], ["which schema?"]
        )
        self.assertEqual(self.runs("send"), [])


W1 = {"name": "w1", "address": "t1", "parent": "t0", "status": "working"}


class WorkerStarterTests(SubLeadCase):
    """A worker w1 on t1 started `sub` on t5: w1 leads its own team, but its terminal is a worker's."""

    def setUp(self):
        super().setUp()
        replies = json.loads((self.dir / "replies").read_text())
        replies["get:w1"] = replies["get:t1"] = {"out": json.dumps(W1)}
        (self.dir / "replies").write_text(json.dumps(replies))
        result, text = self.call(
            self.starter, "spawn", {"kind": "worker", "name": "w1", "task": "t", "cwd": "/tmp"}
        )
        self.assertFalse(result["isError"], text)
        self.worker = InProcessSession(
            self.full_env(HC_TERMINAL_ID="t1", CODEX_THREAD_ID="w1-session")
        )
        self.worker.handshake()
        proof = result["structuredContent"]["assignment_id"]
        result, text = self.call(
            self.worker,
            "spawn",
            {"kind": "lead", "name": "sub", "task": "go on", "cwd": "/tmp", "assignment_id": proof},
        )
        self.assertFalse(result["isError"], text)
        self.sub = InProcessSession(
            self.full_env(HC_TERMINAL_ID="t5", CODEX_THREAD_ID="sub-session")
        )
        self.sub.handshake()
        self.assertFalse(
            self.call(self.sub, "wait", {"target": "inbox", "timeout": 0})[0]["isError"]
        )

    @pytest.mark.spec("Sub-Lead messages")
    def test_a_worker_messages_the_sub_lead_it_started_by_name(self):
        result, text = self.call(self.worker, "message", {"to": "sub", "text": "use v2"})
        self.assertFalse(result["isError"], text)
        result, text = self.call(self.sub, "wait", {"target": "inbox", "timeout": 0})
        self.assertEqual(
            [(m["text"], m["from"], m["sender"]) for m in result["structuredContent"]["messages"]],
            [("use v2", "lead", self.team_of("t1"))],
        )

    @pytest.mark.spec("Idle Lead nudge")
    def test_a_worker_starter_reads_its_sub_lead_s_message_in_its_inbox_and_nothing_is_typed(self):
        sent = self.runs("send")
        result, text = self.call(self.sub, "message", {"to": "lead", "text": "which schema?"})
        self.assertFalse(result["isError"], text)
        self.assertEqual(self.runs("send"), sent)
        result, text = self.call(self.worker, "wait", {"target": "inbox", "timeout": 0})
        self.assertFalse(result["isError"], text)
        self.assertEqual(
            [m["text"] for m in result["structuredContent"]["messages"]], ["which schema?"]
        )
