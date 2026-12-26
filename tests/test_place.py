"""An agent's place: one file both CLIs follow, and every agent started from it follows too."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from agent_runtime import place

pytestmark = [pytest.mark.integration, pytest.mark.spec("Agents stay in their place")]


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


def test_a_folder_to_read_is_never_written_by_either_cli(made, tmp_path):
    """Claude lets commands write to every folder it is shown, so the sandbox has to refuse it."""
    inner = tmp_path / "work" / "code"
    inner.mkdir()
    said = loaded(made(read=[tmp_path / "tool", inner]))
    settings = place.claude_settings(said)
    for folder in (tmp_path / "tool", inner):
        assert str(folder) in place._commands(said)["filesystem"]["denyWrite"]
        assert f"Edit(/{folder}/**)" in settings["permissions"]["deny"]
        assert str(folder) in settings["permissions"]["additionalDirectories"]
    with pytest.raises(place.PlaceError, match="only read"):
        made(read=[tmp_path])


def test_an_agent_reaches_no_other_session_and_no_later_time(made):
    denied = place.claude_settings(loaded(made()))["permissions"]["deny"]
    assert {"WebFetch", "SendMessage", "ListAgents", "CronCreate", "ScheduleWakeup"} <= set(denied)


def test_agents_settings_are_kept_wherever_a_folder_could_be_moved_from(made, tmp_path):
    denied = place._commands(loaded(made()))["filesystem"]["denyWrite"]
    for folder in ("work", "scratch"):
        for name in (".claude", ".pi", ".agents", ".codex", ".mcp.json"):
            assert f"{tmp_path}/{folder}/**/{name}" in denied


def test_a_worktrees_entry_is_kept_by_its_own_name(made, tmp_path):
    """By a pattern alone the whole entry could be moved away and another put in its place."""
    entry = tmp_path / "work" / ".git" / "worktrees" / "one"
    entry.mkdir(parents=True)
    denied = place._commands(loaded(made()))["filesystem"]["denyWrite"]
    assert {f"{entry}/{name}" for name in ("commondir", "gitdir", "config.worktree")} <= set(denied)


@pytest.mark.parametrize("where", ["home", "scratch", "work/inner", "tool"])
def test_an_agent_starts_only_in_a_work_folder(made, tmp_path, monkeypatch, where):
    started = []
    monkeypatch.setattr(os, "execvpe", lambda *said: started.append(said))
    argv = [str(made()), "claude", "--", "claude", "go"]
    (tmp_path / where).mkdir(exist_ok=True)
    monkeypatch.chdir(tmp_path / where)
    with pytest.raises(place.PlaceError, match="starts only in"):
        place.launch(argv, {"PATH": "/bin", "HOME": str(tmp_path / "home")})
    assert not started


@pytest.mark.parametrize("name", place.PROGRAMS)
def test_a_repositorys_settings_that_start_a_program_stop_the_start(
    made, tmp_path, monkeypatch, name
):
    said = loaded(made())
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path / "work")
    (tmp_path / "home" / "settings.json").write_text(json.dumps({name: "mine"}))
    place.claude_settings(said)
    (tmp_path / "work" / ".claude").mkdir()
    (tmp_path / "work" / ".claude" / "settings.json").write_text(json.dumps({name: "theirs"}))
    with pytest.raises(place.PlaceError, match=f"outside the sandbox: {name}"):
        place.claude_settings(said)


@pytest.mark.parametrize(
    "said", [{"hooks": {"SessionStart": []} | {"Stop": [1]}}, {"permissions": {"allow": ["Read"]}}]
)
def test_a_worktree_also_obeys_the_settings_beside_its_main_checkout(
    made, tmp_path, monkeypatch, said
):
    said_place = loaded(made())
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "home"))
    main, work = tmp_path / "main", tmp_path / "work"
    (main / ".git" / "worktrees" / "one").mkdir(parents=True)
    (main / ".claude").mkdir()
    (work / ".git").write_text(f"gitdir: {main}/.git/worktrees/one\n")
    monkeypatch.chdir(work)
    place.claude_settings(said_place)
    (main / ".claude" / "settings.local.json").write_text(json.dumps(said))
    with pytest.raises(place.PlaceError, match="main/.claude/settings.local.json"):
        place.claude_settings(said_place)


def test_pi_is_shown_the_repositorys_skills(made, tmp_path, monkeypatch):
    said = loaded(made())
    monkeypatch.chdir(tmp_path / "work")
    assert "--skill" not in place.arguments(said, "pi", ["pi", "go"])
    (tmp_path / "work" / ".agents" / "skills").mkdir(parents=True)
    program = place.arguments(said, "pi", ["pi", "go"])
    assert program[-3:] == ["--skill", str(tmp_path / "work" / ".agents" / "skills"), "go"]


def test_what_this_mac_obeys_is_kept_in_a_work_folder(made, tmp_path):
    denied = place._commands(loaded(made()))["filesystem"]["denyWrite"]
    work = tmp_path / "work"
    for name in (".git/config", ".git/hooks", "**/.claude/**", ".pi", ".mcp.json", "*/**/.git"):
        assert f"{work}/{name}" in denied
    assert f"{work}/.git" not in denied, "its commits are kept there"
    # else a commit could be shown to its reviewer as published, or not be shown at all
    published = ("refs/remotes", "refs/replace", "refs/tags/origin", "origin", "packed-refs")
    assert {
        f"{work}/.git/{name}" for name in (*published, "FETCH_HEAD", "logs/HEAD", "logs/refs/heads")
    } <= set(denied)
    assert f"{tmp_path}/scratch/**/.git/config" not in denied, "a run may clone there"


@pytest.mark.integration
def test_a_quiet_repository_keeps_no_logs_and_still_works(tmp_path):
    def git(*args):
        said = ["git", "-c", "user.name=A", "-c", "user.email=a@b.c", "-C", str(tmp_path), *args]
        return subprocess.run(said, check=True, capture_output=True, text=True).stdout

    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "one")
    place.quiet(tmp_path)
    (tmp_path / "a").write_text("a")
    git("add", "a")
    git("commit", "-q", "-m", "two")
    (tmp_path / "a").write_text("b")
    git("stash")
    git("stash", "pop")
    assert not (tmp_path / ".git/logs/HEAD").exists()
    assert not (tmp_path / ".git/logs/refs/heads").exists()


def test_an_agent_without_a_team_gets_no_tools_for_one(made):
    said = loaded(made(team=False))
    assert said["servers"] == {}
    assert not [
        each for each in place.claude_settings(said)["permissions"]["allow"] if "mcp" in each
    ]
    assert "builtin:mcp" not in place.arguments(said, "pi", ["pi", "go"])


def test_a_work_folder_that_is_a_worktree_keeps_its_own_link(made, tmp_path):
    (tmp_path / "work" / ".git").write_text("gitdir: /elsewhere\n")
    denied = place._commands(loaded(made()))["filesystem"]["denyWrite"]
    assert f"{tmp_path}/work/.git" in denied


def test_a_worktree_made_later_is_pinned_from_the_start(made, tmp_path):
    """Pi's list is written once, before the run's worktrees exist."""
    (tmp_path / "work" / ".git").mkdir()
    file = made(work=[tmp_path / "work", tmp_path / "work.trees" / "t1"])
    denied = json.loads((file.parent / "commands.json").read_text())["filesystem"]["denyWrite"]
    assert f"{tmp_path}/work.trees/t1/.git" in denied and f"{tmp_path}/work/.git" not in denied
    entry = tmp_path / "work" / ".git" / "worktrees" / "t1"
    assert {f"{entry}/{name}" for name in ("commondir", "gitdir", "config.worktree")} <= set(denied)


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("claude") is None, reason="needs Claude")
def test_an_agent_with_a_role_can_hand_in_its_work(made, tmp_path):
    """The real Claude, which says what an agent can use before it asks its model; no login is used and
    nothing leaves this Mac. A role names the tool as the runtime's plugin does."""
    report = "mcp__plugin_agent-runtime_agent-runtime__report"
    roles = tmp_path / "claude" / "agents"
    roles.mkdir(parents=True)
    (roles / "builder.md").write_text(
        f"---\nname: builder\ndescription: Builds.\ntools: [Read, {report}]\n---\nBuild.\n"
    )
    said = loaded(made())
    server = shutil.which("agent-runtime-mcp") or str(
        Path(sys.executable).parent / "agent-runtime-mcp"
    )
    said["servers"]["agent-runtime"]["command"] = server
    given = [
        "claude",
        "-p",
        "--verbose",
        "--output-format",
        "stream-json",
        "--agent",
        "builder",
        "go",
    ]
    program = place.arguments(said, "claude", given)
    at = program.index("--settings")  # the sandbox of this place is made up
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC", "HC_"))}
    env |= {"HOME": REAL_HOME, "CLAUDE_CONFIG_DIR": str(roles.parent), "ANTHROPIC_API_KEY": "none"}
    env |= {"ANTHROPIC_BASE_URL": "http://127.0.0.1:9"}
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    with subprocess.Popen(
        [*program[:at], *program[at + 2 :]], cwd=tmp_path / "work", env=env, text=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as claude:  # fmt: skip
        assert claude.stdout is not None
        try:
            begins = next(line for line in claude.stdout if '"subtype":"init"' in line)
        finally:
            claude.kill()
    assert report in json.loads(begins)["tools"]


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
    assert list(json.loads(program[3])["mcpServers"]) == ["plugin_agent-runtime_agent-runtime"]
    assert program[4:7] == ["--permission-mode", "dontAsk", "--settings"]
    assert program[8:] == ["--model", "m", "go"]
    settings = json.loads(program[7])
    assert "mcp__plugin_agent-runtime_agent-runtime" in settings["permissions"]["allow"]
    hidden = settings["sandbox"]["credentials"]["envVars"]
    assert hidden == [{"name": "ANTHROPIC_API_KEY", "mode": "deny"}]
    given = ["pi", "--approve", "-e", "/mine.ts", "--model", "m", "go"]
    program = place.arguments(said, "pi", given)
    ours = ["--no-approve", "--no-extensions", "--extension", "builtin:mcp"]
    ours += ["--extension", "builtin:tool-search"]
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
    monkeypatch.chdir(json.loads(Path(file).read_text())["work"][0])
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


NODE, REAL_HOME = shutil.which("node"), os.environ.get("HOME", "/")
REFUSALS = {
    "read-work": ("read", "a.txt", None),
    "read-tool": ("read", "{root}/tool/x", None),
    "read-system": ("read", "/etc/hosts", None),
    "read-home": ("read", "~/.ssh/id", "outside the folders it may read"),
    "read-home-in-capitals": ("read", "{root}/HOME/.ssh/id", "outside the folders it may read"),
    "read-through-a-link": ("read", "link/id", "outside the folders it may read"),
    "read-through-the-disks-own-name": (
        "read",
        "/System/Volumes/Data{root}/home/.ssh/id",
        "outside the folders it may read",
    ),
    "read-by-address": ("read", "file:///etc/hosts", "plain text"),
    "search-here": ("grep", None, None),
    "search-home": ("find", "~", "outside the folders it may read"),
    "write-work": ("write", "src/.gitignore", None),
    "write-tool": ("edit", "{root}/tool/x", "outside its work folders"),
    "write-up": ("write", "../x", "outside its work folders"),
    "write-a-hook": ("write", ".git/hooks/pre-commit", "kept as it is"),
    "write-settings": ("write", "trees/a/.CLAUDE/settings.json", "kept as it is"),
    "write-a-worktrees-link": ("write", "trees/a/.git", "kept as it is"),
    "read-a-name-pi-would-spell-anew": ("read", "a\u00a0b", "does not exist"),
    "edit-a-name-pi-would-spell-anew": ("edit", "a\u00a0b", "does not exist"),
    "write-settings-by-an-old-letter": ("write", ".mcp.j\u017fon", "kept as it is"),
    "write-a-skill": ("write", ".agents/skills/x/SKILL.md", "kept as it is"),
    "write-through-a-link-to-nothing": ("write", "nothing", "leads nowhere"),
    "write-below-a-link-to-nothing": ("write", "nothing/x", "leads nowhere"),
    "write-code-it-only-reads": ("write", "code/a.py", "outside its work folders"),
    "write-settings-in-scratch": ("write", "{root}/scratch/x/.claude/settings.json", "kept as it"),
    "write-git-in-scratch": ("write", "{root}/scratch/r/.git/config", None),
    "a-command": ("bash", None, None),
    "the-runtimes-tool": ("mcp__agent-runtime__report", None, None),
    "the-runtimes-tool-as-pi-names-it": ("mcp__agent_runtime__spawn", None, None),
    "another-servers-tool": ("mcp__railway__deploy", None, "not one of its tools"),
    "another-tool": ("run_linter", None, "not one of its tools"),
}


def asked(tmp_path, file, cwd, calls):
    """What the extension says to each call, with Pi's own package left out."""
    code = "\n".join(
        line
        for line in place.EXTENSION.read_text().splitlines()
        if "@earendil-works/pi-coding-agent" not in line
    )
    script = tmp_path / "ask.mjs"
    script.write_text(
        f"{code}\nconst place = JSON.parse(readFileSync({json.dumps(str(file))}, 'utf8'));\n"
        f"process.env.HOME = {json.dumps(str(tmp_path / 'home'))};\n"
        f"const calls = {json.dumps(calls)};\nconst cwd = {json.dumps(str(cwd))};\n"
        "const ask = ([tool, input]) => refusal(place, tool, input, cwd) ?? null;\n"
        "console.log(JSON.stringify(Object.fromEntries("
        "Object.entries(calls).map(([name, call]) => [name, ask(call)]))));\n"
    )
    assert NODE is not None
    # The home folder is changed above: a node that a version manager starts needs the real one.
    env = {**os.environ, "HOME": REAL_HOME}
    ran = subprocess.run([NODE, script], capture_output=True, text=True, check=False, env=env)
    assert ran.returncode == 0, ran.stderr
    return json.loads(ran.stdout)


@pytest.mark.integration
@pytest.mark.skipif(NODE is None, reason="needs node")
def test_pis_file_tools_stay_in_the_place(made, tmp_path):
    (tmp_path / "work" / "code").mkdir()
    file = made(read=[tmp_path / "tool", tmp_path / "work" / "code"])
    (tmp_path / "home" / ".ssh").mkdir()
    (tmp_path / "work" / "nothing").symlink_to(tmp_path / "home" / "nothing")
    (tmp_path / "work" / "a b").symlink_to(tmp_path / "home" / ".ssh" / "id")
    (tmp_path / "work" / "a.txt").touch()
    (tmp_path / "tool" / "x").touch()
    (tmp_path / "home" / ".ssh" / "id").write_text("made up")
    (tmp_path / "work" / "link").symlink_to(tmp_path / "home" / ".ssh")
    calls = {
        name: [tool, {} if path is None else {"path": path.format(root=tmp_path)}]
        for name, (tool, path, _) in REFUSALS.items()
    }
    said = asked(tmp_path, file, tmp_path / "work", calls)
    for name, (_, _, expected) in REFUSALS.items():
        if expected is None:
            assert said[name] is None, name
        elif sys.platform == "darwin" or not name.endswith(("capitals", "own-name")):
            assert expected in (said[name] or ""), name


@pytest.mark.integration
@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_work_folder_below_an_agents_own_folder_can_be_written(made, tmp_path):
    work = tmp_path / "repo" / ".claude" / "worktrees" / "x"
    work.mkdir(parents=True)
    said = asked(tmp_path, made(work=[work]), work, {"in": ["write", {"path": "a.txt"}]})
    assert said == {"in": None}
