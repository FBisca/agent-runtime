# AGENTS.md

Instructions for agents working in this repo (Claude Code, Codex, Pi alike).

## The spec is the ledger

A spec in `docs/specs/` is the current state of one capability: `### Requirement: <Title>` blocks, each
one sentence with SHALL and its WHEN/THEN scenarios. A plan in `docs/plans/` names the requirements it
adds, modifies or removes, with the scenarios under each; its archive applies that change set to the spec.

- Every behaviour change starts as a scenario in a plan and is written red first.
- Every test that proves a requirement carries `@pytest.mark.spec("<Title>")` (Vitest:
  `describe("spec: <Title>")`; elsewhere a `// spec: <Title>` comment). `scripts/spec_coverage.py` holds
  every title to a tag and every tag to a title.
- Fix the class, not the instance: when you fix a defect, search every other place with the same
  pattern.

The code standard implementers follow and reviewers judge against is `docs/rulebook.md`.

## An invariant, not a point fix

A gate, a config or a test either states a rule that decides every case, or it enumerates today's
answers: a per-file allowance, a table of known offenders, a snapshot of this week's numbers. The
enumeration rots. Every file, rename and split edits it, it drifts from the tree, and reviewers end
up reading diffs of numbers instead of diffs of code.

Prefer the invariant: one sentence that decides the cases nobody has written yet. `git` holds the
past (a merge base) and the tree holds the present (a ceiling), so most rules need nothing stored at
all. "Does this still hold when the tree doubles?" is the test: a per-file row fails it, a count, a
ceiling and a comparison against the merge base pass it. Where the environment already knows a fact
(the history, the filesystem, a manifest), read it there instead of copying it here.

## Keep Dispatcher responsive

When changing a TUI action, show that it started on the next frame and refresh only the state it
can change. Keep project discovery and network reads off the input path. Reuse the last view while
refreshing, but verify the target and permissions against current state before acting. A late read
must not undo a newer result or move a keypress to another target.

Test with a slow read still pending. Measure time to visible feedback separately from time to
completion, with many checkouts. Check that the work per keypress stays independent of their count.

## Everything that asks for the operator has a level

Before you add or change a screen, alert, message or channel in Dispatcher, read
[Levels of attention](packages/agent-dispatcher/README.md#levels-of-attention). Take the level from
`packages/agent-dispatcher/src/agent_dispatcher/attention.py`, and add a new kind of event there.
Never decide a level in the channel itself.

A screen that needs the operator says by itself what is asked, why, and what each choice does. **Explain**
is there for the ones that fail at it, so never point to it in place of a clearer text. It must stand on
every new screen that needs the operator, and its prompt names what each of that screen's choices does.

## The orchestrator serves any repository

`packages/agent-orchestrator` drives workers in repositories of any language, runner and shell, so
its briefs, contract, gates and refusals state invariants: what a worker does and how its report is
judged, the same in every repository. Name a tool in its code or text only when the orchestrator
runs that tool itself (`git`, `gh`, `hc`, the agent CLIs). A repository's own tools (its package
manager, test runner, linter, shell wrapper) reach a worker through that repository's config and
instructions; this repo's are in `.orchestrate/config.yaml` and the sections below.

Name the file, not how to find it; refuse a pointer that resolves to nothing or several files.
`packages/agent-orchestrator/tests/test_driver_pointers.py` holds this rule.

## A prompt is unvalidated until live runs are evaluated

Mark every new or changed agent prompt as unvalidated, and call it that wherever its results are shown.
It becomes validated only when real agents ran it on real work and those results were evaluated; a
scripted model or a stand-in validates nothing. Dispatcher's prompts for planning and building carry
the mark in their first line (`packages/agent-dispatcher/src/agent_dispatcher/prompts.py`), and a
change to the text makes them unvalidated again.

## Testing

- **Unit:** In-process, isolated, deterministic; mock external dependencies.
- **Integration:** Tests real component boundaries (subprocesses, IPC, databases, network), even when
  dependencies are faked.
- Prefer unit tests for fast feedback; use integration tests to verify contracts.
- Classify tests by behaviour, not filename. Never weaken or reclassify tests just to improve speed.

[uv](https://docs.astral.sh/uv/) and pytest are the testing workflow. `uv sync --frozen --all-packages`
sets the environment up from a fresh checkout; `uv run pytest` is the canonical command.

| Command | What it runs |
|---|---|
| `uv run pytest` | the fast suite: the `unit` tests, in process (under 3 seconds) |
| `uv run pytest -m integration` | the `integration` tests: the real boundaries, fakes behind them |
| `uv run pytest -n auto` | the whole suite, one worker per core |
| `uv run pytest --durations=20` | the whole suite, with the slowest tests |

Run the fast suite while you work, and the whole suite before you report a change done. A drive worker
(its brief names its checks) runs targeted tests instead: the brief's checks and the test files it wrote
or changed; verify and CI run the whole suite. Name a file or a node id (`uv run pytest
tests/test_pi_worker.py`) to run every test in it, integration included. The tests are
`unittest.TestCase` classes, so `python3 -B -m unittest discover -s tests` still runs them, but uv and
pytest are how they are run. A live acceptance run needs a real terminal and is opt-in
(`AGENT_RUNTIME_LIVE=1`).

Run pytest in the foreground under a timeout. Every run writes its counts, failing node ids, tracebacks
and captured output to `.pytest/last.log`, and the next run replaces it: read a run's failures there,
then re-run only those with `--lf`. Never wait on a suite by grepping the process table for its own
command line: `pgrep -f "pytest -m integration"` matches the polling shell and hangs; bracket the
pattern (`[p]ytest`).

A test costs the programs it starts and the seconds it waits; the behaviour under test is almost free.
Write each one to start none and wait for nothing, then add back only what it proves:

- **Decide in process.** `ToolCase` (`tests/tools_harness.py`) runs the server's real loop, `hc` and `ps` without
  starting a program. Pass `process=True` when the test is about the server's life, its real ancestry or a
  program that must hang or be killed.
- **Vary what the code branches on.** Run a case for both clients, or on another platform, where the code under
  test differs for it; everywhere else one is the proof.
- **Build once, copy per test.** A repository or a home is made once per session or class (`built` in
  `test_planning.py`, `template_repo` in the orchestrator's `fixtures.py`).
- **Wait on what the code did,** and set a product's window or pause to the shortest that still shows the behaviour.

When a file feels slow, `uv run pytest <file> --durations=10` names the tests to look at.

Each test file carries `pytestmark = pytest.mark.unit` or `pytest.mark.integration`. Classify by what
the test does: a test that starts a process, opens a socket or writes to the filesystem is an
integration test, whatever it is called.

## The hooks and the CLI are the boundary

- The PreToolUse hooks are defence in depth; the CLI and the server are the authority. Never make the
  hook the only thing that refuses something. The one exception: a native in-process subagent cannot be
  told from its Lead outside the host hook, so the hook alone denies such a subagent a runtime tool
  call that names an assignment, and one whose input is not a JSON object. No other refusal is an
  exception.
- A refusal names the reason and the way out. "This is not allowed" is not a refusal.
- Never log a secret, a token or a full environment; the tests check for leaks.

## Style

- Python 3.11, standard library only in `server/` and `hooks/` (the plugin ships without dependencies).
- Keep the server's stdout to protocol JSON only; diagnostics go to stderr.
- Comments say why, not what.
