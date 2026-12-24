"""Read subscription windows over the official clients' stdio protocols. No model turn."""

import argparse
import json
import os
import select
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

from . import quota

TIMEOUT = 30
PROVIDERS = {"claude-code": "claude", "pi-openai": "codex"}
DURATIONS = {"short": 300, "weekly": 10080}


class Refused(Exception):
    """Only a fixed local reason may leave the reader."""


class Peer:
    """One client, one deadline and one byte budget across replies and notifications."""

    def __init__(self, process):
        self.process = process
        self.deadline = time.monotonic() + TIMEOUT
        self.left = quota.MAX_RESPONSE_BYTES
        self.buffer = bytearray()

    def send(self, message):
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        self.process.stdin.flush()

    def receive(self):
        fd = self.process.stdout.fileno()
        while b"\n" not in self.buffer:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                raise Refused("collector-timeout")
            part = os.read(fd, 65536)
            if not part:
                raise Refused("collector-failed")
            self.left -= len(part)
            if self.left < 0:
                raise Refused("response-too-large")
            self.buffer.extend(part)
        line, _, self.buffer = self.buffer.partition(b"\n")
        return json.loads(line)

    def rpc(self, number, method, params):
        self.send({"id": number, "method": method, "params": params})
        while True:
            message = self.receive()
            if message.get("id") == number and "method" not in message:
                if "error" in message:
                    raise Refused("collector-failed")
                return message["result"]

    def control(self, number, **request):
        self.send({"type": "control_request", "request_id": number, "request": request})
        while True:
            message = self.receive()
            if message.get("type") != "control_response":
                continue
            response = message["response"]
            if response["request_id"] == number:
                if response["subtype"] != "success":
                    raise Refused("collector-failed")
                return response["response"]


def _window(used, minutes, reset):
    if type(used) not in (int, float) or not 0 <= used <= 100:
        raise Refused("invalid-response")
    now = time.time()
    if type(reset) not in (int, float) or not now < reset <= now + minutes * 60:
        raise Refused("invalid-response")
    return {"used_percent": used, "window_minutes": minutes, "resets_at": reset}


def _codex(peer, selected):
    peer.rpc(1, "initialize", {"clientInfo": {"name": "agent-quota", "version": "0.1.0"}})
    peer.send({"method": "initialized"})
    identity = peer.rpc(2, "account/read", {"refreshToken": False})
    account = identity["account"]
    if (
        not account
        or account["type"] != "chatgpt"
        or account["planType"] not in ("plus", "pro", "prolite", "promax")
    ):
        raise Refused("identity-mismatch")
    result = peer.rpc(3, "account/rateLimits/read", {"excludeResetCreditDetails": True})
    observed = time.time()
    confirmed = peer.rpc(4, "account/read", {"refreshToken": False})
    limits = result["rateLimits"]
    buckets = result.get("rateLimitsByLimitId")
    if (
        confirmed["account"] != account
        or confirmed.get("userId") != identity.get("userId")
        or limits.get("limitId") not in (None, "codex")
        or (buckets is not None and buckets.get("codex") != limits)
        or limits.get("planType") not in (None, account["planType"])
    ):
        raise Refused("identity-mismatch")
    # A weekly-only subscription reports the week as primary, not secondary.
    windows = {}
    for key in ("primary", "secondary"):
        window = limits.get(key)
        if window is None:
            continue
        minutes = window["windowDurationMins"]
        if type(minutes) is not int or minutes in windows:
            raise Refused("invalid-response")
        windows[minutes] = window
    return (
        account["email"],
        account.get("workspaceName"),
        observed,
        {
            name: _window(w["usedPercent"], minutes, w["resetsAt"])
            for name, minutes in DURATIONS.items()
            if name in selected and (w := windows.get(minutes))
        },
    )


def _claude(peer, selected):
    account = peer.control("1", subtype="initialize")["account"]
    if (
        account.get("apiProvider") != "firstParty"
        or account.get("apiKeySource") is not None
        or account.get("subscriptionType") not in ("Claude Pro", "Claude Max", "Claude Ultra")
    ):
        raise Refused("identity-mismatch")
    # Only the plan windows; do not ask the client to scan past transcripts.
    usage = peer.control("2", subtype="get_usage", skip_behaviors=True)
    if usage.get("rate_limits_available") is not True or not usage.get("rate_limits"):
        raise Refused("collector-failed")
    windows = {}
    for name, key in (("short", "five_hour"), ("weekly", "seven_day")):
        if name not in selected:
            continue
        w = usage["rate_limits"].get(key)
        if w is not None and w.get("utilization") is not None and w.get("resets_at") is not None:
            windows[name] = _window(
                w["utilization"], DURATIONS[name], quota.timestamp(w["resets_at"])
            )
    return account["email"], account.get("organization"), time.time(), windows


def _read(provider, selected):
    path = quota.search_path()
    binary = shutil.which(provider, path=path)
    if not binary:
        raise Refused("collector-unavailable")
    env = {k: os.environ[k] for k in ("HOME", "USER", "LANG", "TMPDIR") if k in os.environ}
    env["PATH"] = path
    args = (
        ["app-server", "--stdio"]
        if provider == "codex"
        else [
            "--safe-mode",
            "--no-session-persistence",
            "--print",
            "--verbose",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--tools",
            "",
            "--strict-mcp-config",
            "--setting-sources",
            "",
        ]
    )
    with (
        tempfile.TemporaryDirectory() as cwd,
        subprocess.Popen(
            [binary, *args],
            env=env,
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as process,
    ):
        peer = Peer(process)
        try:
            result = _codex(peer, selected) if provider == "codex" else _claude(peer, selected)
            assert process.stdin is not None
            process.stdin.close()
            if process.wait(timeout=peer.deadline - time.monotonic()) != 0:
                raise Refused("collector-failed")
            return result
        finally:
            if process.poll() is None:
                process.kill()


def collect(provider: str, config: dict | None = None) -> tuple[dict | None, str]:
    """With a mapping, bind the observation for publication. Otherwise return only public metrics."""
    try:
        selected = config.get("windows", DURATIONS) if config else DURATIONS
        email, organization, observed, windows = _read(provider, selected)
        if (
            not isinstance(email, str)
            or not email.strip()
            or (config and email != config["account"])
        ):
            raise Refused("identity-mismatch")
        if not windows or (config and not all(name in windows for name in selected)):
            raise Refused("invalid-response")
        sample = {"provider": provider, "source": "cli", "observed_at": observed, **windows}
        if config:
            sample["account"] = email
            if organization not in (None, ""):
                if (
                    isinstance(organization, str)
                    and len(organization) <= 320
                    and organization.strip() == organization
                ):
                    sample["organization"] = organization
                else:
                    # Preserve the conflict, not a malformed or unbounded name.
                    sample["organizations_disagree"] = True
        return sample, "ok"
    except Refused as error:
        return None, str(error)
    except subprocess.TimeoutExpired:
        return None, "collector-timeout"
    except OSError:
        return None, "collector-failed"
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        return None, "invalid-response"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Read native subscription limits, without publishing them."
    )
    parser.add_argument("--json", action="store_true", help="JSON is the default")
    parser.add_argument("--provider", choices=["all", *PROVIDERS], default="all")
    args = parser.parse_args(argv)
    report = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        readings = {
            route: pool.submit(collect, provider)
            for route, provider in PROVIDERS.items()
            if args.provider in ("all", route)
        }
        for route, future in readings.items():
            sample, reason = future.result()
            report[route] = {"available": sample is not None, "reason": reason, **(sample or {})}
            if sample is None:
                report[route]["remedy"] = (
                    f"Check the {PROVIDERS[route]} installation and personal sign-in, "
                    f"then retry agent-quota --provider {route}."
                )
    print(json.dumps({"providers": report}, allow_nan=False))
    return 0 if all(row["available"] for row in report.values()) else 2
