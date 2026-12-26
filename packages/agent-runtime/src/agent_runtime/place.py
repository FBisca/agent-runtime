"""Keep an agent and all it starts in one place on this Mac: what its commands read, write and reach.

`create` writes a place down once, in a private folder that no agent of it can write to. `launch` is
the last step before an agent starts: it gives Claude its own sandbox's settings, and Pi an extension
that runs every command through the same sandbox, so both follow the same lists. An agent started from
a place starts its own agents in that place too: `AGENT_RUNTIME_PLACE` names it, and `within` puts the
launcher in front of every program the runtime spawns.

The agent itself runs outside the sandbox, with its login: only its commands are inside. Its file tools
follow the same folders by its own rules.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

VERSION = 1
VARIABLE = "AGENT_RUNTIME_PLACE"
EXTENSION = Path(__file__).with_name("place_pi.mjs")
CLIENTS = ("claude", "pi")
# What a command gets of the environment. Everything else could be a login somebody exported.
PASSED = ("HOME", "LANG", "LC_ALL", "LC_CTYPE", "LOGNAME", "SHELL", "TERM", "TZ", "USER")
SYSTEM = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")
# What the agent itself is started with beside that: its own login and how it reaches the runtime.
AGENTS = re.compile(
    r"(?:AGENT_RUNTIME|ANTHROPIC|CLAUDE|HC|HERDR|MINIMAX|PI|XDG)_\w+|SSH_TTY|COLORTERM|TMPDIR"
)
# What this Mac runs or obeys when it later opens the work folder, at any depth of it: the agents' own
# settings, skills and hooks, and what tells Git which folder and programs to use. Each stands with all
# in it. The agents' own are kept in scratch too: a whole folder made there could be moved in.
SETTINGS = (".claude", ".pi", ".agents", ".codex", ".mcp.json")
KEPT = (
    *SETTINGS,
    ".git/commondir",
    ".git/config",
    ".git/config.worktree",
    ".git/hooks",
    ".git/info",
    ".git/modules",
    ".git/worktrees/*/commondir",
    ".git/worktrees/*/config.worktree",
    ".git/worktrees/*/gitdir",
    # What Git shows as published, or shows in place of a commit: it decides what a reviewer sees. A
    # short name such as `origin/main` is looked for in four other places first. And the files this
    # Mac's own Git adds to, also through a link: `quiet` has a repository do without its logs.
    ".git/FETCH_HEAD",
    ".git/logs/HEAD",
    ".git/logs/refs/agent-orchestrator",
    ".git/logs/refs/heads",
    ".git/logs/refs/remotes",
    ".git/origin",
    ".git/packed-refs",
    ".git/refs/agent-orchestrator",
    ".git/refs/heads/origin",
    ".git/refs/origin",
    ".git/refs/remotes",
    ".git/refs/replace",
    ".git/refs/tags/origin",
    ".git/shallow",
    ".git/worktrees/*/logs",
)
# The operator's own plugins a run keeps. Any other could start programs outside the sandbox, as one
# that lints each changed file by the repository's own rules does.
PLUGINS = ("agent-runtime@agent-runtime",)
# Settings by which a repository starts programs outside the sandbox: an agent could change those.
PROGRAMS = (
    "hooks",
    "statusLine",
    "subagentStatusLine",
    "fileSuggestion",
    "apiKeyHelper",
    "awsAuthRefresh",
    "awsCredentialExport",
    "gcpAuthRefresh",
    "otelHeadersHelper",
)
# A rule for the file tools, and the folder it names: `//` is this Mac's root, `/` the repository's.
OPENS = re.compile(r"(?:Read|Edit|Write|Glob|Grep|NotebookEdit)(?:\((.*)\))?")
# Claude's tools that reach the web, the operator's other sessions, or a time after the run.
BEYOND = (
    "WebFetch",
    "WebSearch",
    "SendMessage",
    "ListAgents",
    "PushNotification",
    "RemoteTrigger",
    "CronCreate",
    "ScheduleWakeup",
    "EnterWorktree",
)
PACKAGES = (
    "extensions/agent-runtime",
    "npm/node_modules/@gotgenes/pi-permission-system",
    "npm/node_modules/pi-ollama-cloud",
)
# Beside the home folder: what other programs of this Mac left, and its other disks.
ELSEWHERE = ("/private/tmp", "/private/var/folders", "/Volumes")
# Launch options a place decides, whoever else set them; each takes a value.
VALUED = ("--permission-mode", "--settings", "--mcp-config", "--extension", "-e")
DECIDED = (*VALUED, "--strict-mcp-config", "--approve", "--no-approve", "--no-extensions", "-ne")


class PlaceError(ValueError):
    """The place cannot be used; nothing was started in it."""


def create(  # noqa: PLR0913 - each is one line of the place
    folder,
    *,
    sandbox,
    work,
    scratch=(),
    read=(),
    programs=(),
    sites=(),
    local_ports=False,
    variables=None,
    team=True,
    hands_in=None,
):
    """Write the place down in `folder` and return its file. `sandbox` is the command that runs the
    sandbox, and `variables` is what commands get beside the usual ones. This Mac opens the `work`
    folders again later, so what it would run or obey there is kept, and an agent starts in one of
    them; `scratch` is for the run alone. A `read` folder is never written, also inside the others.
    Without a `team`, an agent gets none of the runtime's tools: it starts and stops no other.
    `hands_in` is the folder of the program that takes what an agent hands in (hand_in.py).
    """
    from . import pi_mcp  # the launcher runs this file alone, without its package

    folder = Path(folder).resolve()
    home = str(Path.home().resolve())
    work, read = _folders(work), _folders(read)
    write = [*work, *_folders(scratch)]
    if any(_within(str(folder), opened) for opened in write):
        raise PlaceError("the place's own folder lies in a folder its agents can write to")
    if within_read := [each for each in write if any(_within(each, folder) for folder in read)]:
        raise PlaceError("%s lies in a folder its agents may only read" % within_read[0])
    search = [*map(str, programs), *SYSTEM]
    environment = {name: os.environ[name] for name in PASSED if name in os.environ}
    environment |= {"PATH": os.pathsep.join(search), **(variables or {})}
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    commands, shell = folder / "commands.json", folder / "commands.sh"
    read.append(str(shell))
    place = {
        "version": VERSION,
        "home": home,
        "closed": [home, *ELSEWHERE],
        "work": work,
        "write": write,
        "read": read,
        "kept": list(KEPT),
        "settings": list(SETTINGS),
        "sites": list(sites),
        "local_ports": bool(local_ports),
        "sandbox": [*map(str, sandbox), "--settings", str(commands)],
        "environment": environment,
        "servers": {pi_mcp.SERVER: _server(pi_mcp)} if team or hands_in else {},
        "team": bool(team),
        "hands_in": str(Path(hands_in).resolve()) if hands_in else "",
        "shell": str(shell),
    }
    _write(commands, json.dumps(_commands(place), indent=1))
    exports = (f"export {name}={shlex.quote(value)}" for name, value in environment.items())
    _write(shell, "\n".join([*exports, ""]))
    _write(folder / "place.json", json.dumps(place, indent=1))
    return folder / "place.json"


def quiet(repository):
    """Have this repository's Git keep no logs of its branches: they are closed to the agents, and a
    commit that cannot write one fails. The empty folder is one that `git stash` looks for."""
    said = ["git", "-C", str(repository), "config", "core.logAllRefUpdates", "false"]
    subprocess.run(said, check=True, capture_output=True, timeout=30)
    own = Path(repository, ".git")
    for logs in (own / "logs", *own.glob("worktrees/*/logs")):
        shutil.rmtree(logs, ignore_errors=True)
    (own / "logs" / "refs").mkdir(parents=True)


def _server(pi_mcp):
    command, args = pi_mcp.server_command()
    return {"command": command, "args": args, "env": dict(pi_mcp.DISPATCH)}


def load(env):
    """The place this process belongs to, or None."""
    named = env.get(VARIABLE)
    if not named:
        return None
    try:
        place = json.loads(Path(named).read_bytes())
    except (OSError, ValueError) as error:
        raise PlaceError("the place %s cannot be read, so nothing starts in it" % named) from error
    if not isinstance(place, dict) or place.get("version") != VERSION:
        raise PlaceError("the place %s is of another version, so nothing starts in it" % named)
    return place


def within(program, cli, env):
    """The program as it starts from here: as it is, or through this process's place."""
    if load(env) is None:
        return program
    if cli not in CLIENTS:
        raise PlaceError(
            "this run's place takes only %s agents, so %s was not started"
            % (" and ".join(CLIENTS), cli)
        )
    # -I: it starts in the work folder, where an agent could have left a module for it to import.
    return [sys.executable, "-I", os.path.abspath(__file__), env[VARIABLE], cli, "--", *program]


def arguments(place, cli, program, hidden=()):
    """The program with the options the place decides, in front of the ones it was given. `hidden`
    names what the agent's environment holds and its commands may not see."""
    given, skip = [], False
    for word in program[1:]:
        if skip:
            skip = False
        elif word.split("=")[0] in DECIDED:
            skip = word in VALUED
        else:
            given.append(word)
    if cli == "claude":
        named = {_as_plugin(name): server for name, server in place["servers"].items()}
        servers = json.dumps({"mcpServers": named})
        settings = json.dumps(claude_settings(place, hidden))
        ours = ["--strict-mcp-config", "--mcp-config", servers]
        ours += ["--permission-mode", "dontAsk", "--settings", settings]
    else:
        packages = [Path(_own("PI_CODING_AGENT_DIR", ".pi/agent"), name) for name in PACKAGES]
        # The runtime's tools are found by a search, so without the second an agent has none of them.
        loaded = [
            *(("builtin:mcp", "builtin:tool-search") if place["servers"] else ()),
            EXTENSION,
            *(each for each in packages if each.exists()),
        ]
        # The repository's own Pi settings start servers by programs that the agent can change.
        ours = ["--no-approve", "--no-extensions"]
        ours += [word for each in loaded for word in ("--extension", str(each))]
        if (skills := Path(".agents/skills").absolute()).is_dir():  # which no agent can change
            given = ["--skill", str(skills), *given]
    return [program[0], *ours, *given]


def _as_plugin(name):
    """The name Claude gives a server that the runtime's plugin brings. Here the place brings it, but
    a role lists the tools it may use, and the plugin's hooks theirs, by that name: under any other an
    agent with a role cannot hand in its work."""
    return f"plugin_agent-runtime_{name}"


def _own(name, usual):
    """The folder a CLI keeps its own settings in."""
    return Path(os.environ.get(name) or Path.home() / usual)


def _outside(place, rule):
    """Whether a rule or folder of somebody else's settings opens more than the place does."""
    if rule.startswith("//"):
        named = rule[1:]
    elif rule.startswith("~"):
        named = os.path.expanduser(rule)
    else:
        named = os.path.join(os.getcwd(), rule.lstrip("/"))
    folder = os.path.realpath(re.split(r"[*?\[{]", named)[0])
    return not any(_within(folder, opened) for opened in (*place["write"], *place["read"]))


def _main():
    """The main checkout of the worktree an agent starts in, whose local settings Claude obeys too;
    elsewhere the folder itself."""
    try:
        named = Path(".git").read_text(encoding="utf-8").removeprefix("gitdir:").strip()
        return Path(named).resolve().parents[2]
    except (OSError, UnicodeDecodeError, IndexError):
        return Path.cwd()


def _theirs(place):
    """What the operator's and the repository's own settings add to a run: their plugins, all off but
    the runtime's, and the names of the variables they set. Claude joins every list of permissions, so
    a rule there that opens a folder would open it for the run too: nothing starts then, nor where the
    repository's settings start a program, which its agent could change."""
    plugins, names = {}, set()
    own, here = _own("CLAUDE_CONFIG_DIR", ".claude"), Path(".claude").absolute()
    usual = ("settings.json", "settings.local.json")
    for folder, listed in ((own, usual), (here, usual), (_main() / ".claude", usual[1:])):
        for file in (folder / name for name in listed):
            try:
                said = json.loads(file.read_bytes())
                rules = said.get("permissions", {})
                files = [
                    found for rule in rules.get("allow", []) if (found := OPENS.fullmatch(rule))
                ]
                opens = [rule[0] for rule in files if _outside(place, rule[1] or "//")]
                for added in rules.get("additionalDirectories", []):
                    named = f"/{added}" if added.startswith("/") else added
                    opens += [added] if _outside(place, named) else []
                on = said.get("enabledPlugins", {})
                plugins |= {name: name in PLUGINS and on[name] for name in on}
                names |= set(said.get("env", {}))
            except FileNotFoundError:
                continue
            except (OSError, ValueError, AttributeError, TypeError) as error:
                raise PlaceError("%s cannot be read, so nothing starts" % file) from error
            if opens or "sandbox" in said:
                found = opens[0] if opens else "sandbox"
                raise PlaceError("%s would open more than the place does: %s" % (file, found))
            if starts := [name for name in PROGRAMS if folder != own and said.get(name)]:
                raise PlaceError(
                    "%s would start a program outside the sandbox: %s" % (file, starts[0])
                )
    return plugins, names


def claude_settings(place, hidden=()):
    commands = _commands(place)
    home = place["home"]
    plugins, names = _theirs(place)
    hidden = sorted({*hidden, *names} - set(place["environment"]))
    opened = [f"Read(/{folder}/**)" for folder in (*place["write"], *place["read"])]
    return {
        "enabledPlugins": plugins,
        "permissions": {
            "blockReadsOutsideWorkingDirectories": True,
            "additionalDirectories": [
                folder for folder in (*place["write"], *place["read"]) if os.path.isdir(folder)
            ],
            "allow": [
                "Bash",
                *(f"mcp__{_as_plugin(name)}" for name in place["servers"]),
                "Skill",
                "Task",
                "TodoWrite",
                *opened,
                *(f"Edit(/{folder}/**)" for folder in place["write"]),
            ],
            "deny": [
                *BEYOND,
                *(f"Read(/{home}/{name}/**)" for name in (".ssh", ".aws", ".gnupg", ".config")),
                # Claude adds these to the sandbox's own list, where one for the links would also stop
                # a commit; it refuses to write a `.git` by itself.
                *(f"Edit(/{path})" for path in _kept(place)),
                *(f"Edit(/{folder}/**)" for folder in place["read"]),
            ],
        },
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,
            "allowUnsandboxedCommands": False,
            "autoAllowBashIfSandboxed": True,
            "network": {**commands["network"], "strictAllowlist": True},
            "filesystem": commands["filesystem"],
            "credentials": {"envVars": [{"name": name, "mode": "deny"} for name in hidden]},
        },
    }


def _commands(place):
    """The sandbox's own settings, which both agents' commands run under."""
    return {
        "network": {
            "allowedDomains": place["sites"],
            "deniedDomains": [],
            "allowLocalBinding": place["local_ports"],
        },
        "filesystem": {
            "denyRead": place["closed"],
            "allowRead": [*place["write"], *place["read"]],
            "allowWrite": place["write"],
            # Claude would open to commands every folder it is shown, also one only to read.
            "denyWrite": [*_kept(place), *_links(place), *place["read"]],
        },
    }


def _kept(place):
    """Each kept name in and below every folder the agents write to, and all that lies in it."""
    return [
        f"{folder}/{deep}{name}{rest}"
        for folder in place["write"]
        for name in place["kept" if folder in place["work"] else "settings"]
        for deep in ("", "**/")
        for rest in ("", "/**")
    ]


def _links(place):
    """Every `.git` below a work folder: in a worktree it is a file that names the folder Git takes
    its settings from. The work folder's own `.git` holds its commits, unless it is such a file, or
    is still to be made beside a repository of this run. The entry of each worktree is named in full,
    for a pattern would let the entry itself be swapped."""
    main = any(os.path.isdir(f"{folder}/.git") for folder in place["work"])
    links = (f"{folder}/.git" for folder in place["work"])
    own = [link for link in links if not os.path.isdir(link) and (main or os.path.isfile(link))]
    entries = {
        entry
        for folder in place["work"]
        if f"{folder}/.git" not in own
        for entry in (
            *Path(folder).glob(".git/worktrees/*"),
            *(Path(folder, ".git/worktrees", Path(each).parent.name) for each in own),
        )
    }
    names = ("commondir", "gitdir", "config.worktree")
    pinned = sorted(str(entry / name) for entry in entries for name in names)
    return [*own, *pinned, *(f"{folder}/*/**/.git" for folder in place["work"])]


def _folders(folders):
    return [str(Path(folder).resolve()) for folder in folders]


def _within(path, folder):
    return Path(path.casefold()).is_relative_to(folder.casefold())


def _write(path, said):
    path.write_text(said, encoding="utf-8")
    path.chmod(0o600)


def launch(argv, env):
    """Become the agent, in the place: `<place.json> <claude|pi> -- <program> <args...>`."""
    if len(argv) < 4 or argv[2] != "--" or argv[1] not in CLIENTS:
        raise PlaceError("usage: place.py <place.json> <claude|pi> -- <program> <args...>")
    env = {**env, VARIABLE: argv[0]}
    place = load(env)
    if os.path.realpath(os.getcwd()) not in place["work"]:
        # An agent obeys what it finds where it starts, and may read all of it.
        raise PlaceError("an agent of this run starts only in %s" % " or ".join(place["work"]))
    own = {name: value for name, value in env.items() if AGENTS.fullmatch(name)}
    kept = {**own, **{name: env[name] for name in PASSED if name in env}}
    kept["CLAUDE_ENV_FILE"] = place["shell"]  # Claude runs it before each command, in the sandbox
    if temporary := place["environment"].get("TMPDIR"):
        kept["CLAUDE_CODE_TMPDIR"] = temporary  # what a command prints passes through a file there
    # Never the place's own tools: an agent can write to a copy of one, and leave a `claude` in it.
    kept["PATH"] = env.get("PATH", os.defpath)
    program = arguments(place, argv[1], argv[3:], [name for name in own if name != "TMPDIR"])
    os.execvpe(program[0], program, kept)


if __name__ == "__main__":
    try:
        launch(sys.argv[1:], os.environ)
    except (PlaceError, OSError) as error:
        print("agent-runtime place: %s" % error, file=sys.stderr)
        sys.exit(1)
