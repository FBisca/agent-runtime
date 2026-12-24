"""The agent-workbench Herdr mod's pure modules (model.js, data.js) under `node --test`.

One `node --test` run answers every scenario: each test counts the JS tests named with its S-ID and requires
that some ran and none failed, so a renamed or deleted JS test turns its scenario red instead of passing
silently. A missing `node` fails the test naming node: the mod's logic is only proven when its tests run.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

MOD = Path(__file__).resolve().parent.parent / "herdr" / "agent-workbench"


# The run answers every scenario: `node` costs most of a second to start on a shared runner, and this file
# asked it to start once per scenario (34 runs, 28 s of a macOS job for one second of tests).
_RUNS: dict[tuple[str, str | None], tuple[list[str], list[str], str]] = {}


def node_run(path=None):
    """(the JS tests that passed, those that failed, the output) of the one run over the mod's test directory."""
    key = (str(MOD), path)
    if key not in _RUNS:
        _RUNS[key] = run_node(path)
    return _RUNS[key]


def run_node(path=None):
    """Run `node --test` over the mod's test directory, with its names read from the tap report."""
    node = shutil.which("node", path=path)
    if node is None:
        pytest.fail(
            "node is not installed: the agent-workbench mod's tests need `node` on PATH (node --test)"
        )
    command = [node, "--test", "--test-reporter=tap"]
    command.extend(sorted(str(p) for p in (MOD / "test").glob("*.test.js")))
    # The promoted acceptance tests stay in CI after the plan that wrote them is archived.
    command.extend(sorted(str(p) for p in (MOD / "acceptance").rglob("*.test.js")))
    done = subprocess.run(command, capture_output=True, text=True, timeout=120, cwd=MOD)
    passed = re.findall(r"^ok \d+ - (.*)$", done.stdout, re.M)
    failed = re.findall(r"^not ok \d+ - (.*)$", done.stdout, re.M)
    return passed, failed, done.stdout + done.stderr


def node_tests(pattern=None, path=None):
    """(passed, failed, output) of the JS tests whose name matches `pattern`: a run that reported nothing is -1.

    A missing node is a failure that names node, never a skip."""
    passed, failed, output = node_run(path=path)
    if not re.search(r"^# pass \d+$", output, re.M):
        return 0, -1, output

    def named(names):
        return [name for name in names if pattern is None or re.search(pattern, name)]

    return len(named(passed)), len(named(failed)), output


def scenario(sid, at_least):
    passed, failed, output = node_tests(pattern=r"^%s " % sid)
    assert failed == 0, output
    assert passed >= at_least, "%s: %d node tests passed, expected at least %d\n%s" % (
        sid,
        passed,
        at_least,
        output,
    )


def node_passes(*names):
    """The JS tests of these names ran and passed, so a renamed or deleted one fails instead of passing silently."""
    passed, _, output = node_run()
    for name in names:
        assert name in passed, f"the node test did not pass: {name}\n{output}"


def source(name):
    return (MOD / name).read_text()


def layout_tree():
    return json.loads((MOD.parent / "layouts" / "workbench.json").read_text())


def layout_nodes(node):
    yield node
    for child in node.get("children", []):
        yield from layout_nodes(child)


@pytest.mark.spec("Mod plans and tickets")
def test_S40_an_opened_plan_lists_every_ticket_and_its_live_workers():
    scenario("S40", 2)
    view = source("views/plan.js")
    assert "view.tickets" in view and "view.workers" in view


@pytest.mark.spec("Mod plans and tickets")
def test_S41_a_pull_request_to_merge_is_a_row_that_opens_only_a_github_pull_request():
    scenario("S41", 1)
    assert "view.merges" in source("views/plan.js")
    main = source("main.js")
    # The one thing the mod opens is a GitHub pull request, and the mod checks it again before it opens it.
    assert main.count("open_url(") == 1
    assert re.search(r"if \(prLink\(url\)\) cx\.open_url\(url\)", main)


@pytest.mark.spec("Mod failure states")
def test_a_failed_or_foreign_plan_read_is_scoped_to_its_plan():
    node_passes(
        "a plan read that answers something else is an error, with no placeholder data",
        "a scoped plan error keeps the CLI's kind and way out, and names the plan",
        "a failing plan read is scoped to that plan and leaves the overview and the other plans",
    )


@pytest.mark.spec("Mod refresh")
def test_the_reads_are_fixed_argvs_and_stale_answers_are_dropped():
    node_passes(
        "only the three reads ever run, each with a fixed argv and its own time limit",
        "a path with spaces or shell syntax is one argv element, never parsed by a shell",
        "an answer for a plan no longer open is dropped, and the plan opened meanwhile is read next",
        "changes seen by the watcher are flushed as one read, and nothing runs when nothing changed",
        "the watch loop reports every change of the folder until the watch ends, and the fallback is 30 seconds",
    )


@pytest.mark.spec("Mod refresh")
def test_S15_the_mod_runs_no_shell_and_writes_nothing():
    files = [MOD / name for name in ("main.js", "data.js", "model.js", "ui.js")]
    files += sorted((MOD / "views").glob("*.js"))
    for file in files:
        text = file.read_text()
        assert "writeTextFile" not in text, file.name
        assert "fs/promises" not in text, file.name
        assert not re.search(r"exec\(\s*[\"'](sh|bash|zsh)[\"']", text), file.name
        assert "process.run" not in text, file.name
    main = source("main.js")
    assert "watchFolder" in main
    assert "FALLBACK_MS" in main


@pytest.mark.spec("Live terminal join")
def test_S16_an_attempt_offers_Open_only_for_a_live_terminal_at_its_address():
    scenario("S16", 6)


@pytest.mark.spec("Plan header")
def test_a_plan_opens_over_home_and_back_returns_home():
    node_passes("the panel opens on home, a plan opens over it, and back returns home")
    assert not (MOD / "views" / "plans.js").exists(), "there is no plan picker"


@pytest.mark.spec("Plan header")
def test_S57_an_open_plans_header_is_a_way_back_its_name_and_where_it_stands():
    scenario("S57", 2)
    header = source("views/header.js")
    assert "plan.title" in header and "plan.line" in header


@pytest.mark.spec("Live terminal join")
def test_S10_a_ticket_names_its_agents_live_only_at_their_exact_address_with_Open():
    scenario("S10", 4)


@pytest.mark.spec("No Runtime section")
def test_S11_there_is_no_Runtime_section():
    scenario("S11", 1)
    assert not (MOD / "views" / "runtime.js").exists()
    for file in [MOD / "main.js", MOD / "model.js", *sorted((MOD / "views").glob("*.js"))]:
        assert "Runtime" not in file.read_text(), file.name


# Open, and the tab bar's panel button.
ALLOWED_COMMANDS = {
    '"agent.focus"',
    '"layout.toggle"',
}


@pytest.mark.spec("Live terminal join")
def test_S16_the_mod_runs_only_the_focus_command_and_reads_terminals_without_polling():
    files = [MOD / name for name in ("main.js", "data.js", "model.js", "ui.js")]
    files += sorted((MOD / "views").glob("*.js"))
    for file in files:
        text = file.read_text()
        for command in re.findall(
            r"[\"'](?:agent|pane|terminal|space|tab|layout)\.[a-z_]+[\"']", text
        ):
            assert command in ALLOWED_COMMANDS, (file.name, command)
    assert "setInterval" not in source("main.js")
    assert "terminals()" in source("main.js")


@pytest.mark.spec("Mod tests run under node")
def test_S18_the_pytest_runner_also_runs_the_node_tests_under_acceptance(tmp_path, monkeypatch):
    # A failing node test under acceptance/ must fail the runner, so the file is part of what `node --test` is given.
    (tmp_path / "acceptance").mkdir()
    (tmp_path / "test").mkdir()
    (tmp_path / "acceptance" / "x.test.js").write_text(
        'import test from "node:test";\ntest("S99 red", () => { throw new Error("boom"); });\n'
    )
    monkeypatch.setattr(sys.modules[__name__], "MOD", tmp_path)
    passed, failed, _ = node_tests()
    assert (passed, failed) == (0, 1)


@pytest.mark.spec("Mod tests run under node")
def test_S18_node_test_runs_the_mods_pure_modules_from_pytest():
    passed, failed, output = node_tests()
    assert failed == 0, output
    assert passed >= 24, output


@pytest.mark.spec("Mod tests run under node")
def test_S18_a_missing_node_fails_naming_node_instead_of_skipping(tmp_path):
    empty = str(tmp_path)
    with pytest.raises(pytest.fail.Exception, match="node"):
        node_tests(path=empty)
    assert os.path.isdir(empty)


@pytest.mark.spec("Mod failure states")
def test_an_overview_that_cannot_be_read_shows_why_with_the_way_out():
    node_passes("an overview that cannot be read shows why with the way out, and no plans")


@pytest.mark.spec("Mod failure states")
def test_a_dispatcher_that_cannot_be_read_leaves_the_plans_usable():
    node_passes(
        "a dispatcher that cannot be read shows its error in the Dispatcher section and the plans stay usable"
    )


@pytest.mark.spec("Mod failure states")
def test_a_plan_that_does_not_load_is_a_row_with_its_error_and_no_progress():
    node_passes("a plan that does not load is a row with its error and no progress")


@pytest.mark.spec("Mod failure states")
def test_checkouts_or_a_queue_that_cannot_be_read_say_why():
    node_passes(
        "checkouts the overview could not read are one line that opens to name each with its reason",
        "a queue that cannot be read says why in the Dispatcher section",
    )


@pytest.mark.spec("Mod refresh")
def test_ledger_changes_during_an_overview_get_one_more_after_it():
    node_passes(
        "ledger changes while an overview is in flight get one more overview after it, however many they are"
    )


@pytest.mark.spec("Mod refresh")
def test_the_queue_is_read_on_start_and_on_refresh_only():
    node_passes("the queue is read on start and on refresh, never by a timer or a ledger change")


@pytest.mark.spec("Refresh button")
def test_the_refresh_button_is_a_line_icon_on_home_and_on_an_open_plan():
    node_passes("the refresh button is a line icon with no text, on home and on an open plan")


@pytest.mark.spec("Mod refresh")
def test_an_opened_plan_is_read_with_its_projects_repository():
    node_passes(
        "an opened plan is read with its project's repository even when its file is in a plans repository"
    )


@pytest.mark.spec("Mod refresh")
def test_the_panel_starts_nothing_while_herdr_checks_the_mod():
    node_passes("the panel starts nothing while Herdr only checks the mod")


@pytest.mark.spec("Panel actions")
def test_an_action_is_followed_by_a_fresh_overview():
    node_passes("an action is followed by a fresh overview, so the panel offers what applies now")


@pytest.mark.spec("Live terminal join")
def test_a_live_workers_row_shows_herdrs_status_and_an_open():
    node_passes("a live worker's row shows Herdr's status and an Open that focuses its terminal")


@pytest.mark.spec("Live terminal join")
def test_a_worker_that_is_not_live_offers_no_open_even_beside_its_namesake():
    node_passes(
        "a worker with no address or one that is not live offers no Open, even when a terminal has its name"
    )


@pytest.mark.spec("Panel button")
def test_a_click_on_the_icon_toggles_the_panels_column():
    node_passes("a click on the icon toggles the panel's column")
    bar = {n["id"]: n for n in layout_nodes(layout_tree())}["tab-bar"]
    assert [c["id"] for c in bar["children"]] == ["tabs", "workbench-toggle"]
    assert bar["children"][0]["content"] == {"mod": "tabs"}
    assert bar["children"][1]["content"] == {"mod": "agent-workbench", "props": {"toggle": True}}


@pytest.mark.spec("Panel button")
def test_the_button_is_the_mirrored_sidebar_icon_with_no_text():
    node_passes(
        "the button is the mirror image of Herdr's sidebar icon with no text, with the panel open or closed"
    )


@pytest.mark.spec("Panel size")
def test_the_panel_is_the_windows_last_column_320_wide_and_resizable():
    root = layout_tree()
    assert root["type"] == "row" and root.get("resizable", True)
    column = root["children"][-1]
    assert column["id"] == "workbench-panel", [c["id"] for c in root["children"]]
    assert (column["size"], column["min"], column["max"]) == ({"px": 320}, 260, 520)
    assert not column.get("hidden", False)
    held = [n["content"] for n in layout_nodes(column) if "content" in n]
    assert held == [{"mod": "agent-workbench"}]


@pytest.mark.spec("Panel size")
def test_the_side_panel_holds_only_files_and_changes():
    body = {n["id"]: n for n in layout_nodes(layout_tree())}["panel-body"]
    assert [(c["id"], c["content"]) for c in body["children"]] == [
        ("files", {"mod": "files"}),
        ("changes", {"mod": "changes"}),
    ]
    assert body["active"] == "files"


@pytest.mark.spec("Workbench home")
def test_home_draws_dispatcher_needs_you_and_every_projects_plans():
    node_passes(
        "home draws Dispatcher, Needs you and every project's plans, in that order and as the command orders them",
        "a held slot needs the operator with its repository and opens no plan",
    )


@pytest.mark.spec("Workbench home")
def test_nothing_that_needs_the_operator_draws_no_needs_you_section():
    node_passes("with nothing that needs the operator there is no Needs you section")


@pytest.mark.spec("Workbench home")
def test_switching_space_keeps_what_the_panel_shows():
    node_passes("switching to another space keeps what the panel shows")


@pytest.mark.spec("Workbench home")
def test_a_project_folds_and_stays_folded_after_a_restart():
    node_passes(
        "a project's plans fold behind their count when its name is pressed, and stay folded after a restart"
    )


@pytest.mark.spec("Triage runs")
def test_the_opened_runs_stay_open_after_a_restart():
    node_passes("the runs without a proposal stay open after a restart once they were opened")


@pytest.mark.spec("Plan running line")
@pytest.mark.spec("Overview needs you")
def test_a_driven_plan_shows_its_lead_its_time_and_what_the_lead_left_undone():
    node_passes(
        "a driven plan says what its lead does, what is open, and its total time",
        "each live worker has a row under the lead with what it does and its time, and opens its terminal",
        "the lead's grid lights one dot at a time as its brightest, clockwise",
        "what needs the operator says how long it waits and what the lead left undone",
        "each started ticket shows its time until it was done, and one not started what it comes after",
    )
