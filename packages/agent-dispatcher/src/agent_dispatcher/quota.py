"""Explicit independent CodexBar refreshes; never part of admission or preview."""

import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from . import controls

COLLECTOR_TIMEOUT_SECONDS = 30
MAX_RESPONSE_BYTES = 1024 * 1024


def search_path() -> str:
    """Where every refresh looks for CodexBar first, whoever starts it: the background monitor has no
    shell PATH, and a panel's or a phone's may name another release before the operator's."""
    return os.pathsep.join(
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


def configure(path: Path) -> dict:
    # Verify the operator before opening a local policy; repository files never configure sampling.
    controls.sampling_request("sampling_routes")
    try:
        if not path.is_absolute() or not path.is_file():
            raise ValueError("An absolute local policy file is required")
        with path.open("rb") as source:
            raw = source.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("Policy is too large")
        policy = json.loads(raw)
        if not isinstance(policy, dict) or set(policy) != {"routes"}:
            raise ValueError("A routes mapping is required")
    except (OSError, ValueError, RecursionError) as error:
        raise controls.ControlError(
            "Cannot read sampling policy; supply one absolute local JSON file containing a routes mapping."
        ) from error
    return controls.sampling_request("configure_sampling", policy["routes"])


def timestamp(value: str) -> float:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("An observation time must identify its timezone")
    return parsed.timestamp()


def parse_reply(raw: bytes, config: dict) -> tuple[dict | None, str]:
    """Normalize the CodexBar 0.60.5 usage JSON shape, not its diagnostics."""
    if len(raw) > MAX_RESPONSE_BYTES:
        return None, "response-too-large"
    try:
        rows = json.loads(raw)
        row = rows[0] if isinstance(rows, list) and len(rows) == 1 else rows
        usage = row["usage"]
        identity = usage["identity"]
        if (
            row.get("error") is not None
            or row["provider"] != config["provider"]
            or identity["providerID"] != config["provider"]
            or identity["accountEmail"] != config["account"]
            or usage.get("accountEmail", config["account"]) != config["account"]
        ):
            return None, "identity-mismatch"
        source = config.get("source", "oauth")
        if source == "cli" and row.get("source") not in (
            "cli",
            {"claude": "claude", "codex": "codex-cli"}[config["provider"]],
        ):
            return None, "invalid-response"
        sample = {
            "source": source,
            "provider": row["provider"],
            "account": identity["accountEmail"],
            "observed_at": timestamp(usage["updatedAt"]),
        }
        # Only a pilot needs the billing organization: a reading that names none, or two, stays
        # usable. Two are marked, since a contradiction is not a missing field.
        named = [
            value
            for value in (identity.get("accountOrganization"), usage.get("accountOrganization"))
            if value
        ]
        if named and all(value == named[0] for value in named):
            sample["organization"] = named[0]
        elif named:
            sample["organizations_disagree"] = True
        for name, key in (("short", "primary"), ("weekly", "secondary")):
            if name not in config.get("windows", ("weekly", "short")):
                continue
            window = usage[key]
            sample[name] = {
                "used_percent": window["usedPercent"],
                "window_minutes": window["windowMinutes"],
                "resets_at": timestamp(window["resetsAt"]),
            }
        return sample, "ok"
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OverflowError,
        RecursionError,
        OSError,
    ):
        return None, "invalid-response"


def collect(config: dict) -> tuple[dict | None, str]:
    source = config.get("source", "oauth")
    selection = [] if source == "cli" else ["--account", config["account"]]
    codexbar = shutil.which("codexbar", path=search_path()) or "codexbar"
    try:
        reply = subprocess.run(
            [
                codexbar,
                "usage",
                "--provider",
                config["provider"],
                *selection,
                "--source",
                source,
                "--format",
                "json",
                "--json-only",
            ],
            capture_output=True,
            timeout=60 if source == "cli" else COLLECTOR_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, "collector-timeout"
    except OSError:
        return None, "collector-unavailable"
    if reply.returncode != 0:
        return None, "collector-failed"
    return parse_reply(reply.stdout, config)


def refresh(provider: str):
    """Publish each route before yielding; never wait for the other provider's I/O."""
    configured = controls.sampling_request("sampling_routes")
    if provider != "all":
        configured = {provider: configured[provider]} if provider in configured else {}
    if not configured:
        raise controls.ControlError(
            "Sampling route is not configured; use agent-dispatcher quota configure --file with an explicit local mapping."
        )
    with ThreadPoolExecutor(max_workers=len(configured)) as collectors:
        pending = {}
        for route, config in configured.items():
            started_at = time.time()
            pending[collectors.submit(collect, config)] = (route, started_at)
        for future in as_completed(pending):
            route, started_at = pending[future]
            sample, reason = future.result()
            try:
                status = controls.sampling_request(
                    "publish_observation",
                    route,
                    sample,
                    started_at=started_at,
                    reason=reason,
                )
            except controls.ControlError:
                # A changed policy or unavailable store must not discard another route's reply.
                status = {
                    "attempt_reason": "publication-refused",
                    "reason": "publication-refused",
                    "available": False,
                    "remedy": "Run agent-dispatcher status; check the local mapping and private storage before refreshing this route.",
                }
            yield {"route": route, **status}
