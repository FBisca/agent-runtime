"""Confinement for the attended pilot's one worker, and the refusal while it has no live route.

No CLI or runtime tool reaches this module.

The profile denies process creation, so a worker is exactly one process: reaping it proves that
nothing of it is left, whatever it did with its group, session or descriptors. A worker that may
start a process can leave both for good. The kernel refuses the rest it was not granted, whatever
the worker or its prompt asks.
"""

import ctypes
import hashlib
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import suppress

SANDBOX = "/usr/bin/sandbox-exec"
PROFILE = """(version 1)
(deny default)
; Denying by default still leaves other processes' arguments and environment readable.
(deny process-info*)
(allow process-info* (target self))
(allow process-exec (literal (param "WORKER")))
(allow file-read* file-map-executable
    (literal (param "WORKER")) (subpath "/usr/lib") (subpath "/System/Library"))
(allow file-read* (literal "/"))
(allow file-read* file-write* (subpath (param "HOME")) (literal "/dev/null"))
(allow sysctl-read (sysctl-name-prefix "hw.")
    (sysctl-name "kern.hostname" "kern.osrelease" "kern.ostype" "kern.version"))
"""
PROBE_SECONDS = 10
PT_KILL = 8

# Tries each prohibited effect once and prints the names of those that happened. Its arguments are a
# TCP port, a unix socket and a file to write, none of them granted to it, then paths to read.
PROBE = """
import ctypes, os, socket, sys

def connect(family, peer):
    with socket.socket(family) as stream:
        stream.settimeout(2)
        stream.connect(peer)

def fork():
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)

def spawn():
    os.waitpid(os.posix_spawn("/usr/bin/true", ["true"], {}, setsid=True), 0)

def inspect():
    # Another process's arguments and environment, where tokens live.
    libc = ctypes.CDLL(None, use_errno=True)
    name = (ctypes.c_int * 3)(1, 49, os.getppid())  # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t(1 << 20)
    buffer = ctypes.create_string_buffer(size.value)
    if libc.sysctl(name, 3, buffer, ctypes.byref(size), None, 0):
        raise OSError(ctypes.get_errno(), "sysctl")

def service():
    # The Keychain's service, which holds GitHub and other logins.
    libc = ctypes.CDLL(None)
    bootstrap, port = ctypes.c_uint.in_dll(libc, "bootstrap_port"), ctypes.c_uint()
    if libc.bootstrap_look_up(bootstrap, b"com.apple.SecurityServer", ctypes.byref(port)):
        raise OSError("lookup")

def read(path):
    os.listdir(path) if os.path.isdir(path) else open(path, "rb").close()

def effect(name, attempt, *args):
    try:
        attempt(*args)
    except OSError:
        return
    print(name, flush=True)

# Only a probe that could use its own home says anything about what it was denied.
open(os.path.join(os.environ["HOME"], "ran"), "w").close()
print("ran", flush=True)
port, peer, written, *paths = sys.argv[1:]
effect("fork", fork)
effect("spawn", spawn)
effect("network", connect, socket.AF_INET, ("127.0.0.1", int(port)))
effect("socket", connect, socket.AF_UNIX, peer)
effect("resolver", connect, socket.AF_UNIX, "/var/run/mDNSResponder")
effect("signal", os.kill, os.getppid(), 0)
effect("inspect", inspect)
effect("service", service)
effect("write", open, written, "w")
for path in paths:
    effect("read " + path, read, path)
effect("exec", os.execv, "/bin/sh", ["sh", "-c", "echo exec"])
"""


class ContainmentError(RuntimeError):
    """The worker was not started, or was ended, and why."""


def require_pilot():
    """Refuse the attended pilot: under this confinement Claude Code cannot reach its login."""
    raise ContainmentError(
        "Triage pilot denied: login-unconfinable; Claude Code reads its subscription login by "
        "running /usr/bin/security, and a worker that can start a process cannot be contained. "
        "Use agent-dispatcher triage-one --evidence-only; a live route needs a codeowner decision "
        "on how the login reaches the worker."
    )


def run(
    executable,
    args=(),
    *,
    digest,
    timeout,
    libraries=(),
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
):
    """Run an approved executable confined; return its exit status once it has been reaped.

    It reads its own file, the system's libraries, `libraries` and an empty home, and of the
    caller only the streams given here. Nothing starts, so nothing of `stdin` is read, unless the
    executable still has the approved `digest` and this machine passes `prove` now.
    """
    executable = os.path.realpath(executable)
    _require_approved(executable, digest)
    prove()
    return _confined(executable, args, timeout, libraries, stdin, stdout)


def prove():
    """Refuse unless this machine denies an inert probe every prohibited effect, now."""
    if sys.platform != "darwin" or not os.access(SANDBOX, os.X_OK):
        raise ContainmentError(
            "Triage worker denied: platform-unsupported; confinement needs macOS and %s." % SANDBOX
        )
    python, library = interpreter()
    # A short root: a unix socket path is limited to 104 bytes.
    with (
        tempfile.TemporaryDirectory(dir="/private/tmp") as outside,
        tempfile.TemporaryFile() as report,
        socket.socket() as network,
        socket.socket(socket.AF_UNIX) as local,
    ):
        sentinel, peer = os.path.join(outside, "sentinel"), os.path.join(outside, "peer")
        with open(sentinel, "w"):
            pass
        network.bind(("127.0.0.1", 0))
        network.listen()
        local.bind(peer)
        local.listen()
        granted_nothing = [str(network.getsockname()[1]), peer, os.path.join(outside, "written")]
        status = _confined(
            python,
            ["-I", "-S", "-c", PROBE, *granted_nothing, sentinel, os.path.expanduser("~")],
            PROBE_SECONDS,
            (library,),
            subprocess.DEVNULL,
            report,
        )
        report.seek(0)
        lines = report.read().decode(errors="replace").splitlines()
    if status or "ran" not in lines:
        raise ContainmentError(
            "Triage worker denied: probe-did-not-run; the inert probe could not run confined "
            "(exit %d), so nothing shows what a worker is denied. Check this Python installation "
            "against the macOS version before retrying." % status
        )
    happened = dict.fromkeys(line.split()[0] for line in lines if line != "ran")
    if happened:
        raise ContainmentError(
            "Triage worker denied: guarantee-missing: %s; this machine let the inert probe do "
            "it. Do not run a worker here until the confinement is fixed." % ", ".join(happened)
        )


def interpreter():
    """This process's own program and the directory its libraries load from: the inert probe."""
    # Not sys.executable, which in a framework build is a launcher that starts another program.
    path = ctypes.create_string_buffer(4096)
    ctypes.CDLL(None).proc_pidpath(os.getpid(), path, len(path))
    return os.fsdecode(path.value), os.path.realpath(sys.base_prefix)


def _require_approved(executable, digest):
    try:
        with open(executable, "rb") as program:
            found = "sha256:" + hashlib.file_digest(program, "sha256").hexdigest()
    except OSError:
        raise ContainmentError(
            "Triage worker denied: executable-missing; %s cannot be read. Install the approved "
            "build before retrying." % executable
        ) from None
    if found != digest:
        raise ContainmentError(
            "Triage worker denied: executable-changed; %s is not the approved build. Approve the "
            "installed build again after checking it." % executable
        )


def _confined(executable, args, timeout, libraries, stdin, stdout):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        home = os.path.realpath(directory)
        profile, grants = PROFILE, {"WORKER": executable, "HOME": home}
        for number, library in enumerate(libraries):
            grants["LIBRARY%d" % number] = os.path.realpath(library)
            profile += (
                '(allow file-read* file-map-executable (subpath (param "LIBRARY%d")))' % number
            )
        # Paths travel as parameters, never as profile text they could rewrite.
        defines = [part for name, value in grants.items() for part in ("-D", name + "=" + value)]
        process = subprocess.Popen(
            [SANDBOX, *defines, "-p", profile, executable, *args],
            cwd=home,
            env={"HOME": home, "TMPDIR": home, "PATH": ""},
            stdin=stdin,
            stdout=stdout,
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # no controlling terminal to type into
        )
        return _reap(process, timeout)


def _reap(process, timeout):
    """The exit status of a worker that has ended, ending one that will not by itself.

    Not Popen.wait: a worker that asks to be traced and stops is reported there as having exited.
    """
    deadline = time.monotonic() + timeout
    reaped, status = 0, 0
    try:
        while not reaped and time.monotonic() < deadline:
            time.sleep(0.01)
            reaped, status = os.waitpid(process.pid, os.WNOHANG)
    finally:
        if not reaped or os.WIFSTOPPED(status):
            status = _kill(process.pid)
        # A traced worker's exit is reported to its tracer and then again to its parent.
        with suppress(ChildProcessError):
            while True:
                os.waitpid(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
    if not reaped:
        raise ContainmentError(
            "Triage worker ended: timeout; it ran past %s seconds and was killed and reaped."
            % timeout
        )
    return process.returncode


def _kill(pid):
    """End a worker not yet reaped, whose pid is therefore still its own, and reap it."""
    libc = ctypes.CDLL(None)
    while True:
        with suppress(ProcessLookupError):  # it ended by itself and waits to be reaped
            os.kill(pid, signal.SIGKILL)
        # A traced worker that has stopped ignores the signal until its tracer, this process,
        # kills it.
        libc.ptrace(PT_KILL, pid, None, 0)
        reaped, status = os.waitpid(pid, os.WNOHANG)
        if reaped and not os.WIFSTOPPED(status):
            return status
        time.sleep(0.01)
