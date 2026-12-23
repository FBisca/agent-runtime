"""The interactive Claude route, which is closed: there is nothing here that starts a guest.

The host may pass the client's bytes to the provider but never read them, so that no component of
ours holds the sign-in. On that path it sees connections, not requests: the pinned client sends one
request after another down one TLS connection, can send again unasked after a failure, and a failed
reply looks to the host like a whole one. tests/test_interactive_client.py measures each of these.
"""

UNAVAILABLE = (
    "Claude interactive route unavailable: request-control-unproven; without reading the sign-in, "
    "nothing outside the client can admit each metered request per-request or prove that no retry "
    "is sent. Use the evidence-only preview or the one-shot pilot; the route opens only once a "
    "supported control proves both."
)


def unavailable():
    """Why no interactive Claude conversation can start."""
    return UNAVAILABLE
