# Review T1: read, judge, hand in one verdict

You are the reviewer: read the change, judge it, hand in a verdict. The repository stays as it is: your commands are git reads (`git diff`, `git show`, `git log`). CI runs the tests, the format and the lint while you read, and reports a failure itself.

Inputs, each read by you:
- The ticket's scenarios, verbatim in <ROOT>/run/t1/task.md
- The change: `git -C <ROOT>/work diff origin/main...def5678`
- The implementer's report, accepted by the driver:
```json
{
  "head": "def5678",
  "task_id": "t1",
  "status": "COMPLETE"
}
```
- Plan: <ROOT>/plan.md (its Decisions and Seams)
- Checkout contents: 5 files in <ROOT>/work
- Rulebook, the rules the implementer followed: <ROOT>/work/docs/rulebook.md (a finding that breaks one names it in `rule`)
- Repo rules: <ROOT>/work/AGENTS.md, <ROOT>/work/CLAUDE.md

## The pass
1. Read the whole diff first: every file, every test it adds or changes, the commit messages. Judge after the last file.
2. Name what a user or caller would hit: wrong behaviour, data loss, a lost wake, a plan or run that cannot finish or restart, a scenario the ticket satisfies that no test proves, a test that still passes with the change reverted. A test proves its scenario when it asserts the THEN on the real code path; the report's `red` holds each covering test's failing output from before the fix.
3. For added, changed or removed tests, check the worker's `notes` against the assertions. Compare related cases together with still-valid tests at the base, including other files and layers. What plausible defect would escape the rest but fail this case? Red alone shows sensitivity, not uniqueness. Protect distinct contracts, real boundaries, mandatory checks and past regressions.
4. Block lost required protection: name the guarantee and the defect that now escapes. Duplication or avoidable cost alone is `advisory`: cite the surviving test and assertion or a cheaper way to preserve the guarantee. Similar coverage or no obvious defect proves nothing. Distinguish observed failures and timings from inference. Report only actionable findings.
5. When a claim depends on how a library or tool behaves, read its documentation (the repository's docs, or context7) and say in the claim what it says.
6. Each finding is one specific, checkable claim about one line, quoted as the file shows it.
A behaviour the ticket and plan leave undecided is handed in as `report(kind=decision)` with the question, not as a finding; the Lead answers.
A scenario that already holds at the base has no failing test before the change: accept as its red the failing output of its test under a temporary mutation of the code, labelled `mutation red`.

## The verdict
Hand it in as the text of your agent-runtime `report` call, kind=complete, with the assignment id of this brief:
{"verdict": "pass" | "block", "findings": [{"file": "<path in the checkout>", "line": <int>, "quote": "<the line as written>", "claim": "<what breaks and for whom>", "rule": "<bold title of the rulebook rule it breaks>"}]}
The report text is the verdict JSON alone, from its `{` to its closing `}`. The worker protocol's compact block (files changed, checks, decisions, remaining work) is a worker's shape; a review has no use for it, and any text beside the JSON refuses the verdict.
`rule` is optional: leave it out for your own judgment. Classify each finding with `severity`:
- `merge-blocker` (default): merging now would break a supported path or lose required evidence for a new or existing guarantee. Name the path or scenario and what breaks or remains unproved.
- `rollout-blocker`: the defect must be fixed before enabling a feature but cannot be reached in the current shipped configuration. Include `tracking` (URL, `#number`, or issue key) and `unreachable` (the gate and why the affected path cannot bypass it). If current reachability is uncertain, use `merge-blocker`.
- `advisory`: an optional improvement; no supported behavior or required evidence depends on it.

The verdict is `block` exactly when at least one finding is a merge blocker. Rollout blockers and advisories are recorded for humans, not sent to automatic fixes. The driver does not enforce future product rollout. It checks the JSON on receipt and answers a wrong shape at once with the errors; hand in the corrected verdict.
