import json
import stat

import pytest
from agent_dispatcher import cli, places

pytestmark = [pytest.mark.integration, pytest.mark.spec("A place for every step")]

GOOD = """
steps:
  planning: sandbox
  building: sandbox on mac
sandbox:
  app-web:
    tools: [thing]
    folders: [~/cache]
    copies: [~/sdk]
    sites: [registry.npmjs.org, "*.example.com"]
    local_ports: true
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    for folder in ("cache", "sdk/bin", "tools/thing/1.0/bin", ".local/bin", ".ssh", ".config"):
        (home / folder).mkdir(parents=True)
    program(home / "tools/thing/1.0/bin/thing")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("PATH", f"{home}/tools/thing/1.0/bin:{home}/.local/bin:/usr/bin:/bin")
    return home.resolve()


def program(path, said=""):
    path.write_text(f"#!/bin/sh\n{said}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def write(home, text):
    path = home / ".config/agent-dispatcher/places.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)
    return path


def refused(step="building", repository="acme/app-web"):
    with pytest.raises(places.Refused) as error:
        places.place(step, repository)
    return str(error.value)


def test_a_step_runs_where_the_file_says_with_what_its_repository_may_use(home):
    write(home, GOOD)
    place = places.place("building", "Acme/App-Web")
    assert place.record() == {"place": "sandbox", "machine": "mac"}
    assert place.folders == (home / "cache", home / "tools/thing/1.0")
    assert place.programs == (home / "tools/thing/1.0/bin",)
    assert place.copies == (home / "sdk",)
    assert place.sites == ("registry.npmjs.org", "*.example.com")
    assert place.local_ports is True


def test_a_repository_may_be_named_whole_where_two_share_a_name(home):
    write(home, GOOD + "  acme/app-web:\n    sites: [pub.dev]\n")
    assert places.place("building", "acme/app-web").sites == ("pub.dev",)
    assert "pub.dev" not in places.place("building", "other/app-web").sites


def test_triage_runs_in_its_container_without_a_file(home):
    assert places.place("triage", "acme/app-web").record() == {
        "place": "container",
        "machine": "mac",
    }


@pytest.mark.parametrize("step", ["planning", "building"])
def test_a_step_without_a_place_does_not_start(home, step):
    assert f"{step}: sandbox" in refused(step)
    write(home, "steps: {triage: container}\n")
    assert f"{step}: sandbox" in refused(step)


@pytest.mark.parametrize(
    ("step", "said"),
    [("triage", "sandbox"), ("building", "container"), ("planning", "open"), ("building", "7")],
)
def test_no_step_moves_to_a_place_it_was_not_built_for(home, step, said):
    write(home, f"steps: {{{step}: {said}}}\n")
    assert f"steps: {step}" in refused(step)


def test_another_machine_is_named_and_not_yet_used(home):
    write(home, GOOD.replace("sandbox on mac", "sandbox on pc"))
    assert "pc" in refused() and "only on this Mac" in refused()


@pytest.mark.parametrize(
    ("said", "instead", "named"),
    [
        ("steps:", "stages:", "stages"),
        ("building:", "bilding:", "bilding"),
        ("local_ports: true", "local_ports: yes please", "local_ports"),
        ("local_ports: true", "ports: true", "ports"),
        ("[thing]", "thing", "tools"),
        ("[thing]", "[missing-tool]", "missing-tool is not installed"),
        ("[thing]", "[../thing]", "tools"),
        ("~/cache", "cache", "folders"),
        ("~/cache", "~/nowhere", "nowhere"),
        ("~/cache", '"~"', "too much"),
        ("~/cache", "~/.SSH", "too much"),
        ("~/cache", "/", "too much"),
        ("~/cache", "~/.ssh", "too much"),
        ("~/cache", "~/.config/gh", "nowhere|gh"),
        ("~/cache", "~/link", "too much"),
        ("~/sdk", "~/.config", "too much"),
        ("registry.npmjs.org", "https://registry.npmjs.org", "sites"),
        ("registry.npmjs.org", '"*"', "sites"),
        ("registry.npmjs.org", '"*.com"', "sites"),
        ("registry.npmjs.org", "localhost", "sites"),
        ("app-web:", "other:", "app-web"),
        ("steps:", "steps: [", "YAML"),
        (GOOD, "[]", "steps"),
    ],
)
def test_a_wrong_value_stops_the_step_and_names_itself(home, said, instead, named):
    (home / "link").symlink_to(home / ".ssh")
    path = write(home, GOOD.replace(said, instead))
    why = refused()
    assert str(path) in why and any(name in why for name in named.split("|"))


def test_one_wrong_repository_stops_every_step_so_a_mistake_does_not_wait(home):
    write(home, GOOD + "  other:\n    sites: [localhost]\n")
    assert "sandbox: other: sites" in refused()


def test_a_tool_opens_no_more_than_its_own_folder(home):
    program(home / ".local/bin/alone")
    (home / "tools/thing/1.0/bin/linked").symlink_to("../lib/linked/bin/run")
    (home / "tools/thing/1.0/lib/linked/bin").mkdir(parents=True)
    program(home / "tools/thing/1.0/lib/linked/bin/run")
    write(home, GOOD.replace("[thing]", "[alone, linked, sh]"))
    place = places.place("building", "acme/app-web")
    assert place.folders == (home / "cache", home / ".local/bin/alone", home / "tools/thing/1.0")
    assert place.programs == (home / ".local/bin", home / "tools/thing/1.0/bin")


def test_a_tool_of_the_version_manager_is_found_where_it_really_is(home, monkeypatch):
    program(home / ".local/bin/mise", f'[ "$1" = which ] && echo {home}/tools/thing/1.0/bin/$2')
    (home / "shims").mkdir()
    (home / "shims/thing").symlink_to(home / ".local/bin/mise")
    monkeypatch.setenv("PATH", f"{home}/shims:/usr/bin:/bin")
    write(home, GOOD)
    assert places.place("building", "acme/app-web").programs == (home / "tools/thing/1.0/bin",)


def test_the_command_shows_where_each_step_runs(home, capsys):
    assert cli.main(["places"]) == 0
    out = capsys.readouterr().out
    assert "triage     container on mac" in out and "building   not set" in out
    write(home, GOOD)
    assert cli.main(["places", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["steps"]["building"] == {"place": "sandbox", "machine": "mac"}
    assert shown["sandbox"]["app-web"]["sites"] == ["registry.npmjs.org", "*.example.com"]
    write(home, "steps: 1\n")
    assert cli.main(["places"]) == 2
    assert "places.yaml" in capsys.readouterr().err
