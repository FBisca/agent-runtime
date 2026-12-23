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


def home_tests(sid, name, at_least):
    """Home's node tests for one scenario: `<sid> home ...` (the control plan's own `<sid> ...` tests share the ID, so the
    prefix names these)."""
    passed, failed, output = node_tests(pattern=r"^%s home" % sid)
    assert failed == 0, output
    assert passed >= at_least, "%s %s: %d node tests passed, expected at least %d\n%s" % (
        sid,
        name,
        passed,
        at_least,
        output,
    )


def source(name):
    return (MOD / name).read_text()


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
def test_S13_a_failure_is_shown_in_its_scope_with_the_way_out_and_no_placeholder_data():
    scenario("S13", 6)


@pytest.mark.spec("Mod refresh")
def test_S15_a_refresh_runs_one_fixed_argv_fetch_in_flight_and_drops_stale_answers():
    scenario("S15", 6)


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


@pytest.mark.spec("Workbench home")
def test_S7_home_gives_needs_me_per_plan_the_active_plans_with_workers_the_prs_and_the_older_count():
    scenario("S7", 2)


@pytest.mark.spec("Workbench home")
def test_S8_the_mod_opens_on_home_a_plan_opens_over_it_and_back_returns_home():
    scenario("S8", 3)
    assert not (MOD / "views" / "plans.js").exists(), "there is no plan picker"
    assert "pickPlan" not in source("model.js")
    assert "pickerOpen" not in source("main.js")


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
    '"layout.select"',
    '"layout.show"',
    '"layout.hide"',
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


@pytest.mark.spec("Panel button")
def test_S24_the_tab_bar_opens_and_closes_the_workbench_panel():
    scenario("S24", 4)


@pytest.mark.spec("Panel button")
def test_S24_the_workbench_layout_puts_the_button_beside_herdrs_tabs():
    layout = json.loads((MOD.parent / "layouts" / "workbench.json").read_text())

    def nodes(node):
        yield node
        for child in node.get("children", []):
            yield from nodes(child)

    by_id = {n["id"]: n for n in nodes(layout)}
    bar = by_id["tab-bar"]
    assert [c["id"] for c in bar["children"]] == ["tabs", "workbench-toggle"]
    assert by_id["tabs"]["content"] == {"mod": "tabs"}
    assert by_id["workbench-toggle"]["content"] == {
        "mod": "agent-workbench",
        "props": {"toggle": True},
    }
    assert "workbench" in [c["id"] for c in by_id["panel-body"]["children"]]
    assert (MOD / "workbench.svg").is_file()


@pytest.mark.spec("Workbench home")
def test_S30_the_mod_opens_on_needs_me_the_active_plans_and_a_collapsed_older_line():
    scenario("S30", 3)


@pytest.mark.spec("Panel size")
def test_S34_the_shipped_workbench_panel_keeps_520_and_280_with_no_max_so_weight_one_fills_the_area():
    layout = json.loads((MOD.parent / "layouts" / "workbench.json").read_text())

    def nodes(node):
        yield node
        for child in node.get("children", []):
            yield from nodes(child)

    panel = {n["id"]: n for n in nodes(layout)}["panel"]
    assert panel["size"] == {"px": 520}
    assert panel["min"] == 280
    assert "max" not in panel


@pytest.mark.spec("Workbench home")
def test_S13_home_draws_the_header_with_refresh_as_a_plan_does():
    main = source("main.js")
    # One header closure carries refresh; home's branch adds it before its body, as the plan's does.
    assert re.search(r"onRefresh: \(cx\) => this\.fetch\(cx\)", main)
    assert re.search(
        r"return root\.child\(header\(null\)\)\.child\(body\(\)\.child\(homeScreen\(", main
    )


@pytest.mark.spec("Workbench home")
def test_S14_home_lists_needs_me_with_a_glyph_and_an_action_and_each_plan_with_recency_live_agents_and_prs():
    home_tests("S14", "needs me and plans", 3)
    home = (MOD / "views" / "home.js").read_text()
    assert "item.glyph" in home and "item.action" in home
    assert "row.recency" in home and "row.prs" in home and "row.live" in home
