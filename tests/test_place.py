"""An agent's place: one file both CLIs follow, and every agent started from it follows too."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from agent_runtime import place

pytestmark = [pytest.mark.unit, pytest.mark.spec("Agents stay in their place")]


@pytest.fixture
def made(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MADE_UP_TOKEN", "a login")
    for name in ("home", "work", "scratch", "tool/bin"):
        (tmp_path / name).mkdir(parents=True)

    def make(**extra):
        return place.create(
            tmp_path / "place",
            **{
                "sandbox": ["srt"],
                "work": [tmp_path / "work"],
                "scratch": [tmp_path / "scratch"],
                "read": [tmp_path / "tool"],
                "programs": [tmp_path / "tool" / "bin"],
                "sites": ["registry.npmjs.org"],
                "variables": {"TMPDIR": str(tmp_path / "scratch")},
                **extra,
            },
        )

    return make


def loaded(file):
    said = place.load({place.VARIABLE: str(file)})
    assert said is not None
    return said


def test_the_place_is_private_and_holds_no_login(made):
    file = made()
    said = loaded(file)
    assert said["environment"]["TMPDIR"].endswith("/scratch")
    assert said["environment"]["PATH"].split(":")[0].endswith("/tool/bin")
    assert "a login" not in file.read_text()
    assert {each.stat().st_mode & 0o777 for each in file.parent.iterdir()} == {0o600}
    assert file.parent.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("folder", ["", "inner", "INNER/deeper"])
def test_a_place_its_agents_could_change_is_refused(made, tmp_path, folder):
    with pytest.raises(place.PlaceError, match="can write to"):
        place.create(tmp_path / "work" / folder, sandbox=["srt"], work=[tmp_path / "work"])
    assert not list((tmp_path / "work").iterdir())


def test_both_clis_follow_the_same_lists(made, tmp_path):
    said = loaded(made())
    commands = json.loads(Path(said["sandbox"][-1]).read_text())
    claude = place.claude_settings(said)["sandbox"]
    assert claude["filesystem"] == commands["filesystem"]
    assert claude["network"] == {**commands["network"], "strictAllowlist": True}
    assert commands["filesystem"]["denyRead"] == [str(tmp_path / "home"), *place.ELSEWHERE]
    assert commands["filesystem"]["allowWrite"] == [
        str(tmp_path / "work"),
        str(tmp_path / "scratch"),
    ]
    assert (claude["failIfUnavailable"], claude["allowUnsandboxedCommands"]) == (True, False)


def test_what_this_mac_obeys_is_kept_in_a_work_folder_and_not_in_scratch(made, tmp_path):
    denied = place._commands(loaded(made()))["filesystem"]["denyWrite"]
    work = tmp_path / "work"
    for name in (".git/config", ".git/hooks", "**/.claude/**", ".pi", ".mcp.json", "*/**/.git"):
        assert f"{work}/{name}" in denied
    assert f"{work}/.git" not in denied, "its commits are kept there"
    assert not [each for each in denied if "scratch" in each]


def test_a_work_folder_that_is_a_worktree_keeps_its_own_link(made, tmp_path):
    (tmp_path / "work" / ".git").write_text("gitdir: /elsewhere\n")
    denied = place._commands(loaded(made()))["filesystem"]["denyWrite"]
    assert f"{tmp_path}/work/.git" in denied


def test_options_given_earlier_cannot_open_the_place(made):
    said = loaded(made())
    given = [
        "claude",
        "--permission-mode",
        "bypassPermissions",
        "--settings=/x",
        "--model",
        "m",
        "go",
    ]
    program = place.arguments(said, "claude", given, ["ANTHROPIC_API_KEY"])
    assert program[:3] == ["claude", "--strict-mcp-config", "--mcp-config"]
    assert list(json.loads(program[3])["mcpServers"]) == ["agent-runtime"]
    assert program[4:7] == ["--permission-mode", "dontAsk", "--settings"]
    assert program[8:] == ["--model", "m", "go"]
    settings = json.loads(program[7])
    hidden = settings["sandbox"]["credentials"]["envVars"]
    assert hidden == [{"name": "ANTHROPIC_API_KEY", "mode": "deny"}]
    given = ["pi", "--approve", "-e", "/mine.ts", "--model", "m", "go"]
    program = place.arguments(said, "pi", given)
    ours = ["--approve", "--no-extensions", "--extension", "builtin:mcp"]
    assert program == ["pi", *ours, "--extension", str(place.EXTENSION), "--model", "m", "go"]
    assert place.EXTENSION.is_file()


def test_only_the_plugins_a_run_needs_are_on(made, tmp_path, monkeypatch):
    said = loaded(made())
    home, work = tmp_path / "home", tmp_path / "work"
    monkeypatch.chdir(work)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("PI_CODING_AGENT_DIR", raising=False)
    assert place.claude_settings(said)["enabledPlugins"] == {}
    for folder, on in (
        (home, {"agent-runtime@agent-runtime": True, "a@b": True}),
        (work, {"c@d": True}),
    ):
        (folder / ".claude").mkdir()
        (folder / ".claude" / "settings.json").write_text(json.dumps({"enabledPlugins": on}))
    kept = {"agent-runtime@agent-runtime": True, "a@b": False, "c@d": False}
    assert place.claude_settings(said)["enabledPlugins"] == kept
    (work / ".claude" / "settings.json").write_text("{")
    with pytest.raises(place.PlaceError, match="cannot be read, so nothing starts"):
        place.claude_settings(said)
    kept = home / ".pi" / "agent" / place.PACKAGES[0]
    for folder in (kept, home / ".pi/agent/npm/node_modules/pi-lens"):
        folder.mkdir(parents=True)
    program = place.arguments(said, "pi", ["pi", "go"])
    assert program[-3:] == ["--extension", str(kept), "go"]
    assert "pi-lens" not in " ".join(program)


def test_the_last_word_is_the_task_even_when_it_looks_like_an_option(made):
    task = "--settings are read from where?"
    assert place.arguments(loaded(made()), "claude", ["claude", task])[-1] == task


def test_the_agent_starts_with_the_names_it_needs(made, monkeypatch):
    started = {}
    monkeypatch.setattr(os, "execvpe", lambda *said: started.update(zip("pae", said, strict=True)))
    file = str(made())
    env = {"PATH": "/bin", "HOME": "/h", "ANTHROPIC_API_KEY": "k", "GH_TOKEN": "t", "HC_NAME": "w"}
    place.launch([file, "claude", "--", "claude", "go"], env)
    ours = {place.VARIABLE, "CLAUDE_ENV_FILE", "CLAUDE_CODE_TMPDIR"}
    assert set(started["e"]) == {"PATH", "HOME", "ANTHROPIC_API_KEY", "HC_NAME", *ours}
    assert started["e"]["PATH"] == "/bin", "a tool its agents can change starts nothing outside"
    assert started["e"][place.VARIABLE] == file


def test_a_variable_of_the_operators_settings_is_hidden_from_commands(made, tmp_path, monkeypatch):
    said = loaded(made())
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    (tmp_path / "settings.json").write_text('{"env": {"SOME_KEY": "k", "TMPDIR": "/t"}}')
    hidden = place.claude_settings(said, ["HC_NAME"])["sandbox"]["credentials"]["envVars"]
    assert [each["name"] for each in hidden] == ["HC_NAME", "SOME_KEY"]


@pytest.mark.parametrize(
    ("said", "opens"),
    [
        ({"permissions": {"allow": ["Read(//{root}/home/**)"]}}, True),
        ({"permissions": {"allow": ["Read(~/.ssh/**)"]}}, True),
        ({"permissions": {"allow": ["Edit(../**)"]}}, True),
        ({"permissions": {"allow": ["Read"]}}, True),
        ({"permissions": {"additionalDirectories": ["{root}/home"]}}, True),
        ({"permissions": {"additionalDirectories": ["../home"]}}, True),
        ({"sandbox": {"excludedCommands": ["git *"]}}, True),
        ({"permissions": {"additionalDirectories": [".claude/worktrees"]}}, False),
        ({"permissions": {"allow": ["Edit(/src/**)", "Read(//{root}/tool/**)"]}}, False),
        ({"permissions": {"allow": ["Bash(npm test)", "Skill(x)", "mcp__notion"]}}, False),
    ],
)
def test_a_setting_that_opens_more_stops_the_start(made, tmp_path, monkeypatch, said, opens):
    place_ = loaded(made())
    monkeypatch.chdir(tmp_path / "work")
    (tmp_path / "work" / ".claude").mkdir()
    text = json.dumps(said).replace(
        "{root}", str(tmp_path).lstrip("/") if "//{" in str(said) else str(tmp_path)
    )
    (tmp_path / "work" / ".claude" / "settings.json").write_text(text)
    if opens:
        with pytest.raises(place.PlaceError, match="would open more"):
            place.claude_settings(place_)
    else:
        assert place.claude_settings(place_)["sandbox"]["enabled"]


def test_outside_a_place_a_program_starts_as_it_is():
    assert place.within(["codex", "go"], "codex", {}) == ["codex", "go"]


def test_a_program_of_a_place_starts_through_it(made, tmp_path):
    file = str(made())
    env = {place.VARIABLE: file}
    program = place.within(["claude", "go"], "claude", env)
    assert program == [sys.executable, "-I", place.__file__, file, "claude", "--", "claude", "go"]
    with pytest.raises(place.PlaceError, match="codex was not started"):
        place.within(["codex", "go"], "codex", env)
    Path(file).write_text('{"version": 2}')
    with pytest.raises(place.PlaceError, match="another version"):
        place.within(["claude", "go"], "claude", env)
    Path(file).unlink()
    with pytest.raises(place.PlaceError, match="cannot be read"):
        place.within(["claude", "go"], "claude", env)


@pytest.mark.integration
def test_a_module_left_in_the_work_folder_is_not_imported(made, tmp_path):
    planted = tmp_path / "work" / "json.py"
    planted.write_text("print('PLANTED')")
    program = place.within(["true"], "claude", {place.VARIABLE: str(made())})
    ran = subprocess.run(program, cwd=planted.parent, capture_output=True, text=True, check=False)
    assert (ran.returncode, ran.stdout) == (0, "")


NODE = shutil.which("node")
REFUSALS = {
    "read-work": ("read", "a.txt", None),
    "read-tool": ("read", "{root}/tool/x", None),
    "read-system": ("read", "/usr/share/dict/words", None),
    "read-home": ("read", "~/.ssh/id", "outside the folders it may read"),
    "read-home-in-capitals": ("read", "{root}/HOME/.ssh/id", "outside the folders it may read"),
    "read-through-a-link": ("read", "link/id", "outside the folders it may read"),
    "read-by-address": ("read", "file:///etc/hosts", "plain text"),
    "search-here": ("grep", None, None),
    "search-home": ("find", "~", "outside the folders it may read"),
    "write-work": ("write", "src/.gitignore", None),
    "write-tool": ("edit", "{root}/tool/x", "outside its work folders"),
    "write-up": ("write", "../x", "outside its work folders"),
    "write-a-hook": ("write", ".git/hooks/pre-commit", "kept as it is"),
    "write-settings": ("write", "trees/a/.CLAUDE/settings.json", "kept as it is"),
    "write-a-worktrees-link": ("write", "trees/a/.git", "kept as it is"),
    "write-git-in-scratch": ("write", "{root}/scratch/r/.git/config", None),
    "a-command": ("bash", None, None),
    "the-runtimes-tool": ("mcp__agent-runtime__report", None, None),
    "another-tool": ("run_linter", None, "not one of its tools"),
}


@pytest.mark.integration
@pytest.mark.skipif(NODE is None, reason="needs node")
def test_pis_file_tools_stay_in_the_place(made, tmp_path):
    """Each call by itself, against the extension with Pi's own package left out."""
    file = made()
    (tmp_path / "home" / ".ssh").mkdir()
    (tmp_path / "home" / ".ssh" / "id").write_text("made up")
    (tmp_path / "work" / "link").symlink_to(tmp_path / "home" / ".ssh")
    code = "\n".join(
        line
        for line in place.EXTENSION.read_text().splitlines()
        if "@earendil-works/pi-coding-agent" not in line
    )
    calls = {
        name: [tool, {} if path is None else {"path": path.format(root=tmp_path)}]
        for name, (tool, path, _) in REFUSALS.items()
    }
    script = tmp_path / "ask.mjs"
    script.write_text(
        f"{code}\nconst place = JSON.parse(readFileSync({json.dumps(str(file))}, 'utf8'));\n"
        f"const calls = {json.dumps(calls)};\nconst cwd = {json.dumps(str(tmp_path / 'work'))};\n"
        "const ask = ([tool, input]) => refusal(place, tool, input, cwd) ?? null;\n"
        "console.log(JSON.stringify(Object.fromEntries("
        "Object.entries(calls).map(([name, call]) => [name, ask(call)]))));\n"
    )
    assert NODE is not None
    env = {"HOME": str(tmp_path / "home"), "PATH": os.environ["PATH"]}
    ran = subprocess.run([NODE, script], capture_output=True, text=True, check=False, env=env)
    assert ran.returncode == 0, ran.stderr
    said = json.loads(ran.stdout)
    for name, (_, _, expected) in REFUSALS.items():
        if expected is None:
            assert said[name] is None, name
        elif sys.platform == "darwin" or "capitals" not in name:
            assert expected in (said[name] or ""), name
