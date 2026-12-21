Contract: $contract

# $ticket: $delivers

Report with task_id `$task_id`: the driver refuses a report whose task_id is not this one.

Plan: $plan ($plan_note).
Checkout: $checkout on branch feat/$worker (new, from $base). Work only here.
Checkout contents: $checkout_contents
Scope contents: $scope_contents
Start from these paths (edit any other file the change needs, even one another ticket lists in its paths: keep that change, the driver tells the Lead): $owns.
$rulebook
Shared databases are read-only; schema changes go through migrations in your own branch.

Scenarios, verbatim. Work red-first: capture a named assertion failure for each scenario before the fix. Prefer extending an existing test; one test can cover several scenarios when its assertions and failing output prove each. Keep the evidence for each in `covers` and `red`. A scenario that already holds at the base cannot fail before your change: for it, the red is the failing output of its test under a temporary mutation of the code (revert the mutation after), copied under the scenario and labelled `mutation red`.
$tdd

$scenarios

Before you hand in, run: $checks.
$check_instructions
$full_suite
Then open a draft pull request against $pr_base.
