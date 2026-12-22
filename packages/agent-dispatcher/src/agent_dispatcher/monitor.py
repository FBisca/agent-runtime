"""A user-owned macOS LaunchAgent supervising bounded quota refreshes only."""

import os
import plistlib
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from . import controls

LAUNCHCTL = "/bin/launchctl"
LABEL = "local.agent-dispatcher.quota"
INTERVAL = 180


def definition() -> bytes:
    # Never persist arbitrary shell environment, project PATH entries or provider identities.
    env = {
        "PATH": os.pathsep.join(
            [
                str(Path(sys.executable).parent),
                str(Path.home() / ".local/bin"),
                "/opt/homebrew/bin",
                "/usr/local/bin",
                "/usr/bin",
                "/bin",
                "/usr/sbin",
                "/sbin",
            ]
        )
    }
    if os.environ.get("XDG_STATE_HOME"):
        env["XDG_STATE_HOME"] = os.environ["XDG_STATE_HOME"]
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [sys.executable, "-I", "-m", "agent_dispatcher.monitor"],
            "EnvironmentVariables": env,
            "StartInterval": INTERVAL,
            "RunAtLoad": True,
            "ProcessType": "Background",
        }
    )


def launchctl(*args: str) -> bool:
    result = subprocess.run(
        [LAUNCHCTL, *args],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        timeout=15,
        check=False,
    )
    # launchctl print returns 113 for a missing service. A failed probe is not absence.
    if args[0] == "print" and result.returncode not in (0, 113):
        raise subprocess.CalledProcessError(result.returncode, [LAUNCHCTL, *args])
    return result.returncode == 0


def job_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def status() -> str:
    try:
        if sys.platform != "darwin":
            return "not installed"
        installed = job_path().exists()
        if launchctl("print", f"gui/{os.getuid()}/{LABEL}"):
            if not installed:
                return "loaded without a login plist; run agent-dispatcher stop for recovery steps"
            return "loaded (every 3 minutes)"
        return "installed but not loaded" if installed else "not installed"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def change(action: str) -> str:
    if sys.platform != "darwin":
        raise controls.ControlError(
            "Background refresh requires macOS; use quota refresh --provider all."
        )
    if action == "start":
        if not controls.sampling_request("sampling_routes"):
            raise controls.ControlError("Configure local quota routes before starting the monitor.")
    elif action == "stop":
        # Stopping a collector must still work when the sampling database is down.
        runtime = controls.runtime_boundary()
        try:
            runtime.require_operator()
        except runtime.ControlError as error:
            raise controls.ControlError(str(error)) from error
    else:
        raise controls.ControlError("Use start or stop.")
    path = job_path()
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{LABEL}"
    try:
        job = definition()
        if path.is_symlink() or (path.exists() and path.read_bytes() != job):
            plist = shlex.quote(str(path))
            raise controls.ControlError(
                f"The quota LaunchAgent at {path} differs from what this Python, XDG_STATE_HOME "
                f"and release would install, so it was left unchanged. Run `plutil -p {plist}`; "
                "if it runs agent_dispatcher.monitor, remove it with "
                f"`{LAUNCHCTL} bootout {target}` after verifying the job with "
                f"`{LAUNCHCTL} print {target}`, "
                f"then `rm {plist}`, and run agent-dispatcher start to install it again."
            )
        loaded = launchctl("print", target)
        if loaded and not path.exists():
            raise controls.ControlError(
                f"A job is loaded as {LABEL} with no plist at {path}, so it was left running. "
                f"Run `{LAUNCHCTL} print {target}`; if it runs agent_dispatcher.monitor, unload "
                f"it with `{LAUNCHCTL} bootout {target}` and retry."
            )
        if action == "stop":
            if loaded and not launchctl("bootout", domain, str(path)):
                raise controls.ControlError(
                    "Cannot unload the quota monitor; check the login session and retry."
                )
            path.unlink(missing_ok=True)
            return "Quota monitor stopped. Saved limits and operator intent are unchanged."
        if loaded:
            return "Quota monitor already loaded."
        install(path, domain, job)
        return "Quota monitor started: refresh now, every 3 minutes and on login. Issue dispatch unchanged."
    except (OSError, subprocess.SubprocessError) as error:
        raise controls.ControlError(
            "Cannot manage quota refresh; check the user LaunchAgents directory and login session."
        ) from error


def install(path: Path, domain: str, job: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        if not path.exists():
            # Publish a complete private definition without replacing an existing job.
            with tempfile.NamedTemporaryFile(dir=path.parent) as stream:
                stream.write(job)
                stream.flush()
                os.link(stream.name, path)
                created = True
        if not launchctl("bootstrap", domain, str(path)):
            raise controls.ControlError(
                "Unable to load the quota monitor; check login permissions and retry."
            )
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        if created:
            undo_interrupted_install(path, domain, job)
        if isinstance(error, KeyboardInterrupt):
            raise
        raise controls.ControlError(
            "Quota monitor startup timed out; inspect status and retry."
        ) from error
    except (OSError, controls.ControlError):
        if created:
            path.unlink(missing_ok=True)
        raise


def undo_interrupted_install(path: Path, domain: str, job: bytes) -> None:
    """A timeout can follow acceptance. Undo only our new definition, never a label alone."""
    target = f"{domain}/{LABEL}"
    try:
        if not path.is_symlink() and path.read_bytes() == job:
            try:
                if launchctl("bootout", domain, str(path)):
                    return
            finally:
                if not path.is_symlink() and path.read_bytes() == job:
                    path.unlink()
    except (OSError, subprocess.SubprocessError):
        pass
    raise controls.ControlError(
        f"Startup interrupted. Check {path} and run `{LAUNCHCTL} print {target}`. "
        f"If the loaded job runs agent_dispatcher.monitor, unload it with "
        f"`{LAUNCHCTL} bootout {target}` before retrying."
    )


def tick() -> int:
    """Bound the entire refresh including provider startup and publication."""
    try:
        return subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "agent_dispatcher.cli",
                "quota",
                "refresh",
                "--provider",
                "all",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=90,
            check=False,
        ).returncode
    except (OSError, subprocess.SubprocessError):
        return 2


if __name__ == "__main__":
    raise SystemExit(tick())
