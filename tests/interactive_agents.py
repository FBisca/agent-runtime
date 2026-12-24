"""Both interactive routes as the tests stage them, so that a case can run on each in turn.

An `agent` is a prepared stand-in guest whose client is signed in to the one subscription the pool
samples. What differs between the two is here; what the operator sees must not.
"""

import json
from types import SimpleNamespace

import pytest
import test_interactive_guest as claude
import test_interactive_pi as pi
from agent_runtime import interactive_guest, interactive_pi, managed_controls, pilot_guest
from test_pilot_guest import sha256

ROUTES = ("claude-code", "pi-openai")


def claude_report(investigating, changes):
    """What Claude's own client says of its login and session."""
    session = claude.SESSION
    if investigating:
        server = {"name": interactive_guest.SERVER, "status": "connected", "source": "dynamic"}
        tools = list(interactive_guest.GUEST_TOOLS)
        session = {**session, "tools": tools, "mcp_servers": [server]}
    return claude.reported(login={**claude.LOGIN, **changes}, session=session)


def pi_report(investigating, changes):
    return json.dumps({**pi.REPORT, **changes})


CLAUDE = {
    "provider": "claude-code",
    "model": claude.MODEL,
    "name": "Claude",
    "option": "claude",
    "host": "api.anthropic.com:443",
    "account": claude.EMAIL,
    "signed_in": claude.LOGIN,  # what a case may change before the guest reports it
    "module": interactive_guest,
    "file": claude.CLIENT,
    "digest": "CLIENT_DIGEST",
    "said": claude_report,
}
PI = {
    "provider": "pi-openai",
    "model": pi.MODEL,
    "name": "Pi",
    "option": "pi",
    "host": "chatgpt.com:443",
    "account": pi.ACCOUNT,
    "signed_in": pi.REPORT,
    "module": interactive_pi,
    "file": pi.ARCHIVE,
    "digest": "ARCHIVE_DIGEST",
    "said": pi_report,
}
KNOWN = {each["provider"]: each for each in (CLAUDE, PI)}


def staged(provider, machine):
    """The facts of one route, and what its stand-in's client reports."""
    facts = KNOWN[provider]
    route = f"{provider}/{facts['model']}@high"

    def report(investigating=False, **changes):
        return facts["said"](investigating, changes)

    return SimpleNamespace(**{**facts, "route": route, "machine": machine, "report": report})


@pytest.fixture(params=ROUTES)
def agent(request, pool, machine, stand_in, monkeypatch, tmp_path):
    """Each route in turn: the only one sampled, with its guest prepared."""
    chosen = staged(request.param, machine)
    pi.sample(route=chosen.provider, account=chosen.account)
    release = tmp_path / "pinned-release"
    release.write_bytes(chosen.file)
    monkeypatch.setattr(chosen.module, chosen.digest, sha256(chosen.file))
    monkeypatch.setattr(pilot_guest, "dial", stand_in.dial)
    monkeypatch.setattr(managed_controls, "require_operator", lambda: None)
    chosen.module.prepare(str(release))
    machine.configure(report=chosen.report())
    return chosen
