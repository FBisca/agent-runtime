"""The issue queue of the workspace the command runs in, read from GitHub only when asked."""

from collections import Counter
from pathlib import Path

from .discovery import snapshot, workspace_checkouts
from .queue import preview

NO_WORKSPACE = (
    "no workspace lists its repositories — map each code repository under repos in this "
    "checkout's .orchestrate/config.yaml, then run the command again"
)


def report(root: Path) -> dict:
    checkouts = workspace_checkouts(root)
    # The checkout alone is no workspace: only a config that maps repositories makes one.
    if not checkouts[1:]:
        return {"queue": None, "way_out": NO_WORKSPACE}
    proposal = preview(snapshot(checkouts))
    counts = Counter(row["step"] for row in proposal["rows"])
    return {
        "queue": {
            "workspace": str(checkouts[0]),
            "next": proposal["first_candidate"],
            "by_step": dict(sorted(counts.items())),
        },
        "way_out": None,
    }
