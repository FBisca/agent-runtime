"""Independent fake collectors through the public runtime observation boundary."""

import json
import os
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
    # An in-process status must not find the caller's installed quota monitor.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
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
def test_a_refresh_runs_the_operators_codexbar_before_another_on_the_path(
    collectors, tmp_path, monkeypatch, capsys
):
    # An older release prints no account, so its reply cannot be used.
    older = deepcopy(collectors)
    del older[0]["usage"]["identity"]["accountEmail"]
    for folder, reply in (("home/.local/bin", collectors), ("homebrew", older)):
        program = tmp_path / folder / "codexbar"
        program.parent.mkdir(parents=True)
        program.write_text(f"#!/bin/sh\ncat <<'REPLY'\n{json.dumps(reply)}\nREPLY\n")
        program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'homebrew'}{os.pathsep}/usr/bin{os.pathsep}/bin")

    code = cli.main(["quota", "refresh", "--provider", "pi-openai", "--json"])

    assert json.loads(capsys.readouterr().out)["attempt_reason"] == "ok"
    assert code == 0


@pytest.mark.spec("Subscription sampling")
def test_removing_one_mapping_does_not_discard_the_other_routes_completed_refresh(
    collectors, monkeypatch, capsys
):
    import subprocess

    release_pi = Event()
    configured = managed_controls.sampling_routes()
    publish = managed_controls.publish_observation

    def observe_publication(route, *args, **kwargs):
        try:
            return publish(route, *args, **kwargs)
        finally:
            # The fake Pi response follows Claude's real public publication refusal.
            if route == "claude-code":
                release_pi.set()

    def read(command, **kwargs):
        provider = command[command.index("--provider") + 1]
        if provider == "claude":
            managed_controls.configure_sampling({"pi-openai": configured["pi-openai"]})
            row = deepcopy(collectors[0])
            row["provider"] = "claude"
            row["usage"]["identity"]["providerID"] = "claude"
            return SimpleNamespace(returncode=0, stdout=json.dumps([row]).encode(), stderr=b"")
        assert release_pi.wait(5), "the removed route must finish publication before Pi replies"
        return SimpleNamespace(returncode=0, stdout=json.dumps(collectors).encode(), stderr=b"")

    monkeypatch.setattr(managed_controls, "publish_observation", observe_publication)
    monkeypatch.setattr(subprocess, "run", read)
    try:
        code = cli.main(["quota", "refresh", "--provider", "all", "--json"])
    finally:
        release_pi.set()
    out, err = capsys.readouterr()
    results = {row["route"]: row for row in map(json.loads, out.splitlines())}
    assert "pi-openai" in results, (
        "one publication refusal must not discard an independent route's result"
    )
    assert code == 2
    assert results["pi-openai"]["attempt_reason"] == "ok"
    assert results["pi-openai"]["available"] is True
    assert results["claude-code"]["attempt_reason"] == "publication-refused"
    assert "status" in results["claude-code"]["remedy"]
    assert err == ""
    durable = managed_controls.operator_request("status")["providers"]
    assert set(durable) == {"pi-openai"}
    assert durable["pi-openai"]["available"] is True


@pytest.mark.spec("Fresh quota evidence")
def test_text_refresh_shows_the_failed_attempt_separately_from_fresh_evidence(
    collectors, monkeypatch, capsys
):
    import subprocess

    sample, _ = quota.parse_reply(
        json.dumps(collectors).encode(), managed_controls.sampling_routes()["pi-openai"]
    )
    managed_controls.publish_observation("pi-openai", sample, started_at=NOW)
    monkeypatch.setattr(managed_controls.time, "time", lambda: NOW + 1)

    def read(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", read)
    assert cli.main(["quota", "refresh", "--provider", "pi-openai"]) == 2
    out, err = capsys.readouterr()
    assert "collector-timeout" in out, (
        "text refresh must disclose a failed read even with fresh retained evidence"
    )
    assert "evidence: ok" in out
    assert err == ""
    durable = managed_controls.operator_request("status")["providers"]["pi-openai"]
    assert durable["available"] is True
    assert durable["observation"]["observed_at"] == NOW


@pytest.mark.spec("Fresh quota evidence")
@pytest.mark.parametrize("older_fails", [True, False], ids=["older-fails", "newer-fails"])
def test_an_overlapping_refresh_reports_its_own_outcome_not_the_newer_reads_outcome(
    collectors, monkeypatch, capsys, older_fails
):
    import subprocess

    sample, _ = quota.parse_reply(
        json.dumps(collectors).encode(), managed_controls.sampling_routes()["pi-openai"]
    )
    assert sample is not None
    sample["observed_at"] = NOW + 1
    clock = [NOW]
    monkeypatch.setattr(managed_controls.time, "time", lambda: clock[0])

    def read(command, **kwargs):
        # A newer independent invocation finishes before the opposite older outcome arrives.
        clock[0] = NOW + 1
        managed_controls.publish_observation(
            "pi-openai",
            sample if older_fails else None,
            started_at=NOW + 1,
            reason="collector-failed",
        )
        clock[0] = NOW + 2
        if older_fails:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return SimpleNamespace(returncode=0, stdout=json.dumps(collectors).encode(), stderr=b"")

    monkeypatch.setattr(subprocess, "run", read)
    code = cli.main(["quota", "refresh", "--provider", "pi-openai", "--json"])
    out, err = capsys.readouterr()
    assert code == (2 if older_fails else 0), (
        "overlapping refreshes must not inherit another invocation's outcome"
    )
    result = json.loads(out)
    assert result.get("attempt_reason") == ("collector-timeout" if older_fails else "ok")
    latest_reason = "ok" if older_fails else "collector-failed"
    assert result["last_read_reason"] == latest_reason
    assert result["last_started_at"] == NOW + 1
    assert result["available"] is True
    assert result["observation"]["observed_at"] == (NOW + 1 if older_fails else NOW)
    assert err == ""
    durable = managed_controls.operator_request("status")["providers"]["pi-openai"]
    assert durable["last_read_reason"] == latest_reason
    assert "attempt_reason" not in durable, (
        "per-invocation outcomes must not overwrite latest-read metadata"
    )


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


@pytest.mark.spec("Explicit quota sources and windows")
@pytest.mark.parametrize("route,source", [("claude-code", "claude"), ("pi-openai", "codex-cli")])
def test_verified_cli_reports_only_the_selected_weekly_balance(
    collectors, monkeypatch, route, source, capsys
):
    routes = managed_controls.sampling_routes()
    routes[route].update(source="cli", windows=["weekly"])
    managed_controls.configure_sampling(routes)
    row = collectors[0]
    row["source"] = source
    row["provider"] = row["usage"]["identity"]["providerID"] = routes[route]["provider"]
    row["usage"]["primary"] = None
    calls = []

    def read(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout=json.dumps(collectors).encode())

    monkeypatch.setattr("subprocess.run", read)
    (result,) = quota.refresh(route)
    assert result["attempt_reason"] == "ok"
    assert result["observation"]["weekly"]["used_percent"] == 30
    assert "short" not in result["observation"]
    assert calls[0][calls[0].index("--source") + 1] == "cli"
    assert "--account" not in calls[0]
    assert not managed_controls.operator_request("status")["dispatch_enabled"]
    assert cli.main(["status"]) == 0
    assert "weekly: 70% remaining" in capsys.readouterr().out
    row["usage"]["identity"]["accountEmail"] = "other@example.invalid"
    assert next(quota.refresh(route))["attempt_reason"] == "identity-mismatch"
    row["usage"]["identity"]["accountEmail"] = routes[route]["account"]
    row["usage"]["secondary"] = None
    assert next(quota.refresh(route))["attempt_reason"] == "invalid-response"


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


ORGANIZATION = "Synthetic Organization"


@pytest.mark.spec("Pilot subscription verification")
@pytest.mark.spec("Single-subscription pilot matching")
@pytest.mark.parametrize(
    "identity,usage,reported",
    [
        ({"accountOrganization": ORGANIZATION}, {}, (ORGANIZATION, False)),
        ({}, {}, (None, False)),
        ({"accountOrganization": ORGANIZATION}, {"accountOrganization": "Another"}, (None, True)),
        ({}, {"accountOrganization": ORGANIZATION}, (ORGANIZATION, False)),
    ],
    ids=["reported", "unreported", "contradicted", "reported-by-usage-alone"],
)
def test_a_reading_tells_a_missing_organization_from_a_contradicted_one(
    collectors, identity, usage, reported
):
    row = deepcopy(collectors[0])
    row["usage"]["identity"].update(identity)
    row["usage"].update(usage)
    config = managed_controls.sampling_routes()["pi-openai"]

    sample, reason = quota.parse_reply(json.dumps([row]).encode(), config)

    assert reason == "ok", "ordinary monitoring does not depend on an organization"
    assert sample is not None
    assert (sample.get("organization"), sample.get("organizations_disagree", False)) == reported
