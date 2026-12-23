# One attended readiness attempt over a daily discontinuity

Cause: a broken day history leaves the Claude daily allowance unknown until the next local midnight, so the synthetic readiness check cannot run. The codeowner approved one attempt, on the Madrid date 2026-12-23 only, accepting that its spend is unknown.

Add **Attended discontinuity exception** (dispatcher) at the readiness check and the runtime's contained-attempt claim and handoff. Modify **Scoped triage admission** and **Pilot subscription verification** so their daily-allowance scenarios name this one exception. The quota decision, stored limits, history, operator intent and general admission do not change.

## Attended discontinuity exception

- WHEN on that date the readings leave only `daily-discontinuity` refusing a configured 15 point Europe/Madrid daily limit and 30 percent reserve, with a reading at most 300 seconds old, THEN the readiness check warns that unknown spend can exceed the daily allowance and that the exception is consumed even on failure, and its own typed phrase sends the fixed example once.
- WHEN the answer is anything else, the normal approval phrase included, or there is no plain terminal, THEN nothing starts and the exception stays unused.
- WHEN another date, limit, reading age, read result, reserve, account, operator intent or capacity refuses, or the organization readings across the Madrid day conflict or identify the organization, THEN nothing is sent and the exception stays unused.
- WHEN any of those changes before the claim, THEN nothing launches and the exception stays unused; after the claim, the guest receives nothing and the exception is consumed.
- WHEN private bytes, another command or an uncontained worker would use it, THEN they are refused as without it.
- WHEN its attempt was claimed, however it ended, THEN no second one starts in any process, build or after a restart.
- WHEN the operator verifies its successful check, THEN it is readiness proof like any other, while the private pilot still needs a proven daily allowance and its own approval.
