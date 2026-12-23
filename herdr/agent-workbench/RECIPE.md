# Agent workbench mod

One Herdr pane: home (Needs me and the plans) and an opened plan (its live workers, pull requests to merge and
tickets). Requirements: `docs/specs/agent-workbench.md`.

## Where things live

| File | Holds | Runs under `node --test` |
|---|---|---|
| `model.js` | pure: reads an answer or its failure, what each screen says, the panel button's commands | yes |
| `data.js` | the fetch: one in flight, stale guard, flush, watch loop (`exec` is handed in) | yes, with a fake `exec` |
| `ui.js`, `views/` | draw what the model hands them, coloured from `theme()` | no: they import Herdr |
| `main.js` | the `View`: follows the shown space, timers, the watcher | no |
| `test/` | `*.test.js`, each test named with its scenario's S-ID, and `fixtures.js` (answers as the CLI prints them) | yes |

## Changing it

1. Write the test first in `test/` and see it fail.
2. Keep logic in `model.js` or `data.js`; a view only maps a model value to elements.
3. `uv run pytest tests/test_workbench_mod.py` runs the node tests from pytest.
4. `herdr-app check herdr/agent-workbench` loads the mod and renders it once. It does not lay out async states,
   so say what you saw with `herdr-app shot`, not that it passed.

## Rules

- The mod renders the orchestrator's order, states and nulls. It decides only how an answer, or the lack of one, reads.
- Commands are a fixed argv with no shell: `agent-orchestrator workbench plans|plan --json`, in the shown space's
  folder. The mod writes no file.
- Herdr commands are `agent.focus` (Open) and the panel button's `layout.select`, `layout.show` and `layout.hide`.
- `open_url` takes only a URL `prLink` accepts, checked again where it is called.
- A worker joins a terminal by exact address. A remote space joins none.
- An unknown value reads as unknown, and a failure shows where it belongs (project or plan) with its way out.
- Refresh: the state directory watcher marks the view dirty (flushed every `FLUSH_MS`), and a `FALLBACK_MS` timer
  fetches regardless. `render` already follows Herdr's live state.

## The tab bar button

Herdr's tabs mod draws Files and Changes only, so the workbench layout puts this mod beside it with props
`{ toggle: true }`: that instance draws the Workbench button (`views/toggle.js`, logic in `panelToggle` and
`panelsWith`) and fetches nothing.

## Try it

The mod is `place: "none"`: it appears only where a layout or `herdr-app do tab.new --mod agent-workbench` puts it.
