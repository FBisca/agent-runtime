"""The operator boundary is durable and never granted to model tools."""

import pytest
from agent_runtime import agent_runtime as runtime
from agent_runtime import managed_controls, mcp_server

pytestmark = pytest.mark.integration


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
@pytest.mark.parametrize("action", ["pause", "drain", "resume"])
def test_an_agent_cannot_bypass_tool_refusal_with_the_local_control_api(pool, monkeypatch, action):
    monkeypatch.setattr(
        runtime,
        "ps_entry",
        lambda _pid: (1, "node /opt/node_modules/@earendil-works/pi-coding-agent/dist/cli.js"),
    )
    with pytest.raises(managed_controls.ControlError, match="plain terminal"):
        managed_controls.operator_request(action)
    assert managed_controls.operator_request("status") == pool
