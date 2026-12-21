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
