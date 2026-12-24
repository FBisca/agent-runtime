"""Which model would investigate one issue, decided before anything is reviewed or spent.

Triage has its own two tiers and its own local defaults; no orchestration setting reaches it.
Resolving a route only reads quota evidence: it reserves nothing and starts no client.
"""

import json
import os
from collections.abc import Mapping
from pathlib import Path

from . import controls
from .discovery import PreviewError

DEFAULT_TIER = "regular"
# The only models each tier may use, as the client of each managed route is given them. Exact ids,
# not aliases that a newer client could point elsewhere.
APPROVED = {
    "regular": {"claude-code": "claude-sonnet-5-6", "pi-openai": "openai-codex/gpt-6.1-sol"},
    "simple": {"claude-code": "claude-haiku-5-5", "pi-openai": "openai-codex/gpt-6.1-terra"},
}
TIER_EFFORT = {"regular": "high", "simple": "medium"}
# What all four approved models take in both clients. A level a client would quietly map onto
# another is left out.
EFFORTS = ("low", "medium", "high", "xhigh", "max")


class Refused(PreviewError):
    """No route: the limiting condition and the way out. Nothing was started."""


def approved_route(tier: str, text) -> dict:
    """`provider/model@effort` as a route of this tier, or a refusal naming what rules it out."""
    name, at, effort = text.rpartition("@") if isinstance(text, str) else ("", "", "")
    provider, slash, model = name.partition("/")
    if not (at and slash and effort):
        raise Refused(f"write the route as provider/model@effort, not {text!r}")
    if APPROVED[tier].get(provider) != model:
        for other, models in APPROVED.items():
            if models.get(provider) == model:
                raise Refused(
                    f"{name} is not approved for {tier} triage; pass --difficulty {other} to use it"
                )
        choices = " or ".join(f"{route}/{exact}" for route, exact in APPROVED[tier].items())
        raise Refused(f"{name} is not approved for {tier} triage; choose {choices}")
    if effort not in EFFORTS:
        raise Refused(
            f"effort {effort} is not supported on {name}; choose one of {', '.join(EFFORTS)}"
        )
    return {"provider": provider, "model": model, "effort": effort}


def built_in(provider: str, tier: str = DEFAULT_TIER) -> dict:
    """The route this provider has on a tier unless the operator names another."""
    return {"provider": provider, "model": APPROVED[tier][provider], "effort": TIER_EFFORT[tier]}


def defaults_path() -> Path:
    root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    if not root.is_absolute():
        # A relative one would let whatever checkout the command runs in supply the defaults.
        raise Refused("XDG_CONFIG_HOME must be absolute; set it to your local config directory")
    return root / "agent-dispatcher" / "triage-routes.json"


def default_routes(tier: str) -> list[dict]:
    """The operator's routes for this tier, or the built-in ones where they name none."""
    path = defaults_path()
    try:
        try:
            configured = json.loads(path.read_bytes())
        except FileNotFoundError:
            configured = {}
        except OSError as error:
            raise Refused("it cannot be read") from error
        except (ValueError, RecursionError) as error:
            raise Refused("it is not JSON") from error
        if not isinstance(configured, dict) or set(configured) - set(APPROVED):
            raise Refused(f"it must be an object with no keys but {' and '.join(APPROVED)}")
        # Both tiers are checked, so that a mistake does not wait for the run that needs it.
        routes = {}
        for name, models in APPROVED.items():
            listed = configured.get(name, [name_of(built_in(route, name)) for route in models])
            if not isinstance(listed, list) or not listed:
                raise Refused(f"{name} must be a list of routes")
            routes[name] = [approved_route(name, text) for text in listed]
            if len({route["provider"] for route in routes[name]}) != len(routes[name]):
                raise Refused(f"{name} may name only one route per provider")
    except Refused as error:
        raise PreviewError(
            f"the local triage defaults {path} are invalid: {error} — fix that file, or remove "
            "it to use the built-in routes"
        ) from error
    return routes[tier]


def name_of(route: dict) -> str:
    return f"{route['provider']}/{route['model']}@{route['effort']}"


def limit_on(provider: dict | None) -> tuple[str, str] | None:
    """Why this provider's evidence cannot carry a new assignment, and the remedy; None if it can."""
    if provider is None:
        return "no-sampling-mapping", "map it with agent-dispatcher quota configure --file"
    quota = provider["quota"]
    if not quota["available"]:
        return quota["reason"], quota["remedy"]
    # A failed latest read can hide a changed account, however fresh the earlier reading is.
    if provider["last_read_reason"] != "ok":
        return (
            f"latest-read-failed ({provider['last_read_reason']})",
            "refresh its quota with agent-dispatcher quota refresh and retry once it succeeds",
        )
    # Where no reserve holds a spent window, spending past it is billed outside the subscription.
    if any(
        provider["observation"].get(window, {}).get("used_percent", 0) >= 100
        for window in ("short", "weekly")
    ):
        return "allowance-exhausted", "wait for the window to reset, then refresh its quota"
    if quota.get("headroom") is None:
        raise controls.ControlError(
            "The installed runtime reports no quota headroom to rank routes by; upgrade "
            "agent-runtime and agent-dispatcher together and retry."
        )
    return None


def resolve(
    tier: str,
    override: str | None,
    closed: Mapping[str, str | None] | None = None,
    *,
    anyway: bool = False,
) -> dict:
    """The one route a new assignment of this tier would use now, with what it was chosen from.

    An override is for this call alone and is never replaced: the route it names is used or
    refused. `closed` gives, by provider, why this caller cannot launch a route now. With `anyway` an
    override is used though a limit holds it, for a caller whose review asks the operator to run
    past that limit. Raises PreviewError when there is no route, and ControlError when the runtime
    cannot say.
    """
    routes = [approved_route(tier, override)] if override is not None else default_routes(tier)
    providers = controls.request("status")["providers"]
    eligible, excluded = [], []
    for route in routes:
        provider = providers.get(route["provider"])
        reason = (closed or {}).get(route["provider"])
        limit = ("route-closed", reason) if reason else limit_on(provider)
        if limit and not reason and anyway and override is not None and provider:
            eligible.append({**route, "headroom": 0.0})  # nothing shows that any is left
        elif limit is None:
            eligible.append({**route, "headroom": provider["quota"]["headroom"]})
        else:
            excluded.append({**route, "reason": limit[0], "remedy": limit[1]})
    if not eligible:
        limits = "; ".join(
            f"{route['provider']}: {route['reason']} ({route['remedy'].rstrip('.')})"
            for route in excluded
        )
        refused = (
            f"the {override} override is not eligible"
            if override is not None
            else f"no eligible {tier} triage route"
        )
        named = (
            " To run past a limit this once, name the route with --route and approve it in your "
            "own terminal."
            if anyway and override is None
            else ""
        )
        raise Refused(
            f"{refused}: {limits} — nothing was started and no other route is tried.{named}"
        )
    # Most headroom first; the provider's name breaks a tie, the same way every time.
    eligible.sort(key=lambda route: (-route["headroom"], route["provider"]))
    chosen = eligible[0]
    return {
        "tier": tier,
        "provider": chosen["provider"],
        "model": chosen["model"],
        "effort": chosen["effort"],
        "chosen_by": "override" if override is not None else "headroom",
        "candidates": [
            {"route": name_of(route), "headroom": route["headroom"]} for route in eligible
        ]
        + [{"route": name_of(route), "reason": route["reason"]} for route in excluded],
    }


def render(route: dict) -> str:
    lines = [
        f"Tier: {route['tier']}",
        f"Provider: {route['provider']}",
        f"Model: {route['model']}",
        f"Effort: {route['effort']}",
        "Chosen by: your --route override, for this run only"
        if route["chosen_by"] == "override"
        else "Chosen by: most remaining headroom",
    ]
    lines += [
        f"Candidate: {row['route']} "
        + (
            f"{row['headroom']:.0%} of its tightest allowance left"
            if "headroom" in row
            else f"not eligible ({row['reason']})"
        )
        for row in route["candidates"]
    ]
    lines.append("Preview only: nothing was reserved, sent or spent.")
    return "\n".join(lines)
