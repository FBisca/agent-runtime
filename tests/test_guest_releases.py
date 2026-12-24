"""Which client each interactive guest runs: chosen by version, proven by its publisher."""

import contextlib
import io
import os
import tarfile
from contextlib import ExitStack
from http.client import BadStatusLine, IncompleteRead

import pytest
from agent_runtime import guest_releases, interactive_pi, managed_controls
from agent_runtime import interactive_triage as interactive
from agent_runtime import triage_containment as containment
from agent_runtime.triage_containment import ContainmentError
from guest_publisher import stand_in_publisher
from interactive_agents import agent  # noqa: F401
from test_interactive_launch import approve, guest, private_grant, run  # noqa: F401
from test_interactive_pi import ARCHIVE_FILE, archive_of
from test_interactive_triage import CLICK, operator  # noqa: F401
from test_pilot_guest import (
    sha256,
    stand_in,  # noqa: F401
)
from test_triage_containment import MAC, machine  # noqa: F401

pytest_plugins = ["test_managed_admission"]
pytestmark = [pytest.mark.integration, pytest.mark.spec("Guest client versions")]
NEWER = {"claude-code": b"a newer Claude", "pi-openai": archive_of({"pi/pi": b"a newer Pi"})}


def refusal(action, *args):
    with pytest.raises(managed_controls.ControlError) as refused:
        action(*args)
    return str(refused.value)


@MAC
@pytest.mark.spec("Provider parity")
def test_the_newest_release_is_installed_by_default_and_any_by_its_version(agent, machine):  # noqa: F811
    route, first = agent.provider, guest_releases.installed(agent.provider)
    agent.publisher.release(route, NEWER[route], "9.10.0")

    assert agent.module.prepare() == "9.10.0"

    assert (machine.root / "installed").read_bytes() == NEWER[route]
    assert guest_releases.installed(route).version == "9.10.0"
    assert guest_releases.versions()[route] == "9.10.0"
    assert managed_controls.operator_request("status")["guest_clients"][route] == "9.10.0"

    assert agent.module.prepare(first.version) == first.version  # and back
    assert guest_releases.installed(route) == first


@MAC
@pytest.mark.parametrize(
    "fault, reason",
    [
        ("checksum", "client-unverified"),
        ("unlisted", "client-not-downloaded"),
        ("offline", "newest version"),
        ("path", "version-unknown"),
    ],
)
def test_nothing_but_a_release_its_publisher_lists_is_installed(agent, machine, fault, reason):  # noqa: F811
    route, version = agent.provider, None
    before = guest_releases.installed(route)
    (machine.root / "installed").unlink()
    agent.publisher.release(
        route, NEWER[route], "9.10.0", checksum="0" * 64 if fault == "checksum" else None
    )
    if fault == "unlisted":
        version = "8.8.8"
    elif fault == "offline":
        agent.publisher.pages.clear()
    elif fault == "path":
        version = "../../evil"

    assert reason in refusal(agent.module.prepare, version)

    assert not (machine.root / "installed").exists()
    assert guest_releases.installed(route) == before


@MAC
def test_a_client_that_changed_needs_a_new_readiness_check(guest, agent, operator):  # noqa: F811
    reservation, said = run(approve(operator, agent), b"\r\x03")
    assert reservation, said
    operator.answers(CLICK)
    interactive.verify_check(reservation)
    agent.publisher.release(agent.provider, NEWER[agent.provider], "9.10.0")
    agent.module.prepare()

    with pytest.raises(managed_controls.ControlError, match="readiness-unverified"):
        with interactive.supervise(
            private_grant(operator, agent), stop=lambda: None, dial=lambda _: None
        ):
            pass


@MAC
def test_no_client_is_replaced_while_an_assignment_may_use_it(agent, operator):  # noqa: F811
    agent.publisher.release(agent.provider, NEWER[agent.provider], "9.10.0")
    asked = len(agent.publisher.asked)
    with interactive.supervise(approve(operator, agent), stop=lambda: None, dial=lambda _: None):
        assert "assignment-running" in refusal(agent.module.prepare)
    assert len(agent.publisher.asked) == asked


@MAC
def test_an_assignment_that_starts_during_the_download_keeps_its_client(agent, machine, operator):  # noqa: F811
    route, before = agent.provider, guest_releases.installed(agent.provider)
    agent.publisher.release(route, NEWER[route], "9.10.0")
    (machine.root / "installed").unlink()
    grant = approve(operator, agent)
    with ExitStack() as running:

        def starts(url):
            if url == guest_releases.CLIENTS[route].file("9.10.0"):
                held = interactive.supervise(grant, stop=lambda: None, dial=lambda _: None)
                running.enter_context(held)

        agent.publisher.meanwhile = starts
        assert "assignment-running" in refusal(agent.module.prepare)
    assert not (machine.root / "installed").exists()
    assert guest_releases.installed(route) == before


@MAC
def test_one_client_is_installed_at_a_time(agent):  # noqa: F811
    route, seen = agent.provider, []
    agent.publisher.release(route, NEWER[route], "9.10.0")

    def another(url):
        agent.publisher.meanwhile = lambda url: None
        seen.append(refusal(agent.module.prepare))

    agent.publisher.meanwhile = another
    assert agent.module.prepare() == "9.10.0"
    assert len(seen) == 1 and "preparation-running" in seen[0]


@MAC
def test_every_guest_is_checked_against_the_release_last_installed(
    guest,  # noqa: F811
    agent,  # noqa: F811
    machine,  # noqa: F811
    operator,  # noqa: F811
    monkeypatch,
):
    route = agent.provider
    agent.publisher.release(route, NEWER[route], "9.10.0")
    agent.module.prepare()
    digest = sha256(NEWER[route])
    if route == "pi-openai":
        digest = interactive_pi.archive_digest(io.BytesIO(NEWER[route]))
    assert guest_releases.installed(route).digest == digest

    reservation, said = run(approve(operator, agent), b"\r\x03")
    assert reservation, said
    assert digest in (machine.root / "created.json").read_text()

    (machine.root / "created.json").unlink()
    monkeypatch.setattr(os, "isatty", lambda _: True)
    with contextlib.suppress(ContainmentError):  # the stand-in has no one to sign in
        agent.module.sign_in(timeout=2)
    assert digest in (machine.root / "created.json").read_text()


@MAC
def test_a_guest_left_with_another_client_says_how_to_install_it_again(
    guest,  # noqa: F811
    agent,  # noqa: F811
    operator,  # noqa: F811
):
    """What an installation that was cut short before its record leaves."""
    guest.configure(guard="guarantee-missing: client")
    reservation, said = run(approve(operator, agent), b"\r\x03")
    assert (
        reservation is None
        and f"run agent-dispatcher triage-interactive --prepare-{agent.option}" in said
    )


@MAC
@pytest.mark.parametrize("fault", [IncompleteRead(b""), BadStatusLine("?")])
def test_a_reply_cut_short_is_a_refusal_with_a_way_out(agent, monkeypatch, fault):  # noqa: F811
    def cut(url):
        raise fault

    agent.publisher.meanwhile = cut
    assert "newest version" in refusal(agent.module.prepare)
    assert "client-not-downloaded" in refusal(agent.module.prepare, "9.10.0")


@pytest.mark.parametrize("text", ["{", "[]", '{"pi-openai": {"version": "1.0.0"}}'])
def test_an_unreadable_record_is_never_taken_for_the_tested_release(
    pool, text, monkeypatch, tmp_path
):
    path = managed_controls.state_path().with_name("guest-clients.json")
    path.write_text(text)
    assert str(path) in refusal(guest_releases.installed, "pi-openai")
    # Nothing is downloaded or replaced that could then not be recorded.
    publisher = stand_in_publisher(monkeypatch, tmp_path)
    monkeypatch.setattr(containment, "_require_installation", lambda: None)
    assert str(path) in refusal(interactive_pi.prepare)
    assert publisher.asked == []
    assert guest_releases.versions()["pi-openai"] is None


def test_a_guest_prepared_before_versions_were_kept_still_holds_the_tested_one(pool):
    for route, client in guest_releases.CLIENTS.items():
        assert guest_releases.installed(route) == client.tested


def test_versions_are_compared_as_numbers():
    assert guest_releases.newer("2.1.100", "2.1.99")
    assert not guest_releases.newer("2.1.99", "2.1.100")
    assert not guest_releases.newer("2.1.99", "2.1.99")


def test_pis_installed_files_have_the_digest_its_archive_foretells(tmp_path):
    """The guest checks files, so what the archive will install is reckoned before it is."""
    archive = tmp_path / "pi.tar.gz"
    archive.write_bytes(archive_of({"pi/pi": b"client", "pi/lib/a.js": b"a", "stray": b"no"}))
    with tarfile.open(archive) as packed:
        for name in ("pi/pi", "pi/lib/a.js"):
            packed.extract(name, tmp_path, filter="data")
    with archive.open("rb") as file:
        assert interactive_pi.archive_digest(file) == interactive_pi.client_digest(tmp_path / "pi")


@pytest.mark.skipif(not ARCHIVE_FILE, reason="set AGENT_RUNTIME_PI_CLIENT to the tested archive")
def test_the_tested_pi_archive_has_the_digest_this_build_names():
    with open(ARCHIVE_FILE or "", "rb") as file:
        found = interactive_pi.archive_digest(file)
    assert found == guest_releases.CLIENTS["pi-openai"].tested.digest
