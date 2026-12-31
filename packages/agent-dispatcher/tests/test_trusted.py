"""A run answers Claude's question about trust for the copies it made, and for nothing else."""

import json
import os
import threading

import pytest
from agent_dispatcher import trusted
from agent_dispatcher.places import Refused

pytestmark = [
    pytest.mark.integration,
    pytest.mark.spec("No agent waits at a question about the run's own copy"),
]


@pytest.fixture
def file(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    file = tmp_path.resolve() / ".claude.json"
    file.write_text(json.dumps({"name": "Zoë", "projects": {"/a": {"history": [1]}}}))
    file.chmod(0o600)
    return file


def test_only_the_runs_own_copies_are_trusted_and_the_rest_stays(file, tmp_path):
    trusted.trust(tmp_path / "copy")
    said = json.loads(file.read_text())
    copy = {str(tmp_path / "copy"): {"hasTrustDialogAccepted": True}}
    assert said == {"name": "Zoë", "projects": {"/a": {"history": [1]}, **copy}}
    assert file.stat().st_mode & 0o777 == 0o600
    assert sorted(each.name for each in tmp_path.iterdir()) == [".claude.json"]
    before = file.stat().st_ino
    trusted.trust(tmp_path / "copy")
    assert file.stat().st_ino == before, "written again for nothing"


def test_half_an_emoji_that_a_program_cut_is_kept(file, tmp_path):
    file.write_text('{"title": "cut \\ud83d"}')
    trusted.trust(tmp_path / "copy")
    assert json.loads(file.read_text())["title"] == "cut \ud83d"


def test_it_waits_while_claude_writes_the_file(file, tmp_path):
    lock = tmp_path.resolve() / ".claude.json.lock"
    lock.mkdir()

    def written():
        file.write_text(json.dumps({"projects": {"/b": {}}}))
        lock.rmdir()

    threading.Timer(0.2, written).start()
    trusted.trust(tmp_path / "copy")
    assert set(json.loads(file.read_text())["projects"]) == {"/b", str(tmp_path / "copy")}


def test_a_lock_that_was_left_behind_is_taken_over_and_a_held_one_is_not(
    file, tmp_path, monkeypatch
):
    lock = tmp_path.resolve() / ".claude.json.lock"
    lock.mkdir()
    os.utime(lock, (0, 0))
    trusted.trust(tmp_path / "copy")
    assert not lock.exists()
    lock.mkdir()
    monkeypatch.setattr(trusted, "WAIT_SECONDS", 0.1)
    with pytest.raises(Refused, match="in use"):
        trusted.trust(tmp_path / "other")
    assert lock.exists()


@pytest.mark.parametrize("text", ["{", "[]", '{"projects": []}'])
def test_a_file_that_cannot_be_read_is_left_as_it_is(file, tmp_path, text):
    file.write_text(text)
    with pytest.raises(Refused, match="cannot be read"):
        trusted.trust(tmp_path / "copy")
    assert file.read_text() == text


def test_nothing_is_made_where_claude_was_never_set_up(file, tmp_path):
    file.unlink()
    trusted.trust(tmp_path / "copy")
    assert not list(tmp_path.iterdir())
