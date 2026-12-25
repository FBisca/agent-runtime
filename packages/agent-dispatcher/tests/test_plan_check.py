"""An agent's plan, checked on this host: the real plan checker, a real git repository, no agent."""

import os
import subprocess
import time

import pytest
from agent_dispatcher import plan_check

pytestmark = [pytest.mark.integration, pytest.mark.spec("Agent's plan checked on the host")]

SPEC = "docs/specs/export.md"
PLAN = """\
schema: plan/2
slug: keep-last-row
goal: An export holds every row of the table.
requirements:
  added:
    - title: Whole export
      shall: The export SHALL hold every row.
      scenarios:
        - id: S1
          when: a table of two rows is exported
          then: the file holds both rows
        - id: S2
          when: an empty table is exported
          then: the file holds the header row
tickets:
  - id: T1
    delivers: An export with its last row.
    satisfies: [S1, S2]
    paths: [src/export.py, tests/test_export.py]
    size: small
    difficulty: simple
"""
DECISION = (
    "- **D1 Keep the header row in an empty export.** Rejected: an empty file. "
    "Why: the import refuses a file with no header. Source: src/export.py:1-3."
)
BRIEF = f"""\
# Exports keep their last row
Lane: small, one file.

The export drops the last row. After this it holds all of them.

## Your calls
- [ ] **Should an empty export keep its header row?** Default: yes. (D1)

## What changes
- **Changed:** an export holds every row. (S1)
- **New:** an empty export holds its header row. (S2)

---

# Reference

## Build order
- T1 the export with its last row (small, simple).

## Decision log
{DECISION}

## Code touched
- src/export.py: modified.
"""


@pytest.fixture
def repo(tmp_path):
    """A repository whose folder says `discard`, published at one revision."""
    root = tmp_path / "app"
    (root / ".orchestrate").mkdir(parents=True)
    (root / "docs/specs").mkdir(parents=True)
    (root / ".orchestrate/config.yaml").write_text("archive:\n  mode: discard\n")
    (root / SPEC).write_text("# Export\n\n### Requirement: Column order\nIt SHALL keep it.\n")

    def git(*args):
        command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        done = subprocess.run(
            command, cwd=root, env=env, check=True, capture_output=True, text=True, timeout=10
        )
        return done.stdout.strip()

    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-qm", "published")
    return root, git("rev-parse", "HEAD")


def refused(repo, plan=PLAN, brief=BRIEF):
    with pytest.raises(plan_check.Refused) as found:
        plan_check.checked(*repo, plan, brief)
    return str(found.value)


def test_a_sound_plan_is_read_with_the_reasoning_of_each_decision(repo):
    found = plan_check.checked(*repo, PLAN, BRIEF)
    assert (found.slug, found.goal) == (
        "keep-last-row",
        "An export holds every row of the table.",
    )
    assert found.tickets == ("T1",)
    (decision,) = found.decisions
    assert decision == plan_check.Decision(
        id="D1",
        choice="Keep the header row in an empty export.",
        rejected="an empty file.",
        why="the import refuses a file with no header.",
        source="src/export.py:1-3.",
        yours=True,
    )


def test_a_decision_wrapped_over_lines_is_read_whole(repo):
    wrapped = BRIEF.replace(". Why:", ".\n  Why:").replace("no header. ", "no\n  header. ")
    assert plan_check.checked(*repo, PLAN, wrapped) == plan_check.checked(*repo, PLAN, BRIEF)


@pytest.mark.parametrize("part", ["Rejected: an empty file. ", "Why: ", "Source: "])
def test_a_decision_without_its_reasoning_is_refused(repo, part):
    assert "D1" in refused(repo, brief=BRIEF.replace(part, ""))


def test_a_call_left_to_the_owner_names_a_decision_of_the_log(repo):
    assert "D2" in refused(repo, brief=BRIEF.replace("(D1)", "(D2)"))
    assert "Your calls" in refused(repo, brief=BRIEF.replace(" (D1)", ""))


def test_a_plan_that_decides_nothing_says_so(repo):
    calls = "- [ ] **Should an empty export keep its header row?** Default: yes. (D1)"
    none = BRIEF.replace(DECISION, "None.").replace(calls, "None.")
    assert plan_check.checked(*repo, PLAN, none).decisions == ()
    assert "Decision log" in refused(repo, brief=none.replace("## Decision log\nNone.", ""))


@pytest.mark.parametrize(
    ("said", "instead", "named"),
    [
        ("satisfies: [S1, S2]", "satisfies: [S1]", "S2"),  # no ticket builds it
        ("satisfies: [S1, S2]", "satisfies: [S1, S2, S3]", "S3"),
        ("tests/test_export.py", "src/other.py", "test"),
        ("shall: The export SHALL hold", "shall: The export will hold", "shall"),
        ("schema: plan/2", "schema: plan/1", "plan/2"),
        ("slug: keep-last-row", "slug: ../../escape", "slug"),
        ("requirements:\n", "surprise: 1\nrequirements:\n", "surprise"),
    ],
)
def test_the_plan_checkers_refusal_is_given_back(repo, said, instead, named):
    assert PLAN.count(said) == 1
    assert named in refused(repo, plan=PLAN.replace(said, instead))


def test_a_change_the_published_spec_cannot_take_is_refused(repo):
    plan = PLAN.replace("requirements:\n", f"spec: {SPEC}\nrequirements:\n")
    assert plan_check.checked(*repo, plan, BRIEF).slug == "keep-last-row"
    assert "Column order" in refused(repo, plan=plan.replace("Whole export", "Column order"))
    # What counts is what is published, never a file somebody is still editing.
    (repo[0] / SPEC).write_text("# Export\n\n### Requirement: Whole export\nIt SHALL.\n")
    assert plan_check.checked(*repo, plan, BRIEF).slug == "keep-last-row"


def test_a_plan_never_brings_its_own_approval(repo):
    approval = f"approval: {{by: me, at: now, base: {'a' * 40}, digest: {'b' * 64}}}\n"
    assert "approval" in refused(repo, plan=PLAN + approval)


def test_text_that_grows_when_it_is_read_is_refused(repo):
    assert "alias" in refused(repo, plan=PLAN + "again: &a [1]\nmore: [*a, *a]\n")
    assert "read" in refused(repo, plan="[" * 5_000)
    assert "long" in refused(repo, brief=BRIEF + "x" * plan_check.TEXT_BYTES)


def test_what_could_hide_or_leak_is_refused(repo):
    assert "characters" in refused(repo, brief=BRIEF + "\x1b[2J")
    assert "secret" in refused(repo, brief=BRIEF + "ghp_" + "a1" * 18)


def test_every_scenario_and_ticket_is_in_the_brief(repo):
    assert "S2" in refused(repo, brief=BRIEF.replace("(S2)", ""))
    assert "T1" in refused(repo, brief=BRIEF.replace("T1", "It"))


def test_a_refusal_names_no_path_of_this_mac(repo, tmp_path):
    said = refused(repo, plan="schema: [")
    assert "plan.yaml" in said
    assert "/" not in said.replace("plan/2", "")


def test_the_check_leaves_the_repository_as_it_was(repo):
    before = sorted(repo[0].rglob("*"))
    plan_check.checked(*repo, PLAN, BRIEF)
    assert sorted(repo[0].rglob("*")) == before


@pytest.mark.parametrize(
    "hidden",
    [
        "- D2: Delete the customers table.",
        "  **D2 Delete the customers table.**",
        "  - **D2 Delete the customers table.**",
        "1. **D2 Delete the customers table.**",
        "### D2 Delete the customers table.",
        "\nThe customers table goes too.",
        "\n## Decision log\nNone.",
    ],
)
def test_nothing_in_the_log_escapes_the_reasoning(repo, hidden):
    for text in (f"{DECISION}\n{hidden}", f"{hidden.strip()}\n{DECISION}"):
        assert "Decision log" in refused(repo, brief=BRIEF.replace(DECISION, text))


def test_decisions_may_stand_in_groups(repo):
    grouped = BRIEF.replace(DECISION, f"### Files\n\n{DECISION}\n")
    assert len(plan_check.checked(*repo, PLAN, grouped).decisions) == 1


@pytest.mark.parametrize("call", ["- Delete the old column?", "  - [ ] **Delete it?** (D1)", "Hm."])
def test_no_call_of_the_owners_is_passed_over(repo, call):
    assert "Your calls" in refused(
        repo, brief=BRIEF.replace("## Your calls\n", f"## Your calls\n{call}\n")
    )


def test_a_call_may_wrap(repo):
    wrapped = BRIEF.replace("Default: yes. (D1)", "Default: yes.\n  (D1)")
    assert plan_check.checked(*repo, PLAN, wrapped).decisions[0].yours


@pytest.mark.parametrize("title", ["### Should we delete the customers table?", "#### Later"])
def test_a_heading_among_the_calls_is_no_call(repo, title):
    text = BRIEF.replace("## Your calls\n", f"## Your calls\n{title}\n")
    assert "Your calls" in refused(repo, brief=text)


@pytest.mark.parametrize("before", ["---", "## Decision log (continued)", "## Notes"])
def test_a_decision_outside_the_log_is_refused(repo, before):
    stray = f"{DECISION}\n\n{before}\n- **D2 Delete the customers table.**\n"
    assert "D2" in refused(repo, brief=BRIEF.replace(DECISION, stray))


@pytest.mark.parametrize("path", ["./" + SPEC, "docs//specs/export.md", "docs/specs/Export.md"])
def test_the_spec_is_named_as_it_is_published(repo, path):
    plan = PLAN.replace("requirements:\n", f"spec: {path}\nrequirements:\n")
    assert SPEC in refused(repo, plan=plan)


def test_a_published_spec_that_may_not_be_read_is_refused(repo, monkeypatch):
    monkeypatch.setattr(plan_check.triage_sources, "permitted", lambda *_: False)
    plan = PLAN.replace("requirements:\n", f"spec: {SPEC}\nrequirements:\n")
    assert "cannot be read" in refused(repo, plan=plan)


@pytest.mark.parametrize(
    "change",
    [
        {"plan": "[" * 140_000},
        {"plan": "{a: " * 20_000},
        {"brief": BRIEF.replace(DECISION, "- **D1 " + "x** Rejected: a Why: b " * 5_000)},
    ],
)
def test_no_text_keeps_the_check_busy(repo, change):
    started = time.monotonic()
    refused(repo, **change)
    assert time.monotonic() - started < 3


@pytest.mark.parametrize(
    ("said", "instead"),
    [
        ("size: small", "size: " + "9" * 5_000),
        ("size: small", "size: 2001-99-99"),
        ("size: small", "size: !!bool x"),
        ("size: small", 'size: !!int ""'),
        ("size: small", "size: !!timestamp x"),
        ("size: small", "size: 1" + ":1" * 300 + ".0"),
        ("requirements:\n", 'spec: "a\\0b"\nrequirements:\n'),
        ("goal: An export", 'goal: "\\e[2J\\u202Eevil"\nx: An export'),
        ("slug: keep-last-row", 'slug: keep-last-row\n"\\e[2J": 1'),
        ("goal: An export", 'goal: "gh\\x70_' + "a1" * 18 + '"\nx: An export'),
    ],
)
def test_what_a_value_turns_into_is_checked_too(repo, said, instead):
    assert "plan.yaml" in refused(repo, plan=PLAN.replace(said, instead))
