# A two-session test budget for Pi's readiness check

Cause: the dated exception of #619 was claimed with the launch, so a guest refused before anything was sent spent it, and nothing but a code change allows another check. The refusal also did not say whether the account, the plan or the expiry was wrong.

Replace **Attended missing-baseline exception** with **Synthetic test budget** (dispatcher) at the check's route choice, its dialog, the hand-over to the guest and the running supervision. Modify **Interactive assignment eligibility** to name the budget and **Separate interactive verification** for the sign-in a check accepts. The row the dated exception left in the pool stays as it is, and neither counts nor blocks. The quota decision, sampling, stored limits, operator intent, the private trial and the exception of 2026-12-23 do not change.

The codeowner approved bounded retries started by hand, and trusted approval without phrases. The cap of two sessions, never renewed, is the Lead's implementation choice under that approval, not a number the codeowner gave. A verified check of Pi closes the budget. A readiness check is approved, and verified, with one click.

## Synthetic test budget

- WHEN the check is asked for while a missing baseline is all that refuses Pi's quota, under a Europe/Madrid daily limit of at most 15 points and a reserve of at least 30 percent, with a successful reading of today at most 300 seconds old and none of today's naming an organization, THEN the dialog names the account, the sessions left, the unknown spend and the personal subscription to confirm, and one click on Approve starts the fixed synthetic check.
- WHEN the dialog is cancelled or left, or an agent asks, THEN nothing starts and no session is counted.
- WHEN anything but the missing baseline refuses, THEN nothing starts and no session is counted.
- WHEN the guest has shown the approved account and everything still holds at the hand-over, THEN the session is counted in the same step as that last look, before the guest is given a prompt or a connection, and stays counted however the check ends.
- WHEN anything refuses before that, THEN the guest is given nothing, no session is counted and the operator can run the check again.
- WHEN two sessions were counted or a check of Pi was verified, THEN no process, build, restart or later day starts another on the budget.
- WHEN a private assignment would use the budget, THEN it is refused as without it.
- WHEN the operator clicks Approve to attest that its follow-up was answered correctly, THEN it is readiness proof like any other, while the private trial still needs a proven daily allowance and its own approval.

## Separate interactive verification

- WHEN the guest of an approved Pi check reports the approved account in another letter case, or no plan, THEN the check goes on; another account, a plan that is not personal and an expiring sign-in are each refused by a reason of their own that repeats nothing of the sign-in. A private assignment still needs the exact account and a named personal plan.
