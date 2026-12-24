"""The interactive Pi guest: the pinned client's own terminal interface in one disposable VM.

It is the pilot's confinement with volumes, a client and a sign-in of its own; nothing of this
Mac's or of the Claude route's reaches it. The guest has no network interface, and its connection
is the pilot's relay, which passes bytes and never reads them: the client's TLS ends at the
provider. The host therefore counts no requests, and the client may send several, or send one
again. What the host holds instead is the connection and the VM, and `Control.stop` takes both
away whatever the terminal is doing.

A readiness check reaches the model and nothing else. An investigation also has the two tools of
EXTENSION, whose requests leave over the same relay for READS, a name this host answers itself and
never dials. Every sign-in a conversation sees is mounted read-only. Others can
type into its terminal, so it must not be able to sign in again: that would send what follows to
another account. It cannot renew the login either, so one about to expire is refused. Signing in
is a separate guest that reaches the sign-in service alone.

Nothing here spends on its own authority: the launch is private until a claim stands in front of it.
"""

import base64
import hashlib
import inspect
import json
import os
import stat
import tarfile
import time
from dataclasses import replace
from functools import partial

from . import guest_releases, guest_terminal, managed_samples, pilot_guest
from . import managed_controls as controls
from . import triage_containment as containment
from .interactive_channel import NOT_SERVED, READS, TOOL_NAMES, TOOLS, Reads

# Its own volumes: the installed client, and the one sign-in that outlives a guest.
CLIENT_VOLUME = "agent-runtime-interactive-pi-client"
LOGIN_VOLUME = "agent-runtime-interactive-pi-login"
ROUTE = "pi-openai"
MODELS = "openai-codex/"
# What each kind of guest may reach: the subscription's model service, or its sign-in service.
CONVERSATION_HOSTS = ("chatgpt.com:443",)
SIGN_IN_HOSTS = ("auth.openai.com:443",)
EXTENSION_FILE = "/tmp/pi/triage.mjs"
# The client's whole extension: it asks this host and shows the answer. It holds no rule of its
# own, so what it may read or hand in is decided here alone.
EXTENSION = r"""
import net from "node:net";

const tools = %s;

function ask(tool, args) {
  const proxy = new URL(process.env.HTTPS_PROXY);
  return new Promise((answer, failed) => {
    const socket = net.connect(Number(proxy.port), proxy.hostname);
    const received = [];
    socket.on("connect", () => {
      const request = JSON.stringify({ tool, arguments: args });
      socket.write("CONNECT %s HTTP/1.1\r\n\r\n" + request + "\n");
    });
    socket.on("data", (data) => received.push(data));
    socket.on("error", failed);
    socket.on("close", () => {
      const said = Buffer.concat(received).toString();
      const body = said.slice(said.indexOf("\r\n\r\n") + 4);
      if (said.startsWith("HTTP/1.1 200") && body.endsWith("\n")) answer(JSON.parse(body));
      else failed(new Error(%s));
    });
  });
}

export default function (pi) {
  for (const tool of tools) {
    pi.registerTool({
      ...tool,
      label: tool.name,
      async execute(_id, params, _signal, _update, context) {
        const answer = await ask(tool.name, params);
        const shown = { content: [{ type: "text", text: JSON.stringify(answer) }], details: {} };
        if (tool.name !== "triage_propose" || !answer.accepted) return shown;
        context.shutdown();
        return { ...shown, terminate: true };
      },
    });
  }
}
""" % (json.dumps(TOOLS), READS, json.dumps(NOT_SERVED))
ENVIRONMENT = (
    "HOME=/tmp/home",
    "PI_CODING_AGENT_DIR=/tmp/pi",
    "HTTPS_PROXY=http://127.0.0.1:%d" % pilot_guest.PROXY_PORT,
    # The client comes last, so that nothing in its volume can stand in for the guard's Python.
    "PATH=/usr/local/bin:/usr/bin:/bin:/client",
    "PI_OFFLINE=1",
    "TERM=xterm-256color",
)
# The guest's whole configuration, written afresh into each one.
SETTINGS = {
    "transport": "sse",
    "retry": {"enabled": False, "provider": {"maxRetries": 0}},
    "enableInstallTelemetry": False,
    "enableAnalytics": False,
    "quietStartup": True,
    "defaultProjectTrust": "never",
}
# The device-code sign-in: the operator enters a code on this Mac and the guest needs no browser.
SIGN_IN = ("pi", "auth", "login", "openai-codex", "--no-browser")
READABLE = ("/client", "/etc", "/proc", "/dev/urandom")
WRITABLE = ("/tmp", "/dev/null")
# The plans a person holds alone, so that the account's email names the one subscription. A
# workspace can share it, and nothing the client holds says which workspace a reading was of.
# The Pro variants are those OpenAI's own client names (openai/codex, protocol/src/auth.rs).
PERSONAL_PLANS = ("plus", "pro", "prolite", "promax")
# The client renews a login this close to its expiry, which a conversation cannot.
RENEWAL_SECONDS = 300
UNAVAILABLE = "Pi interactive route unavailable: "
REFUSALS = {
    "route-mismatched": "this guest runs openai-codex models on the OpenAI subscription and nothing "
    "else; no other route is tried in its place. Review the assignment for the Pi route.",
    "subscription-unsampled": "today's readings do not show which account and organization the "
    "OpenAI subscription is. Map it with agent-dispatcher quota configure, set its daily limit, "
    "run agent-dispatcher quota refresh --provider pi-openai and retry.",
    "login-unverified": "the guest holds no readable ChatGPT sign-in. Sign it in again with "
    "agent-dispatcher triage-interactive --sign-in-pi.",
    "account-mismatched": "the guest's ChatGPT sign-in is of another account than the sampled one. "
    "Sign the guest in to that account with agent-dispatcher triage-interactive --sign-in-pi.",
    "plan-mismatched": "the guest's ChatGPT sign-in is of the sampled account, but not shown to be "
    "on a personal Plus or Pro plan, or the quota readings name an organization. Sign the guest in "
    "to the personal plan with agent-dispatcher triage-interactive --sign-in-pi.",
    "login-expiring": "the guest's sign-in could expire before the assignment ends, and a "
    "conversation cannot renew it. Sign it in again with "
    "agent-dispatcher triage-interactive --sign-in-pi.",
}

# Runs as root in an offline guest of its own, with the approved archive on its stdin.
INSTALL = r"""
import os, shutil, sys, tarfile
for name in os.listdir("/client"):
    path = os.path.join("/client", name)
    if name != "lost+found":
        shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|gz") as archive:
    for member in archive:
        name = member.name.removeprefix("pi/")
        if not member.isfile() or name == member.name or ".." in name.split("/"):
            continue
        path = os.path.join("/client", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            shutil.copyfileobj(archive.extractfile(member), file)
        os.chmod(path, 0o555 if member.mode & 0o111 else 0o444)
os.sync()
os.chmod("/login", 0o700)
os.chown("/login", 65534, 65534)
print("installed", flush=True)
"""

# The guest's first process, after the pilot keeper's functions. It opens the terminal before
# anything is restricted, confines one child, and hands that child the terminal and the task only
# once the host has seen the verdict and agreed.
GUEST = r"""
import base64, fcntl, select, termios

def attach(device):
    task = bytearray()  # the host's first bytes, up to a NUL: the client's first prompt
    while (byte := os.read(0, 1)) not in (b"\0", b""):
        task += byte
    if task:
        # Even after `--` the client reads the file a leading `@` names into the prompt.
        sys.argv += ["--", b" " + task if task.startswith(b"@") else bytes(task)]
    os.write(1, b"attached\n")
    os.setsid()
    fcntl.ioctl(device, termios.TIOCSCTTY, 0)
    for descriptor in (0, 1, 2):
        os.dup2(device, descriptor)
    os.close(device)

def join(terminal):
    # Until the client ends or the host closes the keyboard.
    typed, partial = b"", b""
    os.set_blocking(terminal, False)
    while True:
        sources = [terminal, 0] if len(typed) < 65536 else [terminal]
        readable, writable, _ = select.select(sources, [terminal] if typed else [], [])
        if 0 in readable:
            data = os.read(0, 4096)
            if not data:
                return
            keys, size, partial = sized(partial + data)
            typed += keys
            if size:  # the client is told by its terminal, and draws anew
                fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack("HHHH", *size, 0, 0))
        if writable:
            try:
                typed = typed[os.write(terminal, typed):]
            except OSError:  # the client ended with input still waiting for it
                return
        if terminal in readable:
            try:
                shown = os.read(terminal, 65536)
            except OSError:  # the client ended and closed its side
                return
            if not shown:
                return
            while shown:
                shown = shown[os.write(1, shown):]

def converse(approved, attest, carry, rows, columns):
    try:
        found = unapproved(CLIENT, LOGIN, approved)
        if found:
            refuse("guarantee-missing: " + ", ".join(found))
        for folder in (STATE, HOME, WORK):
            os.mkdir(folder, 0o700)
        keep_sign_in(LOGIN, STATE)
        with open(os.path.join(STATE, "settings.json"), "w") as file:
            json.dump(SETTINGS, file)
        if EXTENSION:
            with open(os.path.join(STATE, "triage.mjs"), "w") as file:
                file.write(EXTENSION)
        os.chdir(WORK)
        if attest:
            print("report " + json.dumps(signed_in(STATE)), flush=True)
        terminal, device = os.openpty()
        fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
        said, saying = os.pipe()
        worker = os.fork()
    except Exception as error:
        refuse("guard-failed: " + type(error).__name__)
    if not worker:
        os.dup2(saying, 1)
        for descriptor in (terminal, said, saying):
            os.close(descriptor)
        guard(readable=READABLE, writable=WRITABLE, ready=lambda: attach(device))
    os.close(device)
    os.close(saying)
    with os.fdopen(said, "rb") as child:
        print(child.readline().decode().strip() or "guard-failed: no-verdict", flush=True)
        # The child reads the host's answer and the task itself; nothing typed is read before it has.
        if child.readline() != b"attached\n":
            sys.exit(1)
    join(terminal)
    with suppress(OSError):
        os.kill(worker, signal.SIGKILL)
    status = os.waitstatus_to_exitcode(os.waitpid(worker, 0)[1])
    if carry:
        keep_sign_in(STATE, LOGIN)
    sys.exit(status if status >= 0 else 128 - status)
"""


# The four functions below also run in the guest, from their own source: they use only what the
# guest program imports and refer to nothing else in this module.
def client_digest(folder):
    """One digest of every file under `folder`, or None when it holds anything but files."""
    found = []
    for root, folders, files in os.walk(folder):
        if root == folder and "lost+found" in folders:
            folders.remove("lost+found")
        for name in folders + files:
            path = os.path.join(root, name)
            mode = os.lstat(path).st_mode
            if stat.S_ISDIR(mode):
                continue
            if not stat.S_ISREG(mode):
                return None
            with open(path, "rb") as file:
                digest = hashlib.file_digest(file, "sha256").hexdigest()
            found.append(digest + " " + os.path.relpath(path, folder))
    return "sha256:" + hashlib.sha256("\n".join(sorted(found)).encode()).hexdigest()


def unapproved(client, login, digest):
    """Name each prepared part that is not the approved one.

    The client volume holds the approved files and nothing else. The login volume holds the
    sign-in and nothing else, so no setting, extension or history reaches a guest through it.
    """
    found = []
    try:
        if client_digest(client) != digest:
            found.append("client")
    except OSError:
        found.append("client")
    if set(os.listdir(login)) - {"auth.json", "auth.json.new", "lost+found"}:
        found.append("login-state")
    return found


def keep_sign_in(source, target):
    """Copy the ChatGPT sign-in, and nothing else, between configuration directories.

    No API key and no other provider's credential is carried. Where the source holds no sign-in
    that can be read, the target's stays as it was.
    """
    try:
        # Neither a link out of the directory nor a pipe that never ends is followed.
        opened = os.open(
            os.path.join(source, "auth.json"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        )
        with os.fdopen(opened, "rb") as file:
            if not stat.S_ISREG(os.fstat(opened).st_mode):
                return
            found = json.loads(file.read(1_000_000))["openai-codex"]
        if found["type"] != "oauth":
            return
        kept = {key: found[key] for key in ("type", "access", "refresh", "expires", "accountId")}
    except (OSError, ValueError, LookupError, TypeError, RecursionError):
        return
    path = os.path.join(target, "auth.json")
    # Replaced whole, so that a guest stopped midway leaves the earlier sign-in.
    written = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(written, "w") as file:
        json.dump({"openai-codex": kept}, file)
        file.flush()
        os.fsync(written)
    os.replace(path + ".new", path)


def signed_in(folder):
    """What the sign-in the client is about to use says of itself, without any token, or None."""
    try:
        with open(os.path.join(folder, "auth.json"), "rb") as file:
            credential = json.load(file)["openai-codex"]
        body = credential["access"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return {
            "email": claims["https://api.openai.com/profile"]["email"],
            "plan": claims["https://api.openai.com/auth"].get("chatgpt_plan_type"),
            "expires": credential["expires"],
        }
    except (OSError, ValueError, LookupError, TypeError, AttributeError, RecursionError):
        return None


def command(model, effort=None, *, reads=False):
    """The client's command: its own terminal interface and nothing inherited. It has no tool,
    or with `reads` the two of EXTENSION alone."""
    tools = ("--no-tools",)
    if reads:
        tools = ("--tools", ",".join(TOOL_NAMES), "--extension", EXTENSION_FILE)
    # The guest keeps its launch size. A smaller HC viewer clips fullscreen replies on attach.
    chosen = ("pi", "--offline", "--no-session", "--tui-mode", "regular")
    chosen += (*tools, "--no-extensions", "--no-mcp")
    chosen += ("--no-skills", "--no-prompt-templates", "--no-themes", "--no-context-files")
    chosen += ("--no-approve", "--model", model)
    return chosen + (("--thinking", effort) if effort else ())


def _require_prepared():
    how = "with agent-dispatcher triage-interactive --prepare-pi"
    pilot_guest._require_prepared(*_volumes(), how=how)


def unavailable():
    """Why no interactive Pi conversation can start on this installation, or None.

    The client, the sign-in and the confinement can only be shown by the guest itself, so a launch
    checks them again before it sends anything.
    """
    try:
        _require_prepared()
    except containment.ContainmentError as error:
        return UNAVAILABLE + str(error)
    return None


def archive_digest(file):
    """The client_digest of the files INSTALL unpacks from the release archive `file`."""
    found = {}
    with tarfile.open(fileobj=file, mode="r|gz") as archive:
        for member in archive:
            name = member.name.removeprefix("pi/")
            if not member.isfile() or name == member.name or ".." in name.split("/"):
                continue
            if unpacked := archive.extractfile(member):
                found[name] = hashlib.sha256(unpacked.read()).hexdigest()
    listed = sorted(digest + " " + name for name, digest in found.items())
    return "sha256:" + hashlib.sha256("\n".join(listed).encode()).hexdigest()


def prepare(version=None):
    """Install this published release, or the newest, and create the login volume.

    Returns its version. Only the operator may; it signs nothing in or out, and copies nothing
    from this host.
    """
    controls.require_operator()
    containment._require_installation()
    with guest_releases.download(ROUTE, version) as (release, archive):
        files = archive_digest(archive)
        pilot_guest._run_installer(archive, _volumes(), INSTALL)
        guest_releases.record(ROUTE, release._replace(digest=files))
    return release.version


def sign_in(*, timeout=pilot_guest.SIGN_IN_SECONDS):
    """Let the operator sign the guest's client in to ChatGPT, at their own terminal.

    The client prints an address to open on this Mac and the code to enter there. Nothing here
    opens it or supplies a code, and no credential of this Mac is copied.
    """
    controls.require_operator()
    if not (os.isatty(0) and os.isatty(1)):
        raise containment.ContainmentError(
            "Sign-in denied: terminal-required; only you can sign in, by entering the client's code "
            "at the address it prints. Run it yourself in a plain terminal."
        )
    _require_prepared()
    guest = _guest(_program(carry=True), SIGN_IN_HOSTS, writable_login=True)
    attended = replace(guest, converse=pilot_guest._attend)
    with guest_releases.way_back(ROUTE):
        result = containment.run(SIGN_IN, b"\0", timeout=timeout, guest=attended)
    if result.status:
        raise containment.ContainmentError(
            "Sign-in failed: the guest exited %d, with any reason the client gave above. Run it "
            "again; if it repeats, prepare the guest again." % result.status
        )


def _volumes():
    return CLIENT_VOLUME, LOGIN_VOLUME


def _program(*, attest=False, carry=False, size=(40, 120), reads=False):
    functions = "\n".join(
        inspect.getsource(part)
        for part in (client_digest, unapproved, keep_sign_in, signed_in, guest_terminal.sized)
    )
    settings = (
        "CLIENT, LOGIN, STATE, HOME, WORK = "
        "'/client', '/login', '/tmp/pi', '/tmp/home', '/tmp/work'\n"
        "READABLE, WRITABLE, SETTINGS = %r, %r, %r\n"
        % (READABLE, WRITABLE, SETTINGS)
        + "EXTENSION = %r\n" % (EXTENSION if reads else None)
    )
    # A terminal no viewer has opened yet can be 200 columns wide. Its padded footer alone would
    # fill a phone screen after reflow. Leave the separate sign-in terminal alone.
    if attest:
        size = (size[0], min(size[1], 80))
    program = containment.GUARD_LIBRARY + pilot_guest.KEEPER + GUEST + settings + functions
    digest = guest_releases.installed(ROUTE).digest
    return program + "converse(%r, %r, %r, %d, %d)\n" % (digest, attest, carry, *size)


def _guest(program, destinations, *, writable_login=False):
    return containment.Guest(
        program=program,
        options=(
            "--tmpfs",
            "/tmp",
            "--volume",
            CLIENT_VOLUME + ":/client:ro",
            "--volume",
            LOGIN_VOLUME + ":/login" + ("" if writable_login else ":ro"),
            "--memory",
            pilot_guest.MEMORY,
            *(word for variable in ENVIRONMENT for word in ("--env", variable)),
        ),
        mounts=(
            ("tmpfs", "/tmp"),
            ("volume", "/client", CLIENT_VOLUME, True),
            ("volume", "/login", LOGIN_VOLUME, not writable_login),
        ),
        environment=ENVIRONMENT,
        channel=partial(pilot_guest._connection, destinations=destinations),
    )


def _refusal(reason):
    return containment.ContainmentError(UNAVAILABLE + reason + "; " + REFUSALS[reason])


def _unproven(login, timeout, channel):
    """Why the guest's `login` is not shown to be the sampled subscription, or None.

    `channel.passed_organization` gives the organization evidence where the operator set the
    spending limits aside, and with them the need for a standing reading; it is held to the same
    proof. `channel.personal` says the operator confirmed the account as a personal subscription,
    which stands in for a plan the login leaves out, never for one it gives.
    """
    sampled = controls.sampling_routes().get(ROUTE)
    status = managed_samples.provider_status().get(ROUTE)
    # A failed read can hide a changed account.
    read = status and status["available"] and status["last_read_reason"] == "ok"
    billed = controls.organization_evidence(ROUTE) if read else None
    if billed is None:
        billed = channel.passed_organization()
    if not sampled or billed is None:
        return "subscription-unsampled"
    if not (isinstance(login, dict) and managed_samples.number(login.get("expires"))):
        return "login-unverified"
    if not managed_samples.same_account(
        login.get("email"), sampled["account"], any_case=channel.personal
    ):
        return "account-mismatched"
    plan = login.get("plan")
    confirmed = plan is None and channel.personal
    if any(billed.values()) or not (confirmed or plan in PERSONAL_PLANS):
        return "plan-mismatched"
    if login["expires"] / 1000 < time.time() + timeout + RENEWAL_SECONDS:
        return "login-expiring"
    return None


def _launch(
    task,
    *,
    model,
    effort=None,
    control,
    channel,
    terminal=guest_terminal.Ends(),
    timeout,
):
    """Hold one conversation between `terminal` and the pinned client in a guest.

    `task` is the client's first prompt, `control` the supervisor's hold, `timeout` the longest the
    assignment may live. `channel` is the supervised one (interactive_triage.Supervised) and has no
    default: every connection goes through its `dial`, the VM is recorded by its `starting` before
    it is asked for and by its `ended` once it exited, its `passed_organization` and `personal` are
    what _unproven asks of it, and its `require(email)`, given the account the guest's own sign-in
    names, withholds the task by raising.

    The caller sets up its own terminal. Returns containment.run's Result once the VM is proven
    gone. Raises ContainmentError before the task is sent when the login, the isolation or the hold
    on the guest cannot be shown, and when the supervisor stopped it.
    """
    if "\0" in task:
        raise ValueError("a task cannot hold a NUL byte")
    if not model.startswith(MODELS):
        raise _refusal("route-mismatched")
    control.refuse_stopped()
    reason = unavailable()
    if reason:
        raise containment.ContainmentError(reason)
    said = []

    def proven():
        control.refuse_stopped()
        login = pilot_guest._report(said)
        reason = _unproven(login, timeout, channel)
        if reason:
            raise _refusal(reason)
        channel.require(login.get("email"))

    opened = guest_terminal.window(terminal.screen)
    size = opened or (40, 120)
    terminal = terminal._replace(size=opened)
    investigating = control.reads is not None
    hosts = CONVERSATION_HOSTS + ((READS,) if investigating else ())
    with guest_releases.way_back(ROUTE), Reads(control.reads) as served:

        def dial(destination):
            return served.connect() if destination == READS else channel.dial(destination)

        guest = _guest(_program(attest=True, size=size, reads=investigating), CONVERSATION_HOSTS)
        guest = replace(
            guest,
            report=said.append,
            channel=lambda name: control._carrying(
                pilot_guest._connection(name, dial, destinations=hosts)
            ),
            converse=partial(control.converse, terminal=terminal),
        )
        return containment.run(
            command(model, effort, reads=investigating),
            task.encode() + b"\0",
            timeout=timeout,
            guest=guest,
            handoff=proven,
            starting=channel.starting,
            ended=channel.ended,
        )
