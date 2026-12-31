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

from .managed_samples import FORGET, ROUTES, decode_state, number, operator, organizations_since

# A provider rounds what it reports, so two readings of the same use can be this far apart.
SLIP_PERCENT = 1
# A provider can work out the end of the week anew for each reading; a new week is never this near.
SAME_WEEK_SECONDS = 600
JUMPS_KEPT = 20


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
                f"history=CASE WHEN ? THEN history ELSE {FORGET} END, config=excluded.config",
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
    today = local.date().isoformat()
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    history = decode_state(row[1]) if row[1] else {}
    weeks, jumps = _weeks(history), history.get("jumps", [])
    seen, latest = history.get("seen") or {}, history.get("latest")
    before = seen.get("reserved", latest["weekly"]["used_percent"]) if latest else 0
    close = bool(latest) and (
        sample["observed_at"] - latest["observed_at"] < sampling["max_age_seconds"]
    )
    if history.get("date") != today:
        if weeks and sample["observed_at"] == midnight:
            jumps = [*jumps, *_add(weeks, sample, close)]  # it closes the day before it
            prior = None
        history = {"date": today, **_opening(db, route, midnight, history, sample, prior)}
        weeks = [] if history.get("reason") else [_reopened(week, prior) for week in weeks]
    elif history.get("baseline_at") is None and not history.get("reason"):
        # Older publishers retained only the newest weekly reading. Anchor once, before
        # comparing the new reading.
        anchored = prior is not None and history.get("latest") == prior
        if anchored and organizations_since(db, route, midnight) is not None:
            history["baseline_at"] = prior["observed_at"]
        else:
            history["reason"] = "daily-baseline-missing"
    known = len(weeks)
    came = _add(weeks, sample, close)
    opened = history.get("baseline_at")
    if 0 < known < len(weeks) and opened is not None:
        history["rolled_over"] = True
        if organizations_since(db, route, float(opened)) is None:
            # What the weeks show may be of two allowances.
            weeks = weeks[-1:]
            came = [{**jump, "counted": None} for jump in came]
            history.update(baseline_at=None, reason="daily-discontinuity")
    highest = weeks[-1]["highest"]
    # One reading is no proof that a week ended or a count fell, so the reserve waits for two.
    reserved = highest if weeks[-1]["again"] else max(highest, before)
    # A week that ended before today adds nothing and cannot show again.
    weeks = [
        week
        for week in weeks
        if week is weeks[-1]
        or week["resets_at"] > sample["observed_at"]
        or week["highest"] != week["opened"]
    ]
    # Current minus baseline is the day's use, also for an older runtime sharing the store.
    counted = history.get("baseline_at") is not None
    history["baseline"] = float(Decimal(str(highest)) - _used(weeks)) if counted else None
    history["latest"] = {**sample, "weekly": {**sample["weekly"], "used_percent": highest}}
    history["seen"] = {"at": sample["observed_at"], "weeks": weeks, "reserved": reserved}
    if jumps or came:
        history["jumps"] = [*jumps, *came][-JUMPS_KEPT:]
    db.execute("UPDATE quota SET history=? WHERE route=?", (json.dumps(history), route))


def _weeks(history: dict) -> list[dict]:
    """The weekly counts seen today, the current one last: where today's use of each starts and the
    highest it read. A count that fell within its week goes on as another one."""
    latest, seen = history.get("latest"), history.get("seen")
    if not latest:
        return []
    if seen and seen["at"] == latest["observed_at"]:
        return seen["weeks"]
    # Written by a runtime that knows one week alone.
    used, opened = latest["weekly"]["used_percent"], history.get("baseline")
    return [
        {
            "resets_at": latest["weekly"]["resets_at"],
            "opened": used if opened is None else opened,
            "highest": used,
            "again": True,
        }
    ]


def _add(weeks: list[dict], sample: dict, close: bool) -> list[dict]:
    """Count a reading in the week it goes on from, or open another one and say what jumped.

    Every week counts its own growth, so a provider that goes back to an answer it gave before
    adds only what that one grew. `again` says that a week was read twice in a row.
    """
    used, resets_at = sample["weekly"]["used_percent"], sample["weekly"]["resets_at"]
    last = weeks[-1] if weeks else None
    same = [week for week in weeks if _same_week(week["resets_at"], resets_at)]
    for week in same:
        week["resets_at"] = resets_at
    # How much higher the reading is than each count of its week.
    new = Decimal(str(used))
    grew = [(new - Decimal(str(week["highest"])), week) for week in same]
    fits = [(growth, week) for growth, week in grew if growth >= -SLIP_PERCENT]
    fell = [-growth for growth, week in grew if growth < -SLIP_PERCENT]
    # Within one week a lower count is a restart, with the use since then, or a correction, taken
    # to hide no more use than it took back. All of a week not seen before counts.
    counted = min([new, *fell]) if weeks else Decimal(0)
    growth, week = min(fits, key=lambda each: each[0], default=(None, None))
    going_on = next((week for _, week in fits if week is last and week["again"]), None)
    if going_on and not close:
        week = going_on  # after a gap, all that the count read last grew is use
    elif growth is not None and fell and growth > counted:
        week = None  # one that fell explains the reading with less use
    if week:
        # A slip back leaves the highest. The opening may have been rounded up the same way.
        week["opened"] = min(week["opened"], used)
        week["highest"] = max(week["highest"], used)
        week["again"] = week is last
        weeks[:] = [each for each in weeks if each is not week] + [week]
        return []
    weeks.append(
        {
            "resets_at": resets_at,
            "opened": float(new - counted),
            "highest": used,
            "again": False,
        }
    )
    if last is None or not (used or last["highest"]):
        return []  # nothing to compare with, or an idle week that moves with the clock
    return [
        {
            "at": sample["observed_at"],
            "from": {"used_percent": last["highest"], "resets_at": last["resets_at"]},
            "to": {"used_percent": used, "resets_at": resets_at},
            "counted": float(counted),
        }
    ]


def _used(weeks: list[dict]) -> Decimal:
    each = (Decimal(str(week["highest"])) - Decimal(str(week["opened"])) for week in weeks)
    return sum(each, Decimal(0))


def _reopened(week: dict, prior: dict | None) -> dict:
    """A week on a new day. The last reading as it came opens it, where the ledger kept a higher."""
    opened, weekly = week["highest"], (prior or {}).get("weekly")
    if weekly and _same_week(week["resets_at"], weekly["resets_at"]):
        if opened - SLIP_PERCENT <= weekly["used_percent"]:
            opened = min(opened, weekly["used_percent"])
    return {**week, "opened": opened}


def _opening(db, route, midnight, history, sample, prior) -> dict:  # noqa: PLR0913
    """From when a new day counts, or why it cannot. A lost ledger is not a new subscription."""
    previous = history.get("latest")
    first = (
        previous is None
        and "date" not in history
        and prior is None
        and not db.execute(
            "SELECT 1 FROM sampling_reset WHERE route=? AND observed_at>=?", (route, midnight)
        ).fetchone()
    )
    if sample["observed_at"] == midnight or (
        first and organizations_since(db, route, midnight) is not None
    ):
        return {"baseline_at": sample["observed_at"]}
    # No age limit: all use since the last reading counts toward today, however old it is.
    if (
        previous
        and previous["observed_at"] < midnight
        and organizations_since(db, route, previous["observed_at"]) is not None
    ):
        return {"baseline_at": previous["observed_at"], "carried": True}
    # Distinguish withheld openings from a legacy monitor's unmarked, unopened day.
    return {"baseline_at": None, "reason": "daily-baseline-missing"}


def _same_week(one: float, other: float) -> bool:
    return abs(one - other) <= SAME_WEEK_SECONDS


def invalidate_conflicting_opening(db, route: str, sample: dict) -> bool:
    """Late weekly evidence must agree with what one of the day's weeks already showed."""
    row = db.execute("SELECT history FROM quota WHERE route=?", (route,)).fetchone()
    history = decode_state(row[0]) if row and row[0] else {}
    opening_at = history.get("baseline_at")
    if opening_at is None or sample["observed_at"] < opening_at:
        return False
    used = sample["weekly"]["used_percent"]
    for week in _weeks(history):
        highest = week["highest"]
        if sample["observed_at"] == opening_at:  # it may have been rounded up
            highest = min(highest, week["opened"] + SLIP_PERCENT)
        if _same_week(week["resets_at"], sample["weekly"]["resets_at"]):
            if week["opened"] <= used <= highest:
                return False
    db.execute(f"UPDATE quota SET history={FORGET} WHERE route=?", (route,))
    return True


def _standing(history: dict, observation: dict) -> dict:
    """The observation with the higher weekly reading that the ledger kept after a slip."""
    kept, weekly = (history.get("latest") or {}).get("weekly"), observation.get("weekly")
    if not kept or not weekly or kept["resets_at"] != weekly["resets_at"]:
        return observation
    used = max(kept["used_percent"], weekly["used_percent"])
    return {**observation, "weekly": {**weekly, "used_percent": used}}


def _reserved(history: dict, observation: dict) -> dict:
    """The observation with the weekly use that the reserve is judged by."""
    seen = history.get("seen") or {}
    if "weekly" not in observation or seen.get("at") != observation["observed_at"]:
        return observation
    weekly = {**observation["weekly"], "used_percent": seen["reserved"]}
    return {**observation, "weekly": weekly}


def evaluate_quota(policy: dict, provider: dict, history: dict, now: float) -> dict:
    result: dict = {
        "state": "unknown",
        "available": False,
        "reason": "daily-baseline-missing",
        "daily_used_percent": None,
        "headroom": None,
        "jumps": history.get("jumps", []),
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
    observation = _reserved(history, observation)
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
