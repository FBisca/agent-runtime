"""A program that is no agent, such as a dispatcher, opens a Lead under its own terminal: Herdr shows it
there, it goes on when that program ends, and the runtime takes it for a Lead that starts workers."""

import json
import os
import sqlite3
from unittest import mock

import pytest
from agent_runtime import agent_runtime as lib
from agent_runtime import hc_boundary
from agent_runtime.dispatch_store import Store
from agent_runtime.tool_call import Context, ToolError

pytestmark = [pytest.mark.integration, pytest.mark.spec("Sub-Lead start")]
LEAD = {"name": "plan-app-7", "address": "t5", "parent": "t0", "state": "live"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """An operator's terminal t0, whose hc opens the Lead at t5 and keeps what it was asked."""
    programs, home = tmp_path / "bin", tmp_path / "home"
    for each in (programs, home):
        each.mkdir()
    hc = programs / "hc"
    hc.write_text(
        '#!/bin/sh\necho "$@" >> "$ASKED"\n'
        '[ "$1" = run ] && [ -n "$REFUSES" ] && { echo "$REFUSES" >&2; exit 2; }\n'
        "[ \"$1 $2\" = 'get t0' ] && { echo '%s'; exit 0; }\necho '%s'\n"
        % (json.dumps({"address": "t0", "parent": None}), json.dumps(LEAD))
    )
    hc.chmod(0o700)
    env = {
        "PATH": "%s:/usr/bin:/bin" % programs,
        "HOME": str(home),
        "HC_TERMINAL_ID": "t0",
        "HC_SCOPE": "open-lead",
        "ASKED": str(tmp_path / "asked"),
    }
    for name in ("AGENT_RUNTIME_CLI", "HERDR_PANE_ID", "CLAUDECODE", "XDG_STATE_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PATH", env["PATH"])
    monkeypatch.setenv("ASKED", env["ASKED"])
    return env


def opened(env):
    return hc_boundary.open_lead("plan-app-7", ["work"], "/tmp", env, Context())


def test_it_stands_under_its_starter_outlives_it_and_leads(env):
    assert opened(env) == "t5"
    asked = open(env["ASKED"]).read()
    assert "--parent t0" in asked and "--outlive-parent" in asked and "--no-notify" in asked
    assert lib.hc_role(env, "t5", LEAD) == "lead"
    assert lib.hc_role(env, "t6", dict(LEAD, address="t6", name="gather")) == "worker"


def test_it_leads_from_its_first_call_on_which_may_come_before_hc_answers(env):
    roles = []
    run = hc_boundary.run

    def early(argv, *args, **options):
        if argv[1] == "run":
            roles.append(lib.hc_role(env, "t5", LEAD))
        return run(argv, *args, **options)

    with mock.patch.object(hc_boundary, "run", early):
        opened(env)
    assert roles == ["lead"]


def test_a_refusal_leaves_no_lead_behind(env, monkeypatch):
    monkeypatch.setenv("REFUSES", "name_taken")
    with pytest.raises(ToolError, match="name_taken"):
        opened(dict(env, REFUSES="name_taken"))
    assert lib.hc_role(env, "t5", LEAD) == "worker"


def test_nothing_is_opened_where_the_link_cannot_be_kept(env):
    with mock.patch.object(Store, "team", side_effect=sqlite3.OperationalError("locked")):
        with pytest.raises(hc_boundary.CommandNotStarted):
            opened(env)
    assert not os.path.exists(env["ASKED"]) or "run" not in open(env["ASKED"]).read()
