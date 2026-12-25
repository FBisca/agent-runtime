"""Each prompt says whether real agents were judged on it, and only its very text counts as judged."""

import hashlib

import pytest
from agent_dispatcher import planning, prompts
from test_build_screen import build
from test_build_screen import shows as shows_builds
from test_plan_screen import plan, shows
from test_team_screen import opened
from test_tui import world  # noqa: F401

pytestmark = [pytest.mark.spec("Prompts marked until they are validated")]
TEXT = "# Decide\n\nFor {who}.\n"
OPEN = "<!-- unvalidated: no live run was evaluated -->\n"


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(prompts, "_folder", lambda: tmp_path)
    return tmp_path


def judged(text):
    return f"<!-- validated 2026-12-30 {prompts.digest(text)}: 5 live plans -->\n"


def test_every_prompt_of_this_package_carries_a_mark():
    names = [each.name for each in prompts._folder().iterdir() if each.name.endswith(".md")]
    assert names
    for name in names:
        assert prompts.MARK.match(prompts._folder().joinpath(name).read_text()), name


def test_an_agent_gets_the_prompt_without_its_mark(folder):
    (folder / "plan-lead.md").write_text(OPEN + TEXT)
    assert prompts.text("plan-lead.md", {"who": "Ana"}) == "# Decide\n\nFor Ana.\n"
    assert planning._prompt("plan-lead.md", {"who": "Ana"}) == "# Decide\n\nFor Ana.\n"


@pytest.mark.parametrize(
    ("said", "open_"),
    [
        (OPEN + TEXT, True),
        (TEXT, True),
        (judged(TEXT) + TEXT, False),
        (judged(TEXT) + TEXT + "One more rule.\n", True),
    ],
    ids=["marked", "without a mark", "validated", "changed since"],
)
def test_only_the_text_that_was_judged_is_validated(folder, said, open_):
    (folder / "plan-lead.md").write_text(said)
    (folder / "build-lead.md").write_text(judged(TEXT) + TEXT)
    assert prompts.unvalidated("planning") is open_
    assert prompts.unvalidated("building") is False


def test_the_digest_is_of_the_text_alone():
    assert prompts.digest(TEXT) == hashlib.sha256(TEXT.encode()).hexdigest()[:12]


@pytest.mark.parametrize(("open_", "count"), [(True, 1), (False, 0)])
def test_a_plan_and_a_build_say_so(world, open_, count):  # noqa: F811
    said = "not validated on live runs yet"
    screen = shows(world, plan("ready", unvalidated=open_))
    assert opened(world, screen, "acme/app").count(said) == count
    screen = shows_builds(world, builds=[build("ready", unvalidated=open_)])
    assert opened(world, screen, "acme/app").count(said) == count
