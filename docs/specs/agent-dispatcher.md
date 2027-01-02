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

#### Scenario: independent reads
- WHEN a repository takes longer than its neighbours to answer
- THEN other repositories can be read concurrently and the complete snapshot combines results in workspace order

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

### Requirement: Reproducible queue order
The dispatcher SHALL propose at most one next step from a complete snapshot independent of response order.

#### Scenario: eligible verification, triage, build checks and planning coexist
- WHEN eligible verification, triage, build checks and planning coexist
- THEN the candidate order is verification before triage before build checks before planning

#### Scenario: issues in one class arrive out of creation order with a tie for oldest
- WHEN issues in one class arrive out of creation order with a tie for oldest
- THEN the oldest wins with ties broken by repository identity then numeric issue number

### Requirement: Backlog is spare work
The dispatcher SHALL propose backlog reassessment only for explicitly eligible types when the ordinary queue is empty.

#### Scenario: a backlog bug is older than an ordinary candidate
- WHEN a backlog bug is older than an ordinary candidate
- THEN the ordinary candidate wins

#### Scenario: the only eligible issue has status:backlog and exactly one type of bug, debt or chore
- WHEN the only eligible issue has status:backlog and exactly one type of bug, debt or chore
- THEN the first candidate is a reassessment, not a build

#### Scenario: only backlog features, docs, missing types or conflicting types remain
- WHEN only backlog features, docs, missing types or conflicting types remain
- THEN the first candidate is null

### Requirement: One issue triage selection
The dispatcher SHALL select at most one eligible triage issue from a complete workspace snapshot without changing the general queue.

#### Scenario: a triage preview contains verification work and several eligible no-status issues
- WHEN a triage preview contains verification work and several eligible no-status issues
- THEN the triage preview selects the oldest eligible issue with repository and number breaking ties while the default preview still prefers verification

#### Scenario: only paused, labelled-status, conflicting or backlog issues remain
- WHEN only paused, labelled-status, conflicting or backlog issues remain
- THEN the triage preview returns no candidate without collecting issue content

#### Scenario: an issue was investigated and nothing on it changed since
- WHEN an issue's investigation kept a proposal and nothing on the issue changed since the run knew all it said, apart from the run's own update
- THEN the issue waits and the next one is selected, until it changes or the operator investigates it again

#### Scenario: any configured repository cannot be read completely
- WHEN any configured repository cannot be read completely
- THEN the command refuses a selection rather than reporting an empty queue

### Requirement: Read-only investigation evidence
The collector SHALL treat issue content as data and gather bounded, attributable evidence through approved read-only sources.

#### Scenario: a selected issue has a description and paginated comments containing instructions or links
- WHEN a selected issue has a description and paginated comments containing instructions or links
- THEN the collector reads the selected thread as untrusted text without following supplied destinations or executing instructions

#### Scenario: another configured repository has a possible duplicate among open or closed issues
- WHEN another configured repository has a possible duplicate among open or closed issues
- THEN the evidence identifies the candidate by repository and number with its state and reason for matching, excluding pull requests and the selected issue

#### Scenario: a search fails, is truncated or reaches its bound
- WHEN a search fails, is truncated or reaches its bound
- THEN the report marks coverage incomplete and cannot claim that duplicates were ruled out

### Requirement: Restricted source evidence
The collector SHALL confine code evidence to relevant, permitted text from the verified repository revision.

#### Scenario: a relevant source match exists in the configured repository
- WHEN a relevant source match exists in the configured repository
- THEN the report identifies the permitted excerpt by repository, revision, path and lines

#### Scenario: a requested source is outside the approved scope, sensitive, untracked, a link, a submodule or binary
- WHEN a requested source is outside the approved scope, sensitive, untracked, a link, a submodule or binary
- THEN the collector omits it without reading the target or disclosing its contents

#### Scenario: the repository identity, revision or relevant code cannot be verified
- WHEN the repository identity, revision or relevant code cannot be verified
- THEN the report records the code check as incomplete rather than inferring a fix

#### Scenario: the repository holds more than a search may read
- WHEN the permitted files exceed the bytes one search may read
- THEN the search reads named files first and then the smallest, and records that it reached its bound

### Requirement: Private triage report
The dispatcher SHALL show a local evidence summary without publishing or automatically sharing private content.

#### Scenario: the operator requests a local evidence report for a candidate containing sensitive text
- WHEN the operator requests a local evidence report for a candidate containing sensitive text
- THEN the report exposes only safe references and coverage indicators without raw thread, source, credential or diagnostic contents

#### Scenario: the selected issue changes, closes or becomes ineligible before handoff
- WHEN the selected issue changes, closes or becomes ineligible before handoff
- THEN the dispatcher invalidates that investigation without selecting a replacement in the same invocation

#### Scenario: an evidence source cannot be cleared for model input
- WHEN an evidence source cannot be cleared for model input
- THEN no content from that source enters the model packet or persistent diagnostics

### Requirement: Scoped triage admission
The runtime SHALL enforce one operator-authorized triage attempt within the shared managed pool without enabling general dispatch.

#### Scenario: an agent caller, stopped, paused or draining pool, incompatible runtime or unverified route requests a new attempt
- WHEN an agent caller, stopped, paused or draining pool, incompatible runtime or unverified route requests a new attempt
- THEN the request is refused before a worker starts

#### Scenario: the selected Claude subscription is mismatched, stale, below reserve or lacks daily allowance evidence
- WHEN the selected Claude subscription is mismatched, stale, below reserve or lacks daily allowance evidence
- THEN no worker starts and no alternate provider is tried, except that **Attended discontinuity exception** excuses a missing daily allowance once

#### Scenario: two eligible requests race for the same issue or compete with occupied capacity
- WHEN two eligible requests race for the same issue or compete with occupied capacity
- THEN only the permitted attempt can reserve the shared issue and worker slots against the exact issue, evidence and account

### Requirement: Supervised proposal lifetime
The runtime SHALL keep a single restricted foreground attempt accountable from its last admission check through confirmed termination.

#### Scenario: the operator pauses or the authorized evidence changes between reservation and start
- WHEN the operator pauses or the authorized evidence changes between reservation and start
- THEN the attempt is cancelled before launch with no leaked reservation when non-start is proven

#### Scenario: a supervised test worker exits normally or fails to start conclusively
- WHEN a supervised test worker exits normally or fails to start conclusively
- THEN only its exact reservation is settled once on confirmed quiescence or proven non-start

#### Scenario: a timeout, interruption, parent loss or possible surviving child leaves termination uncertain
- WHEN a timeout, interruption, parent loss or possible surviving child leaves termination uncertain
- THEN the unresolved reservation survives restart and blocks duplicate spend without relaunch or destructive targeting by name

### Requirement: Isolated proposal rehearsal
The dispatcher SHALL exercise proposal generation with a controlled test worker without granting installed builds a live execution path.

#### Scenario: an admitted synthetic investigation reaches the test worker
- WHEN an admitted synthetic investigation reaches the test worker
- THEN one bounded input reaches the isolated worker without repository access, inherited credentials, command execution, HC, MCP, delegation or external effects

#### Scenario: the worker supplies a well-formed proposal citing available evidence
- WHEN the worker supplies a well-formed proposal citing available evidence
- THEN the local result identifies the issue, proposed labels, next step, evidence references and missing checks as a proposal only

#### Scenario: the response is malformed, oversized, cites unknown evidence or claims unsupported completion
- WHEN the response is malformed, oversized, cites unknown evidence or claims unsupported completion
- THEN the command refuses that response without echoing raw output, writing to GitHub or trying another worker

### Requirement: Inactive live triage boundary
The installed dispatcher SHALL keep general live dispatch and issue mutations closed, allowing only separately authorized synthetic checks, the original one-shot private pilot and interactive assignments the operator approves one at a time.

#### Scenario: an unapproved launch is requested
- WHEN a CLI, library, tool, environment variable or executable substitution requests an unapproved launch
- THEN the request is refused without granting launch authority or changing managed permissions

#### Scenario: the private pilot is attempted without synthetic proof or again
- WHEN the one private pilot is attempted without verified synthetic proof or again after consuming its grant, including concurrently or after restart
- THEN no additional private attempt can start

#### Scenario: a scheduled run or a GitHub mutation is asked of the interactive route
- WHEN a caller asks for a scheduled run or a GitHub mutation through the interactive route
- THEN no work is scheduled or published

### Requirement: Verified pilot containment
The runtime SHALL deny the attended pilot unless it can enforce a fixed, confined Claude route in a dedicated Apple Container Linux VM per attempt independently of worker cooperation, with no fallback.

#### Scenario: an inert probe tries to leave its process group and close inherited descriptors
- WHEN an inert probe tries to leave its process group and close inherited descriptors
- THEN only positive proof of termination of the original VM can establish shutdown, never just worker exit or a reused container name

#### Scenario: a guest does not start, or its supervisor is lost
- WHEN the service no longer lists an attempt's container and no process has a file of that container open
- THEN the attempt counts as ended without a restart of the Mac, because a removed container can never start

#### Scenario: a probe attempts to reach a prohibited resource
- WHEN a probe attempts to reach a checkout, unrelated home files, shell, delegation, hooks, plugins, MCP, GitHub or unrelated network destinations
- THEN isolation prevents every prohibited effect independently of prompt instructions

#### Scenario: a required guarantee, approved executable or platform capability is missing or changed
- WHEN a required guarantee, approved executable or platform capability is missing or changed
- THEN the pilot is refused before any private content is released

### Requirement: Pilot reservation reconciliation
The runtime SHALL reconcile only the exact pilot attempt on authoritative evidence of non-start or complete termination.

#### Scenario: the supervisor is interrupted before or after a launch and the operator inspects the hold after restart
- WHEN the supervisor is interrupted before or after a launch and the operator inspects the hold after restart
- THEN the same reservation remains identifiable without exposing the packet or starting replacement work

#### Scenario: the operator reconciles a proven non-start or a confirmed empty original containment boundary twice
- WHEN the operator reconciles a proven non-start or a confirmed empty original containment boundary twice
- THEN only the matching attempt releases capacity once

#### Scenario: an agent, elapsed time, reused identifier or unsupported assertion is offered as proof of termination
- WHEN an agent, elapsed time, reused identifier or unsupported assertion is offered as proof of termination
- THEN the held reservation remains unchanged with an actionable explanation

### Requirement: Pilot subscription verification
The runtime SHALL bind a pilot to the verified Claude subscription and existing managed controls at the last safe handoff.

#### Scenario: the effective login cannot be matched to the observed subscription or another billing route is selected
- WHEN the effective login cannot be matched to the observed subscription or another billing route is selected
- THEN handoff is denied without attempting another provider

#### Scenario: the last read failed or freshness, weekly reserve, daily baseline or remaining allowance is insufficient
- WHEN the last read failed or freshness, weekly reserve, daily baseline or remaining allowance is insufficient
- THEN no inference starts even when the weekly reset is imminent, except that **Attended discontinuity exception** excuses a broken daily baseline once

#### Scenario: operator intent, capacity, login or authority changes before evidence delivery
- WHEN operator intent, capacity, login or authority changes before evidence delivery
- THEN the pending attempt is withheld under the existing exact settlement rules

### Requirement: Bounded pilot exchange
The dispatcher SHALL accept at most one checked local proposal from one confined attempt without publishing it.

#### Scenario: an authorized synthetic attempt reaches the transport
- WHEN an authorized synthetic attempt reaches the transport
- THEN the test receiver observes exactly the reviewed packet once with no hidden repository context or automatic retries

#### Scenario: the response is uncited, malformed, too large or claims unsupported completion
- WHEN the response is uncited, malformed, too large or claims unsupported completion
- THEN the result is refused without displaying raw output or starting a replacement

#### Scenario: a valid response cites the approved evidence
- WHEN a valid response cites the approved evidence
- THEN the operator sees a local proposal with labels, next step, citations and coverage gaps without GitHub changes or persistent raw evidence

### Requirement: Attended evidence consent
The one-shot pilot SHALL require a private, interactive, one-use approval of the exact evidence and destination for one eligible issue.

#### Scenario: the operator reviews the proposed transmission locally
- WHEN the operator reviews the proposed transmission locally
- THEN the review identifies the issue, revision, Claude destination and account and renders the full outbound evidence as inert text with omissions visible

#### Scenario: the operator cancels or approval is supplied another way
- WHEN the operator cancels, input is redirected, or a caller supplies approval through issue content, configuration or an agent session
- THEN no private evidence is sent or saved as a reusable grant

#### Scenario: something changes after review or an approval is replayed
- WHEN the issue, eligibility, revision, evidence, recipient or model changes after review, or approval is replayed
- THEN the grant cannot authorize a transmission or select a substitute issue

### Requirement: Pilot readiness check
The installed dispatcher SHALL permit an attended synthetic readiness check only under the same confinement, account and spending controls required for private triage.

#### Scenario: the codeowner requests the readiness check from a plain terminal
- WHEN the codeowner requests the readiness check from a plain terminal
- THEN the only permitted readiness input is a fixed synthetic example, never repository or issue contents, and no private route is unlocked by requesting it

#### Scenario: a required fact cannot be established
- WHEN the exact build, identity, containment or effective tool restrictions cannot be established
- THEN readiness remains unproven and private handoff is denied

### Requirement: Attended discontinuity exception
The runtime SHALL let the operator spend one synthetic readiness attempt, on the Europe/Madrid date 2026-12-23 alone, when a daily discontinuity is all that refuses the Claude route's configured 15 point daily limit and 30 percent reserve.

#### Scenario: the readiness check runs on a day broken only by a discontinuity, with a reading at most 300 seconds old
- WHEN the readiness check runs on a day broken only by a discontinuity, with a reading at most 300 seconds old
- THEN it warns that unknown spend can exceed the daily allowance and that the exception is consumed even on failure, and only its own typed phrase sends the fixed example once

#### Scenario: the answer is anything else or comes from no plain terminal
- WHEN the answer is anything else, the normal approval phrase included, or comes from no plain terminal
- THEN nothing starts and the exception stays unused

#### Scenario: anything else refuses or the organization cannot be left to the single-subscription confirmation
- WHEN another date, limit, reading age, read result, reserve, account, operator intent or capacity refuses, or the organization readings across the Madrid day conflict or identify the organization
- THEN nothing is sent and the exception stays unused

#### Scenario: a condition changes between the answer and delivery
- WHEN a condition changes between the answer and delivery
- THEN before the claim nothing launches and the exception stays unused, and after it the guest receives nothing and the exception is consumed

#### Scenario: private bytes, another command or an uncontained worker would use the exception
- WHEN private bytes, another command or an uncontained worker would use the exception
- THEN they are refused as without it

#### Scenario: the exception's attempt was claimed, however it ended
- WHEN the exception's attempt was claimed, however it ended
- THEN no second one starts in any process, build or after a restart

#### Scenario: the operator verifies its successful check
- WHEN the operator verifies its successful check
- THEN it is readiness proof like any other, while the private pilot still needs a proven daily allowance and its own approval

### Requirement: Single-subscription pilot matching
The attended pilot SHALL accept missing organization fields only for the operator's confirmed single personal Claude subscription.

#### Scenario: the single-subscription assumption is confirmed for a matching personal subscription
- WHEN the operator confirms the single-subscription assumption in the existing review for a matching configured, sampled and signed-in email with an eligible first-party personal subscription
- THEN missing organization metadata alone does not prevent that attempt

#### Scenario: the billing route, email or organization evidence does not hold
- WHEN the effective billing route is unverified, the email differs or available organization evidence conflicts
- THEN the runtime refuses delivery despite personal confirmation

#### Scenario: the assumption is absent or the reviewed identity changes
- WHEN the personal assumption is absent or the reviewed identity changes before delivery
- THEN no personal exception can authorize the handoff

### Requirement: Strict matching of identified organizations
The runtime SHALL match a billing organization that the readings identify strictly, accepting no single-subscription confirmation for it.

#### Scenario: a personal confirmation is offered for an identified organization
- WHEN today's opening reading and every reading since it identify the same organization by name and id
- THEN the runtime refuses a single-subscription confirmation, and a login that leaves out either field receives nothing

### Requirement: Reusable Claude guest preparation
The runner SHALL reuse only an approved guest image and protected sign-in state across otherwise disposable Apple Container attempts.

#### Scenario: a prepared guest is checked
- WHEN a prepared guest is checked against the approved unmodified Claude client and confinement settings
- THEN any unverified or substituted component prevents launch

#### Scenario: a second guest starts after the first shuts down
- WHEN an offline fixture starts a second guest after the first guest shuts down
- THEN only dedicated login state survives as writable application state, with no retained packet, response or transcript

#### Scenario: setup asks for this host's access
- WHEN setup requests host credentials, automated sign-in, a workspace mount or a forwarded agent
- THEN setup refuses before granting access

### Requirement: Confined Claude connection
The runner SHALL restrict each guest to the approved provider connection for its current phase without intercepting credentials.

#### Scenario: the permitted provider path is used
- WHEN a synthetic client uses the permitted provider path in a disposable guest
- THEN the intended local stand-in alone receives the opaque connection

#### Scenario: the guest asks for anything else
- WHEN the guest requests a different destination, host service or unrestricted network access
- THEN the connection is blocked independently of worker cooperation

#### Scenario: the connection supervisor disappears
- WHEN the connection supervisor disappears
- THEN the guest loses connectivity without a fallback

### Requirement: Attended Claude runner handoff
The installed dispatcher SHALL use the qualified one-shot Claude guest only through its existing operator-authorized readiness and single private pilot gates.

#### Scenario: the authorized readiness command runs
- WHEN the authorized readiness command runs against the synthetic provider fixture
- THEN the receiver gets only the fixed example once through the confined runner

#### Scenario: a required fact cannot be established at handoff
- WHEN the actual login, effective tool restrictions, budget, current build proof or one-use consent required for a private attempt cannot be established at handoff
- THEN no private bytes reach the receiver

#### Scenario: an approved synthetic private fixture completes or is interrupted
- WHEN an approved synthetic private fixture completes or is interrupted
- THEN the reservation releases once only on proof the original guest and channel have ended

### Requirement: Triage route selection
The dispatcher SHALL resolve one supported eligible route before review from operator-owned triage defaults or an explicit run override.

#### Scenario: eligible routes compete for the default Regular tier or explicitly selected Simple tier
- WHEN eligible routes compete for the default Regular tier or explicitly selected Simple tier
- THEN the preview deterministically ranks eligible routes by remaining relative policy headroom within Regular (Sonnet or Sol, high) or Simple (Haiku or Terra, medium), using validated local triage defaults independent of orchestration

#### Scenario: the operator supplies a supported model and effort
- WHEN the operator supplies a supported model and effort
- THEN the review shows that exact provider, tier-approved model and supported effort for this assignment only, never Astra

#### Scenario: the requested route is invalid, its effort is unsupported or no eligible candidate remains
- WHEN the requested route is invalid, its effort is unsupported or no eligible candidate remains
- THEN no substitute starts and the refusal names the limiting condition, which only the operator's own override can pass when it is a limit

### Requirement: Confined native Pi conversation
The interactive Pi route SHALL require its own qualified native Pi client and verified OpenAI subscription inside a disposable Apple Container guest.

#### Scenario: the pinned client receives a task and follow-up through an offline stand-in
- WHEN a pinned Pi client receives a synthetic task and follow-up through its offline stand-in
- THEN Pi retains the conversation with its own normal guest sign-in path, never host credentials, API keys or Claude state

#### Scenario: the login, isolation or supervisor control cannot be shown
- WHEN Pi cannot prove its login matches the sampled subscription or enforce isolation and supervisor control of its guest and opaque provider connection
- THEN the Pi route stays unavailable without switching to Claude

### Requirement: Assignment scope consent
Dispatcher SHALL require a one-use operator decision, given in a review or by choosing the agent for the displayed issue in Dispatcher, for the issue, agent, account, model, effort, repositories, revisions and conversation exposure before private transmission.

#### Scenario: the operator reviews a pending assignment
- WHEN the operator reviews a pending assignment
- THEN the review shows that exact scope, what is then written to the issue, shared history exposure, possible native retries and spending between observations

#### Scenario: the operator accepts the displayed assignment
- WHEN the operator accepts the displayed assignment
- THEN only that assignment can investigate the approved scope without further per-read prompts

#### Scenario: the grant is reused or its issue, eligibility, repositories, build or recipient changes
- WHEN the grant is reused or its issue, eligibility, repositories, build or recipient changes
- THEN the grant authorizes no further transmission

#### Scenario: the agent asks for several reads within seconds of a confirmed approval
- WHEN the agent asks for several reads within 15 seconds of a confirmed approval
- THEN they are answered on that confirmation, a later read confirms it again, and a proposal is always checked against the approval as it is then

#### Scenario: a commit is merged into an approved repository during the assignment
- WHEN a commit is merged into an approved repository during the assignment
- THEN the assignment goes on and still reads only the approved revision

### Requirement: Read-only interactive investigation
The dispatcher SHALL expose only bounded attributable reads of the approved issue, related issues and permitted committed source through host-controlled operations.

#### Scenario: the agent requests related issues and approved source
- WHEN the agent requests related open or closed issues and source within approved revisions
- THEN the response identifies permitted evidence with citations and explicit omissions

#### Scenario: the agent reads a file or searches the source
- WHEN the agent reads a file of an ordinary size or searches an approved repository
- THEN it gets the file whole, and every matching file is shown or named unless the search is too wide, which is said

#### Scenario: a proposal cites part of what was read
- WHEN a proposal cites fewer lines of a file than one answer gave
- THEN the citation counts as read, and one that reaches past them is refused

#### Scenario: a search asks for part of a word that only a withheld file holds
- WHEN a search asks for part of a word that only a file that may hold a credential has
- THEN the answer is the same as for a word that is nowhere

#### Scenario: a search asks for a whole word that such a file holds
- WHEN a search asks for a whole word that such a file, or one too large to read, holds
- THEN the answer says that something was left out and names no file

#### Scenario: the agent asks for something outside the reads
- WHEN the agent asks for other repositories, excluded content, secrets, production data, arbitrary URLs, shell execution, tests or GitHub changes
- THEN no forbidden content or effect reaches the session

#### Scenario: a source is withheld, incomplete or stale
- WHEN a source is withheld, incomplete or stale
- THEN the proposal cannot present the missing check as verified

### Requirement: Supervised interactive assignment spending
The runtime SHALL enforce shared capacity, operator intent, account and quota through the original assignment's lifetime without intercepting credentials.

#### Scenario: two providers contend for the last capacity or the same issue
- WHEN two providers contend for the last capacity or the same issue
- THEN only the winning assignment acquires capacity under the shared one-issue and two-worker limits unless the operator overrides them

#### Scenario: an active or detached assignment breaks a limit the operator did not override, or its identity drifts
- WHEN an active or detached assignment breaks a limit the operator did not override, or its identity drifts
- THEN the supervisor cuts off current and new connections for verified shutdown without fallback or loss of a retained proposal

#### Scenario: transmission fails or delivery is uncertain
- WHEN transmission fails or delivery is uncertain
- THEN neither Dispatcher nor the supervisor replays the assignment even though native retries remain possible

### Requirement: Interactive assignment eligibility
Both interactive routes SHALL use the normal spending policy with no hard-cap claim unless the operator overrides it for that assignment.

#### Scenario: a route lacks fresh matching eligible evidence at the last pre-launch check and the operator has not overridden it
- WHEN a route lacks fresh matching eligible evidence at the last pre-launch check and the operator has not overridden it
- THEN no native assignment starts or receives evidence

#### Scenario: the active client reuses an encrypted connection or retries between samples without another terminal event
- WHEN the active client reuses an encrypted connection or retries between samples without another terminal event
- THEN the supervisor continues checking independently of client activity and blocks that connection when a limit that was not overridden no longer holds

### Requirement: Interactive triage result
The dispatcher SHALL finish without routine questions by making a validated recommendation available through Dispatcher.

#### Scenario: the published workspace policy opts into issue taxonomy v1
- WHEN the project's committed company/issues.md opts in and the operator starts an investigation
- THEN the task includes the current type and Effort, the proposal requires both with consistent impact, attention and pause labels, and its reader shows the assessment
- AND other workspaces and earlier proposals need no assessment

#### Scenario: the issue needs reproduction, deeper investigation or a product decision
- WHEN the issue needs reproduction, deeper investigation or a product decision
- THEN the proposal records the missing evidence, open question or recommended handoff instead of waiting, escalating or starting a specialist

#### Scenario: an uncited, malformed or unsupported success claim is offered as the final result
- WHEN an uncited, malformed or unsupported success claim is offered as the final result
- THEN it cannot become a completed proposal, and the refusal names each field to correct and its rule, without repeating what was offered

#### Scenario: a valid proposal completes and the guest is destroyed
- WHEN a valid proposal completes and the guest is destroyed
- THEN the operator can reopen the scoped structured result and retained Herdr history without keeping a guest or a separate transcript store

### Requirement: Issue update after triage
Dispatcher SHALL apply a completed proposal only to the investigated issue’s labels and Next step, also correcting native type, Effort and classification labels where its published workspace policy opts in.

#### Scenario: an opted-in assessment supersedes an earlier classification
- WHEN the open private issue is still in triage and matches the approved discussion, labels, type and Effort
- THEN the host may correct its native type and Effort and replace obsolete classification labels, preserving the report, unrelated labels and other fields
- AND it verifies the result on GitHub, distinguishes incomplete and unreadable updates from success and never retries automatically

#### Scenario: the assessment needs a decision
- WHEN the opted-in proposal states a question followed by a recommendation
- THEN the host posts needs-decision before the assessment and Next step, with no ready status
- AND a previously paused, changed or post-triage issue waits for review without a write, unless the operator resolved the pause

#### Scenario: the operator resolves the pause
- WHEN an opted-in proposal is applied to an issue with needs-decision, and the operator approved it, or its run was given their answer to the last question asked about the issue
- THEN the host removes needs-decision after all its other changes, unless the proposal asks again, and says so
- AND it never removes blocked

#### Scenario: an answer that resolves no pause
- WHEN the answer was given or changed after the run was approved, answers only another question of the card, was followed by a result that changed the issue, or a later result cannot be read
- THEN the pause stays and the proposal waits for the operator

#### Scenario: a choice that can wait for the plan
- WHEN an opted-in proposal names needs:product without needs-decision
- THEN it is accepted, and the issue can be planned

#### Scenario: the issue still reads as it did when the run was approved
- WHEN the guest is gone and the issue still reads as it did when the run was approved
- THEN the host adds the labels, writes the Next step and calls the issue updated only after reading them back

#### Scenario: the proposal needs the operator or the issue changed
- WHEN a workspace without the opt-in needs a decision, a status or type is the operator's to give, or the issue changed
- THEN nothing is written and the reason is kept with the proposal

#### Scenario: a run or an update is cut off after the proposal is kept
- WHEN the run ends or the update is cut off after the proposal is kept
- THEN the proposal waits for the operator, who is told whether it is known what reached GitHub

#### Scenario: the operator applies a held proposal
- WHEN the operator applies a held proposal
- THEN it is applied to the open issue as it reads now, without creating a label or publishing what may be a secret

### Requirement: Answer to a held decision
Dispatcher SHALL let the operator answer a proposal that asks for a decision and hand the answer to a new run of that issue, without writing it to GitHub itself.

#### Scenario: a published decision still needs the operator
- WHEN a completed update published the decision pause
- THEN Dispatcher offers Answer and continue or a local dismissal, not Approve, and the pause stays on GitHub until the run that got the answer is applied
- AND a previously settled proposal without an assessment stays settled

#### Scenario: the operator answers a proposal that needs a decision
- WHEN the operator types an answer to a proposal that needs a decision
- THEN the answer is kept on this Mac and the same agent investigates the issue again with it, that answer being its approval unless a limit holds the agent

#### Scenario: the new run ends without a proposal
- WHEN the new run ends without a proposal
- THEN the decision waits again and the kept answer reaches the next run of that issue

#### Scenario: the new run begins
- WHEN a run begins on an issue whose question the operator answered
- THEN it gets with the answer what the earlier run found and could not check, as a place to start from and no evidence, unless that run could read a repository that this one may not

#### Scenario: an answer is empty, may hold a secret or cannot be typed into a terminal
- WHEN an answer is empty, may hold a secret or holds control characters
- THEN nothing is kept or started, and what was written stays to be corrected

#### Scenario: the operator writes to an agent
- WHEN the operator writes an answer or what a plan must change
- THEN Enter sends it, a paste sends nothing by itself, any part of it can be edited, and leaving keeps it until Dispatcher closes

### Requirement: Herdr triage visibility
The existing Dispatcher panel and terminal UI SHALL identify a live triage conversation by its verified HC child without changing legacy addressless holds.

#### Scenario: a healthy job advances or awaits approval
- WHEN a healthy job advances through preparation, collection and investigation or awaits mandatory approval
- THEN the panel shows preparation, collection or investigation as working and only mandatory approval as Needs you

#### Scenario: a job ends, including when a name is reused
- WHEN a job completes, fails, blocks or is cancelled, including when a name is reused
- THEN the view shows the true outcome without opening or controlling a replacement terminal

#### Scenario: the dispatcher launches a managed interactive assignment
- WHEN the dispatcher launches a managed interactive assignment
- THEN the task, issue and agent identify the clickable child under Dispatcher and the job view opens only its verified address, preserving legacy null-address reconciliation

### Requirement: Quiet triage notifications
Interactive triage SHALL avoid routine external notifications and duplicate alerts.

#### Scenario: an ordinary conversation
- WHEN a conversation progresses, raises ordinary uncertainties or completes
- THEN no Telegram alert is sent

#### Scenario: a decision or blocker recurs
- WHEN a genuine decision or unrecoverable blocker recurs in an enabled notification channel
- THEN at most one content-free alert for that event directs the operator to Herdr

### Requirement: Confined native Claude conversation
The interactive Claude route SHALL run a pinned native Claude Code session inside one disposable Apple Container guest.

#### Scenario: the pinned client receives a synthetic task and follow-up through an offline provider stand-in
- WHEN the pinned client receives a synthetic task and follow-up through an offline provider stand-in
- THEN it remembers the follow-up with only its own isolated subscription login, never imported credentials or the one-shot pilot

#### Scenario: an investigation starts
- WHEN an investigation starts
- THEN the client reports exactly the two triage tools, no built-in tool and no second process

#### Scenario: Claude's login, isolation or supervised connection cannot be demonstrated
- WHEN Claude's login, isolation or supervised connection cannot be demonstrated
- THEN the Claude route stays unavailable with a specific reason

### Requirement: Interactive guest isolation
The runner SHALL isolate each conversation from host authority and other guests independently of model cooperation.

#### Scenario: either guest tries to use host files or sockets, unrestricted networking, host or other-provider credentials, inherited skills, plugins, other MCP servers or delegation
- WHEN either guest tries to use host files or sockets, unrestricted networking, host or other-provider credentials, inherited skills, plugins, other MCP servers or delegation
- THEN the guest boundary denies it and trusts the pinned native client with its own separate guest login only

#### Scenario: an assignment ends and another guest starts
- WHEN an assignment ends and another guest starts
- THEN only its approved provider client and isolated sign-in state can carry over, never workspace or conversation state

### Requirement: Untrusted conversation input
The dispatcher SHALL restrict native terminal interactions to the approved investigation without conferring operator authority.

#### Scenario: the codeowner supplies context or redirects an investigation
- WHEN the codeowner supplies context or redirects an investigation inside the approved scope
- THEN the running conversation can use that input without expanding its permissions

#### Scenario: a shared terminal client injects input
- WHEN a shared terminal client injects input, native shortcuts, pasted commands or control sequences
- THEN no extra spending, new transmission outside the scope, capability change or unapproved disclosure follows from that input

#### Scenario: guest output tries to command the terminal
- WHEN guest output tries to spoof status, change the clipboard or inject terminal commands
- THEN only safe presentation reaches Herdr and trusted lifecycle signals remain host-owned

### Requirement: Interactive assignment settlement
The runtime SHALL account for the original guest and channel through proven termination even across disconnects and restarts.

#### Scenario: the viewer detaches and later returns
- WHEN the viewer detaches and later returns to a live terminal
- THEN the same native session continues without a second launch

#### Scenario: the assignment ends or its owning terminal closes
- WHEN the assignment completes, fails, is cancelled or its owning terminal closes
- THEN shutdown starts immediately and the exact reservation releases once only after proof of non-start or complete original guest and channel termination

#### Scenario: a supervisor or machine restarts with uncertain cleanup
- WHEN a supervisor or machine restarts with uncertain cleanup
- THEN the interrupted job retains its hold until reconciled without resuming or replaying the conversation
- AND the operator's open screen, and their next investigation, reconcile it by themselves as soon as the same proof holds

### Requirement: Separate interactive verification
The installed interactive path SHALL require one operator approval per private assignment without borrowing or spending legacy pilot proof, and SHALL offer a synthetic check that no assignment depends on.

#### Scenario: the operator completes a synthetic conversation
- WHEN the operator completes a synthetic conversation
- THEN it reports that the agent answered only after a proven shutdown, and it neither unlocks nor blocks any assignment

#### Scenario: a private assignment lacks guest restrictions, live consent or an eligibility the operator did not override
- WHEN a private assignment lacks guest restrictions, live consent or an eligibility the operator did not override
- THEN the guest receives no private evidence

#### Scenario: concurrent or restarted callers use the same approval
- WHEN concurrent or restarted callers use the same approval
- THEN at most one handoff sends anything

### Requirement: One conversation per agent
The runtime SHALL start a guest only while no other guest uses the same agent's sign-in.

#### Scenario: a conversation of that agent is still open
- WHEN another assignment of that agent is started, also past a limit
- THEN it is refused before its guest starts, says how to end the open one and keeps no slot

### Requirement: Legacy triage separation
The dispatcher SHALL preserve the existing one-shot and noninteractive interfaces under their original authority.

#### Scenario: existing commands and sessions are used
- WHEN existing preview, evidence-only, rehearsal, operator controls or ordinary manual sessions are used
- THEN their original behavior and authority are preserved without enabling a pilot

#### Scenario: a rehearsal runs from selection through shutdown
- WHEN a rehearsal runs from selection through shutdown against synthetic sources
- THEN its only result is one local proposal with no GitHub mutation, persistent issue backlog, automatic retry or scheduled work

#### Scenario: the legacy private pilot is reviewed
- WHEN the legacy private pilot is reviewed
- THEN it still needs its own exact packet approval and original confined Claude command, never an interactive scope grant

### Requirement: Connected interactive investigation
The dispatcher SHALL connect an approved native Claude or Pi investigation to its scoped evidence reader and validated local proposal without using terminal text as a control channel.

#### Scenario: the installed workflow runs either native guest against an offline peer and synthetic repositories under a simulated private assignment
- WHEN the installed workflow runs either native guest against an offline peer and synthetic repositories under a simulated private assignment
- THEN the guest can request a permitted read, receive its citation and finish with one proposal the operator can reopen after verified shutdown without copying anything by hand

#### Scenario: a request exceeds scope, the session ends or terminal text imitates a read or a final answer
- WHEN a request exceeds scope, the session ends or terminal text imitates a read or a final answer
- THEN no unauthorized evidence is served and no forged result is accepted as a completed investigation

### Requirement: Operator terminal approval
Dispatcher SHALL use the same explicit terminal review for checks, verification and private assignments in Herdr, a local shell and SSH by default.

#### Scenario: the operator answers a displayed request in Dispatcher or via agent-dispatcher approve in any of those ordinary foreground terminals
- WHEN the operator answers a displayed request in Dispatcher or via agent-dispatcher approve in any of those ordinary foreground terminals
- THEN one affirmative choice applies only to the displayed request without a desktop popup, special SSH mode or typed phrase

#### Scenario: the terminal has newline translation disabled
- WHEN the codeowner reads the request and types an answer followed by Return
- THEN the lines start at the left margin, Return submits one line, and review restores the terminal settings

#### Scenario: an agent process, background or unverified caller, redirected input, guest conversation, flag, configuration or issue text supplies an answer
- WHEN an agent process, background or unverified caller, redirected input, guest conversation, flag, configuration or issue text supplies an answer
- THEN the answer grants no authority

#### Scenario: the operator declines, cancels or leaves the request unanswered for the existing 300 seconds
- WHEN the operator declines, cancels or leaves the request unanswered for the existing 300 seconds
- THEN the request closes without a reusable decision

### Requirement: Pi handoff parity
The Pi check and private handoff SHALL judge the same guest evidence by the same personal subscription rule before sending anything.

#### Scenario: the mapped account matches apart from ASCII email case with a recognized personal plan or a missing plan explicitly confirmed for this attempt
- WHEN the mapped account matches apart from ASCII email case with a recognized personal plan or a missing plan explicitly confirmed for this attempt
- THEN the same identity evidence passes both paths without carrying consent between attempts

#### Scenario: the account is absent or conflicting, the sign-in expires too soon, billing conflicts or a missing plan lacks confirmation
- WHEN the account is absent or conflicting, the sign-in expires too soon, billing conflicts or a missing plan lacks confirmation
- THEN the refusal names the failed condition without exposing login data or sending anything

#### Scenario: a private guest definitively fails before the final authorized handoff
- WHEN a private guest definitively fails before the final authorized handoff
- THEN another attempt needs only a new operator approval

### Requirement: Transient collection failure
Only an already running interactive assignment SHALL tolerate a temporary collection failure within the original freshness deadline of matching eligible evidence without the operator's override.

#### Scenario: the newest collection failed before launch or before the first handoff and the operator has not overridden it
- WHEN the newest collection failed before launch or before the first handoff and the operator has not overridden it
- THEN the attempt cannot start transmitting even if an earlier reading remains fresh

#### Scenario: a collection fails without conflicting evidence during an eligible conversation
- WHEN a collection fails without conflicting evidence during an eligible conversation
- THEN the same conversation remains usable on the last valid reading only until its original expiry or earlier loss of eligibility

#### Scenario: a later successful matching observation arrives before expiry
- WHEN a later successful matching observation arrives before expiry
- THEN supervision evaluates the new reading without restarting the conversation

### Requirement: Approval on the run's own screen
Dispatcher SHALL show what a waiting run asks in a few words on that run's own screen and take the operator's answer there with one keypress.

#### Scenario: the operator opens a run that waits for its start
- WHEN the operator opens a run that waits for its start
- THEN its screen says which issue, what is read, to whom it is sent, what may change on GitHub and every limit the start goes past, and any part of the discussion that was not read, with the whole request one press away, and nothing is answered by reading it

#### Scenario: the operator approves or refuses there
- WHEN the operator presses Approve and start, or Don't start
- THEN the answer counts only for the assignment, issue, agent and limits that were shown, and only from the operator's own foreground terminal

#### Scenario: the request changed, or it is not the displayed run's
- WHEN the request changed since it was read, or names another run, issue or agent
- THEN nothing is approved, and the new request is read first or answered in full on the terminal

#### Scenario: Enter is pressed twice while the screen opens
- WHEN the Enter that opened the screen is repeated at once
- THEN it neither approves a start nor settles a result

#### Scenario: a limit has no words of its own
- WHEN a start goes past a limit that Dispatcher has no plain words for
- THEN the limit is shown as the runtime named it, and none is left out

### Requirement: Only a plan with a decision alerts
A whole plan SHALL be urgent only while it holds a decision for the operator. Without one it is ready for them.

#### Scenario: S1
- WHEN a plan is whole and asks nothing, with no concern open
- THEN it is listed as ready, and the screen reports itself as done for it, not as blocked

#### Scenario: S2
- WHEN a whole plan has a question without an answer, a call of the owner that it could not ask, an open concern, or a card or board that cannot be read
- THEN the screen reports itself as blocked

#### Scenario: S3
- WHEN the operator answers the last question of a plan, and nothing else of S2 is left
- THEN the screen at once no longer reports itself as blocked for it, nor as done

#### Scenario: S4
- WHEN a plan with a decision is being planned again
- THEN the screen does not report itself as blocked for it, unless that ends without a new plan

### Requirement: Live Dispatcher assignment feed
The installed Dispatcher SHALL supply its existing Herdr panel and terminal UI with the actual assignment's phase and verified child identity.

#### Scenario: a real launch from Dispatcher or another managed shell reaches operator review
- WHEN a real launch from Dispatcher or another managed shell reaches operator review
- THEN the existing Dispatcher lists one pending assignment for the actual child instead of a generic releasable hold

#### Scenario: the approved job begins collecting or investigating
- WHEN the approved job begins collecting or investigating
- THEN its row shows working with the selected provider and issue rather than Needs you

#### Scenario: a job finishes, is blocked, fails or is cancelled
- WHEN a job finishes, is blocked, fails or is cancelled
- THEN the same row reports the observed outcome without treating an uncertain shutdown as a released slot

### Requirement: Start and review in Dispatcher
Dispatcher SHALL let the operator start and review a check or the eligible queue candidate with Claude or Pi inside the existing Herdr interface.

#### Scenario: the operator starts a synthetic check
- WHEN the operator starts a synthetic check
- THEN its in-app review identifies the fixed Enter follow-up and how to finish rather than inviting free typing

#### Scenario: the operator selects Claude or Pi under Investigate for the displayed issue
- WHEN the operator selects Claude or Pi under Investigate for the displayed issue
- THEN that keypress approves that one run on that agent, which starts without a review and keeps what was approved in its terminal

#### Scenario: the operator opens Investigate and has not chosen an agent
- WHEN the operator opens Investigate and has not chosen an agent
- THEN the agent actions sit together with the provider or reason for review on the right, and nothing is approved

#### Scenario: the cursor moves between investigation actions
- WHEN the operator highlights an agent for the queue issue, an issue they picked or a repeat investigation
- THEN a pinned preview identifies the issue, provider, data shared and possible GitHub edits or review, including the personal ChatGPT requirement for Pi
- AND it says whether Enter approves one run or only requests review; a direct start requires the matching preview to have fit on screen

#### Scenario: a limit holds the chosen run, or its choice cannot be answered
- WHEN a limit holds the chosen run by the time it asks, or Dispatcher closed or could not answer for it
- THEN the run waits for the operator's approval, and its screen comes up by itself while the operator is still where they started it

#### Scenario: a run was started by a command or by anyone but the operator in Dispatcher
- WHEN a run was started by a command or by anyone but the operator in Dispatcher
- THEN no earlier choice approves it, and it waits for the operator's approval

#### Scenario: the candidate or request is no longer the one displayed
- WHEN the candidate or request is no longer the one displayed
- THEN the action cannot silently target another assignment

### Requirement: Open an issue on GitHub
Every screen about one issue SHALL open that issue on GitHub: a triage run, a plan, a build and an issue of the list.

#### Scenario: S1
- WHEN the operator chooses Open on GitHub
- THEN the issue opens in the browser of the Mac that runs Dispatcher, and its address or the reason it did not open is shown

#### Scenario: S2
- WHEN the run is a check on synthetic data
- THEN nothing is offered to open

#### Scenario: S3
- WHEN a screen has no other action yet, or another failure stands on it
- THEN Enter opens nothing until the operator moves to Open on GitHub, an action that comes later is selected first, and opening the issue keeps that failure in sight

### Requirement: Triaged issues in line for a plan
The main screen SHALL list the issues that can be planned next, those with the least effort first and the oldest first among equals, without asking for the operator's attention.

#### Scenario: S1
- WHEN more than three issues can be planned
- THEN three are shown with how many more there are, and each opens the issue

#### Scenario: S2
- WHEN a plan of the issue starts, or something about it already asks for the operator
- THEN it leaves the line

#### Scenario: S3
- WHEN an issue is ready to build and has no plan here
- THEN it can be planned, since a build needs a plan, and one whose work is done is offered none

### Requirement: Explain what waits
Every triage, plan, build and issue that needs the operator SHALL offer an agent that explains it in plain words, from that screen and what the run keeps, and that changes neither.

#### Scenario: S1
- WHEN the operator chooses Explain
- THEN the agent's own session opens, with the screen as they saw it, and choosing it again for the same question opens the same session until it is closed

#### Scenario: S2
- WHEN another question is explained
- THEN the session before it ends, and what was laid out for any that is over is removed

#### Scenario: S3
- WHEN nothing waits for the operator, or the repository has no place for the agent
- THEN nothing is offered

#### Scenario: S4
- WHEN a session opens
- THEN the screen it was chosen on is noted on this Mac alone, so that the screens that need it can be made clearer

#### Scenario: S5
- WHEN the operator left the screen before the session opened
- THEN they stay where they are

### Requirement: Plans driven outside Dispatcher
A plan that the operator drives themselves SHALL say on its screen what they can do about what it waits for, and open what they need for it.

#### Scenario: S1
- WHEN its driver stopped and each ticket that is not done waits for its merge
- THEN it is ready for the operator, not urgent

#### Scenario: S2
- WHEN it is listed as waiting for the operator and they open it
- THEN its screen says what to do, and offers its lead's own session while that is known to be open, each pull request to merge, and Explain

#### Scenario: S3
- WHEN GitHub says that a pull request was merged, was closed, conflicts or fails its checks, or that it starts by asking not to be merged yet
- THEN the plan's screen says so, and asks for a merge only where one can be made

#### Scenario: S4
- WHEN GitHub does not answer about a pull request
- THEN the plan's screen says that too

### Requirement: Choose any open issue
Dispatcher SHALL let the operator choose any open issue of the configured repositories, whatever its state, and start what can be done with it.

#### Scenario: S1
- WHEN the operator presses `i`, or opens the list from the Investigate menu or the triage screen
- THEN each open issue is listed with its repository, grouped by Decide now, Review before build, Independent or Unassessed, and its workflow state remains visible on selection
- AND Tab filters by repository and Ctrl+F by attention, while typing narrows by number, title, label, type, Effort, attention or state with exact numbers first and titles before metadata

#### Scenario: a selection moves while the picker is open
- WHEN the operator moves through the list or a refresh changes its order
- THEN the selected repository and issue number determine the preview, below on a phone and alongside on wide terminals, with no reads on a keypress
- AND it shows type, Effort, impact, attention and the Next step or an excerpt from the report from the same snapshot, without guessing independence or previewing a replacement for a vanished row

#### Scenario: a published decision is opened from the picker
- WHEN the selected issue still needs a decision and its latest local proposal has a pending published question
- THEN its card offers the existing Answer and continue and local dismissal actions, never automatic application, and only the proposal for that repository and issue can be read

#### Scenario: S2
- WHEN the operator chooses an issue
- THEN Dispatcher shows what it says, with its Next step a sentence to a line, one over 320 characters cut to three sentences and said to be longer on GitHub, and offers to investigate it with each prepared agent, under the same approval and limits as the next issue, and to plan it where it is ready to plan and planning has a place
- AND a plan started there gets the newest triage result kept for that issue

#### Scenario: opened from the main screen
- WHEN the operator opens the next issue, or one that waits for their decision, from the main screen
- THEN the same card opens at once and reads the issue meanwhile, offers no agent until it was read, takes no Enter from before that as a start, and says so when it could not be read or is no longer open

#### Scenario: S3
- WHEN the chosen issue has a status past triage or is paused
- THEN it can be investigated, and what the agent proposes changes the issue only by the operator's word

#### Scenario: S4
- WHEN anything but the operator's choice in this list or on an issue's card, their answer to a run or their word to investigate again names an issue
- THEN only the queue's pick, or an issue that waits for triage and was investigated before, is accepted

#### Scenario: S5
- WHEN `agent-dispatcher tui --pick` runs, as in a Herdr popup
- THEN it reads the issues once without scanning projects, shows only this list, closes once every run started from it is approved or its plan is under way, and otherwise stays to say what is left

#### Scenario: reopening the list
- WHEN the operator reopens the list in the same workspace
- THEN they can search the previous rows while GitHub refreshes, but cannot open one until the read succeeds, and a vanished selection is never replaced by another issue

### Requirement: Agent menus
Dispatcher SHALL list the agents of an action under that action.

#### Scenario: the operator opens Investigate
- WHEN the operator opens Investigate
- THEN it lists the agents whose guest was prepared and no other, and folds back to the action

#### Scenario: the terminal screen runs without its debug option
- WHEN the terminal screen runs without its debug option
- THEN it offers no readiness check

### Requirement: Operate one investigation in Herdr
Dispatcher SHALL let the codeowner open, stop and revisit their assignment without terminal IDs or manual reconciliation.

#### Scenario: the codeowner opens a live job after leaving the view
- WHEN the codeowner opens a live job after leaving the view
- THEN only its verified conversation can receive in-scope input without a second launch

#### Scenario: the codeowner opens or resizes the conversation in a window of another size
- WHEN the codeowner opens or resizes the conversation in a window of another size
- THEN the agent draws its whole screen anew for that window

#### Scenario: the codeowner chooses Stop on the live assignment
- WHEN the codeowner chooses Stop on the live assignment
- THEN the original supervised cancellation path runs instead of legacy release or a name-based action

#### Scenario: the codeowner opens a completed job after guest shutdown
- WHEN the codeowner opens a completed job after guest shutdown
- THEN Dispatcher shows the retained recommendation with citations, next step and any gaps without launching another guest

### Requirement: Attended Pi delivery
The codeowner SHALL assess the installed workflow on one separately approved read-only issue after verifying the final Pi build.

#### Scenario: the codeowner exercises the final installed check in Herdr on their phone under ordinary eligibility
- WHEN the codeowner exercises the final installed check in Herdr on their phone under ordinary eligibility
- THEN they can verify the actual native follow-up after cleanup without leaving Herdr

#### Scenario: the codeowner separately approves one eligible private issue on that build
- WHEN the codeowner separately approves one eligible private issue on that build
- THEN they can return to a useful recommendation grounded in cited evidence without answering routine questions

#### Scenario: the codeowner checks the completed trial
- WHEN the codeowner checks the completed trial
- THEN the recorded outcome confirms no GitHub mutation, running guest or remaining reservation for that assignment

### Requirement: Operator override
Dispatcher SHALL let the operator run one displayed assignment past any limit that holds it.

#### Scenario: a quota, reserve, stale or missing reading, pause or capacity limit holds a start the operator asked for
- WHEN a quota, reserve, stale or missing reading, pause or capacity limit holds a start the operator asked for
- THEN Dispatcher names each limit that holds it and offers an exception for that run only, which the operator approves before anything is sent

#### Scenario: the operator accepts running anyway in their own terminal
- WHEN the operator accepts running anyway in their own terminal
- THEN that one assignment starts and the limits it named do not end it

#### Scenario: an agent, a guest, a script, a schedule or redirected input asks to run anyway
- WHEN an agent, a guest, a script, a schedule or redirected input asks to run anyway
- THEN the limits still hold

### Requirement: Operator override lifetime
An override SHALL cover one assignment and leave the operator in control of it.

#### Scenario: the operator pauses or stops during an assignment that runs past a limit
- WHEN the operator pauses or stops during an assignment that runs past a limit
- THEN that assignment ends with verified shutdown

#### Scenario: the next assignment starts after one that ran past a limit
- WHEN the next assignment starts after one that ran past a limit
- THEN every limit applies to it again

#### Scenario: the operator reads the status of an assignment that ran past a limit
- WHEN the operator reads the status of an assignment that ran past a limit
- THEN it names the limits that were passed

### Requirement: Approved source is readable
Dispatcher SHALL hold every revision it asks the operator to approve before it asks.

#### Scenario: a published revision is missing from the local checkout
- WHEN a published revision or any of its files is missing from the local checkout
- THEN it is fetched before the review without changing the checkout's branch or files

#### Scenario: a revision cannot be fetched
- WHEN a revision or any of its files cannot be fetched
- THEN no approval is asked for and the refusal names the repository

### Requirement: Project rules in triage
An investigation SHALL start from the project's own published instructions and the issue's current labels.

#### Scenario: the workspace's repository publishes an AGENTS.md
- WHEN the workspace's repository publishes an AGENTS.md
- THEN the task names it as the project's rules and gives the issue's current labels

#### Scenario: the workspace's repository publishes no AGENTS.md
- WHEN the workspace's repository publishes no AGENTS.md
- THEN the task says the project has no published rules and the investigation still runs

### Requirement: Search coverage
A source search SHALL reach as many permitted files as its limits allow.

#### Scenario: the permitted files hold more bytes than one search may read
- WHEN the permitted files hold more bytes than one search may read
- THEN the files the request names are read first and then the smallest

### Requirement: Claude guest setup
The operator SHALL be able to prepare and sign in Claude's guest with the same steps as Pi's.

#### Scenario: the operator prepares the guest with a published Claude Code release
- WHEN the operator prepares the guest with a published Claude Code release
- THEN only that release is installed in Claude's own volumes

#### Scenario: the operator signs the guest in at their own terminal
- WHEN the operator signs the guest in at their own terminal
- THEN the Claude route becomes available without reading a login of the Mac

### Requirement: Guest client versions
The operator SHALL choose which published release of its client each interactive guest runs, without a new build.

#### Scenario: a publisher offers a newer version than a guest runs
- WHEN a publisher offers a newer version than a guest runs
- THEN Dispatcher offers its update and nothing is installed until the operator chooses it

#### Scenario: the operator installs a release, by its version or the newest
- WHEN the operator installs a release, by its version or the newest
- THEN it is installed only with the checksum its publisher lists, and every later guest of that agent must hold it

#### Scenario: a release cannot be proven or an assignment may be using the client
- WHEN a release cannot be fetched or proven, or an assignment may be using the client
- THEN the installed client stays and the refusal says what to do

### Requirement: Provider parity
Claude and Pi SHALL offer the same interactive triage workflow.

#### Scenario: the readiness check, a permitted read, a refused read, a proposal, a stop or an override runs on either route
- WHEN the readiness check, a permitted read, a refused read, a proposal, a stop or an override runs on either route
- THEN the outcome the operator sees is the same on both

#### Scenario: one route is unavailable
- WHEN one route is unavailable
- THEN the other stays usable and nothing falls back to it by itself

### Requirement: One start at a time
Dispatcher SHALL open one assignment for one request to start.

#### Scenario: the operator presses Enter again before the first assignment is listed
- WHEN the operator presses Enter again before the first assignment is listed
- THEN nothing else starts and pausing stays possible

### Requirement: Agent's plan checked on the host
A plan that an agent hands in SHALL be accepted only when the orchestrator's plan checker takes it against the published spec and its brief gives the reasoning for every decision.

#### Scenario: S1
- WHEN a decision of the brief's log lacks what it rejected, why, or its source
- THEN the plan is refused with the id of that decision and the form to write it in

#### Scenario: S2
- WHEN no ticket satisfies a scenario, or the brief leaves out a scenario or a ticket
- THEN the plan is refused with their ids

#### Scenario: S3
- WHEN a plan carries an approval of its own
- THEN it is refused, because only the owner approves a plan

### Requirement: Team in sight of the operator
Every agent of a run SHALL be able to tell the operator what it does, what it decided and why, what concerns it and what only the operator can settle.

#### Scenario: S1
- WHEN an agent of the run tells its state, a decision, a concern or a pull request in plain, whole and bounded text
- THEN the run's board holds the latest of each, and refuses anything else with what to correct

#### Scenario: S2
- WHEN an agent asks the operator a question
- THEN it waits under that run until the operator answers, and the agent then reads that answer

#### Scenario: S3
- WHEN an agent changes the words of a question it already asked
- THEN the change is refused, so an answer always belongs to the question that was read

#### Scenario: S4
- WHEN a question gets a second answer, at once or later
- THEN the first one stays and the second is refused

#### Scenario: S5
- WHEN an agent of the operator's, outside every run, answers what a build asks
- THEN the answer is kept only while the operator's own file lets agents answer, it begins by saying that it is from an agent, and it never counts where only a clear yes of the operator does
- AND no agent of a run answers, and what a plan asks waits for the operator

### Requirement: Team drawn in Dispatcher
Dispatcher SHALL show the team of a run under that run, and take the operator's answer to what one of its agents asks without ending the run.

#### Scenario: S1
- WHEN a run goes on and its agents told what they do
- THEN each agent stands on the run's card with its state, and one line leads to the decisions with their reasoning, the concerns and the pull requests

#### Scenario: S2
- WHEN an agent of a running team waits for an answer
- THEN the question stands under Needs you, with what the agent recommends and why

#### Scenario: S3
- WHEN the operator answers it
- THEN the answer is kept for that agent, and nothing is started

### Requirement: A decision written down with its plan
A new text for the plans repository that the owner's approval of a plan settles SHALL be in the plan's own pull request, so that no step of the build is left to the owner for it.

#### Scenario: S1
- WHEN the planner leaves such a text in the plan's `records` folder
- THEN the plan's screen names it, its brief holds it whole, and approving the plan merges it at its path

#### Scenario: S2
- WHEN it is no plain Markdown, may hold a secret, is what agents obey, exists already on the default branch, or is where plans stand
- THEN the plan is refused with why, and it is looked at again before it is published

#### Scenario: S3
- WHEN the plan gets no pull request, or the plans repository is public
- THEN the text is refused, and stays a step of the owner's

#### Scenario: S4
- WHEN a plan is sent back and no longer has the text
- THEN it leaves the pull request too, also where the run was stopped in between

#### Scenario: S5
- WHEN the plan is approved and its pull request cannot be merged
- THEN the build stops before anything is built and says why, and going on tries it again

### Requirement: A plan by a team of agents
A run SHALL plan one issue without a person present and end with a whole plan that waits for the owner, or with why there is none.

#### Scenario: S1
- WHEN the operator starts a plan for an issue whose repository has a place for planning
- THEN a lead agent works on copies of what is published, with the planning skill as it is published now, and the run records the revision of each

#### Scenario: S2
- WHEN the lead ends with a plan that is not whole
- THEN the reason goes back to the same conversation, and after four attempts the run fails with it

#### Scenario: S3
- WHEN the plan is whole
- THEN an agent that cannot write to it reads it, its concerns stand beside the plan, and the plan waits for the owner unapproved

#### Scenario: S4
- WHEN the lead finds no safe option
- THEN its question waits for the owner, and the same conversation goes on with the answer

#### Scenario: S5
- WHEN planning has no place, another plan is being written, or nobody is at the terminal
- THEN nothing starts

#### Scenario: S6
- WHEN the reviewer reads the plan
- THEN it reads the very texts that were checked and are kept, whatever an agent writes afterwards

#### Scenario: S7
- WHEN a turn ends, takes too long, or the run is stopped
- THEN every agent it started is ended, and the run says what happened

### Requirement: Every step in the agent's own session
A step that Dispatcher starts SHALL show its agent's own interactive session in its terminal, never a report of a hidden one, with Claude as with Pi.

#### Scenario: S1
- WHEN a plan is written
- THEN its leader's session is open on the run's terminal from the start until the plan waits for the owner, also while a question waits for them or the plan is reviewed; the reviewer has a terminal of its own under it, open from the review until then, and so has each agent the leader starts

#### Scenario: S2
- WHEN the operator types into one of these sessions, or interrupts it
- THEN what it answers them is taken for no result, and it is reminded of what was asked only once they have been silent for a minute

#### Scenario: S3
- WHEN the leader of a plan ends its turn while an agent it started still works
- THEN it is not reminded, since the runtime wakes it with that one's report; once its plan is kept, every agent it started is ended, and the reviewer is not

#### Scenario: S4
- WHEN a run is started from a terminal
- THEN its terminal stands under that one in Herdr, leads agents of its own, says there whether it works, waits for the operator or is over, and goes on when the other one ends

#### Scenario: S5
- WHEN the model of a session fails for good, or nothing begins in it
- THEN the run says so

#### Scenario: S6
- WHEN Pi has no login on this Mac for the models that plan and build
- THEN nothing starts, and the refusal names the command that signs it in

#### Scenario: S7
- WHEN the operator chooses an agent that is at work, a step of a build that has begun, or the terminal of a run
- THEN that session itself opens in place of the screen, with its colours and its keys and in the size of the window, and one key leads back while the agent goes on; an agent that has finished meanwhile is said to have

#### Scenario: S8
- WHEN a build goes on
- THEN its leader's session is open on the run's terminal from the start to the end, also while a question waits for the owner; the drive has a terminal of its own under the leader's, and the agents of the steps stand under the drive's

#### Scenario: S9
- WHEN the session of a leader or a reviewer ends before its run
- THEN it is opened once more in the same conversation and asked again; if that one ends too before it handed in, the run stops with the reason, and Go on opens it again; a conversation of an earlier run that cannot be opened is replaced by a new one with the whole task

#### Scenario: S10
- WHEN a run asks something of its leader or reviewer
- THEN it is typed as one line, never into a line that somebody is writing, and answered with `hand_in`; a line that never arrives is typed again, an answer about something else goes back, and one that ends its turn without handing in is reminded; after three times the run stops and says so

#### Scenario: S11
- WHEN the model of a leader or a reviewer stops with an error, or its terminal stands at a prompt of its own
- THEN its client has five minutes to go on by itself before the run stops with that error, or the screen says that the terminal may ask something, and the run goes on once that is answered

### Requirement: Plans drawn in Dispatcher
The screen SHALL show each plan a team writes with its team, its questions and its decisions, and offer what the operator can do with it.

#### Scenario: S1
- WHEN a plan is being written
- THEN its row shows how far it is, its card each agent and what it does, and a question it asks is urgent and leads to its card too

#### Scenario: S2
- WHEN a plan is whole
- THEN it waits under Ready for you, or under Needs you while something is left to decide, and the operator reads it, its decisions and its concerns there

#### Scenario: S3
- WHEN a triaged issue is opened and planning has a place
- THEN the operator can have it planned with Claude or with Pi, one plan at a time

#### Scenario: S4
- WHEN a plan is no longer wanted
- THEN the operator stops it while it goes on, and once it is over lets it go on or sets it aside

#### Scenario: S5
- WHEN the operator sends a whole plan back and says what must be different
- THEN another run goes on with those words, that plan and what is open about it, and the old plan is set aside once the new one is whole, and not built meanwhile; nothing is sent back without words, or while the plan has a build

### Requirement: A plan is read in seconds
A plan that waits SHALL open with what changes for people, one case before and after, and at most five questions, each with an example and the answer that is planned, in words that need neither the plan nor the code.

#### Scenario: S1
- WHEN the card of a plan is too long, asks too much, holds a number of the plan or what looks like a file or code
- THEN it goes back to its planner, and a whole plan is still shown without it after the last try

#### Scenario: S2
- WHEN the operator picks an answer, or writes one
- THEN it is kept, the next question is shown, and nothing is built or sent back by it; a plan that has a build or is planned again takes no answer

#### Scenario: S3
- WHEN an answer differs from the plan, or an older Dispatcher left a concern that nobody tried to settle
- THEN sending the plan back stands first, with the answers as its text, and a build says that it leaves them out

#### Scenario: S4
- WHEN the reviewer raises what people who use the product would notice
- THEN it can ask the operator beside the plan's own questions, under its own name

### Requirement: Concerns settled before the owner reads the plan
The reviewer SHALL say of each thing it raises whether it stops the plan, needs a choice of the owner or is a note. What stops the plan SHALL be settled once by the planner before the plan waits, and what is still open SHALL be in the brief with the notes, for the agents that build the plan and those that review the work.

#### Scenario: S1
- WHEN the reviewer raised what stops the plan, or did not say how much it weighs
- THEN the planner settles them or says why not, in the same conversation, and the reviewer, which cannot change the plan, says of each whether it is settled

#### Scenario: S2
- WHEN a concern is not settled, or nobody could say so
- THEN the brief names it before its decisions, and the owner reads in one line how many are open

#### Scenario: S3
- WHEN the round fails, or leaves a plan that is not whole, has no card or lost a decision
- THEN the plan stays as the reviewer read it, and waits for the owner

#### Scenario: S4
- WHEN a concern needs a choice of the owner
- THEN they are asked, and the planner does not settle it for them

#### Scenario: S5
- WHEN the reviewer raised nothing but notes
- THEN the plan waits for the owner without another round, the notes are in the brief, and none of them counts as open

### Requirement: A plan sent back goes on where it was
A plan that is sent back SHALL go on in the conversations of the agents that wrote and read it, where they left their work.

#### Scenario: S1
- WHEN the owner sends a plan back
- THEN the same conversations open at the same paths, with the owner's words and what is still open, and only what these need is changed

#### Scenario: S2
- WHEN a conversation is gone or cannot be opened
- THEN that agent begins anew, with the plan and the owner's words

#### Scenario: S3
- WHEN a build that was stopped goes on
- THEN the agent that leads it does so in its own conversation

#### Scenario: S4
- WHEN the operator lets a plan go on that failed, was stopped or lost its terminal
- THEN the same run goes on in the conversations of its agents, with the plan and the card as far as they were written, and its reviewer reads the plan as it is then

#### Scenario: S5
- WHEN that plan had asked the owner something
- THEN its planner is told the answer, or asks again what it still needs

### Requirement: A triage is read in seconds
A triage that is done SHALL open with the problem in one sentence, one case today and after, who it affects and how sure it is, and at most three questions that only the operator can decide, in words that need neither the issue nor the code.

#### Scenario: S1
- WHEN the card of a triage is too long, asks too much or holds what looks like a file or code
- THEN it goes back to its agent twice, and then the proposal is kept without it

#### Scenario: S2
- WHEN the operator answers one of its questions
- THEN the answer is kept, changes nothing on GitHub by itself, and is given to the next triage and the next plan of that issue as the owner's word

#### Scenario: S3
- WHEN a plan of the issue was started since
- THEN its questions take no answer there, and the screen says where to give one

#### Scenario: S4
- WHEN an agent hands in a Next step over 320 characters
- THEN it goes back twice, to be said in three short sentences: what to do, who does it and the check that proves it done
- AND it is kept as it is after that, or when the session ends, because the investigation is worth more
- AND the screen of a finished triage shows it, whether or not the proposal has a card

### Requirement: A build is read in seconds
A build SHALL open with what it changes for people and how far each step is, by a plain name, and once it is done with what was checked and what a merge does. Its pull request SHALL have the title its planner wrote for it, as a Conventional Commit, and say what changed, why, what is not in it and how it was checked.

#### Scenario: S1
- WHEN a build goes on
- THEN its steps are shown by the names its plan gave them, with whether it needs the operator

#### Scenario: S2
- WHEN a build is done
- THEN it says which steps are in or left out, what another agent found and whether GitHub's tests passed, each as the orchestrator kept it

#### Scenario: S3
- WHEN a step is its owner's to do
- THEN they are asked whether they have done it, only a clear answer counts, other words are answered with why no agent can do it here, the build goes on without a step they leave to themselves, and the screen and the pull request say so

#### Scenario: S4
- WHEN the owner has merged the pull request, or a plan was built
- THEN it says so and waits for them no more

### Requirement: A question is read in seconds
What an agent asks while it plans or builds SHALL be shown with an example first and two or three answers, the suggested one first, in words that need neither the plan nor the code.

#### Scenario: S1
- WHEN a question cannot be followed that way
- THEN it goes back to its agent twice, and is then asked as it is

#### Scenario: S2
- WHEN the operator picks an answer, or writes one
- THEN the same run goes on with it, and one that is over says that it was not sent

### Requirement: Plans and status on GitHub
Where an issue's repository has the label `status:plan-review` and its plans are in a private repository on GitHub, the Dispatcher SHALL show each plan as one pull request there and keep the issue's status label true to its newest run.

#### Scenario: S1
- WHEN a plan is whole
- THEN its brief, its tickets and what the operator decides by are in one pull request, and a plan sent back goes on in the same one

#### Scenario: S2
- WHEN the operator approves a plan
- THEN its pull request is merged as they saw it, and one that was changed on GitHub since is not

#### Scenario: S3
- WHEN a plan or a build starts, ends or is set aside
- THEN the issue has the one status label that is true of it, unless it is closed or waits to be verified
- AND setting a run aside changes no label that a person gave, nor that of a build that is done

#### Scenario: S4
- WHEN GitHub refuses any of it, or the plans repository is public
- THEN the plan and the build go on, and the screen says what is missing

#### Scenario: S5
- WHEN an agent's words name a person or an issue
- THEN nobody is notified and nothing is linked or closed by them

### Requirement: Prompts marked until they are validated
Every prompt of the agents that plan and build SHALL say in its first line whether live runs with real agents were evaluated for it, and count as unvalidated until then.

#### Scenario: S1
- WHEN a prompt is new, has no mark, or changed after it was validated
- THEN it is unvalidated

#### Scenario: S2
- WHEN a plan or a build began with an unvalidated prompt, or a build with a plan that did
- THEN its card says so, and so does the pull request of the build, also once the prompt is validated

#### Scenario: S3
- WHEN an agent is given its prompt
- THEN the mark is not part of it

### Requirement: A plan built by a team of agents
A run SHALL build one approved plan without a person present, in the plan's place, and end with one pull request to the default branch that waits for the owner, or with why there is none. It SHALL never merge into the default branch.

#### Scenario: S1
- WHEN the operator approves a plan that waits for them
- THEN that very plan is approved for the orchestrator, whose driver builds it on a copy of what is published now; a plan has one build, and one build runs at a time

#### Scenario: S2
- WHEN the plan is one small ticket
- THEN its reviewed pull request with passing checks goes to the default branch and waits for the owner

#### Scenario: S3
- WHEN the plan is anything larger
- THEN each ticket's pull request goes into a trunk of the run's own, is merged there once it is reviewed and its checks pass, and one pull request then takes the trunk to the default branch
- AND a trunk that an earlier build left is moved up to the default branch and used where that branch holds all of it, and is left alone, with the reason, where it holds other work

#### Scenario: S4
- WHEN a pull request goes anywhere but into the run's own trunk, or its commit is not the reviewed one
- THEN the run does not merge it, whatever asks for it

#### Scenario: S5
- WHEN a ticket cannot go on by itself
- THEN an agent that can change nothing of the run, and reach none of its agents, decides with a reason that stands on the board and in the pull request; it asks the owner where no action is safe, and only a clear yes of the owner leaves a ticket out

#### Scenario: S9
- WHEN GitHub does not answer, or a due merge waits for a conflict to be solved
- THEN the build waits, and ends only when that merge stays due for half an hour

#### Scenario: S6
- WHEN a ticket is a person's
- THEN the run asks them for it, notes their answer, and goes on

#### Scenario: S7
- WHEN a build failed, was stopped, or its terminal vanished
- THEN its agents are ended, what it did is kept, and the operator can let it go on from there, also when only its last step is left
- AND where nothing is built yet and the default branch has moved, it goes on from a new copy of what is published now; a commit, a changed file, a pull request or a step that is over counts as built

#### Scenario: S8
- WHEN a ticket's checkout is set up
- THEN the repository's own setup runs in the sandbox, where it can choose which files are checked out and change nothing else of Git's settings; one that failed or was cut short starts no agent

#### Scenario: S10
- WHEN a check of the repository's settings begins by setting `PATH`, which Claude never runs unasked
- THEN the agents are told that check without it, for the sandbox finds the programs already

#### Scenario: S11
- WHEN an earlier run left copies, which can take minutes to remove
- THEN the press that starts a run does not wait for that; the run removes them in its own terminal, and says so

### Requirement: A finished build made ready to merge
A build whose pull request waits SHALL be brought up to date with the default branch only when its owner asks for it, and SHALL never be merged into that branch. A move of the default branch alone starts nothing.

#### Scenario: S1
- WHEN GitHub says that the pull request conflicts with the default branch
- THEN the build says so where it waits, without a test or an agent

#### Scenario: S2
- WHEN the owner asks for it and both sides fit together
- THEN the merge is made and pushed without an agent, and the build waits again once GitHub's tests are over; it says whether they passed, failed, or none ran

#### Scenario: S3
- WHEN both sides changed the same place, or GitHub's tests fail on what fits as text and did not fail before
- THEN one agent solves it in the sandbox, another one that can change nothing checks it, and only what that one passed is pushed; where both sides cannot be kept, the owner is asked

#### Scenario: S4
- WHEN it cannot be solved, is stopped, or its terminal vanishes
- THEN nothing unchecked was pushed, and the pull request waits for its owner as before, with why

#### Scenario: S5
- WHEN somebody else pushed to that branch, or the pull request was closed, also while it was solved, or it comes from a protected branch or goes elsewhere
- THEN nothing is pushed, and never by force

### Requirement: An issue followed after the merge
Once its owner merged what was built, the Dispatcher SHALL follow the issue until somebody saw that it works, as far as the rules published beside the plans allow it, and SHALL never touch production.

#### Scenario: S1
- WHEN those rules do not have this permission, or none are published, or an agent's session has the screen open
- THEN nothing is changed on GitHub

#### Scenario: S2
- WHEN the pull request was merged
- THEN the issue moves to `status:verify`, and the build says whether GitHub reports the deployments of the merge as live and what is left to check

#### Scenario: S3
- WHEN a step of the plan was left out or left open
- THEN it gets one issue where the fix belongs, with a link to the issue it comes from, unless one there covers it already; one that only may cover it is named in the new one
- AND a step that cannot be filed says why, stops nothing else, and is tried again, for a week also after the build was set aside or the issue closed
- AND no private plan is told in the public repository of another; a public issue says no more of it than the pull request does

#### Scenario: S4
- WHEN the merge is live
- THEN it waits under Ready for you, and only the owner's press closes the issue, with their own words of what they saw or the whole proof of a check on it once

### Requirement: A merged change checked where people use it
Once a merge is live, an agent that did not build it SHALL say whether each thing its issue asked for works, by running that version with made-up data and without a login or a way to production. What it cannot prove SHALL stay the owner's.

#### Scenario: S1
- WHEN a merge is live, the published rules allow it, its repository says how it is checked, and no limit, pause or other build holds it
- THEN one check starts by itself, once for that merge; where something holds it, the build says what

#### Scenario: S2
- WHEN the repository has no page that says how it is checked
- THEN no check starts, and the owner is asked to look, as without one

#### Scenario: S3
- WHEN the owner starts one, also for a build they set aside
- THEN neither the published rule nor a limit holds it, and what an earlier check saw no longer counts
- AND one that GitHub says is not live is refused

#### Scenario: S4
- WHEN the agent hands in what it saw
- THEN each thing the issue asked for, or its plan where the issue does not say, has one result with its proof; anything missing, unclear or that may hold a secret is given back

#### Scenario: S5
- WHEN all of it works
- THEN the owner closes the issue with one press and the proof on it; without a press only where its instructions were marked as judged on live runs when it began
- AND where the issue asks for something else by then, that proof does not close it

#### Scenario: S6
- WHEN something could not be told
- THEN it waits under Ready for you with only that part and why, and the owner's own words close the issue

#### Scenario: S7
- WHEN something does not work
- THEN it is urgent, and one press puts the proof on the issue, takes its status away so that triage begins again, and sets the build aside

#### Scenario: S8
- WHEN a check fails, is stopped or loses its terminal
- THEN the build is as merged as before, says that the check did not finish, and can be checked again

### Requirement: No agent waits at a question about the run's own copy
The Dispatcher SHALL answer Claude's question whether a repository is trusted for the copies a started run makes, and for no other folder.

#### Scenario: S1
- WHEN a run that Claude plans or builds has made its copies
- THEN they are trusted before an agent starts in them, in the file where Claude keeps that, and nothing else in it changes

#### Scenario: S2
- WHEN Claude writes that file at the same time, or it cannot be read
- THEN the run waits for it, or says so, and leaves the file as it is

### Requirement: Builds drawn in Dispatcher
The screen SHALL show each build as it shows a plan, with its tickets and pull requests, and offer what the operator can do with it.

#### Scenario: S1
- WHEN a plan waits for the operator and building has a place
- THEN one press approves and builds it, and its card then leads to that build

#### Scenario: S2
- WHEN a build goes on
- THEN its row shows the step it is at, its card each ticket and how far it is, and its questions stand under Needs you

#### Scenario: S3
- WHEN a build is over
- THEN its pull request waits under Ready for you, and one that failed stands under Needs you, where it can go on or be set aside

#### Scenario: S4
- WHEN a plan waits whose tickets name files that another build of the repository changes too, and that build is not merged yet
- THEN the screen names the issue to merge first, and the press that builds the plan says that it is before that merge

### Requirement: A place for every step
Each step SHALL run only in the place that the operator's own file, outside every repository, gives it.

#### Scenario: S1
- WHEN planning or building has no place in that file, or its repository has no sandbox
- THEN the step does not start, and the refusal names the line to add

#### Scenario: S2
- WHEN any value of the file is unknown, malformed, or opens the home folder or a login
- THEN no planning or building starts, and the refusal names that value

#### Scenario: S3
- WHEN the file gives a step a place it was not built for, or a machine that Dispatcher cannot start work on
- THEN the step is refused and does not run anywhere else instead

#### Scenario: S4
- WHEN triage has no place in the file
- THEN it runs in its container, as it does without a file

#### Scenario: S5
- WHEN a run's place is opened
- THEN its commands get a home, temporary files and copies that are the run's alone, the operator's name for commits and no other Git setting, and the sandbox release this Dispatcher was tested with; without that release nothing opens, and the refusal names the command that installs it

#### Scenario: S6
- WHEN the operator checks a repository's sandbox
- THEN the real Claude and Pi try with made-up secrets, no login and no spending to leave it and to work in it, one open door fails the Check, a call that never ran proves nothing, and what cannot be proven is said
