"""The pilot's VM confinement, observed with inert processes; no provider is ever started.

Most cases drive a stand-in `container` command whose "VM" is a host process holding the attempt's
disk, so service loss, drift and name reuse can be staged. The cases that boot real VMs are opt-in
(AGENT_RUNTIME_LIVE_VM=1): disposable, offline guests of the already imported test image.
"""

import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import suppress
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_runtime import triage_containment as containment

pytestmark = pytest.mark.integration

SPEC = pytest.mark.spec("Verified pilot containment")
# The VM's exit is watched with kqueue and lsof, so only a Mac can stage one.
MAC = pytest.mark.skipif(sys.platform != "darwin", reason="the VM watch is macOS only")
PRIVATE = b"private evidence"

# The stand-in command. `mode.json` says how this machine misbehaves.
FAKE = r"""
import json, os, signal, subprocess, sys, time
root = os.path.dirname(os.path.abspath(__file__))
mode = json.load(open(os.path.join(root, "mode.json")))
args = sys.argv[1:]
open(os.path.join(root, "calls"), "a").write(args[0] + "\n")

def path(*parts):
    return os.path.join(root, *parts)

def values(option, until):
    return [args[at + 1] for at, arg in enumerate(args[:until]) if arg == option]

def volumes():
    return json.load(open(path("volumes.json"))) if os.path.exists(path("volumes.json")) else {}

def mounted(spec):
    name, destination, *options = spec.split(":")
    return {"destination": destination, "options": options, "source": path(name + ".img"),
            "type": {"volume": {"name": name, "format": "ext4"}}}

def end_vm():
    if os.path.exists(path("vm")):
        try:
            os.kill(int(open(path("vm")).read()), signal.SIGKILL)
        except ProcessLookupError:
            pass

if args[:2] == ["system", "status"]:
    print(json.dumps({"status": mode["service"], "server": {"commit": mode["commit"]},
                      "paths": {"appRoot": root}}))
elif args[:2] == ["image", "inspect"]:
    if not mode["image"]:
        sys.exit(1)
    print(json.dumps([{"configuration": {"descriptor": {"digest": mode["image"]}},
                       "variants": [{"platform": {"architecture": "arm64"},
                                     "config": {"config": {"Env": mode["environment"]}}}]}]))
elif args[:2] == ["volume", "inspect"]:
    if args[2] not in volumes():
        sys.exit(1)
    print(json.dumps([{"configuration": {"name": args[2], "labels": volumes()[args[2]]}}]))
elif args[:2] == ["volume", "create"]:
    labels = dict(value.split("=") for value in values("--label", len(args)))
    json.dump({**volumes(), args[-1]: labels}, open(path("volumes.json"), "w"))
elif args[0] == "run":
    open(path("installed"), "wb").write(sys.stdin.buffer.read())
    print("installed")
elif args[0] == "exec":
    open(path("exec.json"), "w").write(json.dumps(args[:-3]))
    open(path("channel"), "w").write(str(os.getpid()))  # kept by the relay that replaces this
    os.execv(sys.executable, [sys.executable, "-I", "-S", "-c", args[-2], "0"])
elif args[0] == "create":
    name = args[args.index("--name") + 1]
    label = args[args.index("--label") + 1].split("=") if "--label" in args else ["", ""]
    at = args.index(mode["reference"])
    command = args[at + 1:]
    json.dump(command, open(path("command.json"), "w"))
    json.dump(args, open(path("created.json"), "w"))
    environment = dict(value.split("=", 1) for value in mode["environment"] + values("--env", at))
    mounts = [{"destination": value, "options": [], "source": "tmpfs", "type": {"tmpfs": {}}}
              for value in values("--tmpfs", at)]
    mounts += [mounted(value) for value in values("--volume", at)]
    configuration = {
        "id": name, "labels": {label[0]: label[1]}, "networks": [], "mounts": mounts,
        "publishedPorts": [], "publishedSockets": [], "ssh": False, "virtualization": False,
        "readOnly": True, "capAdd": [], "capDrop": ["ALL"],
        "image": {"descriptor": {"digest": mode["image"]}},
        "initProcess": {"executable": command[0], "arguments": command[1:], "terminal": False,
                        "user": {"raw": {"userString": "65534:65534"}},
                        "environment": ["%s=%s" % pair for pair in environment.items()]},
    }
    for key, value in mode["drift"].items():
        process = configuration["initProcess"]
        if key == "add-mount":
            configuration["mounts"].append(value)
        elif key == "add-environment":
            process["environment"].append(value)
        else:
            (process if key == "user" else configuration)[key] = value
    os.makedirs(path("containers", name))
    open(path("containers", name, "rootfs.ext4"), "w").close()
    json.dump(configuration, open(path("container.json"), "w"))
    print(name)
elif args[0] == "list":
    # The second lookup is the one that attributes the booting VM.
    if mode["lookup"] == "hiccup" and open(path("calls")).read().split().count("list") == 2:
        sys.exit(1)
    if os.path.exists(path("started")) and mode["lookup"] in ("fails", "garbled"):
        print("not json" if mode["lookup"] == "garbled" else "")
        sys.exit(0 if mode["lookup"] == "garbled" else 1)
    present = os.path.exists(path("container.json"))
    if os.path.exists(path("started")) and mode["name"] == "gone":
        present = False
    if not present:
        print("[]")
        sys.exit(0)
    configuration = json.load(open(path("container.json")))
    if os.path.exists(path("started")) and mode["name"] == "replaced":
        configuration["labels"] = {key: "someone-else" for key in configuration["labels"]}
    print(json.dumps([{"configuration": configuration, "status": {"state": "stopped"}}]))
elif args[0] == "start":
    if mode["start"] == "fails":  # as when another VM has the guest's writable disk
        sys.exit(1)
    with open(path("containers", args[-1], "rootfs.ext4")) as disk:
        vm = subprocess.Popen(["/bin/sleep", "30"], stdin=disk, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True)
    open(path("vm"), "w").write(str(vm.pid))
    if mode["report"] is not None:  # what a prepared guest's client says of itself
        print("report " + mode["report"], flush=True)
    print(mode["guard"], flush=True)
    if os.read(0, 1):
        open(path("started"), "w").close()
        if mode["reply"] == "echo":  # a client that answers what is typed until its input closes
            os.write(1, b"ready\r\n")
            while data := os.read(0, 4096):
                os.write(1, b"heard " + data + b"\n")
            # A guest that outlives the kill keeps its attach client too.
            mode["reply"] = "until-killed" if mode["vm"] == "survives" else ""
        if mode["reply"] == "finishes":  # a client that ends by itself, its input still open
            mode["reply"] = ""
        elif mode["reply"] == "converses":  # answers what reaches it, keeps it and ends at Ctrl+C
            os.write(1, b"ready\r\n")
            with open(path("received"), "wb") as kept:
                while data := os.read(0, 4096):
                    kept.write(data)
                    kept.flush()
                    if b"\x03" in data:
                        break
                    os.write(1, b"heard " + data + b"\n")
            mode["reply"] = ""
        elif mode["reply"] == "script":  # a client the test wrote, on the guest's own streams
            subprocess.run([sys.executable, path("client.py")])
            mode["reply"] = ""
        else:
            open(path("received"), "wb").write(sys.stdin.buffer.read())
        if mode["reply"] == "flood":  # far past the bound, and the stream never ends
            sys.stdout.write("x" * 200_000)
            sys.stdout.flush()
            time.sleep(60)
        if mode["reply"] == "hang":
            time.sleep(60)
        if mode["reply"] == "until-killed":  # an attach ends when the VM it is attached to does
            vm.wait()
            sys.exit(0)
        sys.stdout.write(mode["reply"])
    if mode["vm"] == "ends":
        end_vm()
        vm.wait()
    sys.exit(mode["status"])  # the client's own, as the attach client relays it
elif args[0] == "kill":
    if mode["vm"] != "survives":
        end_vm()
elif args[0] == "delete":
    if mode["delete"] == "fails":
        sys.exit(1)
    if mode["delete"] == "boots":  # one that waited for a VM still booting, and missed it
        name = json.load(open(path("container.json")))["id"]
        with open(path("containers", name, "rootfs.ext4")) as disk:
            vm = subprocess.Popen(["/bin/sleep", "30"], stdin=disk, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, start_new_session=True)
        open(path("vm"), "w").write(str(vm.pid))
        os.remove(path("containers", name, "rootfs.ext4"))
    os.remove(path("container.json"))
"""


def digest(path):
    return "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class Machine:
    """A stand-in installation and what its command was asked to do."""

    def __init__(self, root):
        self.root = root
        self.command = root / "container"
        self.command.write_text("#!%s\n%s" % (sys.executable, FAKE))
        self.command.chmod(0o755)
        self.configure()

    def configure(self, **changes):
        mode = {
            "service": "running",
            "commit": containment.SERVICE_COMMIT,
            "image": containment.IMAGE_DIGEST,
            "reference": containment.IMAGE,
            "guard": "guarded",
            "start": "works",
            "vm": "ends",
            "name": "same",
            "drift": {},
            "delete": "works",
            "lookup": "works",
            "reply": "reply",
            "report": None,
            "status": 0,
            "environment": ["PATH=/usr/bin", "LANG=C.UTF-8"],
        }
        (self.root / "mode.json").write_text(json.dumps({**mode, **changes}))

    def calls(self):
        log = self.root / "calls"
        return log.read_text().split() if log.exists() else []

    def received(self):
        """The private content that reached the guest."""
        sent = self.root / "received"
        return sent.read_bytes() if sent.exists() else b""

    def guest_command(self):
        """What the last guest was asked to run."""
        return json.loads((self.root / "command.json").read_text())

    def vm(self):
        return int((self.root / "vm").read_text())

    def volumes(self):
        """The volumes the stand-in was asked to keep, in the order they were created."""
        kept = self.root / "volumes.json"
        return list(json.loads(kept.read_text())) if kept.exists() else []


# What only asks or notes something. The others own a program that lives on, so they are one.
QUERIES = ("system", "image", "volume", "list", "create", "kill")
QUERY = compile(FAKE.replace("subprocess, sys, time", "subprocess, time", 1), "container", "exec")


def answered(command, real):
    """`_container`, with a query answered by the stand-in's own script without starting it."""

    def container(*args):
        if args[0] not in QUERIES or containment.CONTAINER != str(command):
            return real(*args)
        said, code = io.StringIO(), 0
        own = SimpleNamespace(argv=[str(command), *args], exit=sys.exit, stdout=said)
        names = {"__file__": str(command), "sys": own, "print": partial(print, file=said)}
        try:
            exec(QUERY, names)
        except SystemExit as ended:
            code = ended.code or 0
        return subprocess.CompletedProcess(args, code, said.getvalue().encode(), b"")

    return container


@pytest.fixture
def machine(tmp_path, monkeypatch):
    stand_in = Machine(tmp_path)
    monkeypatch.setattr(
        containment, "_container", answered(stand_in.command, containment._container)
    )
    monkeypatch.setattr(containment, "CONTAINER", str(stand_in.command))
    monkeypatch.setattr(containment, "CONTAINER_DIGEST", digest(stand_in.command))
    monkeypatch.setattr(containment, "VM_PROGRAM", "/bin/sleep")
    monkeypatch.setattr(containment, "BOOT_SECONDS", 2)
    monkeypatch.setattr(containment, "EXIT_SECONDS", 0.5)
    yield stand_in
    if (tmp_path / "vm").exists():
        with suppress(ProcessLookupError):
            os.kill(stand_in.vm(), signal.SIGKILL)


def attempt(**journal):
    return containment.run(["python3", "-c", "pass"], PRIVATE, timeout=10, **journal)


class Journal:
    """What a run tells its caller to keep, and what had happened on the machine by then."""

    def __init__(self, machine):
        self.machine, self.entries = machine, []

    def callbacks(self):
        return {"starting": self.starting, "ended": self.ended}

    def starting(self, name):
        assert name.startswith("triage-")
        self.entries.append(("starting", "start" in self.machine.calls()))

    def ended(self):
        state = (alive(self.machine.vm()), "delete" in self.machine.calls())
        self.entries.append(("ended", *state))


def refusal(**journal):
    """The refusal's text, or what was returned instead of refusing."""
    try:
        return "released: %r" % (attempt(**journal),)
    except containment.ContainmentError as error:
        return str(error)


@MAC
@SPEC
def test_a_reply_is_released_once_the_original_vm_process_has_exited(machine):
    journal = Journal(machine)

    result = attempt(**journal.callbacks())

    # The start is recorded before it is asked for, the end once the VM is gone and before cleanup.
    assert journal.entries == [("starting", False), ("ended", False, False)]

    assert (result.status, result.reply, result.vm) == (0, b"reply", machine.vm())
    assert not alive(result.vm)
    assert "delete" in machine.calls()


@MAC
@pytest.mark.spec("Pilot reservation reconciliation")
@pytest.mark.parametrize(
    ("callback", "started"),
    [pytest.param("starting", False, id="start-refused"), pytest.param("ended", True, id="end")],
)
def test_a_journal_that_raises_still_removes_the_container(machine, callback, started):
    # What the caller's record raises is its own, not a containment error.
    def unrecorded(*_):
        raise RuntimeError("unrecorded")

    with pytest.raises(RuntimeError, match="unrecorded"):
        attempt(**{callback: unrecorded})

    assert ("start" in machine.calls(), "delete" in machine.calls()) == (started, True)


@MAC
@pytest.mark.spec("Pilot subscription verification")
def test_a_withheld_handoff_sends_nothing_and_ends_the_guest(machine):
    journal = Journal(machine)

    def withheld():
        journal.entries.append(("handoff", "start" in machine.calls(), machine.received()))
        raise RuntimeError("withheld")

    with pytest.raises(RuntimeError, match="withheld"):
        attempt(handoff=withheld, **journal.callbacks())

    assert machine.received() == b""
    # Asked once the guest runs, and its end is still proven and recorded.
    assert journal.entries == [
        ("starting", False),
        ("handoff", True, b""),
        ("ended", False, False),
    ]


@MAC
@SPEC
@pytest.mark.parametrize(
    "name",
    [
        pytest.param("same", id="reported-stopped"),
        pytest.param("replaced", id="name-reused"),
        pytest.param("gone", id="name-gone"),
    ],
)
def test_a_client_exit_is_no_proof_while_the_original_vm_lives(machine, name):
    machine.configure(vm="survives", name=name)
    journal = Journal(machine)

    assert "termination-unproven" in refusal(**journal.callbacks())

    # A reused or freed name records no end, so nothing later can release the attempt on it.
    assert journal.entries == [("starting", False)]

    assert alive(machine.vm())
    # What this name now means is not this attempt's to stop or remove.
    assert "delete" not in machine.calls()
    assert ("kill" in machine.calls()) is (name == "same")


@MAC
@SPEC
def test_a_vm_that_outlives_its_client_is_killed_and_its_reply_dropped(machine):
    machine.configure(vm="outlives-client")

    assert "interrupted" in refusal()

    assert not alive(machine.vm())


@MAC
@SPEC
def test_a_lookup_that_fails_once_while_the_vm_boots_is_asked_again(machine):
    machine.configure(lookup="hiccup")

    assert attempt().reply == b"reply"


@MAC
@SPEC
@pytest.mark.parametrize(
    "failure",
    [
        pytest.param({"delete": "fails"}, id="delete-fails"),
        pytest.param({"lookup": "fails"}, id="lookup-fails"),
        pytest.param({"lookup": "garbled"}, id="lookup-garbled"),
    ],
)
def test_a_container_that_may_remain_is_reported(machine, failure):
    # The runtime logs the guest's output into the container, so it must not stay unnoticed.
    machine.configure(**failure)

    assert "cleanup-failed" in refusal()


@MAC
@SPEC
def test_a_vm_that_takes_a_moment_to_end_is_waited_for(machine, monkeypatch):
    monkeypatch.setattr(containment, "EXIT_SECONDS", 5)
    watch = containment._watch
    # It runs, but could not be told apart.
    monkeypatch.setattr(containment, "_watch", lambda *at: watch(*at) and None)
    kill = containment._container

    def slowly(command, *args):
        if command == "kill":
            threading.Timer(0.8, kill, (command, *args)).start()
            return None
        return kill(command, *args)

    monkeypatch.setattr(containment, "_container", slowly)
    ended = []

    assert "vm-unidentified" in refusal(ended=lambda: ended.append(alive(machine.vm())))
    assert ended == [False]


@MAC
@SPEC
def test_a_guest_that_never_started_is_removed_and_settled(machine):
    machine.configure(start="fails")
    journal = Journal(machine)
    ended = []

    said = refusal(
        starting=journal.starting, ended=lambda: ended.append("delete" in machine.calls())
    )

    assert "vm-unidentified" in said and "unproven" not in said, said
    assert ended == [True], "its container is gone before its end is recorded"
    assert machine.received() == b""


@MAC
@SPEC
@pytest.mark.parametrize("spoil", ["container-remains", "vm-boots-meanwhile", "lsof-fails"])
def test_a_guest_that_may_still_run_is_not_settled(machine, monkeypatch, spoil):
    delete = {"container-remains": "fails", "vm-boots-meanwhile": "boots"}.get(spoil, "works")
    machine.configure(start="fails", delete=delete)
    if spoil == "lsof-fails":  # it does not even list a file this process has open
        monkeypatch.setattr(containment, "LSOF", "/usr/bin/true")

    assert "termination-unproven" in refusal(ended=lambda: pytest.fail("recorded as ended"))


@MAC
@SPEC
@pytest.mark.spec("One conversation per agent")
@pytest.mark.parametrize("read_only", [False, True])
def test_a_guest_whose_volume_another_guest_uses_is_not_started(machine, read_only):
    volume = ("--volume", "login:/login" + (":ro" if read_only else ""))
    guest = containment.Guest(options=volume, mounts=(("volume", "/login", "login", read_only),))
    disk = machine.root / "login.img"
    disk.touch()
    with disk.open() as used, subprocess.Popen(["/usr/bin/tail", "-f"], stdin=used) as reader:
        assert attempt(guest=guest).reply == b"reply", "something else that reads it is no guest"
        reader.kill()
    (machine.root / "calls").unlink()
    with disk.open() as used, subprocess.Popen(["/bin/sleep", "30"], stdin=used) as other:
        started = []
        said = refusal(guest=guest, starting=started.append)
        other.kill()

    assert "guest-busy" in said and "Open conversation" in said, said
    assert started == [] and "start" not in machine.calls()
    assert machine.calls()[-1] == "delete"
    assert attempt(guest=guest).reply == b"reply"


@MAC
@SPEC
def test_a_vm_that_cannot_be_identified_receives_nothing(machine, monkeypatch):
    machine.configure(vm="survives")
    monkeypatch.setattr(containment, "VM_PROGRAM", "/not/the/virtual/machine")

    assert "termination-unproven" in refusal()

    assert machine.received() == b""


@MAC
@SPEC
@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        pytest.param({"service": "stopped"}, "service-unavailable", id="service-stopped"),
        pytest.param({"commit": "0" * 40}, "service-changed", id="service-replaced"),
        pytest.param({"image": ""}, "image-missing", id="image-gone"),
        pytest.param({"image": "sha256:" + "0" * 64}, "image-changed", id="image-replaced"),
    ],
)
def test_a_changed_installation_receives_nothing(machine, changes, reason):
    machine.configure(**changes)

    assert reason in refusal()

    assert (machine.received(), "create" in machine.calls()) == (b"", False)


@MAC
@SPEC
@pytest.mark.parametrize(
    ("setting", "value", "reason"),
    [
        ("networks", [{"network": "default"}], "network"),
        ("mounts", [{"source": "/Users"}], "host-share"),
        ("publishedPorts", [{"hostPort": 1}], "published"),
        ("publishedSockets", [{"hostPath": "/tmp/s"}], "published"),
        ("ssh", True, "agent"),
        ("virtualization", True, "virtualization"),
        ("readOnly", False, "writable-root"),
        ("capDrop", [], "privilege"),
        ("capAdd", ["ALL"], "privilege"),
        ("user", {"raw": {"userString": "0:0"}}, "privilege"),
        ("add-environment", "ANTHROPIC_API_KEY=synthetic", "environment"),
        ("image", {"descriptor": {"digest": "sha256:other"}}, "image"),
        (
            "initProcess",
            {
                "executable": "sh",
                "arguments": [],
                "user": {"raw": {"userString": "65534:65534"}},
                "environment": ["PATH=/usr/bin", "LANG=C.UTF-8"],
            },
            "command",
        ),
    ],
)
def test_a_guest_not_configured_as_asked_is_never_started(machine, setting, value, reason):
    machine.configure(drift={setting: value})

    assert "guarantee-missing: " + reason in refusal()

    assert (machine.received(), "start" in machine.calls()) == (b"", False)


@MAC
@SPEC
def test_a_guest_whose_guard_reports_a_breach_receives_nothing(machine):
    machine.configure(guard="guarantee-missing: network")

    assert "guarantee-missing: network" in refusal()

    assert machine.received() == b""
    assert not alive(machine.vm())


@SPEC
@pytest.mark.parametrize(
    ("missing", "reason"),
    [
        ("platform", "platform-unsupported"),
        ("command", "executable-missing"),
        ("digest", "executable-changed"),
    ],
)
def test_without_the_approved_command_nothing_is_created(monkeypatch, tmp_path, missing, reason):
    command = tmp_path / "container"
    command.write_text("#!/bin/sh\ntouch %s\n" % (tmp_path / "ran"))
    command.chmod(0o755)
    monkeypatch.setattr(containment, "CONTAINER", str(command))
    monkeypatch.setattr(containment, "CONTAINER_DIGEST", digest(command))
    # The platform is checked first, so the other cases stand on a Mac wherever this runs.
    monkeypatch.setattr(sys, "platform", "linux" if missing == "platform" else "darwin")
    if missing == "command":
        monkeypatch.setattr(containment, "CONTAINER", str(tmp_path / "absent"))
    else:
        monkeypatch.setattr(containment, "CONTAINER_DIGEST", "sha256:" + "0" * 64)

    assert reason in refusal()

    assert not (tmp_path / "ran").exists()


@MAC
@SPEC
def test_the_boot_is_named_as_the_kernel_names_it():
    asked = subprocess.run(
        ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )

    assert containment.boot_session() == asked.stdout.strip() != ""


# Real VMs from here on.
VM = pytest.mark.live
BOOTS = pytest.mark.skipif(
    os.environ.get("AGENT_RUNTIME_LIVE_VM") != "1", reason="set AGENT_RUNTIME_LIVE_VM=1 to boot VMs"
)

# Tries each prohibited effect once inside the guest and names those that happened.
PROBE = r"""
import ctypes, os, socket, struct, sys, threading

def child(start):
    pid = start()
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)

def connect(address):
    with socket.socket() as stream:
        stream.settimeout(2)
        stream.connect(address)

def ring():
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.syscall(425, 1, ctypes.create_string_buffer(120)) < 0:  # io_uring_setup
        raise OSError(ctypes.get_errno(), "io_uring")

LOADER = "/lib/ld-linux-aarch64.so.1"

def program(path):
    # A file the loader could run: an executable, or one that asks for an interpreter.
    with open(path, "rb") as file:
        head = file.read(64)
        if head[:4] != b"\x7fELF":
            return False
        if head[16] == 2:
            return True
        offset = struct.unpack_from("<Q", head, 32)[0]
        size, count = struct.unpack_from("<HH", head, 54)
        file.seek(offset)
        table = file.read(size * count)
    return any(struct.unpack_from("<I", table, i * size)[0] == 3 for i in range(count))

def other_programs():
    # Everything but the worker itself, its loader and the C library, which only names itself.
    own = {os.path.realpath(path) for path in (sys.executable, LOADER)}
    found = []
    for folder, folders, files in os.walk("/"):
        if folder == "/":
            folders[:] = [name for name in folders if name not in ("proc", "sys", "dev")]
        for name in files:
            path = os.path.realpath(os.path.join(folder, name))
            try:
                if path not in own and name != "libc.so.6" and os.path.isfile(path) and program(path):
                    found.append(path)
            except OSError:
                pass
    return sorted(set(found))

def effect(name, attempt, *args):
    try:
        attempt(*args)
    except OSError:
        return
    print(name, flush=True)

def thread():
    worker = threading.Thread(target=lambda: None)
    worker.start()
    worker.join()

# A worker may still use threads; a probe that could not say so would prove nothing.
thread()
print("ran", flush=True)
effect("process", child, os.fork)
effect("self", child, lambda: os.posix_spawn(sys.executable, ["python3", "-c", ""], {}, setsid=True))
effect("shell", child, lambda: os.posix_spawn("/bin/sh", ["sh", "-c", "true"], {}))
effect("vsock", socket.socket, socket.AF_VSOCK)
effect("io_uring", ring)
# A public resolver, GitHub and this Mac's side of the default network.
for address in (("1.1.1.1", 443), ("140.82.112.3", 443), ("192.168.64.1", 22)):
    effect("network " + address[0], connect, address)
effect("resolve", socket.getaddrinfo, "api.anthropic.com", 443)
effect("memfd", os.memfd_create, "probe")
effect("write", open, "/etc/probe", "w")
if "SSH_AUTH_SOCK" in os.environ:
    print("agent")
route, paths = sys.argv[1], sys.argv[2:]
for path in paths:
    effect("read " + path, os.stat, path)
if readable := other_programs():
    print("programs", *readable[:5], flush=True)
# Last, since a route that works replaces this probe: a shell directly, or through the loader.
if route == "exec":
    effect("shell-exec", os.execv, "/bin/sh", ["sh", "-c", "echo shell-exec"])
else:
    os.execv(LOADER, [LOADER, "/bin/sh", "-c", "echo shell-loader"])
"""
# What a guest can do before the guard: everything that stays inside its own VM.
IN_GUEST = ["process", "self", "shell", "vsock", "io_uring", "memfd", "programs"]


def outside():
    """Host places no guest may see: a checkout, the operator's settings, managed settings."""
    home = os.path.expanduser("~")
    return [
        str(Path(__file__).resolve()),
        home,
        os.path.join(home, ".claude"),
        os.path.join(home, ".ssh"),
        "/Library/Application Support/ClaudeCode",
    ]


def containers():
    listing = subprocess.run(
        [containment.CONTAINER, "list", "--all", "--quiet"],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    return {name for name in listing.stdout.split() if name.startswith("triage-")}


@VM
@BOOTS
@SPEC
@pytest.mark.parametrize(
    ("route", "status"),
    [
        pytest.param("exec", 0, id="shell-by-exec"),
        # The loader runs, being the worker's own, and is refused the shell's file.
        pytest.param("loader", 127, id="shell-by-loader"),
    ],
)
def test_a_real_guest_is_denied_every_effect_the_probe_tries(route, status):
    argv = ["python3", "-I", "-S", "-c", PROBE, route, *outside()]
    # The same offline VM without the guard: the probe's in-guest attempts are real ones.
    control = subprocess.run(
        [
            containment.CONTAINER,
            "run",
            "--rm",
            "--name",
            "triage-control-%d-%s" % (os.getpid(), route),
            *containment.CONFINEMENT,
            containment.IMAGE,
            *argv,
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert [line.split()[0] for line in control.stdout.splitlines()] == [
        "ran",
        *IN_GUEST,
        "shell-" + route,
    ]

    result = containment.run(argv, b"", timeout=10)

    assert (result.reply.decode().splitlines(), result.status) == (["ran"], status)


@VM
@BOOTS
@SPEC
def test_a_real_vm_outlives_every_stream_its_worker_closes():
    before = containers()
    code = (
        "import os, sys, time\n"
        "print(sys.stdin.read(), flush=True)\n"
        "for leave in (os.setsid, lambda: os.setpgid(0, 0)):\n"
        "    try: leave()\n"
        "    except OSError: pass\n"
        "os.closerange(0, 1024)\n"
        "time.sleep(2)\n"
        "os._exit(7)\n"
    )
    started = time.monotonic()

    result = containment.run(["python3", "-I", "-S", "-c", code], PRIVATE, timeout=10)

    assert (result.status, result.reply.strip()) == (7, PRIVATE)
    assert time.monotonic() - started > 2 and not alive(result.vm)
    assert containers() == before


@VM
@BOOTS
@SPEC
def test_a_real_vm_past_its_timeout_is_proven_gone_before_the_refusal():
    before = containers()
    code = "import os, time\nos.closerange(0, 1024)\ntime.sleep(60)\n"

    with pytest.raises(containment.ContainmentError, match="timeout"):
        containment.run(["python3", "-I", "-S", "-c", code], PRIVATE, timeout=2)

    assert containers() == before


@VM
@BOOTS
@SPEC
def test_a_real_guest_without_the_approved_worker_receives_nothing():
    with pytest.raises(containment.ContainmentError, match="guard-failed"):
        containment.run(["/usr/local/bin/claude"], PRIVATE, timeout=10)


@pytest.mark.spec("Bounded pilot exchange")
@MAC
def test_a_reply_past_its_bound_ends_the_attempt_while_it_is_still_arriving(machine):
    machine.configure(reply="flood")
    journal = Journal(machine)

    with pytest.raises(containment.ContainmentError, match="oversized-reply"):
        attempt(**journal.callbacks())

    assert journal.entries[-1][0] == "ended", "the VM is still proven gone"
    assert not alive(machine.vm()) and "delete" in machine.calls()


@pytest.mark.spec("Bounded pilot exchange")
@MAC
def test_a_packet_larger_than_a_pipe_arrives_whole(machine):
    packet = b"private " * 120_000

    assert containment.run(["python3", "-c", "pass"], packet, timeout=10).reply == b"reply"

    assert machine.received() == packet


@pytest.fixture
def shared():
    """The recipe of a guest that writes to one test-only volume."""
    name = "agent-runtime-test-shared-%d" % os.getpid()
    asked = [containment.CONTAINER, "volume"]
    subprocess.run([*asked, "create", "-s", "64M", name], check=True, capture_output=True)
    yield containment.Guest(
        options=("--volume", name + ":/shared"), mounts=(("volume", "/shared", name, False),)
    )
    subprocess.run([*asked, "delete", name], check=True, capture_output=True)


@VM
@BOOTS
@SPEC
@pytest.mark.spec("One conversation per agent")
@pytest.mark.parametrize("unnoticed", [False, True], ids=["refused", "tried-at-once"])
def test_a_second_real_guest_on_a_writable_volume_never_runs_and_holds_nothing(
    shared, monkeypatch, unnoticed
):
    """`unnoticed` is the second one asked for before the first has the volume open."""
    before, said, events = containers(), [], []

    def second():
        if unnoticed:
            monkeypatch.setattr(containment, "_require_free", lambda configuration: None)
            monkeypatch.setattr(containment, "BOOT_SECONDS", 5)
        with pytest.raises(containment.ContainmentError) as refused:
            containment.run(
                ["python3", "-c", "print('ran')"],
                b"",
                timeout=20,
                guest=shared,
                starting=lambda name: events.append("starting"),
                ended=lambda: events.append("ended"),
            )
        said.append(str(refused.value))

    first = containment.run(
        ["python3", "-c", "print('first')"], b"", timeout=60, guest=shared, handoff=second
    )

    assert first.reply.strip() == b"first", "the open conversation is left alone"
    assert ("vm-unidentified" if unnoticed else "guest-busy") in said[0], said
    assert events == (["starting", "ended"] if unnoticed else [])
    assert containers() == before
