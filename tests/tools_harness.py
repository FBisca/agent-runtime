"""The tool harness: the fake hc, its in-process stand-in, and the ToolCase bases the tool tests share."""

import io
import itertools
import json
import os
import subprocess
import sys
import tempfile
import threading
import traceback
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from test_mcp_server import FakeCli, InProcessSession, Session

RUNTIME_SRC = Path(__file__).resolve().parents[1] / "packages" / "agent-runtime" / "src"
sys.path.insert(0, str(RUNTIME_SRC))
from agent_runtime import agent_runtime as lib  # noqa: E402
from agent_runtime import mcp_server, worker_launch  # noqa: E402

STARTUP_WINDOW = 0.5  # longer than the 0.3 s after which the fake's delayed launcher exits

FAKE = """#!%(python)s
import json, os, sys, time
argv = sys.argv[1:]
with open(%(log)r, "a") as log:
    log.write(json.dumps(argv) + "\\n")
# Concurrent calls share the replies file: write it whole and swap it in, so a reader never sees it half written.
def save(replies):
    temp = "%%s.%%d" %% (%(replies)r, os.getpid())
    with open(temp, "w") as stream:
        json.dump(replies, stream)
    os.replace(temp, %(replies)r)
replies = json.load(open(%(replies)r))
key = argv[0] + ":" + argv[1] if len(argv) > 1 and argv[0] + ":" + argv[1] in replies else argv[0]
reply = replies.get(key, {"rc": 0, "out": ""})
if replies.get("profile_ready_at") and argv[0] == "read":
    if time.monotonic() < replies["profile_ready_at"]:
        reply = {"out": ""}
# Opt-in launch model (replies["records"]): a successful `hc run` answers with the new terminal's record,
# taken from its `get:<name>` reply, and `hc get` takes an address as well as a name, as real hc does.
# A reply's own fields override the record; `raw` sends the reply as written.
if replies.get("records"):
    def record(answer):
        try:
            body = json.loads(answer.get("out") or "")
        except ValueError:
            return None
        return body if isinstance(body, dict) else None
    if argv[0] == "run" and not reply.get("rc") and not reply.get("raw"):
        name, parent = argv[argv.index("--name") + 1], argv[argv.index("--parent") + 1]
        terminal, own = record(replies.get("get:" + name, {})), record(reply)
        if terminal and own is not None:
            reply = dict(reply, out=json.dumps({**terminal, "name": name, "parent": parent, **own}))
    if argv[0] == "get" and "get:" + argv[1] not in replies:
        for other, answer in replies.items():
            if other.startswith("get:") and (record(answer) or {}).get("address") == argv[1]:
                reply = answer
# Execute only opt-in test programs, using a simulated login environment. Log no full environment.
if argv[0] == "run" and replies.get("execute_profile"):
    import hashlib, secrets, subprocess
    login = dict(os.environ)
    login.update(replies.get("login_env", {}))
    login["PROFILE_TEST_SECRET"] = secrets.token_hex(24)
    login["ANTHROPIC_API_KEY"] = login["PROFILE_TEST_SECRET"]
    login["PROFILE_TEST_DIGEST"] = hashlib.sha256(login["PROFILE_TEST_SECRET"].encode()).hexdigest()
    if replies.get("exec_failure_path"):
        login["PATH"] = replies["exec_failure_path"] + ":/" + login["PROFILE_TEST_SECRET"]
    child = subprocess.run(argv[10:], env=login, text=True, capture_output=True)
    with open(%(overlay)r, "a") as log:
        log.write(child.stdout)
    artifacts = {"argv": %(log)r, "overlay": %(overlay)r}
    if argv[10].endswith("agent-runtime-profile"):
        artifacts["config"] = argv[12]
    with open(%(overlay)r + ".audit", "w") as audit:
        json.dump({name: login["PROFILE_TEST_SECRET"].encode() in open(path, "rb").read()
                   for name, path in artifacts.items()}, audit)
    if child.returncode:
        if login["PROFILE_TEST_SECRET"] in child.stderr:
            sys.stderr.write("secret-leaked ")
            sys.exit(1)
        if not replies.get("profile_exit"):
            sys.stderr.write(child.stderr)
            sys.exit(child.returncode)
        replies["read:w1"] = {"out": child.stderr}
        replies["get:w1"] = {"out": json.dumps({"address": "t9", "parent": "t0", "state": "finished"})}
        if replies["profile_exit"] == "delayed":
            replies["profile_ready_at"] = time.monotonic() + 0.3
            replies["get:w1"] = {"out": json.dumps({"address": "t9", "parent": "t0", "state": "live"})}
        reply = {"out": json.dumps({"first_message": {"sent": replies["profile_exit"] != "unsent"}})}
        save(replies)
# Opt-in live-name model: replies["live"] lists terminal names; hc run refuses a live name like real hc.
if "live" in replies and argv[0] in ("run", "rm"):
    name = argv[argv.index("--name") + 1] if argv[0] == "run" else argv[1]
    if argv[0] == "run" and name in replies["live"]:
        sys.stderr.write(json.dumps({"error": {"kind": "name_taken", "message": "name " + repr(name) + " is taken"}}))
        sys.exit(1)
    if argv[0] == "run" and reply.get("rc", 0) == 0:
        replies["live"].append(name)
    if argv[0] == "rm" and name in replies["live"]:
        replies["live"].remove(name)
    save(replies)
if reply.get("sleep"):
    time.sleep(reply["sleep"])
sys.stdout.write(reply.get("out", ""))
sys.stderr.write(reply.get("err", ""))
sys.exit(reply.get("rc", 0))
"""


class FakeHcProcess:
    """One `hc` call answered by the fake's own script in this process: the same log, replies and exit code as the
    program, without a process per call."""

    # The script reads the argv and writes the streams of the whole process.
    one_at_a_time = threading.Lock()

    def __init__(self, argv, code, text):
        out, err = io.StringIO(), io.StringIO()
        with self.one_at_a_time:
            saved, sys.argv = sys.argv, list(argv)
            try:
                with redirect_stdout(out), redirect_stderr(err):
                    exec(code, {"__name__": "__main__"})
                self.returncode = 0
            except SystemExit as exit:
                self.returncode = (
                    exit.code if isinstance(exit.code, int) else int(exit.code is not None)
                )
            except (
                Exception
            ):  # as a program that crashes: it failed, and whoever started it goes on
                err.write(traceback.format_exc())
                self.returncode = 1
            finally:
                sys.argv = saved
        self.args, self.pid = argv, 0
        self.out, self.err = out.getvalue(), err.getvalue()
        if not text:
            self.out, self.err = self.out.encode(), self.err.encode()

    def communicate(self, input=None, timeout=None):
        return self.out, self.err

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        pass

    terminate = kill

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Processes:
    """What `ps` says of this process and its ancestors, asked once: none of it changes while a test runs.
    A session with a CLI of its own is one more process here, under the real parent."""

    answers: dict[tuple[str, int], tuple[int, str]] = {}
    clis: dict[int, tuple[str, str]] = {}  # pid: (program, start time)
    here = threading.local()  # the CLI above the thread that asks
    parent = staticmethod(os.getppid)

    @classmethod
    def getppid(cls):
        return getattr(cls.here, "cli", None) or cls.parent()

    @classmethod
    def above(cls):
        """The pids of the ancestors, which are the ones whose answers are kept."""
        listed = subprocess.run(["/bin/ps", "-axo", "pid=,ppid="], capture_output=True, text=True)
        parents = dict(map(int, line.split()) for line in listed.stdout.splitlines())
        pid, found = os.getpid(), set()
        while pid > 1 and pid not in found:
            found.add(pid)
            pid = parents.get(pid, 0)
        return found

    @classmethod
    def ps(cls, argv, real):
        """The answer to `ps -o <columns> -p <pid>`, or None for a process that may change."""
        if len(argv) != 5 or argv[1] != "-o" or argv[3] != "-p" or not argv[4].isdigit():
            return None
        columns, pid = argv[2], int(argv[4])
        if pid in cls.clis:
            program, started = cls.clis[pid]
            return 0, started if columns == "lstart=" else "%d %s" % (cls.parent(), program)
        if pid not in ANCESTORS:
            return None
        if (columns, pid) not in cls.answers:
            asked = real(
                argv,
                env=dict(os.environ, LC_ALL="C"),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            cls.answers[columns, pid] = (asked.communicate()[0], asked.returncode)[::-1]
        return cls.answers[columns, pid]


ANCESTORS = Processes.above()
PS = lib.PS_EXECUTABLE  # a test that puts its own in place of it is asked, not this


@contextmanager
def ps_in_process():
    """Every `ps` about this process's own ancestors is answered from what it said before."""
    real = subprocess.Popen

    def popen(argv, *args, **kwargs):
        if isinstance(argv, list) and argv[:1] == [PS]:
            answer = Processes.ps(argv, real)
            if answer is not None:
                return Answered(argv, *answer)
        return real(argv, *args, **kwargs)

    with mock.patch.object(subprocess, "Popen", popen):
        yield


@contextmanager
def hc_in_process(fake):
    """Every `hc` the code under test starts, bare or behind the `env -u` scrub, is answered in this process by the
    fake script at `fake`; any other program still starts for real. The process boundary has its own tests."""
    source = Path(fake).read_text().split("\n", 1)[1]  # the fake's body, without its shebang
    code = compile(source, str(fake), "exec")
    real = subprocess.Popen

    def popen(argv, *args, **kwargs):
        command = unwrap([str(a) for a in argv]) if isinstance(argv, (list, tuple)) else []
        if command[:1] and os.path.basename(command[0]) == "hc":
            text = kwargs.get("text") or kwargs.get("universal_newlines") or kwargs.get("encoding")
            return FakeHcProcess(["hc", *command[1:]], code, text)
        return real(argv, *args, **kwargs)

    with mock.patch.object(subprocess, "Popen", popen):
        yield


class Answered(FakeHcProcess):
    """A program whose answer is known."""

    def __init__(self, argv, code, out):
        self.args, self.pid, self.returncode, self.out, self.err = argv, 0, code, out, ""


class ServedCli:
    """What `FakeCli` is to `Session`: one CLI that several served sessions run under."""

    pids = itertools.count(10_000_000)  # above any real one

    def __init__(self, program="codex"):
        self.pid = next(self.pids)
        Processes.clis[self.pid] = (program, "started %d" % self.pid)

    def close(self):
        Processes.clis.pop(self.pid, None)


class ServedSession(Session):
    """The server's own loop in this process: its pipes, its thread per call and its cancellations, without
    starting a program. `new_cli` gives it a CLI of its own above it, as `Session` does."""

    def __init__(self, env, new_cli: "bool | ServedCli" = False):
        own = ServedCli() if new_cli is True else None  # it ends with this session
        cli = own or new_cli or None
        (asked, ask), (answered, answer) = os.pipe(), os.pipe()
        self.proc = Served(open(ask, "w"), open(answered), io.StringIO(), own)
        self.next_id = 0

        def serve():
            with open(asked) as stdin, open(answer, "w") as stdout:
                self.proc.returncode = mcp_server.serve(
                    stdin, stdout, dict(env, **{CLI: str(cli.pid if cli else "")})
                )

        self.proc.thread = threading.Thread(target=serve, daemon=True)
        self.proc.thread.start()


CLI = "HARNESS_CLI"


class Served:
    """What the tests use of the process a server would be."""

    thread: threading.Thread
    returncode = None

    def __init__(self, stdin, stdout, stderr, cli):
        self.stdin, self.stdout, self.stderr, self.cli = stdin, stdout, stderr, cli

    def wait(self, timeout=None):
        self.thread.join(timeout)
        if self.thread.is_alive():
            raise subprocess.TimeoutExpired("server", timeout or 0)
        if self.cli:
            self.cli.close()
        return self.returncode

    def poll(self):
        return self.returncode


def called_under_its_cli(name, arguments, env, ctx, *, real=mcp_server.call_tool):
    """One call of a served session, under the CLI that session was given."""
    Processes.here.cli = int(env.get(CLI) or 0)
    return real(name, arguments, {k: v for k, v in env.items() if k != CLI}, ctx)


TOML = 'name = "implementer"\ndeveloper_instructions = """\nCODEX IMPLEMENTER RULES\n"""\n'


def raw(name, parent, state="idle", app=None, *, address=None):
    status = {"app": app, "state": state} if app else state
    return json.dumps(
        {
            "address": address or ("t0" if parent is None else "t9"),
            "name": name,
            "parent": parent,
            "status": status,
            # This shell is an ancestor of in-process calls and server subprocesses alike.
            "pid": os.getppid(),
        }
    )


FIXTURES = Path(__file__).resolve().parent / "fixtures"


PROVIDERS = [
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "CLAUDE_CODE_AUTO_MODE_SERVER",
    "CLAUDE_CODE_AUTO_MODE_MODEL",
    "MINIMAX_API_KEY",
    "PI_API_KEY",
    "PI_PROVIDER",
    "PI_MODEL",
]


def scrub(keys):
    """The `env -u NAME...` prefix a built-in spawn runs under."""
    return ["env"] + [arg for key in sorted(keys) for arg in ("-u", key)]


def unwrap(argv):
    """The CLI argv after the built-in `env -u NAME...` scrub."""
    if argv[:1] != ["env"]:
        return argv
    i = 1
    while argv[i : i + 1] == ["-u"]:
        i += 2
    return argv[i:]


class ToolCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        (self.dir / "bin").mkdir()
        agents = self.dir / "home" / ".codex" / "agents"
        agents.mkdir(parents=True)
        (agents / "implementer.toml").write_text(TOML)
        self.log = self.dir / "log"
        self.log.write_text("")

    in_process = False  # `InProcessToolCase`: the request handling alone, without the server's loop

    def start(
        self, replies=None, env=None, new_cli: bool | FakeCli | ServedCli = False, process=False
    ):
        replies = dict(replies or {})
        replies.setdefault("get:t0", {"out": raw("lead", None)})
        replies.setdefault("get:t1", {"out": raw("worker", "t0", address="t1")})
        (self.dir / "replies").write_text(json.dumps(replies))
        hc = self.dir / "bin" / "hc"
        hc.write_text(
            FAKE
            % {
                "python": sys.executable,
                "log": str(self.log),
                "replies": str(self.dir / "replies"),
                "overlay": str(self.dir / "overlay"),
            }
        )
        hc.chmod(0o755)
        full = {
            "PATH": "%s:/usr/bin:/bin" % (self.dir / "bin"),
            "HOME": str(self.dir / "home"),
            "HC_TERMINAL_ID": "t0",
            "CODEX_THREAD_ID": "test-session",
        }
        full.update(env or {})
        # The server runs in this process. A test about its life, its real ancestry or a program that
        # hangs asks for the server process.
        if process or isinstance(new_cli, FakeCli) or (self.in_process and new_cli):
            session = Session(full, new_cli=new_cli)
        else:
            self.answer_in_process(hc, replies, full)
            session = InProcessSession(full) if self.in_process else ServedSession(full, new_cli)
        self.addCleanup(session.close)
        session.handshake()
        return session

    def answer_in_process(self, hc, replies, env):
        """No program per `hc` or `ps` call, and a launch is watched for less than the product's three
        seconds. A launch that runs the worker's program needs the real `hc`."""
        if self.answering:
            return
        self.answering = True
        window = mock.patch.object(worker_launch, "PROFILE_STARTUP_WINDOW_SECONDS", STARTUP_WINDOW)
        self.enterContext(window)
        self.enterContext(ps_in_process())
        if not replies.get("execute_profile"):
            self.enterContext(hc_in_process(hc))
        if not self.in_process:  # its calls run at once, so they share one environment
            self.enterContext(mock.patch.dict(os.environ, env, clear=True))
            self.enterContext(mock.patch.object(os, "getppid", Processes.getppid))
            self.enterContext(mock.patch.object(mcp_server, "call_tool", called_under_its_cli))

    answering = False

    def call(self, session, name, arguments):
        result = session.send("tools/call", {"name": name, "arguments": arguments})["result"]
        return result, result["content"][0]["text"]

    def runs(self, command=None):
        # A fake that runs right now may have written half of its line.
        whole = self.log.read_text().rpartition("\n")[0]
        calls = [json.loads(line) for line in whole.splitlines()]
        return [c for c in calls if command is None or c[0] == command]


class InProcessToolCase(ToolCase):
    """Tool decisions that need no server process of their own run in this one."""

    in_process = True
