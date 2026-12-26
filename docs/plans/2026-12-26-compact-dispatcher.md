# Short actions and failures in Dispatcher

The operator chose the cursor preview (B) and errors from A in prototype/investigate-menu
at c74e8fca. Keep the existing d for drain: ? opens details, Ctrl+E even while searching.

Scenarios at Screen.press and Screen.frame, using in-process stand-ins:

- Start and review in Dispatcher / Agent menus / Choose any open issue: opening the menu lists
  agents together. Moving highlights the provider and one-run scope before Enter, including
  recipients, evidence, possible edits, decisions and paused issues. Keep that visible while
  scrolling; if the screen cannot show it, refuse a direct approval. Same on repeat and popup.
- Operator override: a held agent names its limit in ordinary language and offers review of
  just this run. A changed row cannot inherit Enter. Synthetic checks still need review.
- TUI actions: a confirmed Container refusal shows what failed and how to recover, not a
  nested CLI diagnostic. Other long failures get a short summary, never guessed launch state.
  Full details are available on demand, without triggering a command or stealing search input.

No change to the CLI, admission, quota policy, handoff, write scope or recovery.
