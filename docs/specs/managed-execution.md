# Managed execution

Local operator controls for explicitly managed work. Live dispatch remains unavailable; ordinary manual sessions and read-only previews retain their existing paths.

## Requirements

### Requirement: Operator controls
The dispatcher SHALL expose durable operator controls for one local automation pool without enabling dispatch.

#### Scenario: status is requested on a new installation
- WHEN status is requested on a new installation
- THEN status reports disabled without creating a pool

#### Scenario: the operator pauses from one checkout and reads status from a second checkout after restart
- WHEN the operator pauses from one checkout and reads status from a second checkout after restart
- THEN status reports the same manual pause

#### Scenario: a managed worker tries to resume the pool or publish policy through a runtime tool
- WHEN a managed worker tries to resume the pool or publish policy through a runtime tool
- THEN the control request is refused without changing state

### Requirement: Preview separation
The dispatcher SHALL keep issue discovery independent of execution controls.

#### Scenario: a dry run finds a candidate while automation is paused
- WHEN a dry run finds a candidate while automation is paused
- THEN the only effects are the original preview reads and proposal output

#### Scenario: run-once omits --dry-run after operator resume
- WHEN run-once omits --dry-run after operator resume
- THEN the installed CLI still refuses before any external call
