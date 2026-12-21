Contract: <ROOT>/run/contract.md

# T1: a retry loop that ends

Report with task_id `t1`: the driver refuses a report whose task_id is not this one.

Plan: <ROOT>/plan-folder/plan.yaml (plan.yaml is the contract; read <ROOT>/plan-folder/brief.md for the decision log, interfaces and code touched).
Checkout: <ROOT>/work on branch feat/demo-t1 (new, from origin/main). Work only here.
Checkout contents: 2 files in <ROOT>/work
Scope contents: src/a/: 2 files in <ROOT>/work/src/a
Start from these paths (edit any other file the change needs, even one another ticket lists in its paths: keep that change, the driver tells the Lead): src/a/: 2 files in <ROOT>/work/src/a, write <ROOT>/work/docs/note.md.
Shared databases are read-only; schema changes go through migrations in your own branch.

Scenarios, verbatim. Work red-first: capture a named assertion failure for each scenario before the fix. Prefer extending an existing test; one test can cover several scenarios when its assertions and failing output prove each. Keep the evidence for each in `covers` and `red`. A scenario that already holds at the base cannot fail before your change: for it, the red is the failing output of its test under a temporary mutation of the code (revert the mutation after), copied under the scenario and labelled `mutation red`.
Read the `tdd` skill first: <ROOT>/skill/SKILL.md; read its rules at <ROOT>/skill/rules.md.

- **S1** WHEN x THEN y

Before you hand in, run: uv run ruff check.
Run the checks above, then run only the test files you wrote or changed; leave every other test to CI. Run each command in the foreground under a timeout of a few times its usual run time; kill a check that hangs and report it `failed` with a reason. Read its failures from that run's output or log, and re-run only the tests that failed.
Then open a draft pull request against main.
