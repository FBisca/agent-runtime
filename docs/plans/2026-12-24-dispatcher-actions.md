# Separate Dispatcher actions from items

The codeowner chose the separate command list, with the bent arrow pointing
towards the verb. Apply it to the terminal, not the separate workbench mod.

- Dispatcher TUI: Next issue and counts are information. A separate Actions
  section marks each command with ↳ and keeps its target or shortcut on the
  right. Bracket control keys. Stop is red, review and reconciliation amber.
- Start and review in Dispatcher: when Pi's reading expires, show the reason
  once and offer Refresh quota instead of starting either assignment. When
  readings recover, never transfer that selection to a start. No automatic
  launch. One start already in progress ignores repeated Enter.
- TUI actions: approval, viewing, Stop, reading a proposal and reconciling a
  held slot keep their existing checks and targets. Show each reconciliation
  once; a running assignment never offers it. Keep pause available during a
  slow start. The CLI keeps its detailed diagnostics.
- Operator terminal approval: in a terminal left without CR/LF translation,
  scope lines still start at the left margin, and y followed by Return submits
  exactly once. Bare Return and cancellation refuse. Restore terminal settings.
