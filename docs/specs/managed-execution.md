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

#### Scenario: inspect both active personal subscriptions without publishing
- WHEN the operator runs `agent-quota` with either or both clients signed in
- THEN one JSON object reports each native client's observed windows or bounded failure without identifiers, prompts or Dispatcher state changes

#### Scenario: two CodexBar releases are installed for the legacy OAuth source
- WHEN `~/.local/bin` holds a `codexbar` and the caller's PATH names another one first
- THEN a refresh runs the one in `~/.local/bin`, as the background monitor does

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

### Requirement: All-use daily allowance
The controller SHALL limit all observed consumption from the local day's opening in percentage points of weekly capacity when a daily rule is configured.

#### Scenario: a first weekly reading arrives at 21:00 with no previous balance
- WHEN the first trustworthy reading for the mapped subscription arrives at 21:00 without a prior balance
- THEN that reading opens the local day once, reserves apply immediately and all later increases count

#### Scenario: an older monitor kept only the current day's latest reading without an opening
- WHEN a compatible publication follows that retained reading on the same day
- THEN the retained reading opens the day and the increase since it counts, without claiming to measure earlier usage

#### Scenario: weekly consumption rises from 20 to 35 percent entirely through manual sessions under a 15 point daily limit
- WHEN weekly consumption rises from 20 to 35 percent entirely through manual sessions under a 15 point daily limit
- THEN the route is held at the limit

#### Scenario: a restart on the same local date follows an earlier observation
- WHEN a restart on the same local date follows an earlier observation
- THEN the previous daily usage is retained

#### Scenario: the local day rolls over across a daylight saving transition with a proven boundary reading
- WHEN the local day rolls over across a daylight saving transition with a proven boundary reading
- THEN the new day uses that baseline rather than a rolling 24-hour total

#### Scenario: a day with a proven opening has a weekly reset between fresh readings of the same account on adjoining windows
- WHEN a day with a proven opening has a weekly reset between fresh readings of the same account on adjoining windows
- THEN daily use counts the old window's whole capacity less the opening, never the last reading before the reset, plus the new window's use

#### Scenario: the provider starts a new weekly window before the last one was over, and the old one was last read within the freshness limit of that start
- WHEN the provider starts a new weekly window before the last one was over, and the old one was last read within the freshness limit of that start
- THEN daily use counts what the old window showed since the opening plus all of the new window's use

#### Scenario: such a new window began before local midnight, or within the freshness limit after it, and the day has no reading yet
- WHEN such a new window began before local midnight, or within the freshness limit after it, and the day has no reading yet
- THEN all of the new window's use counts toward the day

#### Scenario: a reading of the same window is at most one point lower than the highest one
- WHEN a reading of the same window is at most one point lower than the highest one
- THEN the higher count stands for the daily limit and the reserve, the opening takes the lower one, and slips that add up to more than one point still make the day unknown

#### Scenario: the first reading of a local day follows a reading of an earlier day past its freshness limit, in the same weekly window with no lower use and no conflicting organization readings since
- WHEN the first reading of a local day follows a reading of an earlier day past its freshness limit, in the same weekly window with no lower use and no conflicting organization readings since
- THEN all use since that reading counts toward the new day, for as long as the current reading is fresh

#### Scenario: a runtime without rollover accounting shares the store after a bracketed reset
- WHEN a runtime without rollover accounting shares the store after a bracketed reset
- THEN it computes the same daily use or withholds permission

### Requirement: Uncertain consumption
The controller SHALL withhold daily permission where a defensible upper bound on usage is unavailable.

#### Scenario: a daily limit is active with no trustworthy opening observation
- WHEN a daily limit is active with no trustworthy opening observation
- THEN the result is unknown until a trustworthy reading can open the day; a binding change, dispute or lost opening cannot grant a new allowance

#### Scenario: the weekly window resets during the local day without evidence covering both sides
- WHEN the weekly window resets during the local day without evidence covering both sides
- THEN the route stays unavailable rather than gaining a new daily allowance

#### Scenario: the newest reading of an earlier day bounds consumption across midnight in the same weekly window
- WHEN the newest reading of an earlier day bounds consumption across midnight in the same weekly window
- THEN the estimate includes all consumption since that reading

#### Scenario: that earlier reading was disputed, is in another weekly window that did not start early, or shows over one point more use than the first reading of the day, or the organization readings since it conflict
- WHEN that earlier reading was disputed, is in another weekly window that did not start early, or shows over one point more use than the first reading of the day, or the organization readings since it conflict
- THEN the day stays unknown

#### Scenario: an organization conflict or contradicting weekly evidence from after an earlier-day opening arrives once the day has opened
- WHEN an organization conflict or contradicting weekly evidence from after an earlier-day opening arrives once the day has opened
- THEN daily permission is withheld

#### Scenario: the readings around a weekly reset are too far apart, the new window starts after a gap or an organization conflict appears even after acceptance
- WHEN the readings around a weekly reset are too far apart, the new window starts after a gap or an organization conflict appears even after acceptance
- THEN the day stays unknown

#### Scenario: a day that already lost its opening receives a fresh pair of readings around a weekly reset
- WHEN a day that already lost its opening receives a fresh pair of readings around a weekly reset
- THEN the day stays unknown

#### Scenario: an ended-window reading observed at or after the opening arrives after the reset was accepted, even one repeating an earlier reading
- WHEN an ended-window reading observed at or after the opening arrives after the reset was accepted, even one repeating an earlier reading
- THEN daily permission is withheld

### Requirement: Independent provider limits
The controller SHALL enforce every configured rule for the resolved subscription without substituting another route.

#### Scenario: either the weekly or short window is at or below the configured reserve
- WHEN either the weekly or short window is at or below the configured reserve
- THEN that route is held even with daily capacity left

#### Scenario: only a reserve is configured with fresh remaining balances above it
- WHEN only a reserve is configured with fresh remaining balances above it
- THEN a missing midnight baseline does not bar that route

#### Scenario: an opted-in route lacks any valid rule or resolves outside Claude Code and Pi/OpenAI
- WHEN an opted-in route lacks any valid rule or resolves outside Claude Code and Pi/OpenAI
- THEN status reports the route disabled

### Requirement: Runtime managed identity
The runtime SHALL distinguish trusted managed roots and their descendants from ordinary sessions at the existing dispatch boundary.

#### Scenario: the trusted dispatcher binds an unused dedicated caller generation to a repository-qualified issue
- WHEN the trusted dispatcher binds an unused dedicated caller generation to a repository-qualified issue
- THEN runtime status identifies the managed scope without exposing a reusable credential

#### Scenario: a manually started session uses the same repository or model as a paused managed session
- WHEN a manually started session uses the same repository or model as a paused managed session
- THEN the manual session follows the original runtime rules

#### Scenario: a managed caller omits or spoofs its scope in task text or tool arguments
- WHEN a managed caller omits or spoofs its scope in task text or tool arguments
- THEN it cannot escape the recorded scope

### Requirement: Closed managed boundary
The runtime SHALL deny unverified managed requests before any AI launch or send.

#### Scenario: a managed caller lacks a valid policy, verified identity or readable authority
- WHEN a managed caller lacks a valid policy, verified identity or readable authority
- THEN no launch or resume reaches the terminal

#### Scenario: a managed caller requests a sub-lead on a host without verified inheritance support
- WHEN a managed caller requests a sub-lead on a host without verified inheritance support
- THEN the start is refused before a terminal opens

#### Scenario: a caller tries to bind an occupied manual team or reuse a stale binding
- WHEN a caller tries to bind an occupied manual team or reuse a stale binding
- THEN the runtime refuses the binding without converting the manual team

### Requirement: Global issue and worker slots
The runtime SHALL reserve at most one active managed issue and two concurrent managed AI workers per local pool across repositories.

#### Scenario: two processes race to admit different repository identities with the same issue number
- WHEN two processes race to admit different repository identities with the same issue number
- THEN only one issue obtains a reservation

#### Scenario: simultaneous reviewer and implementer requests compete for the last worker slot
- WHEN simultaneous reviewer and implementer requests compete for the last worker slot
- THEN exactly one new worker obtains the remaining slot

#### Scenario: two owners race to start the same logical assignment within an issue step
- WHEN two owners race to start the same logical assignment within an issue step
- THEN at most one logical attempt can launch

### Requirement: Last safe boundary
The runtime SHALL require a current admission decision before every managed worker start or resume through CLI or MCP.

#### Scenario: a fresh permitted route is requested inside both capacity limits
- WHEN a fresh permitted route is requested inside both capacity limits
- THEN a durable reservation exists before the first launch effect

#### Scenario: the resolved profile changes to a route with insufficient quota after selection
- WHEN the resolved profile changes to a route with insufficient quota after selection
- THEN no launch occurs on the substituted route

#### Scenario: a dormant worker requests another assignment after the allowance expires
- WHEN a dormant worker requests another assignment after the allowance expires
- THEN the runtime sends no new task

### Requirement: Idempotent recovery
The runtime SHALL reconcile uncertain managed launches without granting duplicate authority.

#### Scenario: a bound operation is retried by its owner after a lost response
- WHEN a bound operation is retried by its owner after a lost response
- THEN a previously bound assignment is replayed without another launch or slot

#### Scenario: a conflicting fingerprint reuses a reserved operation
- WHEN a conflicting fingerprint reuses a reserved operation
- THEN the runtime refuses the conflict without disturbing the reservation

#### Scenario: the process crashes after send and lookup returns unknown after restart
- WHEN the process crashes after send and lookup returns unknown after restart
- THEN the unresolved reservation still blocks replacement work

### Requirement: Safe capacity release
The runtime SHALL release managed capacity only on authoritative evidence that the reserved work has stopped.

#### Scenario: a launch is confirmed never to have started
- WHEN a launch is confirmed never to have started
- THEN its worker capacity is reclaimed exactly once

#### Scenario: an issue waits for a decision, merge or release after all its attempts have quiesced
- WHEN an issue waits for a decision, merge or release after all its attempts have quiesced
- THEN another issue can acquire the issue slot

#### Scenario: a delayed completion arrives for a superseded generation
- WHEN a delayed completion arrives for a superseded generation
- THEN the current attempt keeps its reservation

### Requirement: Managed descendants
The runtime SHALL propagate verified issue ownership to nested work without bypassing admission.

#### Scenario: an admitted sub-lead starts a reviewer
- WHEN an admitted sub-lead starts a reviewer
- THEN both count against the same two-worker allowance

#### Scenario: a nested lead attempts a third concurrent start from a different team
- WHEN a nested lead attempts a third concurrent start from a different team
- THEN the shared limit prevents the launch

#### Scenario: a child cannot establish inherited ownership before running
- WHEN a child cannot establish inherited ownership before running
- THEN the parent receives a refusal rather than an unmanaged launch

### Requirement: Pause and drain semantics
The runtime SHALL apply operator intent at every safe delegation boundary without killing work in flight.

#### Scenario: pause is acknowledged while an implementer is finishing
- WHEN pause is acknowledged while an implementer is finishing
- THEN a subsequent review start is withheld without interrupting the implementer

#### Scenario: drain is requested with an admitted issue
- WHEN drain is requested with an admitted issue
- THEN only continuations of that active issue remain eligible subject to normal checks

#### Scenario: the drained issue finishes or parks with no live reservations
- WHEN the drained issue finishes or parks with no live reservations
- THEN the pool stays stopped until explicit operator resume

### Requirement: Safe return to work
The runtime SHALL recheck every remaining restriction when a hold clears.

#### Scenario: fresh quota recovers during an operator pause
- WHEN fresh quota recovers during an operator pause
- THEN the manual pause persists

#### Scenario: a waiting issue returns after a different issue acquired the slot
- WHEN a waiting issue returns after a different issue acquired the slot
- THEN its resume is denied until capacity is available

#### Scenario: quota was the sole hold and a fresh sample clears it
- WHEN quota was the sole hold and a fresh sample clears it
- THEN a new admission evaluation is eligible without manual resume

### Requirement: Managed execution compatibility
The installed dispatcher and runtime SHALL expose the same bounded control outcome without enabling any live workflow.

#### Scenario: the installed dispatcher is paired with an older runtime lacking managed admission
- WHEN the installed dispatcher is paired with an older runtime lacking managed admission
- THEN the operator sees a refusal with an upgrade remedy

#### Scenario: a synthetic nested review is attempted after a pause from another checkout
- WHEN a synthetic nested review is attempted after a pause from another checkout
- THEN the installed runtime refuses it with the same pause reason shown by dispatcher status

#### Scenario: the isolated runtime wheel serves an ordinary session without the dispatcher installed
- WHEN the isolated runtime wheel serves an ordinary session without the dispatcher installed
- THEN the original manual dispatch path remains available

### Requirement: Explicit quota sources and windows
The dispatcher SHALL honor the operator's per-route source and required window selection without guessing missing evidence.

#### Scenario: an operator selects CLI and weekly only for a matching Claude or Codex account
- WHEN an operator selects CLI and weekly only for a matching Claude or Codex account
- THEN refresh publishes the verified weekly balance without inventing a short window or enabling work

#### Scenario: the CLI route is upgraded from CodexBar to direct client reads
- WHEN the same CLI mapping is refreshed using Claude Code usage controls or Codex account rate limits
- THEN the selected personal account's windows are matched by kind or duration, not position, without CodexBar fallback or a new daily opening

#### Scenario: the CLI reports a different account or the required window is absent
- WHEN the CLI reports a different account or the required window is absent
- THEN the attempt supplies no usable new evidence

#### Scenario: windows are selected independently
- WHEN windows are selected independently
- THEN reserve checks use selected observations only and daily allowance always requires weekly evidence

### Requirement: Operator-started quota monitor
The dispatcher SHALL let the local operator start and stop one persistent macOS quota refresh job without enabling issue work.

#### Scenario: the operator starts the monitor twice with configured routes
- WHEN the operator starts the monitor twice with configured routes
- THEN one user job refreshes quota at load and every three minutes without saving account details or changing operator intent

#### Scenario: the monitor cannot read a route
- WHEN the monitor cannot read a route
- THEN it reads that route once more at once, and leaves alone one that was read

#### Scenario: the operator stops the monitor
- WHEN the operator stops the monitor
- THEN only the owned job is removed and the quota rules and readings remain intact

#### Scenario: a caller lacks operator authority or installation fails
- WHEN a caller lacks operator authority or installation fails
- THEN no new job is left configured for login
