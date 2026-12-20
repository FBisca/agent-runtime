"""The link a Pi session adds to Pi's permission chain: the same verdict as Claude's hook, and the same Lead.

Pi's permission system asks its chain when a rule says `ask`. The link is driven here through node against a service of
the shape that system publishes, and the node process is the Pi session of the run's implementer. What a command
deserves is `test_permission_rules.py`'s subject, and whose prompts are judged is `test_permission_hook.py`'s.
"""

import functools
import json
import subprocess
import sys
import time
import unittest

import pytest
from agent_orchestrator.driver import permissions
from hook_harness import HOOKS
from test_permission_hook import PERMISSION, PermissionHookCase
from test_pi_extension import INDEX

pytestmark = pytest.mark.integration

DEFER = {"kind": "defer"}
ALLOW = '{"hookSpecificOutput": {"decision": {"behavior": "allow"}}}'
# The hook itself, but with time to find its session on a loaded machine, where `ps` can outlast what a host is
# made to wait.
PATIENT_HOOK = """#!%s -B
import functools, runpy, sys
sys.path.insert(0, %r)
import hook_lib
hook_lib.lib.ANCESTRY_BUDGET_SECONDS, hook_lib.lib.PS_TIMEOUT_SECONDS = 15, 5
hook_lib.lib.ps_entry = functools.partial(hook_lib.lib.real_ps_entry, timeout=5)
runpy.run_path(%r, run_name="__main__")
""" % (sys.executable, str(HOOKS), str(PERMISSION))


@functools.cache
def node():
    """The node program itself: a version manager's `node` starts it under a name of its own, and the hook knows a Pi
    session by its program's name."""
    asked = ["node", "-p", "process.execPath"]
    return subprocess.run(asked, check=True, capture_output=True, text=True).stdout.strip()


# A Pi session with the extension loaded, as the permission system finds it: that system may start before or after it.
SESSION = """
import fs from "node:fs";
const given = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const links = new Map(), handlers = {}, bus = {};
const service = {registerAuthorizer(name, authorize) {
  if (links.has(name)) throw new Error("an authorizer is already registered for " + name);
  links.set(name, authorize);
  return () => links.delete(name);
}};
globalThis[Symbol.for("@gotgenes/pi-permission-system:session-services")] =
  new Map([["mine", service], ["a subagent's", service]]);
const mod = await import(given.index);
mod.default({
  on(name, fn) {(handlers[name] ||= []).push(fn);},
  sendMessage() {},
  events: {on(name, fn) {(bus[name] ||= []).push(fn);}},
});
const turn = new AbortController();
const ctx = {cwd: given.cwd, signal: turn.signal, sessionManager: {getSessionId: () => "mine"}};
const fire = async (name) => {for (const fn of handlers[name] || []) await fn({}, ctx);};
const ready = async (sessionId) => {for (const fn of bus["permissions:ready"] || []) await fn({sessionId});};
await ready("mine");
await fire("session_start");
await ready("a subagent's");
const others = links.size;
await ready("mine");
await ready("mine");
const ask = (details) => links.get("agent-runtime")(details);
const say = (value) => process.stdout.write(JSON.stringify(value) + "\\n");
"""
ANSWER_EACH = """
const verdicts = [];
for (const [at, details] of given.asks.entries()) {
  if (given.hooks) process.env.AGENT_RUNTIME_HOOK = given.hooks[at];
  verdicts.push(await ask(details));
}
await fire("session_shutdown");
say({others, verdicts, left: links.size});
"""
# The session goes on while its prompt is held: a timer finds the prompt the hook shows, marks that, and then does
# what `given.then` says.
WHILE_HELD = """
const watch = setInterval(() => {
  if (!fs.existsSync(given.prompts) || !fs.readdirSync(given.prompts).some((f) => f.endsWith(".json"))) return;
  clearInterval(watch);
  fs.writeFileSync(given.alive, "");
  if (given.then === "abort") turn.abort();
  if (given.then === "shutdown") fire("session_shutdown");
}, 10);
say(await ask(given.asks[0]));
clearInterval(watch);
await fire("session_shutdown");
"""


def bash_ask(command, unit=None, **changed):
    """What Pi's permission system hands its chain for a shell rule. It names the step the rule matched, and the whole
    command beside it only when that is more than the step."""
    unit = unit or command
    whole = [{"label": "full command", "text": command, "detail": None}]
    request = {
        "requester": {"agentName": None, "forwarded": False, "sessionId": None},
        "surface": "bash",
        "toolName": "bash",
        "invokedToolName": None,
        "value": unit,
        "matchedPattern": "rm *",
        **changed.pop("request", {}),
    }
    payload = {
        "kind": "bash",
        "request": request,
        "evidence": [] if unit == command else whole,
        "annotations": [],
        **changed.pop("payload", {}),
    }
    return {
        "requestId": "r1",
        "source": "tool_call",
        "agentName": None,
        "toolCallId": "c1",
        "toolName": "bash",
        "command": unit,
        "payload": payload,
        "accessIntent": {"surface": "bash", "matchValues": [unit], "boundaryValue": None},
        **changed,
    }


class PiSessionCase(PermissionHookCase):
    """The run of the hook's own tests, with a Pi session in the implementer's terminal."""

    def setUp(self):
        super().setUp()
        self.env["AGENT_RUNTIME_HOOK"] = self.script("patient-hook", PATIENT_HOOK)

    def script(self, name, text):
        path = self.root / name
        path.write_text(text)
        path.chmod(0o755)
        return str(path)

    def pi(self, body, asks, **given):
        """Start the session. It is the program hc started in the terminal, so hc's record names its process."""
        script, config = self.root / "session.mjs", self.root / "given.json"
        script.write_text(SESSION + body)
        config.write_text(
            json.dumps({"index": INDEX.as_uri(), "cwd": str(self.tree), "asks": asks, **given})
        )
        started = subprocess.Popen(
            [
                "/bin/bash",
                "-c",
                'printf \'{"pid": %d}\' $$ >"$1/t0.json"; exec -a pi "$2" "$3" "$4"',
                "bash",
                str(self.root),
                node(),
                str(script),
                str(config),
            ],
            env=self.env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(self.ended, started)
        return started

    @staticmethod
    def ended(process):
        if process.poll() is None:
            process.kill()
        process.communicate()

    def said(self, process):
        out, err = process.communicate(timeout=60)
        self.assertEqual((process.returncode, err), (0, ""))
        return json.loads(out)

    def verdicts(self, *asks, **given):
        return self.said(self.pi(ANSWER_EACH, asks, **given))["verdicts"]


@pytest.mark.spec("Claude and Pi implementers get the same judgement")
class SameJudgementTests(PiSessionCase):
    def test_a_command_gets_one_verdict_and_reason_on_claude_and_on_pi(self):
        """Pi names only the step its rule matched, so the third command would pass if that step were judged alone."""
        table = (
            ("rm notes.txt", None, "allow", ""),
            ("git reset --hard", None, "deny", "git reset --soft"),
            ("make && rm notes.txt", "rm notes.txt", "deny", "make"),
            ("bash -c 'rm notes.txt'", None, "deny", "bash"),
        )
        claude = [self.ask(command)["hookSpecificOutput"]["decision"] for command, *_rest in table]
        logged = [(line["verdict"], line["rule"]) for line in self.lines()]
        self.log.unlink()
        pi = self.verdicts(*(bash_ask(command, unit) for command, unit, *_rest in table))
        for (command, _unit, kind, names), on_claude, on_pi in zip(table, claude, pi, strict=True):
            with self.subTest(command):
                self.assertEqual(on_pi["kind"], kind)
                self.assertEqual(on_claude["behavior"], kind)
                self.assertEqual(on_pi.get("reason"), on_claude.get("message"))
                self.assertIn(names, on_pi.get("reason", ""))
        self.assertEqual([(line["verdict"], line["rule"]) for line in self.lines()], logged)

    def test_a_prompt_that_is_not_for_a_shell_rule_is_passed_on_unasked(self):
        outside = {
            "surface": "external_directory",
            "matchValues": ["/etc"],
            "boundaryValue": "/etc",
        }
        path = {**outside, "surface": "path"}
        forwarded = {"agentName": "scout", "forwarded": True, "sessionId": "child"}
        self.env["AGENT_RUNTIME_HOOK"] = self.script("allows", "#!/bin/sh\necho '%s'\n" % ALLOW)
        command = "rm notes.txt"
        others = {
            "a path outside the project": bash_ask(
                command, accessIntent=outside, payload={"kind": "bash_external_directory"}
            ),
            "a path rule": bash_ask(command, accessIntent=path, payload={"kind": "path"}),
            "another tool": bash_ask(
                command, toolName="write", accessIntent=path, payload={"kind": "tool"}
            ),
            "a subagent's prompt": bash_ask(command, request={"requester": forwarded}),
            "a shell under another name, whose whole command Pi does not say": bash_ask(
                command, toolName="exec_command", request={"invokedToolName": "exec_command"}
            ),
            "evidence the link does not know": bash_ask(
                command, payload={"evidence": [{"label": "script", "text": "make", "detail": None}]}
            ),
            "nothing it can read": {},
        }
        *answers, shell_rule = self.verdicts(*others.values(), bash_ask(command))
        self.assertEqual(shell_rule, {"kind": "allow"})
        for what, answer in zip(others, answers, strict=True):
            with self.subTest(what):
                self.assertEqual(answer, DEFER)


@pytest.mark.spec("An implementer's shell prompt is judged before a person is asked")
class PassedOnTests(PiSessionCase):
    def test_a_hook_that_gives_no_verdict_passes_the_prompt_on(self):
        hooks = {
            "it says nothing": "exit 0",
            "it fails after an allow": "echo '%s'; exit 1" % ALLOW,
            "its answer is cut short": "echo '%s'" % ALLOW[:-4],
            "its answer is one the link does not know": "echo '%s'" % ALLOW.replace("allow", "ask"),
        }
        paths = [
            self.script("hook-%d" % at, "#!/bin/sh\n%s\n" % body)
            for at, body in enumerate(hooks.values())
        ]
        paths.append(str(self.root / "missing"))
        answers = self.verdicts(*[bash_ask("rm notes.txt")] * len(paths), hooks=paths)
        for what, answer in zip([*hooks, "it is not there"], answers, strict=True):
            with self.subTest(what):
                self.assertEqual(answer, DEFER)

    def test_the_link_belongs_to_its_own_session_and_leaves_with_it(self):
        said = self.said(self.pi(ANSWER_EACH, [bash_ask("rm notes.txt")]))
        self.assertEqual(said, {"others": 0, "verdicts": [{"kind": "allow"}], "left": 0})


class HeldOnPiCase(PiSessionCase):
    LEFT = "psql -c 'drop table s3cret'"

    def hold(self, then=None):
        """A session whose command the rules leave to the Lead, once its prompt is open."""
        self.alive = self.root / "alive"
        self.alive.unlink(missing_ok=True)
        prompts = self.run_dir.joinpath(*permissions.PROMPTS)
        asks = [bash_ask(self.LEFT)]
        return self.pi(WHILE_HELD, asks, prompts=str(prompts), alive=str(self.alive), then=then)

    def until(self, ready):
        """Wait for what another process does, for as long as a loaded machine may need."""
        deadline = time.monotonic() + 10
        while not (found := ready()) and time.monotonic() < deadline:
            time.sleep(0.01)
        return found


@pytest.mark.spec("A command the hook leaves goes to the drive's Lead first")
class LeadAnswersPiTests(HeldOnPiCase):
    def test_the_lead_answers_while_the_session_goes_on(self):
        session = self.hold()
        self.until(lambda: permissions.open_prompts(self.run_dir) or session.poll() == 0)
        shown = permissions.open_prompts(self.run_dir)
        self.assertEqual([prompt["command"] for prompt in shown], [self.LEFT])
        went_on = self.until(self.alive.exists)
        answer = ("refuse", "use the fixture database")
        self.assertTrue(permissions.give_answer(self.run_dir, shown[0]["id"], *answer))
        reason = "The run's Lead refused this command: use the fixture database"
        self.assertEqual(self.said(session), {"kind": "deny", "reason": reason})
        self.assertTrue(went_on, "Pi stood still while the prompt was held")


@pytest.mark.spec("A Lead's answer reaches only the prompt it was written for")
class ClosedOnPiTests(HeldOnPiCase):
    def test_a_turn_or_session_that_ends_closes_the_held_prompt(self):
        for then in ("abort", "shutdown"):
            with self.subTest(then):
                session = self.hold(then)
                self.assertEqual(self.said(session), DEFER)
                self.assertTrue(self.alive.exists())
                self.assertEqual(
                    self.until(lambda: not permissions.open_prompts(self.run_dir)), True
                )


if __name__ == "__main__":
    unittest.main()
