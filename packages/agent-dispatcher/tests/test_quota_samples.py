"""Independent fake collectors through the public runtime observation boundary."""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from agent_dispatcher import cli, quota
from agent_runtime import agent_runtime as runtime
from agent_runtime import managed_controls

pytestmark = pytest.mark.integration
NOW = 1797883200.0


@pytest.fixture
def collectors(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "/bin/sh"))
    monkeypatch.setattr(managed_controls.time, "time", lambda: NOW)
    config = {"provider": "codex", "account": "operator@example.invalid", "max_age_seconds": 60}
    managed_controls.configure_sampling(
        {"pi-openai": config, "claude-code": {**config, "provider": "claude"}}
    )
    reply = json.loads((Path(__file__).parent / "fixtures" / "codexbar-0.60.5.json").read_text())
    return reply


@pytest.mark.spec("Subscription sampling")
def test_local_operator_policy_is_required_before_any_refresh(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(runtime, "ps_entry", lambda _pid: (1, "/bin/sh"))
    policy = tmp_path / "sampling.json"
    policy.write_text(
        json.dumps(
            {
                "routes": {
                    "pi-openai": {
                        "provider": "codex",
                        "account": "operator@example.invalid",
                        "max_age_seconds": 60,
                    }
                }
            }
        )
    )
    assert cli.main(["quota", "configure", "--file", str(policy), "--json"]) == 0
    out, err = capsys.readouterr()
    status = json.loads(out)
    assert "pi-openai" in status.get("providers", {}), (
        "local policy must explicitly bind each subscription"
    )
    assert status["providers"]["pi-openai"]["reason"] == "no-sample"
    assert status["operator_intent"] == "stopped"
    assert status["dispatch_enabled"] is False
    assert "operator@example.invalid" not in out + err
    policy.write_text('{"routes": "PRIVATE-INVALID-INPUT"}')
    before = managed_controls.operator_request("status")
    assert cli.main(["quota", "configure", "--file", str(policy)]) == 2
    out, err = capsys.readouterr()
    assert "PRIVATE-INVALID-INPUT" not in out + err
    assert managed_controls.operator_request("status") == before


@pytest.mark.spec("Subscription sampling")
def test_explicit_cli_refresh_reports_only_bounded_failures(collectors, monkeypatch, capsys):
    import subprocess

    private = "PRIVATE-RESPONSE-TOKEN"
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(
            returncode=1,
            stdout=json.dumps({"error": private, "token": private}).encode(),
            stderr=private.encode(),
        ),
    )
    assert cli.main(["quota", "refresh", "--provider", "pi-openai", "--json"]) == 2
    out, err = capsys.readouterr()
    result = json.loads(out)
    assert result.get("reason") == "collector-failed", (
        "explicit refresh must report the route's bounded failure"
    )
    assert result["route"] == "pi-openai"
    assert private not in out + err
    assert private.encode() not in managed_controls.state_path().read_bytes()
    assert cli.main(["status"]) == 0
    out, err = capsys.readouterr()
    assert "pi-openai: collector-failed" in out, "text status must explain unavailable routes too"
    assert private not in out + err


@pytest.mark.spec("Subscription sampling")
@pytest.mark.parametrize(
    "invalid", ["unknown-account", "wrong-provider", "wrong-identity-provider", "incomplete-window"]
)
def test_unmapped_or_incomplete_replies_produce_no_usable_reading(collectors, invalid):
    row = deepcopy(collectors[0])
    if invalid == "unknown-account":
        row["usage"]["identity"]["accountEmail"] = "someone-else@example.invalid"
    elif invalid == "wrong-provider":
        row["provider"] = "claude"
    elif invalid == "wrong-identity-provider":
        row["usage"]["identity"]["providerID"] = "claude"
    else:
        del row["usage"]["secondary"]["resetsAt"]
    config = managed_controls.sampling_routes()["pi-openai"]
    sample, reason = quota.parse_reply(json.dumps([row]).encode(), config)
    assert sample is None, (
        "an unbound identity or incomplete window must not become a usable reading"
    )
    managed_controls.publish_observation("pi-openai", sample, started_at=NOW, reason=reason)
    assert (
        managed_controls.operator_request("status")["providers"]["pi-openai"]["available"] is False
    )


@pytest.mark.spec("Subscription sampling")
def test_a_stalled_claude_read_does_not_delay_the_independent_pi_observation(
    collectors, monkeypatch
):
    import subprocess

    claude_reading, release_claude = Event(), Event()

    def read(command, **kwargs):
        provider = command[command.index("--provider") + 1]
        if provider == "claude":
            claude_reading.set()
            assert release_claude.wait(5), "test must release the stalled fake collector"
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        assert claude_reading.wait(2), "both collectors must run independently"
        return SimpleNamespace(returncode=0, stdout=json.dumps(collectors).encode(), stderr=b"")

    monkeypatch.setattr(subprocess, "run", read)
    observations = quota.refresh("all")
    with ThreadPoolExecutor(max_workers=1) as consumer:
        first = consumer.submit(lambda: next(observations))
        try:
            result = first.result(timeout=3)
            assert result["route"] == "pi-openai", (
                "the independent Pi reading must publish before Claude times out"
            )
            status = managed_controls.operator_request("status")["providers"]
            assert status["pi-openai"]["available"] is True
            assert status["pi-openai"]["observation"]["weekly"]["used_percent"] == 30
            assert status["claude-code"]["available"] is False
            assert not release_claude.is_set()
        finally:
            release_claude.set()
        remaining = list(observations)
    assert remaining[0]["route"] == "claude-code"
    assert remaining[0]["reason"] == "collector-timeout"
