Contract: $contract

# Fix round $attempt for $unit (task $task_id): $source findings

Original task: $task_md. Use task_id `$task_id` in your report.
Same checkout and branch: $checkout on $branch. Work only here; start from: $scope (edit any other file the change needs, even one another ticket lists in its paths: keep that change, the driver tells the Lead).
Checkout contents: $checkout_contents
Scope contents: $scope_contents
Findings, verbatim, also in $findings_path. Fix only these:

$items

$ci_instructions
$lead_answer
For each finding you fix, keep the failing test output from before the fix. Extend or share a test when it demonstrates each failure. Then search the code for the same pattern: the other places are fixed or listed in the report's `notes`. Fix each finding you agree with. A finding you disagree with: leave the code and say why in your report's `notes`; the re-review judges it.
Commit and push to the same branch; open no new pull request. Run before you hand in: $checks.
$check_instructions
