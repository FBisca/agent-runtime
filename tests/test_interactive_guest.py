"""The interactive Claude route is closed; test_interactive_client.py measures why."""

import pytest
from agent_runtime import interactive_guest

pytestmark = pytest.mark.unit


@pytest.mark.spec("Inactive live triage boundary")
def test_the_interactive_claude_route_is_unavailable_and_says_what_is_unproven():
    reason = interactive_guest.unavailable() or ""

    for unproven in ("request-control-unproven", "per-request", "retry", "one-shot"):
        assert unproven in reason
    # There is no way in to refuse: the module offers nothing that starts a guest.
    assert [name for name in dir(interactive_guest) if not name.startswith("_")] == [
        "UNAVAILABLE",
        "unavailable",
    ]
