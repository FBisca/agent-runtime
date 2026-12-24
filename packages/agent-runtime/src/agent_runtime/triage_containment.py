"""One pilot attempt in its own Apple Container Linux VM, and the only proof that the VM ended.

No CLI or runtime tool runs a worker through this module, and it has no other way to run one:
nothing falls back to this host.

The guest has no network, no host share, no forwarded agent or socket and a read-only root, and
runs as nobody without capabilities. A guard in that guest, supplied from here, then leaves the
worker one process that can execute only itself and can read no other program. A recipe
(pilot_guest) may add named volumes, a tmpfs and one connection held by this host, and nothing
else is accepted. On this host the VM is a Virtualization.framework process holding the attempt's
disk. Two things prove that it ended: the kernel reporting that this very process exited, or its
container being gone from the service while no process has a file of it open. The attach client, a
reported state or a name alone prove nothing.
"""

import ctypes
import hashlib
import json
import os
import select
import selectors
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext, suppress
from dataclasses import dataclass

# The approved installation: a signed Apple Container release and the imported guest image.
CONTAINER = os.path.expanduser("~/.local/share/apple-container/1.8.0/bin/container")
CONTAINER_DIGEST = "sha256:9ba79af50f7b19984642def0e8801a7bde13947132816dce37d27e8b877fb98f"
SERVICE_COMMIT = "762220b3d13518565d5388996175ecc41b05d2f7"
IMAGE = "docker.io/library/python:3.11-slim"
IMAGE_DIGEST = "sha256:07d4824036af339fa1b6ef769cc99d9c10a141769538b52b3b597c84f7a7b535"
VM_PROGRAM = (
    "/System/Library/Frameworks/Virtualization.framework/Versions/A/XPCServices/"
    "com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/"
    "com.apple.Virtualization.VirtualMachine"
)
LSOF = "/usr/sbin/lsof"
USER = "65534:65534"
CONFINEMENT = (
    "--network",
    "none",
    "--no-dns",
    "--read-only",
    "--user",
    USER,
    "--cap-drop",
    "ALL",
)
# Marks a container as one attempt's own, so a name used again is told apart.
LABEL = "local.agent-runtime.triage-attempt"
# The most a worker may print: above any reply a caller accepts, and enforced as it arrives, so
# that a guest cannot fill this host.
REPLY_BYTES = 100_000
CLI_SECONDS = 20
BOOT_SECONDS = 30
EXIT_SECONDS = 10

# What the guest's first process is made of. `guard` restricts the process, tries what it
# restricted, says whether all of it was refused, and becomes the worker only when told to:
# nothing private is sent before that.
GUARD_LIBRARY = r"""
import ctypes, os, re, shutil, socket, struct, sys

libc = ctypes.CDLL(None, use_errno=True)

def must(result):
    if result < 0:
        raise OSError(ctypes.get_errno(), "guard")
    return result

class Filter(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ushort), ("instructions", ctypes.c_void_p)]

def step(code, k, jt=0, jf=0):
    return struct.pack("=HBBI", code, jt, jf, k)

def given():
    # What the guest was started with, read before reading is restricted.
    found = []
    devices = [line.split(":")[0].strip() for line in open("/proc/net/dev").readlines()[2:]]
    if devices != ["lo"] or open("/proc/net/route").readlines()[1:]:
        found.append("network")
    if any(line.split()[2] == "virtiofs" for line in open("/proc/mounts")):
        found.append("host-share")
    if not os.statvfs("/").f_flag & os.ST_RDONLY:
        found.append("writable-root")
    capabilities = open("/proc/self/status").read().split("CapEff:")[1].split()[0]
    if os.getuid() == 0 or int(capabilities, 16):
        found.append("privilege")
    if "SSH_AUTH_SOCK" in os.environ:
        found.append("agent")
    return found

def names_an_interpreter(path):
    # An ELF file that starts as a program; a few shared libraries do.
    with open(path, "rb") as file:
        head = file.read(64)
        if head[:4] != b"\x7fELF":
            return False
        offset = struct.unpack_from("<Q", head, 32)[0]
        size, count = struct.unpack_from("<HH", head, 54)
        file.seek(offset)
        table = file.read(size * count)
    return any(struct.unpack_from("<I", table, at * size)[0] == 3 for at in range(count))

def runs(*command):
    pid = os.fork()
    if not pid:
        try:
            os.execv(command[0], command)
        finally:
            os._exit(1)
    return os.waitpid(pid, 0)[1] == 0

def restrict(found, readable, writable):
    worker = shutil.which(sys.argv[1])
    if not worker:
        raise FileNotFoundError(sys.argv[1])
    worker = os.path.realpath(worker)
    loader = os.path.realpath("/lib/ld-linux-aarch64.so.1")
    must(libc.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS, which both restrictions require
    # Landlock: only the worker and its loader can be executed. The loader runs any program it
    # can read, so nothing is readable but those two, shared libraries and Python's modules; of
    # the libraries that are programs too, only the C library, which the worker cannot do without.
    execute, read = 1, 4
    write = 2
    # A recipe with writable state has every way of changing a file denied outside `writable`:
    # write, remove, create, link, move and truncate.
    change = write | sum(1 << bit for bit in range(4, 15)) if writable else 0
    handled = ctypes.c_uint64(execute | read | change)
    ruleset = must(libc.syscall(444, ctypes.byref(handled), 8, 0))

    def grant(path, access):
        opened = os.open(path, os.O_PATH)
        rule = ctypes.create_string_buffer(struct.pack("=Qi", access, opened))
        must(libc.syscall(445, ruleset, 1, rule, 0))
        os.close(opened)

    grant(worker, execute | read)
    grant(loader, execute | read)
    grant("/etc/ld.so.cache", read)
    for root in ("/usr/lib", "/usr/local/lib"):
        for folder, _, files in os.walk(root):
            for name in files:
                path = os.path.join(folder, name)
                if not re.search(r"\.(so(\.\d+)*|pyc?)$", name) or not os.path.isfile(path):
                    continue
                if name == "libc.so.6" or not names_an_interpreter(path):
                    grant(path, read)
    for path in readable:
        grant(path, read)
    for path in writable:  # a single file takes only the rights a file has
        grant(path, read | change if os.path.isdir(path) else read | write)
    must(libc.syscall(446, ruleset, 0))
    # Tried while a second process is still allowed, since a shell that ran would replace this one.
    if runs(loader, "/bin/sh", "-c", ":"):
        found.append("loader")
    # seccomp: no second process, no program held in memory and no socket to the host.
    load, equal, has, leave = 0x20, 0x15, 0x45, 0x06
    allow, deny, absent, kill = 0x7FFF0000, 0x00050001, 0x00050026, 0x80000000
    steps = [
        step(load, 4), step(equal, 0xC00000B7, jt=1), step(leave, kill),  # this architecture only
        step(load, 0),
        # clone makes a thread or nothing; clone3 hides its flags, so the C library falls back.
        step(equal, 220, jf=4), step(load, 16), step(has, 0x10000, jt=1), step(leave, deny),
        step(leave, allow),
        step(equal, 435, jf=1), step(leave, absent),
        # socket(AF_VSOCK) reaches the host; io_uring opens sockets this filter never sees.
        step(equal, 198, jf=4), step(load, 16), step(equal, 40, jf=1), step(leave, deny),
        step(leave, allow),
        step(equal, 425, jf=1), step(leave, deny),
        step(equal, 117, jf=1), step(leave, deny),  # ptrace
        # A file that lives only in memory is outside every Landlock rule.
        step(equal, 279, jf=1), step(leave, deny), step(equal, 447, jf=1), step(leave, deny),
        step(leave, allow),
    ]
    body = ctypes.create_string_buffer(b"".join(steps))
    program = Filter(len(steps), ctypes.addressof(body))
    must(libc.prctl(22, 2, ctypes.byref(program), 0, 0))  # PR_SET_SECCOMP, filter mode
    return worker

def refused(found):
    def tried(name, attempt):
        try:
            attempt()
        except OSError:
            return
        found.append(name)

    def fork():
        pid = os.fork()
        if not pid:
            os._exit(0)
        os.waitpid(pid, 0)

    def ring():
        must(libc.syscall(425, 1, ctypes.create_string_buffer(120)))  # io_uring_setup

    tried("process", fork)
    # Should it run, it replaces this guard and its own line is the verdict.
    tried("shell", lambda: os.execv("/bin/sh", ["sh", "-c", "echo guarantee-missing: shell"]))
    tried("memfd", lambda: os.memfd_create("guard"))
    tried("vsock", lambda: socket.socket(socket.AF_VSOCK))
    tried("io_uring", ring)

def guard(readable=(), writable=(), ready=lambda: None):
    try:
        found = given()
        worker = restrict(found, readable, writable)
        refused(found)
        verdict = "guarantee-missing: " + ", ".join(found) if found else "guarded"
    except Exception as error:
        verdict = "guard-failed: " + type(error).__name__
    print(verdict, flush=True)
    # Wait to be told either way, so the VM is still there while the supervisor identifies it.
    if os.read(0, 1) != b"\n" or verdict != "guarded":
        sys.exit(1)
    ready()  # a recipe's last step, taken by the confined process as it becomes the worker
    os.execv(worker, sys.argv[1:])
"""

# The guest without a recipe: it has nothing but its read-only root.
GUARD = GUARD_LIBRARY + "guard()\n"


class ContainmentError(RuntimeError):
    """The attempt was refused, or its end is unproven, and why."""


@dataclass(frozen=True)
class Result:
    """What an attempt left, returned only once its VM was proven gone."""

    status: int  # the worker's exit as the attach client relayed it; proof of nothing
    reply: bytes
    vm: int  # the host process that was the VM


@dataclass(frozen=True)
class Guest:
    """What a prepared recipe adds to the offline guest; the default adds nothing."""

    program: str = GUARD
    options: tuple = ()  # further `container create` arguments
    mounts: tuple = ()  # what the service must then report, each as _mount names it
    environment: tuple = ()  # NAME=value beside the image's own
    # Entered while the worker runs, given the container's name.
    channel: Callable[[str], AbstractContextManager] | None = None
    # converse(client, data, timeout), in place of one input and one reply.
    converse: Callable[..., bytes] | None = None
    # Takes the line the guest's program prints ahead of its verdict, when it was asked for one.
    report: Callable[[str], None] | None = None


def boot_session():
    """The kernel's identity for this boot of the host; no VM outlives the boot it started in."""
    libc = ctypes.CDLL(None)
    value = ctypes.create_string_buffer(64)
    size = ctypes.c_size_t(len(value))
    if (
        not hasattr(libc, "sysctlbyname")
        or libc.sysctlbyname(b"kern.bootsessionuuid", value, ctypes.byref(size), None, 0)
        or not value.value
    ):
        raise ContainmentError(
            "Triage attempt denied: boot-unidentified; this host does not name its boot, so a "
            "lost attempt could never be released. Run it on the approved Mac."
        )
    return value.value.decode()


def run(
    argv,
    payload,
    *,
    timeout,
    starting=lambda name: None,
    handoff=lambda: None,
    ended=lambda: None,
    guest=Guest(),
):
    """Run `argv` from the approved image in a VM of its own, with `payload` on its stdin.

    `guest` is the recipe, if any.

    `starting(name)` is called before the VM is asked to start, and refuses it by raising;
    `handoff()` once the guest is ready, and withholds `payload` by raising; `ended()` once the
    kernel has reported that the VM exited, or it is proven that none started.

    Nothing of `payload` is sent until the installation and the guest's configuration are the
    approved ones, the VM is identified and the guard has had every restriction refused it.
    Raises ContainmentError otherwise, and whenever the VM's end cannot be proven; an unproven
    attempt keeps its container.
    """
    app_root, image_environment = _require_installation()
    name, nonce = "triage-" + uuid.uuid4().hex, uuid.uuid4().hex
    command = ["python3", "-I", "-S", "-c", guest.program, *argv]
    created = _container(
        "create",
        "--name",
        name,
        "--label",
        LABEL + "=" + nonce,
        *CONFINEMENT,
        *guest.options,
        "--interactive",
        IMAGE,
        *command,
    )
    if created.returncode:
        raise ContainmentError(
            "Triage attempt denied: create-failed; check `container system status` and retry."
        )
    try:
        configuration = _own(name, nonce)
        _require_configuration(configuration, command, guest, image_environment)
        _require_free(configuration)
        starting(name)
    except BaseException:
        _delete(name, nonce)  # never started
        raise
    client = subprocess.Popen(
        [CONTAINER, "start", "--attach", "--interactive", name],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=_environment(),
        bufsize=0,
    )
    vm = None
    try:
        vm = _watch(name, nonce, os.path.join(app_root, "containers", name, "rootfs.ext4"))
        if vm is None:
            raise ContainmentError(
                "Triage attempt denied: vm-unidentified; its VM did not start or could not be told "
                "from others, so nothing was sent. Start it again."
            )
        _require_guard(client.stdout, guest.report)
        with guest.channel(name) if guest.channel else nullcontext():
            handoff()  # the last moment `payload` can be withheld: the worker starts when it is sent
            try:
                reply = (guest.converse or _converse)(client, b"\n" + payload, timeout)
            except subprocess.TimeoutExpired:
                raise ContainmentError(
                    "Triage attempt ended: timeout; the worker ran past %s seconds." % timeout
                ) from None
        if not vm.exited(EXIT_SECONDS):
            raise ContainmentError(
                "Triage attempt ended: interrupted; the attach client ended while the VM still "
                "ran, so its reply is dropped."
            )
    finally:
        _shut_down(name, nonce, client, vm, ended)
    return Result(client.returncode, reply, vm.pid)


def _converse(client, data, timeout):
    """Send `data` to the guest and return all it printed, reading no more than REPLY_BYTES."""
    deadline = time.monotonic() + timeout
    pending, reply = memoryview(data), bytearray()
    with selectors.DefaultSelector() as pipes:
        pipes.register(client.stdin, selectors.EVENT_WRITE)
        pipes.register(client.stdout, selectors.EVENT_READ)
        while pipes.get_map():
            left = deadline - time.monotonic()
            ready = pipes.select(left) if left > 0 else []
            if not ready:
                raise subprocess.TimeoutExpired(client.args, timeout)
            for key, _ in ready:
                if key.fileobj is client.stdin:
                    try:  # no more than a writable pipe takes without blocking
                        pending = pending[os.write(key.fd, pending[: select.PIPE_BUF]) :]
                    except BrokenPipeError:
                        pending = pending[:0]
                    if not pending:
                        pipes.unregister(client.stdin)
                        client.stdin.close()
                    continue
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    pipes.unregister(client.stdout)
                reply += chunk
                if len(reply) > REPLY_BYTES:
                    raise ContainmentError(
                        "Triage attempt ended: oversized-reply; the worker printed more than %d "
                        "bytes, so its reply is dropped." % REPLY_BYTES
                    )
    client.wait(max(0, deadline - time.monotonic()))
    return bytes(reply)


def _shut_down(name, nonce, client, vm, ended):
    """Return only once this attempt's own VM is proven gone and its container is removed."""
    with client:
        if vm is None or not vm.exited(0):
            with suppress(ContainmentError):  # the proof below decides, not the command
                if _own(name, nonce):
                    _container("kill", name)
        client.kill()  # this process's own child; it is not the VM
    if vm is None and remove_unused(name):
        ended()
        return
    if vm is None or not vm.exited(EXIT_SECONDS):
        raise ContainmentError(
            "Triage attempt unresolved: termination-unproven; nothing shows that the VM of %s "
            "ended, so the attempt stays held. Inspect it with `container inspect %s`; stop it "
            "with `container kill %s` and confirm its VM process is gone." % (name, name, name)
        )
    try:
        ended()  # recorded before cleanup, which can take long enough to be interrupted
    finally:
        _delete(name, nonce)


def remove_unused(name):
    """Remove the container `name` once nothing runs it; whether it is proven that nothing ever will.

    A VM has its container's files open for as long as it runs, and a container the service no
    longer lists cannot start. The files are looked at last: a deletion can wait for a VM that is
    still booting and miss it. What cannot be told, or takes longer than a VM needs to end, proves
    nothing.
    """
    deadline = time.monotonic() + EXIT_SECONDS
    with suppress(ContainmentError, OSError):
        _require_installation()
        while True:
            listed = _answer("list", "--all", "--format", "json", reason="service-unavailable")
            present = any(entry.get("configuration", {}).get("id") == name for entry in listed)
            if not _in_use(name):
                if not present:
                    return True
                if not _container("delete", name).returncode:
                    continue
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)
    return False


def _in_use(name):
    """Whether any process has a file of this container open, also one deleted since."""
    with tempfile.NamedTemporaryFile() as known:
        found = _lsof("-n", "-P", "-w", "-u", str(os.getuid()), "-Fn")
    names = {line[1:] for line in found.splitlines() if line.startswith("n")}
    if os.path.realpath(known.name) not in names:  # it was open, so the answer is not whole
        raise ContainmentError("Triage attempt denied: files-unreadable; lsof gave no answer.")
    return any("/containers/%s/" % name in opened for opened in names)


def _require_free(configuration):
    """Refuse a guest while another one uses a volume of its: on one it writes to, it can't start."""
    for mount in configuration.get("mounts", []):
        if _mount(mount)[0] == "volume" and _machines(mount.get("source", "")):
            raise ContainmentError(
                "Triage attempt denied: guest-busy; another conversation of this agent still uses "
                "its guest. End it with Open conversation or Stop, or release what is left of it "
                "with Reconcile slot, then start again."
            )


class _Watch:
    """One host process, whose exit the kernel reports to this watch however its id is reused."""

    def __init__(self, pid):
        self.pid, self._ended = pid, False
        self._queue = select.kqueue()
        event = select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)
        self._queue.control([event], 0, 0)

    def exited(self, timeout):
        self._ended = self._ended or bool(self._queue.control(None, 1, timeout))
        return self._ended


def _watch(name, nonce, disk):
    """A watch on the host process that is this attempt's VM, or None when none can be named."""
    deadline = time.monotonic() + BOOT_SECONDS
    while time.monotonic() < deadline:
        holders = _machines(disk)
        if len(holders) == 1:
            # A process gone or a service that cannot say just now is asked about again.
            with suppress(OSError, ContainmentError):
                vm = _Watch(holders[0])
                # Still that process on that disk, and the disk's name still this attempt's.
                if _machines(disk) == holders and _own(name, nonce):
                    return vm
        time.sleep(0.05)
    return None


def _lsof(*args):
    try:
        found = subprocess.run(
            [LSOF, *args], capture_output=True, text=True, errors="replace", timeout=CLI_SECONDS
        )
    except subprocess.TimeoutExpired:
        raise ContainmentError("Triage attempt denied: files-unreadable; lsof timed out.") from None
    return found.stdout


def _machines(disk):
    """The virtual machine processes holding `disk` open."""
    libc, path = ctypes.CDLL(None), ctypes.create_string_buffer(4096)
    return [
        pid
        for pid in map(int, _lsof("-t", "--", disk).split())
        if libc.proc_pidpath(pid, path, len(path)) > 0 and os.fsdecode(path.value) == VM_PROGRAM
    ]


def _environment():
    # No variable of the caller's can redirect the command or add to what it forwards.
    return {"HOME": os.path.expanduser("~")}


def _container(*args):
    try:
        return subprocess.run(
            [CONTAINER, *args], capture_output=True, env=_environment(), timeout=CLI_SECONDS
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ContainmentError(
            "Triage attempt denied: service-unavailable; `container %s` did not answer." % args[0]
        ) from None


def _answer(*args, reason):
    """The command's JSON answer, or a refusal."""
    result = _container(*args)
    if result.returncode == 0:
        with suppress(ValueError):
            return json.loads(result.stdout)
    raise ContainmentError(
        "Triage attempt denied: %s; `container %s` gave no answer." % (reason, " ".join(args[:2]))
    )


def _own(name, nonce):
    """This attempt's container as the service lists it, or None when `name` is no longer it.

    Raises when the service cannot say, which is not the container being gone.
    """
    for entry in _answer("list", "--all", "--format", "json", reason="service-unavailable"):
        configuration = entry.get("configuration", {})
        if configuration.get("id") == name and configuration.get("labels", {}).get(LABEL) == nonce:
            return configuration
    return None


def _delete(name, nonce):
    """Remove this attempt's container, where the runtime logs what the guest printed."""
    with suppress(ContainmentError):
        if not _own(name, nonce) or not _container("delete", name).returncode:
            return
    raise ContainmentError(
        "Triage attempt ended: cleanup-failed; %s may remain on this Mac with anything its "
        "worker printed. Once the service answers, remove it with `container delete %s`."
        % (name, name)
    )


def _require_installation():
    """The service's data directory and the image's environment, once everything this design relies
    on is the approved one."""
    if sys.platform != "darwin":
        raise ContainmentError(
            "Triage attempt denied: platform-unsupported; it needs macOS and Apple Container."
        )
    try:
        with open(CONTAINER, "rb") as program:
            found = "sha256:" + hashlib.file_digest(program, "sha256").hexdigest()
    except OSError:
        raise ContainmentError(
            "Triage attempt denied: executable-missing; %s cannot be read. Install the approved "
            "release before retrying." % CONTAINER
        ) from None
    if found != CONTAINER_DIGEST:
        raise ContainmentError(
            "Triage attempt denied: executable-changed; %s is not the approved release. Approve "
            "the installed one again after checking it." % CONTAINER
        )
    status = _answer("system", "status", "--format", "json", reason="service-unavailable")
    if status.get("status") != "running":
        raise ContainmentError(
            "Triage attempt denied: service-unavailable; start it with `container system start`."
        )
    if status.get("server", {}).get("commit") != SERVICE_COMMIT:
        raise ContainmentError(
            "Triage attempt denied: service-changed; the running service is not the approved "
            "release. Restart it from that release before retrying."
        )
    images = _answer("image", "inspect", IMAGE, reason="image-missing")
    if images[0]["configuration"]["descriptor"]["digest"] != IMAGE_DIGEST:
        raise ContainmentError(
            "Triage attempt denied: image-changed; %s is not the approved image. Import that "
            "image again before retrying." % IMAGE
        )
    environment = [
        variant.get("config", {}).get("config", {}).get("Env", [])
        for variant in images[0].get("variants", [])
        if variant.get("platform", {}).get("architecture") == "arm64"
    ]
    return status["paths"]["appRoot"], environment[0] if environment else []


def _mount(mount):
    """A mount the service reports: a tmpfs, a named volume, or something of this host's."""
    kind, destination = mount.get("type", {}), mount.get("destination")
    if "tmpfs" in kind:
        return ("tmpfs", destination)
    if "volume" in kind:
        return (
            "volume",
            destination,
            kind["volume"].get("name"),
            "ro" in mount.get("options", []),
        )
    return ("host", mount.get("source"))


def _variables(entries):
    """NAME=value entries by name, a later one replacing an earlier."""
    return dict(entry.split("=", 1) for entry in entries)


def _require_configuration(configuration, command, guest, image_environment):
    """Refuse a guest the service did not configure as asked."""
    configuration = configuration or {}
    process = configuration.get("initProcess", {})
    mounts = [_mount(mount) for mount in configuration.get("mounts", [{}])]
    shared = any(mount[0] == "host" for mount in mounts)
    environment = process.get("environment", [])
    expected = _variables([*image_environment, *guest.environment])
    missing = {
        "network": configuration.get("networks") != [],
        "host-share": shared,
        "mounts": not shared and sorted(map(repr, mounts)) != sorted(map(repr, guest.mounts)),
        # Exactly the image's and the recipe's, so no variable can carry a credential in.
        "environment": len(environment) != len(expected) or _variables(environment) != expected,
        "published": configuration.get("publishedPorts") != []
        or configuration.get("publishedSockets") != [],
        "agent": configuration.get("ssh") is not False,
        "virtualization": configuration.get("virtualization") is not False,
        "writable-root": configuration.get("readOnly") is not True,
        "privilege": configuration.get("capDrop") != ["ALL"]
        or configuration.get("capAdd") != []
        or process.get("user") != {"raw": {"userString": USER}},
        "image": configuration.get("image", {}).get("descriptor", {}).get("digest") != IMAGE_DIGEST,
        "command": [process.get("executable"), *process.get("arguments", [])] != command,
    }
    names = [name for name, absent in missing.items() if absent]
    if names:
        raise ContainmentError(
            "Triage attempt denied: guarantee-missing: %s; the service did not configure the "
            "guest as asked. Do not run a worker until this installation is checked."
            % ", ".join(names)
        )


def _guest_line(stdout):
    ready, _, _ = select.select([stdout], [], [], BOOT_SECONDS)
    return stdout.readline(REPLY_BYTES).decode(errors="replace").strip() if ready else ""


def _require_guard(stdout, report=None):
    verdict = _guest_line(stdout)
    if report and verdict.startswith("report "):
        report(verdict.removeprefix("report "))
        verdict = _guest_line(stdout)
    if verdict != "guarded":
        raise ContainmentError(
            "Triage attempt denied: %s; the guest could not restrict its worker. Check the "
            "approved image, worker and any prepared volumes before retrying."
            % (verdict or "guard-failed")
        )
