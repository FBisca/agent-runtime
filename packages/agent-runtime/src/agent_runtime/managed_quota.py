"""Conservative subscription-wide quota decisions for managed routes.

The operator configures a complete route map through configure_quota(version=1).
Each route opts in unless enabled=False and needs daily_limit_percent and/or
reserve_percent (finite 0..100); daily rules also require an IANA timezone.
The account and freshness remain explicit configure_sampling inputs. No defaults
or rules here enable dispatch. Invalid policies are stored only as bounded reasons.

providers[route].available describes observation freshness for compatibility;
providers[route].quota.available is the independent quota decision. An eligible
quota never overrides the operator intent, capacity or the disabled execution pool.
"""

import json
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .managed_samples import ROUTES, decode_state, number, operator, organizations_since

# A provider rounds what it reports, so two readings of the same use can be this far apart.
SLIP_PERCENT = 1


def configure_quota(routes: dict, *, version: int = 1) -> dict:
    """Replace local operator rules; this never opts the execution pool in."""
    from . import managed_controls as controls

    operator(version)
    if not isinstance(routes, dict) or any(
        not isinstance(route, str) or not 1 <= len(route) <= 80 for route in routes
    ):
        raise controls.ControlError(
            "Invalid quota routes; use explicit local route names and rules."
        )
    configured = {route: checked_policy(route, policy) for route, policy in routes.items()}
    with controls.control_database(write=True) as db:
        for (route,) in db.execute("SELECT route FROM quota").fetchall():
            if route not in routes:
                db.execute("DELETE FROM quota WHERE route=?", (route,))
        for route, policy in configured.items():
            previous = db.execute("SELECT config FROM quota WHERE route=?", (route,)).fetchone()
            previous_policy = decode_state(previous[0]) if previous else {}
            # Reserves are independent restrictions, not part of the daily evidence identity.
            compatible = all(
                previous_policy.get(key) == policy.get(key)
                for key in ("daily_limit_percent", "timezone", "disabled_reason")
            )
            db.execute(
                "INSERT INTO quota(route,config) VALUES (?,?) ON CONFLICT(route) DO UPDATE SET "
                "history=CASE WHEN ? THEN history END, config=excluded.config",
                (route, json.dumps(policy, sort_keys=True), compatible),
            )
    return controls.operator_request("status")


def checked_policy(route: str, policy) -> dict:
    """Invalid or unsupported policy is visible, but can never confer permission."""
    if route not in ROUTES:
        return {"disabled_reason": "unsupported-route"}
    if not isinstance(policy, dict) or set(policy) - {
        "enabled",
        "daily_limit_percent",
        "reserve_percent",
        "timezone",
    }:
        return {"disabled_reason": "invalid-policy"}
    if type(policy.get("enabled", True)) is not bool:
        return {"disabled_reason": "invalid-policy"}
    if policy.get("enabled") is False:
        return {"disabled_reason": "route-opted-out"}
    rules = {
        key: policy[key] for key in ("daily_limit_percent", "reserve_percent") if key in policy
    }
    if not rules:
        return {"disabled_reason": "no-rules"}
    if any(not number(value) or not 0 <= value <= 100 for value in rules.values()):
        return {"disabled_reason": "invalid-policy"}
    if "daily_limit_percent" in rules:
        zone = policy.get("timezone")
        try:
            if not isinstance(zone, str):
                return {"disabled_reason": "invalid-timezone"}
            ZoneInfo(zone)
        except (ValueError, ZoneInfoNotFoundError):
            return {"disabled_reason": "invalid-timezone"}
        rules["timezone"] = zone
    return rules


def record_observation(db, route: str, sample: dict, sampling: dict, prior: dict | None) -> None:
    """Update the day ledger atomically with a newly accepted observation."""
    row = db.execute("SELECT config,history FROM quota WHERE route=?", (route,)).fetchone()
    if row is None:
        return
    policy = decode_state(row[0])
    if "daily_limit_percent" not in policy or "weekly" not in sample:
        return
    local = datetime.fromtimestamp(sample["observed_at"], ZoneInfo(policy["timezone"]))
    history = _opening(
        db, route, local, decode_state(row[1]) if row[1] else {}, sample, prior, sampling
    )
    previous = history.get("latest")
    opened = history.get("baseline_at")
    if previous and opened is not None and rolled_over(previous, sample, sampling):
        if organizations_since(db, route, opened) is not None:
            # The old window's tail is unseen, so all of it since the opening counts as used.
            # Restating the opening in the new window's scale makes it negative: current minus
            # baseline stays the bound, for this code and for an older runtime sharing the store.
            history["baseline"] = float(Decimal(str(history["baseline"])) - 100)
            history["rolled_over"] = True
            previous = None
    elif previous and opened is not None and started_early(previous, sample, sampling):
        if organizations_since(db, route, opened) is not None:
            # What the old window showed since the opening, restated in the new window's scale.
            used = Decimal(str(previous["weekly"]["used_percent"]))
            history["baseline"] = float(Decimal(str(history["baseline"])) - used)
            history["rolled_over"] = True
            previous = None
    if previous and slipped(previous, sample):
        # The higher reading stands, so that slips one after another add up to no allowance.
        # The opening may have been rounded up the same way, so it takes the lower one.
        if history["baseline"] is not None:
            history["baseline"] = min(history["baseline"], sample["weekly"]["used_percent"])
        highest = {**sample["weekly"], "used_percent": previous["weekly"]["used_percent"]}
        sample = {**sample, "weekly": highest}
    elif previous and (
        previous["weekly"]["resets_at"] != sample["weekly"]["resets_at"]
        or previous["weekly"]["used_percent"] > sample["weekly"]["used_percent"]
    ):
        history.update(baseline=None, baseline_at=None, reason="daily-discontinuity")
    history["latest"] = sample
    db.execute("UPDATE quota SET history=? WHERE route=?", (json.dumps(history), route))


def _opening(db, route, local, history, sample, prior, sampling) -> dict:  # noqa: PLR0913
    """Return the day's ledger. An invalidated ledger is not a new subscription."""
    date = local.date().isoformat()
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    if history.get("date") != date:
        first = (
            not history
            and prior is None
            and not db.execute(
                "SELECT 1 FROM sampling_reset WHERE route=? AND observed_at>=?", (route, midnight)
            ).fetchone()
        )
        previous = history.get("latest")
        history = {"date": date, "baseline": None, "baseline_at": None}
        if sample["observed_at"] == midnight or (
            first and organizations_since(db, route, midnight) is not None
        ):
            history.update(
                baseline=sample["weekly"]["used_percent"], baseline_at=sample["observed_at"]
            )
        # No age limit: in one window use only grows, so charging the whole gap to today is an
        # upper bound however long nothing was read.
        elif previous and (
            previous["observed_at"] < midnight
            and previous["weekly"]["resets_at"] == sample["weekly"]["resets_at"]
            and (
                previous["weekly"]["used_percent"] <= sample["weekly"]["used_percent"]
                or slipped(previous, sample)
            )
            and organizations_since(db, route, previous["observed_at"]) is not None
        ):
            # `prior` is the last reading as it came, where the ledger kept a higher one.
            read = [
                each["weekly"] for each in (previous, sample, prior) if each and "weekly" in each
            ]
            same = [w for w in read if w["resets_at"] == sample["weekly"]["resets_at"]]
            history.update(
                baseline=min(weekly["used_percent"] for weekly in same),
                baseline_at=previous["observed_at"],
                carried=True,
            )
        # All of the new window counts toward today, and what the old one lost since midnight is
        # nothing or was seen.
        elif (
            previous
            and previous["observed_at"] < midnight
            and started_early(previous, sample, sampling, midnight)
            and organizations_since(db, route, previous["observed_at"]) is not None
        ):
            history.update(baseline=0.0, baseline_at=previous["observed_at"], carried=True)
        else:
            # Distinguish withheld openings from a legacy monitor's unmarked, unopened day.
            history["reason"] = "daily-baseline-missing"
    elif history.get("baseline") is None and not history.get("reason"):
        # Older publishers retained only the newest weekly reading. Anchor once, before
        # comparing the new reading, so a decrease or unproven reset still invalidates it.
        if (
            prior
            and history.get("latest") == prior
            and organizations_since(db, route, midnight) is not None
        ):
            history.update(
                baseline=prior["weekly"]["used_percent"], baseline_at=prior["observed_at"]
            )
        else:
            history["reason"] = "daily-baseline-missing"
    return history


def rolled_over(previous: dict, sample: dict, sampling: dict) -> bool:
    """Whether fresh readings on both sides show the weekly window giving way to the next one.

    A window starting exactly where the last one ended also proves the boundary passed:
    checked_sample admits no window that starts after its own reading.
    """
    ended = previous["weekly"]["resets_at"]
    return (
        sample["weekly"]["resets_at"] == ended + 7 * 86400
        and sample["observed_at"] - previous["observed_at"] < sampling["max_age_seconds"]
    )


def started_early(previous: dict, sample: dict, sampling: dict, since: float = 0) -> bool:
    """Whether a new weekly window began before the last one was over, as a provider may decide, and
    readings leave less of the old one unseen, from `since` on, than a reading stays fresh for.

    One that began longer than that before the old one was last read contradicts it."""
    old, new = previous["weekly"], sample["weekly"]
    began = new["resets_at"] - new["window_minutes"] * 60
    return (
        began < old["resets_at"] < new["resets_at"]
        and began - max(previous["observed_at"], since) < sampling["max_age_seconds"]
        and previous["observed_at"] - began < sampling["max_age_seconds"]
    )


def slipped(previous: dict, sample: dict) -> bool:
    """Whether the same window reads up to one point lower, as a provider's rounded count can."""
    old, new = previous["weekly"], sample["weekly"]
    return (
        old["resets_at"] == new["resets_at"]
        and 0
        < Decimal(str(old["used_percent"])) - Decimal(str(new["used_percent"]))
        <= SLIP_PERCENT
    )


def invalidate_conflicting_opening(db, route: str, sample: dict) -> bool:
    """Late weekly evidence must agree with the retained daily interval's bounds."""
    row = db.execute("SELECT history FROM quota WHERE route=?", (route,)).fetchone()
    if row is None or row[0] is None:
        return False
    history = decode_state(row[0])
    opening_at = history.get("baseline_at")
    if opening_at is None or sample["observed_at"] < opening_at:
        return False
    latest_weekly = history["latest"]["weekly"]
    maximum = (
        history["baseline"]
        if sample["observed_at"] == opening_at
        else latest_weekly["used_percent"]
    )
    same_window = sample["weekly"]["resets_at"] == latest_weekly["resets_at"]
    if same_window and history["baseline"] <= sample["weekly"]["used_percent"] <= maximum:
        return False
    db.execute("UPDATE quota SET history=NULL WHERE route=?", (route,))
    return True


def _standing(history: dict, observation: dict) -> dict:
    """The observation with the higher weekly reading that the ledger kept after a slip."""
    kept, weekly = (history.get("latest") or {}).get("weekly"), observation.get("weekly")
    if not kept or not weekly or kept["resets_at"] != weekly["resets_at"]:
        return observation
    used = max(kept["used_percent"], weekly["used_percent"])
    return {**observation, "weekly": {**weekly, "used_percent": used}}


def evaluate_quota(policy: dict, provider: dict, history: dict, now: float) -> dict:
    result: dict = {
        "state": "unknown",
        "available": False,
        "reason": "daily-baseline-missing",
        "daily_used_percent": None,
        "headroom": None,
        "remedy": "Refresh the mapped weekly reading. A disputed opening cannot be replaced during the day.",
    }
    if policy.get("disabled_reason") or not policy:
        result.update(
            state="disabled",
            reason=policy.get("disabled_reason", "no-rules"),
            remedy="Configure valid local quota rules for claude-code or pi-openai before admission.",
        )
        return result
    if not provider["available"]:
        result.update(reason=provider["reason"], remedy=provider["remedy"])
        return result
    observation = _standing(history, provider["observation"])
    if "daily_limit_percent" in policy and "weekly" not in observation:
        result.update(
            reason="weekly-window-required",
            remedy="Select the weekly window and refresh before applying a daily allowance.",
        )
        return result
    result["reason"] = history.get("reason", result["reason"])
    today = (
        datetime.fromtimestamp(now, ZoneInfo(policy["timezone"])).date().isoformat()
        if "daily_limit_percent" in policy
        else None
    )
    if history.get("baseline") is not None and history.get("date") == today:
        result["daily_used_percent"] = float(
            Decimal(str(observation["weekly"]["used_percent"])) - Decimal(str(history["baseline"]))
        )
        if result["daily_used_percent"] >= policy["daily_limit_percent"]:
            result.update(
                state="held",
                reason="daily-limit-reached",
                remedy="Wait for a proven new local-day baseline or revise the local daily policy.",
            )
        else:
            result.update(state="eligible", available=True, reason="ok")
    if "daily_limit_percent" not in policy:
        result.update(state="eligible", available=True, reason="ok")
    if "reserve_percent" in policy:
        for window in ("weekly", "short"):
            if window not in observation:
                continue
            remaining = Decimal(100) - Decimal(str(observation[window]["used_percent"]))
            if remaining <= Decimal(str(policy["reserve_percent"])):
                result.update(
                    state="held",
                    available=False,
                    reason=f"{window}-reserve-reached",
                    remedy="Wait for all selected balances above the reserve and refresh this route.",
                )
                break
    if result["available"]:
        result["headroom"] = remaining_headroom(policy, observation, result)
        result["remedy"] = (
            "Quota permits evaluation; operator intent and capacity must still allow admission."
        )
    return result


def remaining_headroom(policy: dict, observation: dict, decision: dict) -> float:
    """The unspent fraction of the tightest configured allowance, for an eligible decision only.

    Each rule is measured against its own allowance, so that a large balance behind a high reserve
    does not outrank a small one that is mostly unused.
    """
    fractions = []
    if "daily_limit_percent" in policy and decision["daily_used_percent"] is not None:
        limit = Decimal(str(policy["daily_limit_percent"]))
        fractions.append((limit - Decimal(str(decision["daily_used_percent"]))) / limit)
    if "reserve_percent" in policy:
        reserve = Decimal(str(policy["reserve_percent"]))
        for window in ("weekly", "short"):
            if window in observation:
                used = Decimal(str(observation[window]["used_percent"]))
                fractions.append((100 - used - reserve) / (100 - reserve))
    return float(min(fractions))


def quota_status(db, providers: dict, now: float) -> dict:
    """Read policy and history from the same snapshot as the provider observations."""
    rows = (
        []
        if db.execute("PRAGMA user_version").fetchone()[0] < 3
        else db.execute("SELECT route,config,history FROM quota").fetchall()
    )
    policies = {
        route: (decode_state(config), decode_state(history) if history else {})
        for route, config, history in rows
    }
    result = {}
    for route in sorted(providers.keys() | policies.keys()):
        provider = providers.get(
            route,
            {
                "provider": ROUTES.get(route),
                "available": False,
                "reason": "no-sampling-mapping",
                "age_seconds": None,
                "max_age_seconds": None,
                "observation": None,
                "last_started_at": None,
                "last_read_reason": None,
                "remedy": "Configure the route account and freshness in the local sampling policy.",
            },
        )
        policy, history = policies.get(route, ({}, {}))
        result[route] = {
            **provider,
            "quota": evaluate_quota(
                policy,
                provider,
                history,
                now,
            ),
        }
    return result
