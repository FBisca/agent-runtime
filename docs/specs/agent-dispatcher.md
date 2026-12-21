# Agent dispatcher

A manually invoked, read-only snapshot of the next GitHub issue to consider. A proposal grants no authority to run work.

## Requirements

### Requirement: Read-only issue preview
The dispatcher SHALL expose an explicitly read-only preview as a standalone workspace command.

#### Scenario: the installed command previews a repository with no issues
- WHEN the installed command previews a repository with no issues
- THEN the JSON result has no rows and a null first candidate

#### Scenario: a preview finds a candidate
- WHEN a preview finds a candidate
- THEN its only effects are repository reads, GitHub reads and terminal output

#### Scenario: run-once is invoked without --dry-run
- WHEN run-once is invoked without --dry-run
- THEN the command refuses before any external request with the safe invocation

### Requirement: Bounded preview output
The dispatcher SHALL report issue identity and routing reasons without disclosing untrusted content.

#### Scenario: an issue contains private text and instructions to execute commands
- WHEN an issue contains private text and instructions to execute commands
- THEN the row contains only repository, number, step and reason code

#### Scenario: the same snapshot is requested as text and JSON
- WHEN the same snapshot is requested as text and JSON
- THEN both presentations identify the same first candidate and reason

### Requirement: Complete workspace snapshot
The dispatcher SHALL consider every open issue in the current repository and its declared repository map exactly once.

#### Scenario: two mapped repositories share issue number 7 and the plans repository has its own issue
- WHEN two mapped repositories share issue number 7 and the plans repository has its own issue
- THEN the preview lists all three distinct repository-qualified identities

#### Scenario: a later page repeats an issue and includes a new issue alongside a pull request
- WHEN a later page repeats an issue and includes a new issue alongside a pull request
- THEN the resulting issue set includes each open issue once and no pull request

#### Scenario: a mapped checkout cannot be resolved uniquely
- WHEN a mapped checkout cannot be resolved uniquely
- THEN the command refuses with the offending map entry and remedy

### Requirement: Incomplete discovery is not an empty queue
The dispatcher SHALL withhold the entire proposal when any repository read is incomplete.

#### Scenario: the last page fails after a successful first repository
- WHEN the last page fails after a successful first repository
- THEN the invocation fails with no queue on stdout

#### Scenario: a GitHub failure includes a credential in its diagnostic
- WHEN a GitHub failure includes a credential in its diagnostic
- THEN stderr gives a sanitized reason and recovery action without the credential

### Requirement: Issue status routing
The dispatcher SHALL classify an issue by its current GitHub labels without deciding project priorities.

#### Scenario: an issue has a type and area but no status or pause
- WHEN an issue has a type and area but no status or pause
- THEN the proposed step is triage

#### Scenario: an issue has one ready-to-plan, ready-to-build or verify status
- WHEN an issue has one ready-to-plan, ready-to-build or verify status
- THEN the proposed step is respectively planning, build eligibility check or release verification

#### Scenario: an issue is building, in plan review or ready for review
- WHEN an issue is building, in plan review or ready for review
- THEN the row reports the existing work as waiting rather than proposing a new job

### Requirement: Conflicts and pauses veto work
The dispatcher SHALL exclude paused or ambiguous issues from selection.

#### Scenario: blocked or needs-decision accompanies a ready status
- WHEN blocked or needs-decision accompanies a ready status
- THEN the row waits for the recorded pause to clear

#### Scenario: an issue has multiple status labels
- WHEN an issue has multiple status labels
- THEN the row requests inspection rather than choosing a status

#### Scenario: a status label is not recognized
- WHEN a status label is not recognized
- THEN the row names an unsupported status instead of sending it to triage
