# Responsive Dispatcher

- Dispatcher TUI (keys, clock, frames with controlled background completions):
  when an action finishes, read runs and controls without discovering projects.
  A slow project read must neither delay nor undo it, including on first open. Follow active work within
  half a second on an idle machine, without overlapping polls or scanning idle
  projects more often. Preserve failure reporting and one start at a time.
- Choose any open issue (picker keys and frames): when reopening a list, show
  its last rows immediately while refreshing in the background. Never move a
  selection to another issue, enable a launch from stale data, or cross workspaces.
  The Herdr popup needs one issue snapshot and no project scan.
- Complete workspace snapshot (repository read boundary): when one repository
  is slow the others can start; combine in workspace order, all or nothing.
- Measure local action-to-frame time, project scan cost and read-only GitHub
  list time separately. No live launches or changes to approval and admission.
