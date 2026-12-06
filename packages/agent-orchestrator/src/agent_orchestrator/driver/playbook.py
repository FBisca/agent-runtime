"""The playbook agent's brief: `prompts/playbook.md` filled with a unit's facts and both playbooks' paths."""

from .prompts import render


def brief(**facts):
    """The playbook agent's brief, every placeholder of `prompts/playbook.md` filled from `facts`."""
    return render("playbook", **facts)
