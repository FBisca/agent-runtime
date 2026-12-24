# One attended Pi readiness check over a missing daily baseline

Cause: `pi-openai` has no opening reading for 2026-12-24, so its daily allowance is unknown until the next local midnight and the interactive readiness check cannot run. The codeowner approved one synthetic check, on that Madrid date only, accepting that its spend is unknown.

Add **Attended missing-baseline exception** (dispatcher) at the check's route choice, its approval dialog, the launch claim, the running supervision and the guest's sign-in proof. Modify **Interactive assignment eligibility** to name this one exception. The quota decision, sampling, stored limits, history, operator intent, the private trial and the exception of 2026-12-23 do not change.

## Attended missing-baseline exception

- WHEN the check is asked for while a missing baseline is all that refuses Pi's 15 point limit and 30 percent reserve, with a successful reading of today at most 300 seconds old and none of today's naming an organization, THEN the dialog warns that the spend is unknown and the exception is consumed even on failure, and only its own phrase starts the fixed synthetic check.
- WHEN the answer is anything else, or a flag, terminal text or an agent offers it, THEN nothing starts and the exception stays unused.
- WHEN another date, route, limit, reserve, reading, account, organization evidence, operator intent or capacity refuses, THEN nothing starts and the exception stays unused.
- WHEN a condition changes after the approval, THEN before the launch claim nothing starts and the exception stays unused, and after it the channel is cut, the guest is handed nothing more and the exception is consumed.
- WHEN the guest's sign-in is not the sampled account on a personal plan, THEN it is handed nothing and the exception is consumed.
- WHEN a private assignment would use the exception, THEN it is refused as without it.
- WHEN the check was claimed, however it ended, THEN no second one starts in any process, build or after a restart.
- WHEN the operator verifies its successful check, THEN it is readiness proof like any other, while the private trial still needs a proven daily allowance and its own approval.
