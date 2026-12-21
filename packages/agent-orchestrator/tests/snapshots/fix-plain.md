Contract: <ROOT>/run/contract.md

# Fix round 1 for T1 (task t1r1): ci findings

Original task: <ROOT>/run/t1/task.md. Use task_id `t1r1` in your report.
Same checkout and branch: <ROOT>/work on feat/demo-t1. Work only here; start from: src/a/: 2 files in <ROOT>/work/src/a, write <ROOT>/work/docs/note.md (edit any other file the change needs, even one another ticket lists in its paths: keep that change, the driver tells the Lead).
Checkout contents: 2 files in <ROOT>/work
Scope contents: src/a/: 2 files in <ROOT>/work/src/a
Findings, verbatim, also in <ROOT>/run/t1r1/findings.json. Fix only these:

- ci lint: E501 line too long (exit 1 of `ruff check`; full log /logs/ci.log)

These are CI failures; each finding names the failed job, the run id and the last lines of its failed step. Decide what each one is. A real failure: reproduce it locally, fix it, and re-run the tests. A flaky check or a CI machine problem (it passes locally, or its log shows no failing test or check step): re-run the failed jobs with `gh run rerun <run id> --failed`, wait for the run to finish, and when it is green hand in COMPLETE with a `notes` line naming the flaky check. When it still fails and you cannot make it pass, hand in BLOCKED with a blocker that starts `environment:` and says what differs.
For each finding you fix, keep the failing test output from before the fix. Extend or share a test when it demonstrates each failure. Then search the code for the same pattern: the other places are fixed or listed in the report's `notes`. Fix each finding you agree with. A finding you disagree with: leave the code and say why in your report's `notes`; the re-review judges it.
Commit and push to the same branch; open no new pull request. Run before you hand in: the repository's full CI gate.
Run the checks above, then run only the test files you wrote or changed; leave every other test to CI. Run each command in the foreground under a timeout of a few times its usual run time; kill a check that hangs and report it `failed` with a reason. Read its failures from that run's output or log, and re-run only the tests that failed.
