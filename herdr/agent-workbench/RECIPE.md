# Agent workbench mod

The panel at the window's right edge: home (the Dispatcher section, Needs you, every project's active plans) and an
opened plan (its live workers, pull requests to merge and tickets). It shows this computer, whatever space is shown.
Requirements: `docs/specs/agent-workbench.md`.

## Where things live

| File | Holds | Runs under `node --test` |
|---|---|---|
| `model.js` | pure: reads an answer or its failure, what each screen says, the panel button's command | yes |
| `data.js` | the three reads: one of each in flight, stale guard, flush, watch loop (`exec` is handed in) | yes, with a fake `exec` |
| `main.js` | the `View`: timers, the watcher, the mounted Dispatcher section | yes, through `test/mount.js` |
| `views/dispatcher.js` | the Dispatcher section, a nested view: takes the overview's `dispatcher`, the queue and `run` | yes |
| `ui.js`, the other `views/` | draw what the model hands them, coloured from `theme()` | through `test/mount.js` |
| `test/` | `*.test.js`, `fixtures.js` (answers as the CLIs print them), `mount.js` (the mod on a stand-in Herdr) | yes |

## Changing it

1. Write the test first in `test/`, named for the behaviour, and see it fail. A test that proves a requirement has a
   pytest node in `tests/test_workbench_mod.py` (or `test_workbench_dispatcher.py`) naming it.
2. Keep logic in `model.js` or `data.js`; a view only maps a model value to elements.
3. `uv run pytest tests/test_workbench_mod.py tests/test_workbench_dispatcher.py` runs the node tests from pytest.
4. `herdr-app check herdr/agent-workbench` loads the mod and renders its loading state only. It does not show that a
   later screen draws: see it with `herdr-app shot`, or say it is unseen.

## Rules

- The mod renders the commands' order, states and nulls. It decides only how an answer, or the lack of one, reads.
- Commands are a fixed argv with no shell: `agent-dispatcher overview|queue --json`, `agent-orchestrator workbench plan
  <path> --json --repo <the project's repository>`, and the section's `agent-dispatcher` actions. Start triage
  (`agent-dispatcher tui`) and a run that is over (`agent-dispatcher triage-result <id> --read`) each open in a terminal
  of their own, made with `hc run --bg --json --no-notify`. No panel command supplies an answer. The mod writes no file.
- Actions are clicks only, never mod commands, so `herdr-app do` cannot press them.
- Herdr commands are `agent.focus` (Open) and the panel button's `layout.toggle`.
- `open_url` takes only a URL `prLink` accepts, checked again where it is called.
- A worker joins a terminal by exact address.
- A plan is identified by repository and path: a shared plans repository lists one file under several projects.
- An unknown value reads as unknown, and a failure shows where it belongs (dispatcher, queue, plan or checkout) with
  its way out.
- Refresh: the state directory watcher marks the panel dirty (flushed every `FLUSH_MS`), and a `FALLBACK_MS` timer reads
  regardless. The queue asks GitHub, so only the start and the refresh control read it.
- `init` starts nothing while `checking()`: `herdr-app check` runs it for real.
- `render` already follows Herdr's live terminals.

## The tab bar button

The workbench layout puts this mod at the end of the tab bar with props `{ toggle: true }`: that instance draws the
icon (`views/toggle.js`, `panel.svg`) that toggles the column `PANEL_COLUMN`, and reads nothing.

## Try it

The mod is `place: "none"`: it appears only where a layout or `herdr-app do tab.new --mod agent-workbench` puts it.
