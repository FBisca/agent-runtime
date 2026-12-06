Contract: <ROOT>/run/contract.md

# Answer to T1 (task t1)

What happened: the worker asked which flag to use
The Lead's instruction: continue
The Lead's answer: use the second flag
Copy the Lead's ruling into your report's `notes`.

Findings still open:
- R1: src/a/one.py:12 `while True:` - the retry loop never ends (rule: A failure surfaces as an error a caller can act on.)
- R2: src/a/two.py:3 `cache = {}` - the cache is never cleared

This is the same attempt, not a new one: keep using task_id `t1` in your report.
Original task: <ROOT>/run/t1/task.md. Same checkout and branch: <ROOT>/work on feat/demo-t1. Work only here; start from: src/a/: 2 files in <ROOT>/work/src/a, write <ROOT>/work/docs/note.md (edit any other file the change needs, even one another ticket lists in its paths: keep that change, the driver tells the Lead).
Checkout contents: 2 files in <ROOT>/work
Scope contents: src/a/: 2 files in <ROOT>/work/src/a
Commit and push to the same branch. Run before you hand in: the repository's full CI gate.
Run the checks above, then run only the test files you wrote or changed; leave every other test to CI. Run each command in the foreground under a timeout of a few times its usual run time; kill a check that hangs and report it `failed` with a reason. Read its failures from that run's output or log, and re-run only the tests that failed.
