"""Local CLI profiles; credentials are resolved only by the worker-side launcher."""

import hashlib
import json
import os
import re
import shlex
from pathlib import Path

BUILTINS = ("claude", "codex", "pi")
PROVIDER_VARIABLES = (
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
)
# The variables Pi itself authenticates with. A pi worker keeps them; every other family loses them:
# a Claude or Codex worker can never use a MiniMax or Pi credential.
PI_PROVIDER_VARIABLES = ("MINIMAX_API_KEY", "PI_API_KEY", "PI_PROVIDER", "PI_MODEL")
# Claude Code's --permission-mode choices. Another provider gives no server-side auto mode review: its profile sets
# CLAUDE_CODE_AUTO_MODE_SERVER=0 and CLAUDE_CODE_AUTO_MODE_MODEL, or picks a mode that needs no classifier.
PERMISSION_MODES = ("acceptEdits", "auto", "bypassPermissions", "dontAsk", "manual", "plan")


class ProfileError(ValueError):
    """Invalid profile configuration or selection."""


def config_path(env):
    home = env.get("HOME") or os.path.expanduser("~")
    override = env.get("AGENT_RUNTIME_PROFILES")
    if override == "~" or (override and override.startswith("~/")):
        override = home + override[1:]
    return Path(
        override
        or Path(env.get("XDG_CONFIG_HOME") or Path(home) / ".config")
        / "agent-runtime"
        / "profiles.json"
    ).absolute()


def load(env, path=None):  # noqa: PLR0912
    path = Path(path) if path is not None else config_path(env)
    try:
        with path.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        # Do not echo file contents or env values, including malformed credentials.
        raise ProfileError(
            "invalid profile config %s: cannot read JSON (%s)" % (path, type(error).__name__)
        ) from error
    problem = None
    if not isinstance(data, dict) or not isinstance(data.get("profiles"), dict):
        problem = "expected a profiles object"
    else:
        for name, profile in data["profiles"].items():
            if not name or "\0" in name or name in BUILTINS:
                problem = "profile names must be nonempty and cannot replace built-ins"
                break
            if not isinstance(profile, dict) or not isinstance(profile.get("cli"), str):
                problem = "each profile needs a CLI family"
                break
            overlay = profile.get("env")
            if not isinstance(overlay, dict):
                problem = "each profile needs an env object"
                break
            for key, value in overlay.items():
                if key.startswith(("HC_", "HERDR_")) or key in ("AGENT_RUNTIME_DISPATCH", "PATH"):
                    problem = "reserved environment variable %s" % key
                    break
                if (
                    not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key)
                    or not isinstance(value, str)
                    or "\0" in value
                ):
                    problem = "env requires variable names and string values without NUL"
                    break
                if value.startswith("$") and not re.fullmatch(r"\$[A-Za-z_][A-Za-z0-9_]*", value):
                    problem = "env references must be $NAME"
                    break
                if key in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY") and not value.startswith(
                    "$"
                ):
                    problem = "%s requires a $NAME credential reference" % key
                    break
            if problem:
                break
            problem = launch_options_problem(profile)
            if problem:
                break
    if problem:
        raise ProfileError("invalid profile config %s: %s" % (path, problem))
    return data["profiles"]


def launch_options_problem(profile):
    """Optional claude-family launch options: a permission mode and a settings file (an allowlist, for example)."""
    mode, settings = profile.get("permission_mode"), profile.get("settings")
    if (mode is not None or settings is not None) and profile["cli"] != "claude":
        return "permission_mode and settings apply only to the claude family"
    if mode is not None and mode not in PERMISSION_MODES:
        return "permission_mode must be one of %s" % ", ".join(PERMISSION_MODES)
    if settings is not None and (
        not isinstance(settings, str)
        or "\0" in settings
        or not (settings.startswith("/") or settings.startswith("~/"))
    ):
        return "settings must be an absolute or ~/ path"
    return None


def claude_launch_args(profile, env):
    """`--permission-mode <mode> [--settings <path>]` for a claude-family worker; built-ins pass profile=None."""
    profile = profile or {}
    args = ["--permission-mode", profile.get("permission_mode") or "auto"]
    settings = profile.get("settings")
    if settings:
        if settings.startswith("~/"):
            settings = (env.get("HOME") or os.path.expanduser("~")) + settings[1:]
        if not Path(settings).is_file():
            raise ProfileError("settings file %s does not exist" % settings)
        args += ["--settings", settings]
    return args


def cli_names(env):
    try:
        return list(BUILTINS) + list(load(env))
    except ProfileError:
        return list(BUILTINS)


def scrubbed_variables(configured):
    """Provider variables plus every key any profile sets: a worker inherits none of them, only its profile's."""
    keys = set(PROVIDER_VARIABLES)
    for profile in configured.values():
        keys.update(profile.get("env", {}))
    return sorted(keys)


def scrub_prefix(env, cli=None):
    """`env -u NAME...` for a built-in spawn, so it runs on the CLI's own login whatever the lead or pane carries.

    The family decides what it keeps: a pi worker authenticates with Pi's own provider variables, so those stay.
    """
    try:
        configured = load(env)
    except ProfileError:
        configured = {}  # the provider variables still go
    keys = set(scrubbed_variables(configured))
    if cli == "pi":
        keys -= set(PI_PROVIDER_VARIABLES)
    return ["env"] + [arg for key in sorted(keys) for arg in ("-u", key)]


def login_shell(env, argv):
    """Run `argv` under the user's login shell, so the worker's environment is the one their startup files
    build at spawn time: Herdr starts a pane without a shell and it would inherit the long-running Herdr
    server's environment instead. The scrub and the profile launcher are part of `argv`, so they run after
    the startup files and a startup file cannot bring a scrubbed key back. No `SHELL`: `argv` as it is."""
    shell = env.get("SHELL")
    if not shell:
        return argv
    return [shell, "-lc", " ".join(shlex.quote(part) for part in argv)]


def profile_fingerprint(profile):
    """Pin the selected configuration without copying provider settings into launch arguments."""
    body = json.dumps(profile, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def launch(argv, env):
    """Resolve references here, immediately before exec; never pass values through argv."""
    expected = None
    if len(argv) >= 5 and argv[2] == "--expect-profile":
        expected = argv[3]
        argv = [*argv[:2], *argv[4:]]
    if len(argv) < 4 or argv[2] != "--":
        raise ProfileError(
            "usage: agent-runtime-profile <profile> <config-path> -- <program> <args...>"
        )
    name, program = argv[0], argv[3:]
    configured = load(env, argv[1])
    if name not in configured:
        raise ProfileError("unknown CLI profile %r" % name)
    if expected is not None and profile_fingerprint(configured[name]) != expected:
        raise ProfileError(
            "managed profile-changed; select the current subscription and obtain a new admission before launching"
        )
    family = configured[name]["cli"]
    if family not in BUILTINS:
        raise ProfileError("profile %r has unsupported CLI family %r" % (name, family))
    overlay = {}
    for key, value in configured[name].get("env", {}).items():
        if value.startswith("$"):
            reference = value[1:]
            if reference not in env:
                raise ProfileError(
                    "profile %r requires environment variable %s" % (name, reference)
                )
            value = env[reference]
        overlay[key] = value
    scrubbed = set(scrubbed_variables(configured))
    worker_env = {key: value for key, value in env.items() if key not in scrubbed}
    worker_env.update(overlay)
    try:
        os.execvpe(program[0], program, worker_env)
    except (OSError, ValueError) as error:
        # execvpe's filename may come from PATH and contain a resolved credential.
        raise ProfileError("cannot exec %s" % program[0]) from error


if __name__ == "__main__":
    import sys

    try:
        launch(sys.argv[1:], os.environ)
    except ProfileError as error:
        print("agent-runtime-profile: %s" % error, file=sys.stderr)
        sys.exit(1)
