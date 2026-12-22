"""The operator boundary is durable and never granted to model tools."""

import json
import sqlite3
from contextlib import closing
from copy import deepcopy

import pytest
from agent_runtime import agent_runtime as runtime
from agent_runtime import managed_admission, managed_controls, mcp_server
from test_managed_admission import request

pytestmark = pytest.mark.integration


SAMPLE_TIME = 1797883200.0


@pytest.fixture
def sampling_pool(pool, monkeypatch):
    monkeypatch.setattr(managed_controls.time, "time", lambda: SAMPLE_TIME)
    managed_controls.configure_sampling(
        {
            "pi-openai": {
                "provider": "codex",
                "account": "operator@example.invalid",
                "max_age_seconds": 60,
            }
        }
    )
    return {
        "provider": "codex",
        "account": "operator@example.invalid",
        "observed_at": SAMPLE_TIME,
        "short": {"used_percent": 20, "window_minutes": 300, "resets_at": SAMPLE_TIME + 300},
        "weekly": {"used_percent": 30, "window_minutes": 10080, "resets_at": SAMPLE_TIME + 600},
    }


@pytest.mark.spec("Subscription sampling")
@pytest.mark.parametrize("old_version", [1, 2, 3, 4])
def test_sampling_migration_preserves_existing_operator_intent_without_read_side_effects(
    pool, old_version
):
    path = managed_controls.state_path()
    # Historical fixtures must not inherit tables or columns from newer schemas.
    # Reuse the private fixture file, but build its old on-disk contract independently.
    path.write_bytes(b"")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE pool (singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
            "intent TEXT NOT NULL CHECK(intent IN ('paused','draining','running')), "
            "updated_at REAL NOT NULL)"
        )
        db.execute(
            "INSERT INTO pool VALUES (1, ?, ?)",
            (pool["operator_intent"], pool["operator_updated_at"]),
        )
        if old_version >= 2:
            conflict_column = ", conflict_at REAL" if old_version >= 4 else ""
            db.execute(
                "CREATE TABLE sampling (route TEXT PRIMARY KEY, config TEXT NOT NULL, "
                "sample TEXT, last_started_at REAL, last_read_reason TEXT" + conflict_column + ")"
            )
        if old_version >= 3:
            db.execute(
                "CREATE TABLE quota (route TEXT PRIMARY KEY, config TEXT NOT NULL, history TEXT)"
            )
        db.execute(f"PRAGMA user_version={old_version}")
    before = path.read_bytes()
    assert managed_controls.operator_request("status") == pool
    assert path.read_bytes() == before, "status must never migrate or write state"
    configured = managed_controls.configure_sampling(
        {
            "pi-openai": {
                "provider": "codex",
                "account": "operator@example.invalid",
                "max_age_seconds": 60,
            }
        }
    )
    assert configured["operator_intent"] == "paused", (
        "sampling migration must preserve operator intent"
    )
    assert configured["operator_updated_at"] == pool["operator_updated_at"]
    assert configured["providers"]["pi-openai"]["reason"] == "no-sample"


@pytest.mark.spec("Fresh quota evidence")
@pytest.mark.parametrize(
    "invalid", ["percentage", "boolean", "nonfinite", "future-time", "wrong-window"]
)
def test_invalid_normalized_observations_cannot_supply_fresh_evidence(sampling_pool, invalid):
    sample = deepcopy(sampling_pool)
    if invalid == "future-time":
        sample["observed_at"] += 1
    elif invalid == "wrong-window":
        sample["weekly"]["window_minutes"] = 300
    else:
        sample["short"]["used_percent"] = {
            "percentage": 101,
            "boolean": True,
            "nonfinite": float("nan"),
        }[invalid]
    result = managed_controls.publish_observation("pi-openai", sample, started_at=SAMPLE_TIME)
    assert result["available"] is False, (
        "invalid quota numbers, clocks or window identities must fail closed"
    )
    assert result["observation"] is None
    assert result["last_read_reason"] == "invalid-sample"


@pytest.mark.spec("Subscription sampling")
def test_rebinding_a_route_rejects_an_in_flight_observation_from_the_old_account(
    sampling_pool, monkeypatch
):
    managed_controls.publish_observation("pi-openai", sampling_pool, started_at=SAMPLE_TIME)
    monkeypatch.setattr(managed_controls.time, "time", lambda: SAMPLE_TIME + 1)
    managed_controls.configure_sampling(
        {
            "pi-openai": {
                "provider": "codex",
                "account": "replacement@example.invalid",
                "max_age_seconds": 60,
            }
        }
    )
    result = managed_controls.publish_observation(
        "pi-openai", sampling_pool, started_at=SAMPLE_TIME
    )
    assert result["available"] is False, (
        "a reply collected for the old account must not authorize its replacement"
    )
    assert result["observation"] is None
    assert result["attempt_reason"] == "invalid-sample"
    durable = managed_controls.operator_request("status")["providers"]["pi-openai"]
    assert durable["observation"] is None
    assert durable["last_read_reason"] == "invalid-sample"
    assert (
        managed_controls.sampling_routes()["pi-openai"]["account"] == "replacement@example.invalid"
    )


@pytest.mark.spec("Fresh quota evidence")
@pytest.mark.parametrize(
    "elapsed,reason",
    [(60, "sample-stale"), (300, "short-window-expired"), (600, "weekly-window-expired")],
)
def test_status_explains_expired_observations(sampling_pool, monkeypatch, elapsed, reason):
    sample = deepcopy(sampling_pool)
    # Keep freshness independent of reset expiry in the two window cases.
    if elapsed > 60:
        managed_controls.configure_sampling(
            {
                "pi-openai": {
                    "provider": "codex",
                    "account": sample["account"],
                    "max_age_seconds": 1000,
                }
            }
        )
    managed_controls.publish_observation("pi-openai", sample, started_at=SAMPLE_TIME)
    monkeypatch.setattr(managed_controls.time, "time", lambda: SAMPLE_TIME + elapsed)
    status = managed_controls.operator_request("status")["providers"]
    assert "pi-openai" in status, (
        "status must explain the configured route, including expired readings"
    )
    assert status["pi-openai"]["available"] is False
    assert status["pi-openai"]["reason"] == reason
    assert status["pi-openai"]["age_seconds"] == elapsed


@pytest.mark.spec("Fresh quota evidence")
def test_a_late_older_observation_cannot_replace_the_newer_reading(sampling_pool, monkeypatch):
    managed_controls.publish_observation("pi-openai", sampling_pool, started_at=SAMPLE_TIME)
    newer = deepcopy(sampling_pool)
    newer["observed_at"] += 10
    newer["weekly"]["used_percent"] = 40
    monkeypatch.setattr(managed_controls.time, "time", lambda: SAMPLE_TIME + 20)
    managed_controls.publish_observation("pi-openai", newer, started_at=SAMPLE_TIME + 10)
    managed_controls.publish_observation("pi-openai", sampling_pool, started_at=SAMPLE_TIME)
    status = managed_controls.operator_request("status")["providers"]["pi-openai"]
    assert status["observation"]["observed_at"] == SAMPLE_TIME + 10, (
        "late replies must not roll evidence back"
    )
    assert status["observation"]["weekly"]["used_percent"] == 40
    assert status["last_started_at"] == SAMPLE_TIME + 10
    # Even a more recent poll may return cached, older evidence.
    managed_controls.publish_observation("pi-openai", sampling_pool, started_at=SAMPLE_TIME + 20)
    assert (
        managed_controls.operator_request("status")["providers"]["pi-openai"]["observation"]
        == status["observation"]
    )


@pytest.mark.spec("Fresh quota evidence")
def test_a_failed_refresh_does_not_extend_the_last_valid_samples_lifetime(
    sampling_pool, monkeypatch
):
    managed_controls.publish_observation("pi-openai", sampling_pool, started_at=SAMPLE_TIME)
    monkeypatch.setattr(managed_controls.time, "time", lambda: SAMPLE_TIME + 50)
    managed_controls.publish_observation(
        "pi-openai", None, started_at=SAMPLE_TIME + 50, reason="collector-timeout"
    )
    recent = managed_controls.operator_request("status")["providers"]["pi-openai"]
    assert recent["last_read_reason"] == "collector-timeout"
    assert recent["available"] is True, "a transient failure must not discard still-fresh evidence"
    monkeypatch.setattr(managed_controls.time, "time", lambda: SAMPLE_TIME + 60)
    expired = managed_controls.operator_request("status")["providers"]["pi-openai"]
    assert expired["available"] is False, "a failed refresh must not renew old evidence"
    assert expired["reason"] == "sample-stale"
    assert expired["age_seconds"] == 60
    assert expired["observation"]["observed_at"] == SAMPLE_TIME


@pytest.mark.spec("Subscription sampling")
@pytest.mark.parametrize(
    "has_sample,expected_reason",
    [(True, "invalid-sample"), (False, "collector-failed")],
    ids=["malformed-sample", "failed-collector"],
)
def test_private_fields_and_unbounded_failure_reasons_never_enter_observation_state(
    sampling_pool, monkeypatch, has_sample, expected_reason
):
    private = "PRIVATE-COLLECTOR-TOKEN-" * 1000
    sample = deepcopy(sampling_pool)
    sample["token"] = private
    sample["short"]["debug"] = private
    managed_controls.publish_observation("pi-openai", sample, started_at=SAMPLE_TIME)
    monkeypatch.setattr(managed_controls.time, "time", lambda: SAMPLE_TIME + 1)
    published = managed_controls.publish_observation(
        "pi-openai",
        {"error": private, "credentials": private} if has_sample else None,
        started_at=SAMPLE_TIME + 1,
        reason=private,
    )
    assert private not in json.dumps(published), (
        "per-attempt outcomes must never echo private reasons"
    )
    assert published["attempt_reason"] == expected_reason
    status = managed_controls.operator_request("status")
    route = status["providers"]["pi-openai"]
    assert private not in json.dumps(status), (
        "raw collector fields and errors must never reach output"
    )
    assert private.encode() not in managed_controls.state_path().read_bytes(), (
        "private response data must never be persisted"
    )
    assert set(route["observation"]) == {"provider", "observed_at", "short", "weekly"}
    assert set(route["observation"]["short"]) == {"used_percent", "window_minutes", "resets_at"}
    assert route["last_read_reason"] == expected_reason
    assert len(json.dumps(route)) < 2000, (
        "stored observations must stay bounded independent of collector diagnostics"
    )


@pytest.fixture
def pool(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "/bin/sh"))
    return managed_controls.operator_request("pause")


@pytest.mark.spec("Operator controls")
@pytest.mark.parametrize("action", ["resume", "publish-policy"])
def test_managed_worker_cannot_control_the_pool_through_a_runtime_tool(pool, action):
    before = managed_controls.state_path().read_bytes()
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "controls", "arguments": {"action": action}},
    }
    # Valid live tools/call requests reach this handler, not the synchronous handle dispatcher.
    response = mcp_server.hc_tools_dispatch(
        message,
        message["params"],
        {"AGENT_RUNTIME_DISPATCH": "1", "HC_TERMINAL_ID": "managed-worker"},
        mcp_server.hc_tools.Context(),
    )
    assert "error" in response, "operator controls must not be exposed as runtime tools"
    assert response["error"]["code"] == -32602
    assert managed_controls.operator_request("status") == pool
    assert managed_controls.state_path().read_bytes() == before


@pytest.mark.spec("Operator controls")
@pytest.mark.parametrize(
    "action",
    ["pause", "drain", "resume", "configure-sampling", "configure-quota", "publish-observation"],
)
def test_an_agent_cannot_bypass_tool_refusal_with_the_local_control_api(pool, monkeypatch, action):
    monkeypatch.setattr(
        runtime,
        "ps_entry",
        lambda _pid: (1, "node /opt/node_modules/@earendil-works/pi-coding-agent/dist/cli.js"),
    )
    with pytest.raises(managed_controls.ControlError, match="plain terminal"):
        if action == "configure-quota":
            managed_controls.configure_quota({})
        elif action == "configure-sampling":
            managed_controls.configure_sampling({})
        elif action == "publish-observation":
            managed_controls.publish_observation("pi-openai", None, started_at=SAMPLE_TIME)
        else:
            managed_controls.operator_request(action)
    assert managed_controls.operator_request("status") == pool


def reserve_while_disabled():
    managed_admission.reserve(**request("build"))


def start_without_a_reservation():
    permit = {"reservation_id": "x", "assignment_id": "x", "worker_id": "x"}
    managed_admission.start_once(permit, owner="triage", check=lambda *_: None)


def publish_without_a_route():
    managed_controls.publish_observation(
        "claude-code", None, started_at=SAMPLE_TIME, reason="collector-timeout"
    )


@pytest.mark.spec("Operator controls")
@pytest.mark.parametrize(
    "refused,reason",
    [
        (reserve_while_disabled, "pool-disabled"),
        (start_without_a_reservation, "not an unstarted attempt"),
        (publish_without_a_route, "not configured"),
    ],
    ids=["reserve", "start", "publish"],
)
def test_a_first_request_that_is_refused_leaves_status_answering(
    tmp_path, monkeypatch, refused, reason
):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(managed_controls, "require_operator", lambda: None)

    with pytest.raises(managed_controls.ControlError, match=reason):
        refused()

    try:
        answered = managed_controls.operator_request("status")["operator_intent"]
    except managed_controls.ControlError as error:
        answered = str(error)
    assert answered == "stopped"
