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

### Requirement: Subscription sampling
The collector SHALL publish a bounded independent observation for each explicitly mapped subscription outside the admission path.

#### Scenario: the Claude source is stalled while Pi/OpenAI has a valid independent reply
- WHEN the Claude source is stalled while Pi/OpenAI has a valid independent reply
- THEN the Pi/OpenAI observation becomes available before the Claude timeout

#### Scenario: an unknown account, wrong provider or incomplete window is returned
- WHEN an unknown account, wrong provider or incomplete window is returned
- THEN that route has no new usable reading

#### Scenario: a failing collector includes private fields in its response
- WHEN a failing collector includes private fields in its response
- THEN only allowlisted observation fields and bounded reasons reach storage or output

### Requirement: Fresh quota evidence
The controller SHALL accept only time-bounded samples for the configured account and provider windows.

#### Scenario: a sample is past its configured freshness limit or its window has expired
- WHEN a sample is past its configured freshness limit or its window has expired
- THEN status explains why the route is unavailable

#### Scenario: an older result arrives after a newer result
- WHEN an older result arrives after a newer result
- THEN the newer reading remains authoritative

#### Scenario: the latest read fails before the last valid sample expires
- WHEN the latest read fails before the last valid sample expires
- THEN the failure does not extend the last valid observation’s lifetime
