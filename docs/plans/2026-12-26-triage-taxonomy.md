# Triage taxonomy

One manually started investigation on a workspace whose published company/issues.md opts in.

- Interactive triage result (triage_propose, retain/reopen, read proposal): require a native
  type and Effort for opted-in issues only. Reject incompatible labels. Existing proposals
  and other projects retain their contract.
- Issue update after triage (in-memory GitHub and gh command boundary): correct a classification
  without changing unrelated metadata. Check the reviewed issue and fields before writing,
  refuse stale/paused targets and verify each edit. A partial write is not success.
- Answer to a held decision (overview, TUI keys): publish a question and recommendation with
  the assessment and a pause. Keep Answer and continue available without inviting a repeat
  application. No automatic decision, unpause, approval, launch or schedule.
- Verify prompt quality separately in operator-started trials. No live fixtures in tests.
