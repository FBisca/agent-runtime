"""Text as the reader shows it: a proposal as Markdown, whole words on every line, bat or less."""

import pytest
from agent_dispatcher import reading

pytestmark = pytest.mark.unit

KEPT = {
    "assignment": "a",
    "route": "pi-openai/model@high",
    "revisions": {"acme/app": "0123456789abcdef"},
    "terminal": "t9",
    "outcome": "proposal",
    "issue": {"repository": "acme/app", "number": 7},
    "labels": ["bug"],
    "next_step": "Audit the callers.",
    "evidence": [
        "thread",
        "issue:acme/app#8",
        "code:acme/app@0123456789abcdef:src/a.py:1-9",
        "code:acme/app@0123456789abcdef:src/a.py:20-30",
    ],
    "missing_checks": ["No test was run."],
    "gaps": [{"source": "code", "repository": "acme/web", "reason": "revision-unavailable"}],
    "complete": False,
    "open_questions": ["Who calls it?"],
    "handoff": "The API owners decide.",
}


@pytest.mark.spec("Text reader")
def test_a_proposal_starts_with_what_to_do_and_groups_its_code_by_file():
    lines = reading.proposal(KEPT).splitlines()

    assert lines[0] == "# acme/app #7"
    assert "> Proposal only. Nothing was published." in lines
    titles = [line for line in lines if line.startswith("## ")]
    assert titles == [
        "## Next step",
        "## Recommended handoff",
        "## Open questions",
        "## Not checked",
        "## Gaps",
        "## Evidence",
        "## Run",
    ]
    for line in (
        "**Labels** bug",
        "**Coverage** incomplete",
        "Audit the callers.",
        "The API owners decide.",
        "- Who calls it?",
        "- No test was run.",
        "- **acme/web** its latest version could not be read",
        "- the issue thread",
        "- issue acme/app#8",
        "- **acme/app** at `01234567`",
        "  - `src/a.py` 1-9, 20-30",
        "- terminal `t9`",
    ):
        assert line in [each.rstrip() for each in lines], line


@pytest.mark.spec("Text reader")
def test_a_proposal_leaves_out_what_it_does_not_have_and_draws_escapes_as_text():
    bare = {"handoff": None, "open_questions": [], "missing_checks": [], "gaps": [], "labels": []}
    said = reading.proposal({**KEPT, **bare, "next_step": "Do \x1b[2J it", "complete": True})

    assert "**Labels** none" in said and "**Coverage** complete" in said
    assert "\x1b" not in said and "\\u001b[2J" in said
    for title in ("Recommended handoff", "Open questions", "Not checked", "Gaps"):
        assert title not in said


@pytest.mark.spec("Text reader")
@pytest.mark.parametrize(
    ("line", "folded"),
    [
        ("- one two three four", ["- one two", "  three four"]),
        ("  - one two three", ["  - one two", "    three"]),
        ("1. one two three", ["1. one two", "   three"]),
        ("> one two three four", ["> one two", "> three four"]),
        ("  key: one two three", ["  key: one", "  two three"]),
        ("", [""]),
        ("a\x1b[31mb\tc", ["a[31mb c"]),
        ("abcdefghijklmnopq", ["abcdefghijkl", "mnopq"]),
    ],
)
def test_a_long_line_breaks_between_words_and_keeps_its_indent(line, folded):
    assert reading.folded(line, 12).splitlines() == folded


@pytest.mark.spec("Text reader")
def test_the_rest_of_a_long_yaml_value_stands_further_in_than_its_key():
    said = reading.folded("a:\n  - key: one two three", 14, "yaml")
    assert said.splitlines() == ["a:", "  - key: one", "      two", "      three"]


@pytest.mark.spec("Text reader")
def test_the_reader_is_bat_and_less_where_bat_is_not_installed(monkeypatch):
    monkeypatch.setattr(reading.shutil, "which", lambda name: "/bin/bat")
    argv = reading.viewer("yaml")
    assert argv[0] == "bat" and "--language=yaml" in argv

    monkeypatch.setattr(reading.shutil, "which", lambda name: None)
    assert reading.viewer("yaml")[0] == "less"


LONG = "Long " * 70 + "end."


@pytest.mark.parametrize(
    "step,lines,more",
    [
        ("Audit the callers.", ["Audit the callers."], False),
        ("Plan it. Ana checks v2.1 first. Done when 1 works.", 3, False),
        ("Ask Ana, e.g. by mail. She picks. Leo waits. Done when it works.", 4, False),
        (f"One. Two. Three. {LONG}", ["One.", "Two.", "Three."], True),
        (f"Short. {LONG}", ["Short."], True),
        (LONG, 1, True),
        ("", [], False),
    ],
    ids=["one", "three", "short-is-whole", "long-fourth", "long-second", "long-first", "none"],
)
def test_a_next_step_is_shown_as_three_short_sentences(step, lines, more):
    shown, cut = reading.brief(step)
    assert (shown if isinstance(lines, list) else len(shown)) == lines
    assert cut is more and sum(map(len, shown)) <= reading.STEP_CHARS
