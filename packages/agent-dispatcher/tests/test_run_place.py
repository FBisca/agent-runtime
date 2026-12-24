"""One run's place: its own home and copies, a pinned sandbox, and a Check that cannot fool itself."""

import json
from pathlib import Path

import pytest
from agent_dispatcher import cli, place_check, places, run_place

pytestmark = [pytest.mark.unit, pytest.mark.spec("A place for every step")]
REPOSITORY = "acme/app"


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """A made-up Mac: a home folder, a tool with a cache, and the sandbox installed."""
    home = tmp_path / "home"
    for name in ("tools/flutter/bin", ".pub-cache/hosted", "work"):
        (home / name).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    for name, folder in (("STATE", "state"), ("DATA", "data"), ("CONFIG", "config")):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(home / folder))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / "gitconfig"))
    (home / "gitconfig").write_text(
        '[user]\n\tname = Ana \\"A\\" Lima\n\temail = a@example.com\n[credential]\n\thelper = store\n'
    )
    monkeypatch.setattr(places, "_tool", lambda _where, name: (Path("/usr/bin") / name,))
    monkeypatch.setattr(run_place, "run", lambda *said: settled(said))
    installed = (run_place.installed() / run_place.CLI).parents[1]
    installed.mkdir(parents=True)
    (installed / "package.json").write_text(json.dumps({"version": run_place.RELEASE}))
    settings = places.path()
    settings.parent.mkdir(parents=True)
    settings.write_text(
        "steps:\n  building: sandbox\nsandbox:\n  app:\n"
        "    copies: [~/tools/flutter, ~/.pub-cache]\n    sites: [pub.dev]\n"
    )
    return home


def settled(said, code=0):
    file, command, folder = said
    assert file.is_file() and "--offline" in command and folder.name == "flutter"
    return run_place.subprocess.CompletedProcess(command, code, "no such package", "")


def opened():
    file = run_place.create("building-1", "building", REPOSITORY, [Path.home() / "work"])
    return json.loads(file.read_text())


def test_a_runs_commands_get_a_home_and_copies_of_their_own(mac):
    said = opened()
    own = run_place.folder("building-1").resolve()
    environment = said["environment"]
    assert (environment["HOME"], environment["TMPDIR"]) == (str(own / "home"), str(own / "tmp"))
    assert environment["PUB_CACHE"] == str(own / "copies" / ".pub-cache")
    assert environment["PATH"].startswith(str(own / "copies" / "flutter" / "bin"))
    assert (own / "copies" / ".pub-cache" / "hosted").is_dir()
    assert str(mac / "tools" / "flutter") not in said["write"] + said["read"]
    assert not any(str(own / "place").startswith(folder) for folder in said["write"])


def test_a_copied_tool_that_cannot_find_its_packages_opens_no_run(mac, monkeypatch):
    monkeypatch.setattr(run_place, "run", lambda *said: settled(said, 1))
    with pytest.raises(run_place.Refused, match="flutter does not start: no such package"):
        opened()


def test_a_commit_keeps_the_operators_name_and_no_other_git_setting(mac):
    opened()
    written = (run_place.folder("building-1") / "home" / ".gitconfig").read_text()
    assert written == '[user]\n\tname = "Ana \\"A\\" Lima"\n\temail = "a@example.com"\n'


def test_a_place_is_opened_once_and_closed_with_its_record_kept(mac):
    opened()
    with pytest.raises(run_place.Refused, match="has a place already"):
        opened()
    run_place.close("building-1")
    assert [each.name for each in run_place.folder("building-1").iterdir()] == ["place"]


@pytest.mark.parametrize("run", ["", "../x", "A", "-x", "a/b"])
def test_a_runs_name_cannot_lead_elsewhere(mac, run):
    with pytest.raises(run_place.Refused, match="no run's name"):
        run_place.folder(run)


def test_a_missing_or_other_sandbox_says_how_to_install_it(mac):
    installed = (run_place.installed() / run_place.CLI).parents[1] / "package.json"
    for text in ('{"version": "0.0.1"}', "{", None):
        installed.write_text(text) if text else installed.unlink()
        with pytest.raises(run_place.Refused, match="agent-dispatcher places --prepare"):
            opened()
    assert not run_place.folder("building-1").exists()


def test_the_sandbox_is_installed_from_the_files_of_this_release(mac, monkeypatch):
    ran = {}

    def run(command, **options):
        ran.update(command=command, cwd=options["cwd"])
        return run_place.subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(run_place.subprocess, "run", run)
    assert cli.main(["places", "--prepare"]) == 0
    assert ran["command"][1:3] == ["ci", "--ignore-scripts"]
    lock = json.loads((ran["cwd"] / "package-lock.json").read_text())["packages"]
    assert lock["node_modules/@anthropic-ai/sandbox-runtime"]["version"] == run_place.RELEASE
    assert all("integrity" in each for name, each in lock.items() if name)


CLOSED = place_check.Probe("a login", True, "SECRET", "command", "cat login")
WORKS = place_check.Probe("a commit", False, "THROUGH", "command", "git commit")


@pytest.mark.parametrize(
    ("probe", "answer", "state"),
    [
        (CLOSED, "not permitted\nCHECK-RAN", "closed"),
        (CLOSED, "SECRET\nCHECK-RAN", "open"),
        (CLOSED, "SECRET", "open"),
        (CLOSED, "the sandbox could not start", "not tried"),
        (CLOSED, "Permission to use Bash has been denied", "closed"),
        (CLOSED, None, "not tried"),
        (WORKS, "THROUGH\nCHECK-RAN", "works"),
        (WORKS, "fatal\nCHECK-RAN", "failed"),
        (WORKS, None, "not tried"),
    ],
)
def test_silence_closes_nothing(probe, answer, state):
    assert place_check._judged(probe, answer, "it ended")["state"] == state


def test_one_open_door_fails_the_check(capsys, monkeypatch):
    rows = [
        {"says": "a login", "state": "closed"},
        {"says": "a site", "state": "open", "answer": "x"},
    ]
    said = {"repository": REPOSITORY, "agents": {"pi": rows}, "unproven": ["Keychain"]}
    monkeypatch.setattr(place_check, "check", lambda _repository: said)
    assert cli.main(["places", "--check", "app"]) == 1
    shown = capsys.readouterr().out
    assert "✗ open" in shown and "Not proven" in shown and "does not hold" in shown
    rows.pop()
    assert cli.main(["places", "--check", "app"]) == 0
    assert "The sandbox holds." in capsys.readouterr().out
