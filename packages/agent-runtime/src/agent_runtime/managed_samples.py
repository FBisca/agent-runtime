"""Bounded subscription observations, separate from managed admission.

Only trusted local operator calls can configure or publish. Collector payloads
are untrusted even then: construct the persisted fields rather than copying them.
"""

import json
import math
from typing import TypeGuard

ROUTES = {"claude-code": "claude", "pi-openai": "codex"}
READ_REASONS = {
    "ok",
    "collector-failed",
    "collector-timeout",
    "collector-unavailable",
    "invalid-response",
    "identity-mismatch",
    "invalid-sample",
    "response-too-large",
}
# The plans a person holds alone; a team or enterprise one belongs to an organization.
PERSONAL_PLANS = ("pro", "max")
# Clears what a day counted, and keeps the jumps in it that can say why it was lost.
FORGET = (
    "CASE WHEN json_extract(history,'$.jumps') IS NOT NULL "
    "THEN json_object('jumps',json_extract(history,'$.jumps')) END"
)


def number(value) -> TypeGuard[int | float]:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def decode_state(value: str) -> dict:
    from .managed_controls import ControlError

    try:
        decoded = json.loads(value)
        if isinstance(decoded, dict):
            return decoded
    except (ValueError, RecursionError):
        pass
    raise ControlError(
        "Stored sampling state is invalid; restore the private local control database."
    )


def operator(version: int) -> None:
    from . import managed_controls as controls

    if type(version) is not int or version != controls.API_VERSION:
        raise controls.ControlError(
            "Managed sampling API is incompatible; upgrade agent-runtime and agent-dispatcher."
        )
    controls.require_operator()


def checked_routes(routes: dict) -> dict:
    from .managed_controls import ControlError

    if not isinstance(routes, dict) or set(routes) - ROUTES.keys():
        raise ControlError("Unknown sampling route; explicitly map claude-code or pi-openai.")
    result = {}
    for route, config in routes.items():
        if (
            not isinstance(config, dict)
            or config.get("provider") != ROUTES[route]
            or not isinstance(config.get("account"), str)
            or not 1 <= len(config["account"]) <= 320
            or config["account"].strip() != config["account"]
            or not number(config.get("max_age_seconds"))
            or config["max_age_seconds"] <= 0
        ):
            raise ControlError(
                "Invalid sampling mapping; set the route's provider, exact account and a positive "
                "finite max_age_seconds in the local operator policy."
            )
        result[route] = {key: config[key] for key in ("provider", "account", "max_age_seconds")}
        source = config.get("source", "oauth")
        windows = config.get("windows", ["short", "weekly"])
        if source not in ("oauth", "cli") or windows not in (
            ["weekly"],
            ["short"],
            ["short", "weekly"],
            ["weekly", "short"],
        ):
            raise ControlError(
                "Select oauth or cli and a nonempty list of unique short or weekly windows."
            )
        if source == "cli":
            result[route]["source"] = source
        if len(windows) == 1:
            result[route]["windows"] = windows
    return result


def configure_sampling(routes: dict, *, version: int = 1) -> dict:
    from . import managed_controls as controls

    operator(version)
    configured = checked_routes(routes)
    with controls.control_database(write=True) as db:
        for route in ROUTES:
            config = json.dumps(configured[route], sort_keys=True) if route in configured else None
            previous = db.execute(
                "SELECT config,sample FROM sampling WHERE route=?", (route,)
            ).fetchone()
            if previous is None or previous[0] != config:
                if previous and previous[1]:
                    # Replacing both configuration rows must not create another first reading.
                    db.execute(
                        "INSERT INTO sampling_reset VALUES (?,?) ON CONFLICT(route) DO UPDATE SET "
                        "observed_at=max(observed_at,excluded.observed_at)",
                        (route, decode_state(previous[1])["observed_at"]),
                    )
                db.execute("UPDATE quota SET history=NULL WHERE route=?", (route,))
                db.execute("DELETE FROM billing WHERE route=?", (route,))
                db.execute("DELETE FROM organization_seen WHERE route=?", (route,))
            if route not in configured:
                db.execute("DELETE FROM sampling WHERE route=?", (route,))
                continue
            # A changed binding cannot inherit evidence from a different account.
            db.execute(
                "INSERT INTO sampling(route,config) VALUES (?,?) ON CONFLICT(route) DO UPDATE SET "
                "sample=CASE WHEN config=excluded.config THEN sample END, "
                "conflict_at=CASE WHEN config=excluded.config THEN conflict_at END, "
                "last_started_at=CASE WHEN config=excluded.config THEN last_started_at END, "
                "last_read_reason=CASE WHEN config=excluded.config THEN last_read_reason END, "
                "config=excluded.config",
                (route, config),
            )
    return controls.operator_request("status")


def sampling_routes(*, version: int = 1) -> dict:
    from . import managed_controls as controls

    operator(version)
    with controls.control_database() as db:
        if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 2:
            return {}
        return {
            route: decode_state(config)
            for route, config in db.execute("SELECT route,config FROM sampling")
        }


def organization_field(value) -> bool:
    """Whether `value` can be read as an organization's name or id."""
    return isinstance(value, str) and 1 <= len(value) <= 320 and value.strip() == value


def organization_identity(name, unique) -> str | None:
    """The one string for one billing organization, or None.

    Two organizations can share a name, so a name identifies none without the provider's id. An id
    holds no space, so two different pairs never read alike.
    """
    if not (organization_field(name) and organization_field(unique)):
        return None
    return f"{name} (id {unique})" if unique.split() == [unique] else None


def checked_organization(sample: dict) -> str | None:
    """The billing organization a reading identifies, or None; monitoring needs none."""
    return organization_identity(sample.get("organization"), sample.get("organization_id"))


def note_billing(db, route: str, organization: str | None, observed_at: float) -> None:
    """Keep the organization that every reading since `since` has named, or none of them."""
    query = "SELECT organization,since,latest FROM billing WHERE route=?"
    row = db.execute(query, (route,)).fetchone()
    named, since, latest = row or (organization, observed_at, observed_at)
    if organization == named:
        latest = max(latest, observed_at)
    elif observed_at > latest:
        named, since, latest = organization, observed_at, observed_at
    elif observed_at >= since:  # a late reading that contradicts the others
        named, since = None, latest
    db.execute("INSERT OR REPLACE INTO billing VALUES (?,?,?,?)", (route, named, since, latest))


def billed_organization_at(db, route: str) -> str | None:
    """The one organization behind both the current reading and today's opening one, or None."""
    if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='billing'").fetchone():
        return None
    row = db.execute(
        "SELECT billing.organization,billing.since,billing.latest,sampling.sample,quota.history "
        "FROM billing JOIN sampling USING (route) JOIN quota USING (route) WHERE route=?",
        (route,),
    ).fetchone()
    if row is None or row[0] is None or row[3] is None or row[4] is None:
        return None
    organization, since, latest, sample, history = row
    opened = decode_state(history).get("baseline_at")
    if opened is None or opened < since or decode_state(sample)["observed_at"] != latest:
        return None
    return organization


def note_organization(db, route: str, sample: dict, observed_at: float) -> None:
    """Keep each organization name and id a reading gave, and whether one could not be trusted.

    Billing above forgets a partial identity, and so could not tell a missing field from a
    conflicting one.
    """
    given = (("name", sample.get("organization")), ("id", sample.get("organization_id")))
    seen = [(field, value) for field, value in given if value is not None]
    if sample.get("organizations_disagree") or not all(organization_field(v) for _, v in seen):
        seen = [("conflict", "")]
    for field, value in seen:
        db.execute(
            "INSERT INTO organization_seen VALUES (?,?,?,?) ON CONFLICT(route,field,value) "
            "DO UPDATE SET latest=max(latest,excluded.latest)",
            (route, field, value, observed_at),
        )

    # A late or same-time report may add identity evidence without advancing the sample.
    # Withdraw the bound in the publishing transaction, including for older readers.
    if seen:
        row = db.execute("SELECT history FROM quota WHERE route=?", (route,)).fetchone()
        history = decode_state(row[0]) if row and row[0] else {}
        opened = history.get("baseline_at")
        # Both bounds compare readings across time, which only holds within one organization.
        if (history.get("carried") or history.get("rolled_over")) and opened is not None:
            if organizations_since(db, route, opened) is None:
                db.execute(f"UPDATE quota SET history={FORGET} WHERE route=?", (route,))


def organization_evidence_at(db, route: str) -> dict | None:
    """The organization name and id the readings since today's opening give, each None if none does.

    None when they conflict, or when there is no reading and daily opening one to judge by.
    """
    query = "SELECT 1 FROM sqlite_master WHERE name='organization_seen'"
    if db is None or not db.execute(query).fetchone():
        return None
    row = db.execute(
        "SELECT sampling.sample,quota.history FROM sampling JOIN quota USING (route) WHERE route=?",
        (route,),
    ).fetchone()
    if row is None or row[0] is None or row[1] is None:
        return None
    opened = decode_state(row[1]).get("baseline_at")
    if opened is None:
        return None
    return organizations_since(db, route, opened)


def organizations_since(db, route: str, since: float) -> dict | None:
    """The one organization name and id the readings since `since` gave, or None if they conflict."""
    seen = db.execute(
        "SELECT field,value FROM organization_seen WHERE route=? AND latest>=?", (route, since)
    ).fetchall()
    found = dict(seen)
    if "conflict" in found or len(found) != len(seen):  # a field with two values
        return None
    return {"name": found.get("name"), "id": found.get("id")}


def billed_organization(route: str, *, version: int = 1) -> str | None:
    from . import managed_controls as controls

    operator(version)
    with controls.control_database() as db:
        return billed_organization_at(db, route)


def organization_evidence(route: str, *, version: int = 1) -> dict | None:
    from . import managed_controls as controls

    operator(version)
    with controls.control_database() as db:
        return organization_evidence_at(db, route)


def checked_sample(sample: dict | None, config: dict, now: float) -> dict | None:
    if not isinstance(sample, dict):
        return None
    if sample.get("provider") != config["provider"] or sample.get("account") != config["account"]:
        return None
    if sample.get("source", "oauth") != config.get("source", "oauth"):
        return None
    observed = sample.get("observed_at")
    if not number(observed) or not 0 < observed <= now:
        return None
    result = {"provider": config["provider"], "observed_at": observed}
    for name, duration in (("short", 300), ("weekly", 10080)):
        if name not in config.get("windows", ("weekly", "short")):
            continue
        window = sample.get(name)
        if (
            not isinstance(window, dict)
            or not number(window.get("used_percent"))
            or not 0 <= window["used_percent"] <= 100
            or type(window.get("window_minutes")) is not int
            or window["window_minutes"] != duration
            or not number(window.get("resets_at"))
            or not observed < window["resets_at"] <= observed + duration * 60
        ):
            return None
        result[name] = {key: window[key] for key in ("used_percent", "window_minutes", "resets_at")}
    return result


def same_account(given, mapped: str, *, any_case: bool = False) -> bool:
    """Whether the email a login gives is the mapped account's.

    `any_case` ignores the letter case of plain ASCII addresses, where it is only presentation.
    """
    if any_case and isinstance(given, str) and given.isascii() and mapped.isascii():
        return given.lower() == mapped.lower()
    return given == mapped


def subscription_login(report) -> str | None:
    """The account a Claude login report shows paying from its own subscription, or None.

    An API key, a token or a cloud provider is another billing route, and a report that does not
    say is no proof of this one.
    """
    if (
        not isinstance(report, dict)
        or report.get("loggedIn") is not True
        or report.get("authMethod") != "claude.ai"
        or report.get("apiProvider") != "firstParty"
        # Named only for a key, which is billed in place of the signed-in account.
        or report.get("apiKeySource") is not None
        or not report.get("subscriptionType")
        or not isinstance(report.get("email"), str)
    ):
        return None
    return report["email"]


def personal_login_within(report: dict, evidence: dict) -> bool:
    """Whether a subscription login is on a personal plan and contradicts no organization field.

    Each field it gives must be readable and, where `evidence` has one, the same; one it leaves out
    contradicts nothing.
    """
    if report.get("subscriptionType") not in PERSONAL_PLANS:
        return False
    for key, field in (("orgName", "name"), ("orgId", "id")):
        value = report.get(key)
        if value is not None and (
            not organization_field(value) or evidence[field] not in (None, value)
        ):
            return False
    return True


def publish_observation(
    route: str,
    sample: dict | None,
    *,
    started_at: float,
    reason: str = "collector-failed",
    version: int = 1,
) -> dict:
    from . import managed_controls as controls

    operator(version)
    now = controls.time.time()
    if (
        not isinstance(route, str)
        or route not in ROUTES
        or not number(started_at)
        or not 0 < started_at <= now
    ):
        raise controls.ControlError(
            "Invalid sampling request; refresh an explicitly configured route using the current clock."
        )
    with controls.control_database(write=True) as db:
        row = db.execute(
            "SELECT config,sample,last_started_at FROM sampling WHERE route=?", (route,)
        ).fetchone()
        if row is None:
            raise controls.ControlError(
                "Sampling route is not configured; publish an explicit local account mapping first."
            )
        config, previous, last_started = row
        normalized = checked_sample(sample, decode_state(config), now)
        previous_sample = decode_state(previous) if previous else None
        failure = (
            "invalid-sample"
            if sample is not None
            else (
                reason
                if isinstance(reason, str) and reason in READ_REASONS - {"ok"}
                else "collector-failed"
            )
        )
        if normalized is not None and sample is not None:
            note_billing(db, route, checked_organization(sample), normalized["observed_at"])
            note_organization(db, route, sample, normalized["observed_at"])
        attempt_reason = (
            accept_observation(db, route, normalized, previous_sample, decode_state(config))
            if normalized is not None
            else failure
        )
        if last_started is None or started_at > last_started:
            db.execute(
                "UPDATE sampling SET last_started_at=?, last_read_reason=? WHERE route=?",
                (started_at, attempt_reason, route),
            )
        stored = db.execute(
            "SELECT config,sample,last_started_at,last_read_reason,conflict_at FROM sampling WHERE route=?",
            (route,),
        ).fetchone()
        status = observation_status(
            route,
            decode_state(stored[0]),
            decode_state(stored[1]) if stored[1] else None,
            stored[2],
            stored[3],
            now,
            conflict_at=stored[4],
        )
    return {**status, "attempt_reason": attempt_reason}


def accept_observation(db, route: str, sample: dict, previous: dict | None, config: dict) -> str:
    """Keep the newest sample without trusting contradictory peer or opening evidence."""
    if previous is None or sample["observed_at"] > previous["observed_at"]:
        from .managed_quota import record_observation

        record_observation(db, route, sample, config, previous)
        db.execute(
            "UPDATE sampling SET sample=?, conflict_at=NULL WHERE route=?",
            (json.dumps(sample), route),
        )
    elif sample["observed_at"] == previous["observed_at"] and sample != previous:
        db.execute(
            "UPDATE sampling SET conflict_at=? WHERE route=?", (sample["observed_at"], route)
        )
        if sample.get("weekly") != previous.get("weekly"):
            # A later sample cannot reconstruct usage hidden by a contradictory weekly reading.
            db.execute(f"UPDATE quota SET history={FORGET} WHERE route=?", (route,))
        return "conflicting-observation"
    elif sample["observed_at"] < previous["observed_at"]:
        from .managed_quota import invalidate_conflicting_opening

        if "weekly" in sample and invalidate_conflicting_opening(db, route, sample):
            return "conflicting-observation"
    return "ok"


def observation_status(
    route: str,
    config: dict,
    sample: dict | None,
    started: float | None,
    last_reason: str | None,
    now: float,
    conflict_at: float | None = None,
) -> dict:
    age = now - sample["observed_at"] if sample is not None else None
    reason = "no-sample"
    if started is not None and started > now:
        reason = "clock-ambiguity"
    elif conflict_at is not None:
        reason = "conflicting-observation"
    elif sample is not None and age is not None:
        if not all(name in sample for name in config.get("windows", ("weekly", "short"))):
            reason = "invalid-sample"
        elif "weekly" in sample and sample["weekly"]["resets_at"] <= now:
            reason = "weekly-window-expired"
        elif "short" in sample and sample["short"]["resets_at"] <= now:
            reason = "short-window-expired"
        elif age < 0:
            reason = "clock-ambiguity"
        elif age >= config["max_age_seconds"]:
            reason = "sample-stale"
        else:
            reason = "ok"
    elif last_reason:
        reason = last_reason
    return {
        "provider": config["provider"],
        "available": reason == "ok",
        "reason": reason,
        "age_seconds": age,
        "max_age_seconds": config["max_age_seconds"],
        "observation": sample,
        "last_started_at": started,
        "last_read_reason": last_reason,
        "remedy": f"Run agent-dispatcher quota refresh --provider {route}; check its local mapping if unavailable.",
    }


def provider_status() -> dict:
    from . import managed_controls as controls

    with controls.control_database() as db:
        return provider_status_at(db, controls.time.time())


def provider_status_at(db, now: float) -> dict:
    """Read observations and quota within the caller's current control transaction."""
    from .managed_quota import quota_status

    if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 2:
        return {}
    conflict_column = (
        "conflict_at" if db.execute("PRAGMA user_version").fetchone()[0] >= 4 else "NULL"
    )
    providers = {
        route: observation_status(
            route,
            decode_state(config),
            decode_state(sample) if sample else None,
            started,
            reason,
            now,
            conflict_at=conflict,
        )
        for route, config, sample, started, reason, conflict in db.execute(
            "SELECT route,config,sample,last_started_at,last_read_reason,"
            f"{conflict_column} FROM sampling ORDER BY route"
        )
    }
    return quota_status(db, providers, now)
