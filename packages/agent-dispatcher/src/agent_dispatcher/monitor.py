"""A user-owned macOS LaunchAgent supervising bounded quota refreshes only."""

import os
import plistlib
import subprocess
import sys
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
    return (
        subprocess.run(
            [LAUNCHCTL, *args],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=15,
            check=False,
        ).returncode
        == 0
    )


def job_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def status() -> str:
    try:
        if not job_path().exists():
            return "not installed"
        if launchctl("print", f"gui/{os.getuid()}/{LABEL}"):
            return "loaded (every 3 minutes)"
        return "installed but not loaded"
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
    try:
        job = definition()
        if path.is_symlink() or (path.exists() and path.read_bytes() != job):
            raise controls.ControlError(
                "Different quota service definition found; inspect the LaunchAgent before changing it."
            )
        loaded = launchctl("print", f"{domain}/{LABEL}")
        if loaded and not path.exists():
            raise controls.ControlError(
                "Unrecognized loaded job; inspect the quota LaunchAgent before changing it."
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
            with path.open("xb") as stream:
                created = True
                os.fchmod(stream.fileno(), 0o600)
                stream.write(job)
        if not launchctl("bootstrap", domain, str(path)):
            raise controls.ControlError(
                "Unable to load the quota monitor; check login permissions and retry."
            )
    except (OSError, subprocess.SubprocessError, controls.ControlError):
        if created:
            path.unlink(missing_ok=True)
        raise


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
