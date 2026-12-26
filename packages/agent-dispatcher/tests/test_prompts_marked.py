"""Each prompt says whether real agents were judged on it, and only its very text counts as judged."""

import hashlib
import json
from types import SimpleNamespace

import pytest
from agent_dispatcher import building, planning, prompts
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
        assert name.startswith(tuple(prompts.OF.values())), f"{name} belongs to no step"


def test_an_agent_gets_the_prompt_without_its_mark(folder):
    (folder / "plan-lead.md").write_text(OPEN + TEXT)
    assert prompts.text("plan-lead.md", {"who": "Ana"}) == "# Decide\n\nFor Ana.\n"
    assert planning._prompt("plan-lead.md", {"who": "Ana"}) == "# Decide\n\nFor Ana.\n"


def test_only_the_first_line_is_a_mark(folder):
    (folder / "plan-lead.md").write_text(TEXT + OPEN)
    assert prompts.text("plan-lead.md", {}) == TEXT + OPEN
    assert prompts.unvalidated("planning")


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


@pytest.mark.parametrize(
    ("planned", "now", "said"),
    [(False, False, False), (True, False, True), (False, True, True)],
    ids=["all validated", "the plan was not", "the build is not"],
)
def test_a_build_keeps_what_it_and_its_plan_began_with(tmp_path, monkeypatch, planned, now, said):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(planning, "may_start", lambda *_step: None)
    monkeypatch.setattr(planning, "opened", lambda run: run)
    monkeypatch.setattr(prompts, "unvalidated", lambda _step: now)
    plan = planning.Run("planning-0123456789ab", "acme/app", 7, "Last row", "pi", "ready")
    plan.unvalidated = planned
    plan.save()
    for name in ("plan.yaml", "brief.md", "issue.json", "checkout"):
        (plan.folder / name).write_text("")
    run = building.start(plan.id)
    monkeypatch.setattr(prompts, "unvalidated", lambda _step: False)  # judged while it ran
    assert [row["unvalidated"] for row in planning.listed("planning")] == [planned]
    assert [row["unvalidated"] for row in planning.listed("building")] == [said]
    run.base = "main"
    monkeypatch.setattr(building, "_ledger", lambda _desk: {})
    monkeypatch.setattr(building, "_states", lambda _desk, _ledger: {})
    desk = SimpleNamespace(model=SimpleNamespace(tickets=()))
    body = building._body(run, desk)  # ty: ignore[invalid-argument-type]
    assert (prompts.SAID in body) is said


@pytest.mark.parametrize(
    ("before", "now", "said"),
    [(False, False, False), (True, False, True), (False, True, True)],
    ids=["all validated", "kept", "added"],
)
def test_a_build_that_goes_on_keeps_or_gains_the_mark(tmp_path, monkeypatch, before, now, said):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(planning, "may_start", lambda *_step: None)
    monkeypatch.setattr(planning, "opened", lambda run: run)
    monkeypatch.setattr(prompts, "unvalidated", lambda _step: now)
    run = building.Build("building-0123456789ab", "acme/app", 7, "Last row", "pi", "failed")
    run.unvalidated = before
    run.save()
    building.again(run.id)
    assert planning.load(run.id).unvalidated is said


@pytest.mark.parametrize("kind", ["planning", "building"])
def test_a_run_kept_before_there_were_marks_is_unvalidated(tmp_path, monkeypatch, kind):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    run = planning._class(kind)(f"{kind}-0123456789ab", "acme/app", 7, "Last row", "pi", "ready")
    run.save()
    kept = run.folder / "run.json"
    old = json.loads(kept.read_bytes())
    del old["unvalidated"]
    kept.write_text(json.dumps(old))
    assert [row["unvalidated"] for row in planning.listed(kind)] == [True]


def test_a_plan_keeps_what_it_began_with(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(planning, "may_start", lambda *_step: None)
    monkeypatch.setattr(planning, "opened", lambda run: run)
    monkeypatch.setattr(planning, "_gh", lambda *_args: {"title": "Last row"})
    for open_ in (True, False):
        monkeypatch.setattr(prompts, "unvalidated", lambda _step, now=open_: now)
        monkeypatch.setattr(planning, "_settled", lambda _kind: None)
        assert planning.start(tmp_path, "acme/app", 7, "pi").unvalidated is open_
    assert {row["unvalidated"] for row in planning.listed("planning")} == {True, False}


@pytest.mark.parametrize(("open_", "count"), [(True, 1), (False, 0)])
def test_a_plan_and_a_build_say_so(world, open_, count):  # noqa: F811
    said = "not validated on live runs yet"
    screen = shows(world, plan("ready", unvalidated=open_))
    assert opened(world, screen, "acme/app").count(said) == count
    screen = shows_builds(world, builds=[build("ready", unvalidated=open_)])
    assert opened(world, screen, "acme/app").count(said) == count
