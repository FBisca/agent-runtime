# Retire completed workers before ending a lead turn

Cause: receiving and acknowledging a complete report removes its assignment from `unfinished`, but leaves its reusable worker terminal active. The lead can therefore end with no outstanding work and many idle processes.

Modify **Stop guard**, **Lead reminder context**, and **Backgrounded wait exemption** at the existing runtime rhythm predicate and hook entry seams. No auto-kill on report or acknowledgement: the lead must review the result and may resume the worker for follow-up before stopping it.

- WHEN a lead has active workers whose current assignment is complete, THEN the Stop guard names them and directs the lead to `stop` each worker or `resume` it for follow-up; completed reports still awaiting delivery retain the existing `receive_events` instruction first.
- WHEN a live watcher or parked background wait exists, THEN it does not exempt completed workers from cleanup; the existing bounded Stop budget and fail-open behavior remain unchanged.
- WHEN the lead resumes a completed worker, THEN its old complete assignment is not counted; after the worker is stopped it no longer requires cleanup. Other teams and inactive workers are excluded.
- WHEN a prompt or compact/clear reminder runs after delivery, THEN it names the same completed workers instead of implying that zero unfinished assignments means no live workers.

Verification: extend the existing pure rhythm tests and existing hook boundary fixtures; reproduce report/delivery/acknowledgement with the real store, then check all three harness dialects, reuse and stop. Run the full suite, spec coverage, Ruff and type checks before opening the PR.
