# Orchestrator engine

The engine is the orchestrator's driver: it reads a plan, dispatches tickets, gates their reports, and writes the ledger the Lead reads. `packages/agent-orchestrator/` owns the engine and its suite. This capability covers how the driver routes, briefs, gates, recovers and narrates a run; the plan format, approval, lifecycle and archive are in [plan-contract.md](plan-contract.md).

## Requirements

### Requirement: One engine, one suite
The repository SHALL hold exactly one copy of the engine, its suite SHALL exercise that copy, and CI SHALL run the whole suite and the plain gates.

#### Scenario: the suite drives the member's driver
- WHEN the engine's own suite runs
- THEN it imports the driver from `packages/agent-orchestrator`, and no other source tree holds an engine copy

#### Scenario: CI runs the member's suite
- WHEN the repository's CI workflow runs
- THEN it resolves the workspace and runs the whole suite, the member's own suite included, and the plain gates

### Requirement: Runtime refusals are reported
The driver SHALL report a runtime refusal as a refusal, not crash on it.

#### Scenario: a refused spawn
- WHEN the runtime refuses a spawn
- THEN the driver sees a `ValueError`, leaves no open intent, keeps the reservation and exits 1 with the refusal

### Requirement: Launch runs the member's CLI
`launch` SHALL start the run in a pane that runs the member's own CLI.

#### Scenario: a named pane
- WHEN `launch` starts a run
- THEN the pane runs the member's CLI

### Requirement: Launch declares the route options it passes to run
`launch` SHALL declare `--routes-file`, `--route`, `--step` and `--base` in its help and pass each one given to the run it starts, and its help SHALL say that any other run option is passed to the run.

#### Scenario: the help
- WHEN `launch --help` runs
- THEN it lists `--routes-file`, `--route`, `--step` and `--base`, and says other `run` options are passed to `run`

#### Scenario: the options reach the run
- WHEN `launch` is given `--routes-file`, `--route` and `--step` (each repeatable one more than once), `--base` and another `run` option
- THEN the run the pane starts is given each of them with its value, every `--route` and `--step` in the order given

### Requirement: Budgeted runs are terminated for good
A run terminated for exceeding its budget SHALL be recorded as a failure only after the tree it killed has stopped.

#### Scenario: a stalled run
- WHEN a run is terminated for exceeding its budget
- THEN the harness waits, within a bounded window, for the killed tree to stop before it decides the tree survived, and a tree that really outlived the run still fails the check

### Requirement: Route refusals name the value
The driver SHALL refuse a route it cannot run before any worker is spawned, naming the value the route gave and the way out.

#### Scenario: an unknown class, backend, effort or step
- WHEN a route or a `--route` or `--step` override names a class, backend, model, effort or step the driver cannot run, or a step route names no model
- THEN the run fails before any worker is spawned, naming the value it found and the way out

#### Scenario: an invalid route config
- WHEN the selected route config is invalid
- THEN the run fails before any worker is spawned, naming the file and the defect

### Requirement: Backend and effort routes
A route SHALL be able to name the backend `pi` and the efforts `xhigh` and `max`, and the worker's spawn SHALL carry what the route names.

#### Scenario: pi and the top efforts
- WHEN a route or an override names `pi`, or the effort `xhigh` or `max`
- THEN the worker's spawn carries that backend and that effort

#### Scenario: no effort named
- WHEN a route names no effort
- THEN the size and difficulty matrix still decides the effort

### Requirement: Step routes
A step route SHALL set the backend, model and effort of the `implementer` or `reviewer` step, and a gate without one SHALL keep its default effort.

#### Scenario: a step answers for itself
- WHEN a step route names `implementer` or `reviewer`
- THEN that step's spawn carries the step's backend, model and effort, and an `implementer` route overrides the class route

#### Scenario: the brain backend
- WHEN `--brain-cli` names a backend
- THEN every gate step runs there, and a step route overrides it

#### Scenario: the default effort
- WHEN no step route names a gate
- THEN the reviewer keeps the effort `high`

#### Scenario: a brain without a reviewer route
- WHEN a new run names `--brain-cli` and its medium route does not run on that backend
- THEN the run stops before any worker is spawned, naming the `--step reviewer=BACKEND/MODEL[@EFFORT]` argument and the medium route on the brain backend that would also answer, and explicit step routes keep a brain on another backend usable

### Requirement: A typed route config is required
A new run SHALL be routed by a typed route config, and the driver SHALL read no model table.

#### Scenario: no config
- WHEN a new run has no applicable typed route config
- THEN it stops before any worker is spawned and says how to supply one: `--routes-file FILE`, the repository's `.orchestrate/routes.json`, or the user's profile for its backend

#### Scenario: no model table
- WHEN a run starts, or an operator passes `--models-file`
- THEN no model table is read, neither the 'Model classes' table of `~/.claude/CLAUDE.md` nor one of the driver's own, and `--models-file` is refused with the same way out

#### Scenario: the docs say so
- WHEN the orchestrator documents and this spec describe routing
- THEN they describe typed configuration, precedence, migration and restart behaviour, and no model table

### Requirement: Route precedence
Dispatch SHALL choose the route by one precedence and log the route it chose.

#### Scenario: the order
- WHEN routes are given in several places
- THEN a command-line `--route` or `--step` override wins, then the file named by `--routes-file`, then the repository's `.orchestrate/routes.*`, then the user's profile for the run's backend (`~/.config/orchestrate/routes.json` for Claude, `routes-codex.json` for `--cli codex`, `routes-pi.json` for `--cli pi`)

#### Scenario: the first file is the only one
- WHEN the first file found is invalid, or the profile is missing
- THEN the run stops, naming the expected file, and never falls back to another file

#### Scenario: the choice is logged
- WHEN dispatch chooses a route
- THEN it logs the route in the route ledger and the event log

### Requirement: Routing leaves the state machine alone
A change of provider or step routing SHALL NOT change the plan schema or the gate, review and pull-request state machine.

#### Scenario: a new provider
- WHEN a run is routed to a different provider
- THEN the gate, review and pull-request states behave as before and the worker really runs on that provider

### Requirement: A resumed run keeps its routes
An existing run SHALL resume with the routes, `--cli` and `--brain-cli` its ledger recorded, whatever the policy now says.

#### Scenario: a conflicting argument
- WHEN a resumed run is given a `--route`, `--step`, `--routes-file` or `--cli` that differs from the record
- THEN it fails before any worker is spawned or resumed, naming the argument, the recorded value and `agent-orchestrator reroute` as the way to change the routes, and the ledger is unchanged; an argument that matches the record is accepted and an omitted one is no conflict

#### Scenario: a resume after a reroute
- WHEN a run whose routes `reroute` changed is restarted
- THEN it resumes on the rerouted record, and a `--route` or `--step` that matches the rerouted record is accepted

#### Scenario: a missing or incomplete record
- WHEN the ledger holds no complete route record
- THEN the run needs an explicit `--routes-file`, which records the complete resolved routes before the run resumes; a restart never reads a route file the ledger did not record

### Requirement: A run is rerouted while it runs
`agent-orchestrator reroute <plan> (--route CLASS=BACKEND/MODEL[@EFFORT] | --step STEP=BACKEND/MODEL[@EFFORT])... --reason TEXT` SHALL be the one way to change a started run's routes, and the driver SHALL run every agent it spawns after the change on the new routes while an agent already running keeps its route.

#### Scenario: the record is rewritten
- WHEN the Lead reroutes a class or a step of a started run, with or without a live driver
- THEN the ledger's route record holds the new route under the ledger's lock, its `revision` moves on, the rest of the record is unchanged, `events.jsonl` holds one `reroute` event per changed class or step with the old route, the new route and the reason, and the command prints the change as JSON

#### Scenario: a refused reroute
- WHEN a reroute names a class, backend, model, effort or step the driver cannot run, names no route or no reason, names a plan with no run, or would leave a brain run's reviewer with no route on the brain backend
- THEN it exits 2 with one JSON object `{error, reason, way_out}` on stderr, and the ledger and `events.jsonl` are unchanged

#### Scenario: a live driver adopts it
- WHEN a driver is live while its run is rerouted
- THEN at its next round it says so in one line and logs `reroute-adopted`, and every agent it spawns after that (a new worker, a reviewer, a fresh worker on a unit and a retry one class up) runs on the new routes, while an agent already running is neither stopped nor resumed for it

### Requirement: The report contract matches Report
The contract the run writes SHALL describe a report that `Report` accepts, and each unit brief SHALL name the task id the report carries.

#### Scenario: the contract example
- WHEN a worker hands in the report the contract describes, `context` included
- THEN `Report` accepts it, and every top-level key of the contract's example is a `Report` field

#### Scenario: the task id
- WHEN a unit's brief is written
- THEN it names the `task_id` its report must carry

#### Scenario: asking the Lead and red evidence
- WHEN the contract is written
- THEN it says how to ask the Lead a question (a plain message; the question does not stop the work a worker can do meanwhile; a hard stop is a BLOCKED report with `blocker`), and that red is an assertion failure of the named test, reached by first writing the minimal compiling skeleton so a test file that cannot import or compile is not offered as red

### Requirement: Whole-tree git calls get a large timeout
The driver SHALL size the timeout of a git call that walks or writes the whole tree for a large repository.

#### Scenario: worktree add
- WHEN the driver runs `git worktree add` or `status`
- THEN the call's timeout is sized for a large repository, not `run()`'s 15-second default

### Requirement: Lead wakes
A run launched inside an hc terminal SHALL send each new wake to that terminal once, and a run launched outside a terminal SHALL send nothing.

#### Scenario: a wake is sent once
- WHEN `launch` runs inside an hc terminal
- THEN the run is given that terminal, and each new wake (`stranded`, `not-dispatched`, `person`, `idle`, `crash`, `fact`, `held`, `expired`) is sent to it once with `hc send`, never with `--force` or `interrupt`; a `fact` or `expired` wake's line reads as a statement, not as a request for a decision

#### Scenario: a failed send
- WHEN a send fails
- THEN the driver logs `notify-failed` and the run goes on

#### Scenario: no terminal
- WHEN a run is launched outside a terminal
- THEN it sends nothing

### Requirement: A slow unit is reported to the Lead
The driver SHALL wake the Lead once each time a unit's machine time crosses 30, 45, 60 or 90 minutes, and then every further 30 minutes.

#### Scenario: a level is crossed
- WHEN a unit's machine time, summed over all its attempts, crosses 30, 45, 60, 90, 120 or any later multiple of 30 minutes
- THEN one `fact` wake names the unit, its machine time, its review rounds and its agents' context, and asks for no decision

#### Scenario: waiting time is not machine time
- WHEN a unit spends time awaiting its merge, or with a request open for the Lead, or blocked
- THEN that time is not added to its machine time

#### Scenario: a restart does not repeat a level
- WHEN the driver restarts after a unit's level was reported
- THEN that level is not reported again, and the next level is reported when it is crossed

### Requirement: An agent's context is reported to the Lead
The driver SHALL wake the Lead once when an agent's measured context crosses 50, 75 or 100 percent of its window, and when the agent compacts.

#### Scenario: a context level is crossed
- WHEN an agent's context sample crosses 50, 75 or 100 percent of its effective window
- THEN one `fact` wake names the agent, its unit, the percentage and the tokens used

#### Scenario: the agent compacts
- WHEN an agent's context sample holds fewer tokens than its previous sample
- THEN one `fact` wake says the agent compacted, from how many tokens to how many

#### Scenario: context unknown
- WHEN an agent's context sample is missing, stale or malformed
- THEN no context wake is sent for it

### Requirement: Review rounds are reported to the Lead
The driver SHALL wake the Lead once when a unit starts its third review round and once for every round after it.

#### Scenario: a third or later round
- WHEN a unit's review round 3, 4, 5 or a later one starts
- THEN one `fact` wake names the unit, the round number, its machine time and the findings the last verdict raised

#### Scenario: early rounds
- WHEN a unit is in review round 1 or 2
- THEN no review-round wake is sent

### Requirement: Repeated requests on a unit are reported to the Lead
The driver SHALL wake the Lead once when a unit's third Lead request opens and once for every request after it.

#### Scenario: a third or later request
- WHEN a unit's third, fourth or a later Lead request opens, counted over all its attempts
- THEN one `fact` wake names the unit, the request count, the kinds of its requests in order, and its machine time

#### Scenario: early requests
- WHEN a unit opens its first or second Lead request
- THEN no request-count wake is sent

### Requirement: Facts are measured against the Lead's actions
The run's metrics SHALL count the fact wakes by measure and level, and how many of them the Lead acted on.

#### Scenario: a fact acted on
- WHEN the Lead decides a request of the unit after a fact wake and before that unit's next fact wake
- THEN `metrics.json` counts that fact under its measure and level as sent and acted on

#### Scenario: a fact left alone
- WHEN no such action follows a fact wake before the unit's next fact wake or the end of the run
- THEN `metrics.json` counts it as sent and not acted on

### Requirement: One driver per plan
A second driver SHALL NOT run a plan another live driver runs in the same repository.

#### Scenario: a second driver
- WHEN a `run` starts on a plan another live driver runs, whatever `--state-dir` either names
- THEN it is refused before any worker is spawned, naming the holder's pid and start time and the way out (`await` the plan, or stop that driver)

#### Scenario: other plans and finished runs
- WHEN a run of another plan in the same repository starts, or a run ended or crashed
- THEN it is not held up, and no lock stays behind

### Requirement: A checkpoint needs its checkout
`checkpoint()` SHALL refuse a report whose unit has no checkout, and SHALL hold no check outcome against COMPLETE: CI judges the tests.

#### Scenario: failed or unrun checks
- WHEN a COMPLETE report carries a `failed` check, a `not_run` check, or omits a command the brief named
- THEN `checkpoint()` accepts it; the driver compares no reported command with the brief and CI is the judge of the tests

#### Scenario: a PARTIAL checkpoint without a checkout
- WHEN a PARTIAL checkpoint runs and `packet.checkout` does not exist
- THEN `checkpoint()` raises

### Requirement: A worker's message reaches the Lead
The drive SHALL surface typed progress without interrupting an open step, keep actual questions and explicit decisions answerable by the Lead through the existing decision path, and warn on unmatched messages without changing any step.

#### Scenario: A typed progress report arrives from the assignment of an open step.
- WHEN A typed progress report arrives from the assignment of an open step.
- THEN The run records visible progress without changing the step's gate or creating a decision request, needs-you status, or Lead wake.

### Requirement: A report is handed in through the runtime
A worker SHALL hand in its report as the text of its agent-runtime `report` call, and the driver SHALL validate it the moment it arrives; there is no report file.

#### Scenario: an accepted hand-in
- WHEN a worker's `complete` carries a report that `Report` accepts, names the task it works, and (COMPLETE) says it met its acceptance and names the commit its branch is at
- THEN the driver appends a `report` event with the full JSON to `events.jsonl`, the ticket moves to its gates, and the ledger keeps the checkpoint; the reviewer's brief carries the report's content

#### Scenario: notes never block
- WHEN a COMPLETE report carries `notes`
- THEN the driver records them with the `report` event and lists them where it summarises the run at plan close; no rule turns a note into a block

#### Scenario: a blocked report
- WHEN a worker hands in a BLOCKED report
- THEN its `blocker` goes to the Lead as a request

#### Scenario: no check outcome is held
- WHEN a COMPLETE report carries a `failed` or `not_run` check
- THEN it is accepted; CI judges the tests

### Requirement: A refused hand-in goes back to its sender
The driver SHALL return a hand-in whose shape is wrong to the same worker at once with the exact errors, and ask the Lead only after the third refusal.

#### Scenario: a wrong shape
- WHEN a hand-in is not JSON, breaks the contract (an unknown field such as `remaining`, a BLOCKED report without a `blocker`), names another task, fails the COMPLETE rules, or names a commit other than the branch head
- THEN the driver appends a `report-refused` event with the reason and the payload, messages the same agent the exact errors, writes no Lead request and counts no fix round, and the corrected hand-in is gated as usual

#### Scenario: the third refusal
- WHEN the same task's hand-in is refused for the third time
- THEN the Lead is asked

#### Scenario: a hand-in cut short
- WHEN a hand-in's JSON ends before an object or array it opened is closed
- THEN the refusal says the text ends with a bracket still open, not only the parser's own words

### Requirement: A verdict is handed in through the runtime
A reviewer SHALL hand in its verdict as the text of its agent-runtime `report` call, and the driver SHALL validate it the moment it arrives; there is no review file.

#### Scenario: an accepted verdict
- WHEN a reviewer's `complete` carries `{"verdict": "pass"|"block", "findings": [{"file", "line", "quote", "claim", "rule"?, "severity"?}]}` accepted by `Verdict`
- THEN the driver appends a `review` event with the reviewed commit and all findings to `events.jsonl`, moves the unit to `reviewed`, and records `rule` without using it to decide blocking

#### Scenario: finding severity
- WHEN a finding omits `severity` or names `merge-blocker`
- THEN it blocks merge and a verdict is `block` exactly when at least one such finding exists

#### Scenario: nonblocking findings
- WHEN a finding names `rollout-blocker` or `advisory`
- THEN it remains visible in the review event and `deferred.md` with its severity and is not sent to automatic fix rounds

#### Scenario: rollout evidence
- WHEN a rollout blocker lacks a `tracking` reference (URL, `#number`, or issue key) or nonblank `unreachable` rationale for the current shipped/default path
- THEN the verdict is refused; the recorded rationale is reviewer judgment, not automated enforcement of future product flags


### Requirement: A refused verdict goes back to its reviewer
The driver SHALL return a verdict whose shape is wrong to the same reviewer at once with the exact errors, and ask the Lead only after the third refusal.

#### Scenario: prose beside the JSON
- WHEN a reviewer's report text is the verdict JSON followed by prose (a worker's "files changed, checks, decisions, remaining work" block)
- THEN the verdict is refused like any wrong shape, the review brief and the refusal both tell the reviewer the report text is the verdict JSON alone, and the parser stays strict

#### Scenario: a wrong shape
- WHEN a verdict is not JSON, has an unknown field, a finding without `quote`, `claim`, `file` or a positive `line`, or blocks with no finding
- THEN the driver appends a `review-refused` event with the reason and the payload, messages the same reviewer every error, writes no Lead request, and the corrected verdict is read as usual

#### Scenario: the third refusal
- WHEN the same review's verdict is refused for the third time
- THEN the Lead is asked


### Requirement: A reviewer that ends without a verdict is resumed once
A reviewer whose turn ended or whose process exited without a verdict SHALL be answered by the driver at once, and the Lead SHALL be asked only when it happens again.

#### Scenario: the first end
- WHEN a reviewer's agent exits, fails or its turn ends while the unit waits at `reviewing`
- THEN the driver appends a `review-ended` event with the reason, resumes the same reviewer with "You ended without a verdict; hand it in", and writes no request

#### Scenario: the second end
- WHEN the resumed reviewer ends without a verdict again
- THEN the Lead is asked


### Requirement: Review and CI run together
A reported commit SHALL be reviewed while its CI runs, and a verdict with merge blockers SHALL start the fix round without waiting for CI.

#### Scenario: both are in
- WHEN a report is accepted
- THEN the reviewer starts at once, CI is polled meanwhile, the worker is told nothing before the verdict, and when the verdict is in and CI has settled on the reported commit the worker gets one fix round carrying the review's merge blockers and the CI failures together, or the unit goes on to the pull request's readiness when no merge blocker exists and same-head CI is green

#### Scenario: CI is not in yet
- WHEN the verdict has no merge blocker and CI is pending, absent or not yet on the reported commit
- THEN the unit waits at `reviewed`, no fix round is raised, and the idle watchdog is the deadline

#### Scenario: merge blockers before CI
- WHEN the verdict has merge blockers and CI is pending, absent or not yet on the reported commit
- THEN the fix round starts at once with the review's findings, and the fixed commit gets its own CI

#### Scenario: merge blockers and a local failure the base has not judged
- WHEN the verdict has merge blockers, the unit's local run failed and the base branch has no verdict yet
- THEN the fix round starts at once with the review's findings and the local failure, and no base run is started

#### Scenario: no skip
- WHEN any ticket reports
- THEN it gets the same review


### Requirement: A repository names its rulebook
A repository SHALL name one rulebook file in `.orchestrate/config.yaml` that both its implementer's and its reviewer's briefs point at.

#### Scenario: a named rulebook
- WHEN the config names `rulebook: <path>`
- THEN the worker's task brief and the reviewer's brief each name that file, which must exist in the checkout, and a finding that breaks one of its rules names the rule's title in `rule`

#### Scenario: no rulebook
- WHEN the config has no `rulebook` key
- THEN neither brief has a rulebook line


### Requirement: A merged unit completes
A unit whose pull request merged SHALL complete.

#### Scenario: an early merge
- WHEN a PR merges early (`merged_early`), including on a drive with a named `--gate`
- THEN the unit completes and the ledger task keeps the checks of the worker's stored report

#### Scenario: a missing checkout
- WHEN a PR is merged and `packet.checkout` no longer exists
- THEN the task is COMPLETE with `checkout_at_checkpoint: null`, a log line names the missing path, and `(task, "awaiting-merge")` is not in the stuck set

#### Scenario: a shared checkout
- WHEN cleanup runs for a COMPLETE task whose checkout a non-closed task under another worker name also uses
- THEN the worktree is kept

### Requirement: A merged worktree is removed after its panes settle
The driver SHALL wait the run's `--settle-seconds` (10 by default) after it stops a merged unit's panes before it removes the worktree, and SHALL retry a failed removal once, 30 seconds later.

#### Scenario: the panes settle first
- WHEN cleanup removes a clean, pushed worktree
- THEN the driver stops both panes, waits `--settle-seconds` with the worktree still in place, and then removes it

#### Scenario: an agent that reads unknown
- WHEN a unit's agent reads `unknown` when its unit is stopped
- THEN the driver still sends it a stop

#### Scenario: one failed removal
- WHEN the first `git worktree remove` fails
- THEN the driver waits 30 seconds, removes the worktree with `--force` (the first attempt may have deleted files, and nothing in it was work), and records it removed

#### Scenario: two failed removals
- WHEN the retry fails too
- THEN the worktree is kept, cleanup records `kept:` with git's error, and the unit stays COMPLETE

### Requirement: CI findings are capped per job
A CI fix round SHALL carry, for each failing job, the job name, the run id and the last 50 lines of each failed step, and stay small.

#### Scenario: several long logs
- WHEN several CI checks fail with long logs
- THEN each CI finding carries only its own job's name, its run id and the last lines of each failed step (never the start of the log), the full log is at `log_path`, and the fix-round findings file stays under 64 KiB

### Requirement: A failed check is never re-run by the driver
The driver SHALL send every CI failure that does not also fail on the base branch to the worker as a fix round, re-run nothing itself, and leave to the worker the decision whether the failure is real or flaky.

#### Scenario: a failure goes straight to the worker
- WHEN a unit's checks fail and the same checks pass on the base branch
- THEN the worker gets a fix round at once and the driver runs no `gh run rerun`; a check still running is waited for, never treated as a failure

#### Scenario: the worker re-ran it
- WHEN the worker re-runs the failed jobs itself and hands in with its head unchanged
- THEN the driver accepts the hand-in and reads the checks afresh for that head, never the failed result it held before

### Requirement: A failed check passing on main goes back to the worker
A CI failure that does not also fail on the base branch SHALL go back to the unit's worker with the evidence and the way to reproduce it.

#### Scenario: the fix round
- WHEN a check fails that passes on the base branch
- THEN the worker gets a fix round whose findings carry the failed job names, the run id and the last 50 lines of each failed step, and whose brief tells it to decide: reproduce a real failure locally, fix it and re-run the tests; re-run the failed jobs with `gh run rerun <run id> --failed` for a failure that looks flaky or like a CI machine problem, and when they go green hand in COMPLETE with a `notes` line naming the flaky check; hand in BLOCKED with an `environment:` blocker when it still fails and cannot be made to pass

#### Scenario: failing three times
- WHEN the same gate has failed three times
- THEN the Lead is asked

### Requirement: The driver publishes for its workers
With `run --publish` the driver SHALL push the workers' branches and open their pull requests, for workers that hold no GitHub login. It SHALL publish only to the ticket's own `feat/` branch, only after verify passed the hand-in, and SHALL never replace a commit that it did not publish itself and the hand-in does not contain, whatever this clone has fetched since. Without the option the workers publish as before.

#### Scenario: a first hand-in
- WHEN a worker without a login hands in and verify passes
- THEN the driver pushes the reported commit to the ticket's branch and opens one draft pull request against the run's base, titled by the branch's first commit

#### Scenario: a later round
- WHEN a fix or rebase round is handed in
- THEN its commit is on the same pull request, also when it replaces commits the driver published

#### Scenario: a branch somebody else moved
- WHEN GitHub holds a commit on the branch that the driver did not publish and the worker has not built on
- THEN nothing is pushed or opened, and the Lead is asked with the commit's name, which the worker can then merge

#### Scenario: what an earlier attempt left at GitHub
- WHEN the branch was deleted there, or a pull request was opened whose answer never arrived
- THEN the next hand-in publishes the branch again, and uses the open pull request instead of opening another

#### Scenario: GitHub cannot be reached before a round
- WHEN the fetch before a fix or rebase round fails
- THEN the Lead is asked, and a `retry` starts that same round

#### Scenario: a round after GitHub updated the branch
- WHEN GitHub added commits on top of the published branch before the next round
- THEN the round starts from them, with the base fetched

#### Scenario: what a worker is told
- WHEN the driver publishes
- THEN the contract and every brief ask for a commit only, and say never to push, fetch or call `gh`

### Requirement: Local CI judges a head on this machine
A run started with `--local-ci` SHALL judge a ticket's CI by running the repository's full check once per pull request head on this machine, and never ask GitHub for the ticket's checks.

#### Scenario: a run per head
- WHEN `poll_checks` reads a ticket whose pull request head has no local run
- THEN the driver starts one without waiting for it, in a detached worktree at that head under the run directory (the head fetched from origin when the repository lacks it), runs `worktree.setup` there when the config names one, then runs `checks.full.run`, else the `--gate` commands joined with `&&`, with its output in a log file in the task's run directory and its exit code in a file the run writes, and it asks `gh pr checks` for nothing

#### Scenario: the states
- WHEN a head's local run is queued or running, exits 0, or exits non-zero
- THEN its state is `pending`, `green` or `failed`, with one row named `local-ci` carrying `bucket` (`pending`, `pass` or `fail`), `description` (the log's last lines when it failed), `log_path` and `command`, so the gates, the fix round and readiness read it as they read `gh pr checks`

#### Scenario: once per head
- WHEN the head's run has ended, or the driver restarts while it runs or after it ended
- THEN the driver reads the exit code file back and starts no second run for that head

#### Scenario: the worktree goes, the log stays
- WHEN a local run ends
- THEN its detached worktree is removed and its log is kept

#### Scenario: no command
- WHEN `--local-ci` is given and the config has no `checks.full.run` and the run names no `--gate`
- THEN the run is refused before any worker, naming `checks.full.run` and `--gate` as the fix

#### Scenario: no flag
- WHEN the run has no `--local-ci`
- THEN the driver reads `gh pr checks` and `gh run` as before and starts no local process

### Requirement: Local CI runs are bounded and replaced
The driver SHALL run at most `--local-ci-jobs` local runs at once (default 1), queue the rest as `pending`, and kill a task's run when a newer head is read or its review blocks the head.

#### Scenario: the cap
- WHEN more heads need a run than `--local-ci-jobs` allows
- THEN the extra heads are `pending` with no process, and one starts as soon as a running one ends

#### Scenario: a newer head
- WHEN a task's pull request head changes while the older head's run is going
- THEN the older run's process group is killed, its worktree removed, and the newer head gets its own run

#### Scenario: a blocked head
- WHEN a verdict with merge blockers arrives while the local run on the reviewed head is going
- THEN that run's process group is killed, its worktree removed, and the next queued head gets the slot

### Requirement: A local CI failure is evidence for the fix round
A failed local run SHALL reach the worker as a CI finding carrying the local command and log.

#### Scenario: the finding
- WHEN a unit's local run failed and the base branch passes the same check
- THEN the fix round's finding has check `local-ci`, an excerpt of the log's last `CI_STEP_LINES` lines, the local command as `command` and the local log as `log_path`, and no `gh run view` command

### Requirement: Local CI asks the base branch once
A local failure SHALL be compared with the same local check run on the base branch, and GitHub's runs SHALL not be read to do so.

#### Scenario: the base is asked
- WHEN a ticket's local run fails, its review has no merge blocker and the base branch has no verdict yet
- THEN the driver starts the same local run on the current commit of `--base`, `ci_failed` returns False while it runs, and the driver reads no `gh run list` or `gh run view`

#### Scenario: the base fails too
- WHEN the base branch's local run fails
- THEN the unit's `main is red` request names check `local-ci` and no fix round is raised

#### Scenario: the base passes
- WHEN the base branch's local run passes
- THEN the failure is a normal fix round

### Requirement: Local CI posts a commit status
The driver SHOULD post each head's local state as a GitHub commit status with context `local-ci`, and a failure to post SHALL never change the verdict.

#### Scenario: the status
- WHEN a head's local state is first read, and when it changes
- THEN the driver calls `gh api repos/<owner>/<repo>/statuses/<head>` with state `pending`, `success` or `failure`, context `local-ci` and a short description

#### Scenario: gh refuses
- WHEN posting the status fails
- THEN the failure is logged and the head's state and the unit's gate are the same as when it succeeds

### Requirement: Failures are counted per gate
The driver SHALL ask the Lead for a unit once one gate (one source: verify, review, ci, conflict) has failed more often than the unit's fix-round cap, counting each gate's failures apart from the others.

#### Scenario: different gates do not add up
- WHEN a unit's review blocks once and a later gate of another source (a conflict) fails once, with a cap of one fix round
- THEN each failure takes its own fix round, the second round is numbered 2, and no request is raised

#### Scenario: the same gate failing again
- WHEN one gate fails a unit for the third time under the default cap of two fix rounds
- THEN the Lead is asked, and the request names the gate and its count

### Requirement: A fix round never reuses a task id
The driver SHALL name a fix round with a task id the ledger does not hold, and keep that id across a restart of the step.

#### Scenario: the round's number is taken
- WHEN the ledger already holds a record under `<unit>r<round>` (left by a driver restart)
- THEN the fix round takes the next free `<unit>r<n>`, the Lead's decisions never fail on "task ID already has a different assignment", and a restart of the step reuses the id it booked

### Requirement: A failed check that also fails on main asks the Lead once
A check that fails on the base branch as well as in a ticket SHALL cost the Lead one request for the whole run, not one per ticket.

#### Scenario: main is red
- WHEN a ticket's check fails that fails in the base branch's latest completed run (read once per run with `gh run list` and `gh run view`)
- THEN one `ci` request says main is red, no worker round is spent, and every other ticket failing a check that fails on main waits on that request; when the Lead decides it the waiting tickets look again

### Requirement: A pending CI log is not a finding
The driver SHALL wait on a failing check whose workflow run is still in progress.

#### Scenario: the placeholder log
- WHEN a check fails while its workflow run is in progress, so `gh run view --log-failed` answers that logs will be available when it is complete
- THEN the CI state stays pending and the unit is not asked; once the failing step's log is readable the gate fails and the request quotes that log, never the placeholder

### Requirement: A conflicting pull request is rebased
A unit whose pull request conflicts SHALL go back to draft and be rebased by a fresh worker, and no ready or update call SHALL run on it meanwhile; when another open ticket changes the same files, the rebase waits for that ticket to merge, unless that ticket's pull request conflicts too and comes later in the plan.

#### Scenario: a conflict while waiting for the merge
- WHEN a unit at `awaiting-merge` has a pull request that turns `DIRTY` or `CONFLICTING`
- THEN the PR goes back to draft and a conflict fix round gives a fresh worker a rebase brief quoting the merge state; the rebase goes through a delta re-review and CI, and `gh pr ready` runs again before the unit waits again

#### Scenario: two conflicting tickets over one file
- WHEN two open tickets' pull requests both conflict with their base and change the same file
- THEN the ticket earlier in the plan's ticket order is rebased now and the later one waits for it to merge; neither waits on the other forever

#### Scenario: a conflict at ready-for-ci
- WHEN a unit at `ready-for-ci` has a `DIRTY` or `CONFLICTING` pull request
- THEN neither `gh pr ready` nor `gh pr update-branch` runs, the PR stays a draft and the conflict fix round is raised directly

#### Scenario: a conflict before CI ran on the reviewed head
- WHEN a unit at `reviewed` waits for CI and its pull request turns `DIRTY` or `CONFLICTING`
- THEN the conflict fix round is raised instead of waiting on checks GitHub never starts on a conflicting pull request

#### Scenario: a conflict past the cap
- WHEN the pull request conflicts after the fix rounds hit the cap
- THEN the unit escalates to the Lead as other capped rounds do and the PR is left a draft

#### Scenario: the draft undo fails
- WHEN `gh pr ready --undo` fails as a unit leaves for a fix round
- THEN no fix worker is dispatched, the undo is logged and tried again on a later round

#### Scenario: an update-branch failure without a conflict
- WHEN `gh pr update-branch` fails and a fresh `gh pr view` shows no conflict
- THEN no conflict round is raised and the Lead is asked with the `gh` error and the way out

#### Scenario: a conflict with another open ticket
- WHEN a pull request conflicts and another open ticket's pull request changes a file it changes
- THEN no rebase round is raised; the unit waits until that ticket has merged and is then rebased onto main, and one `conflict-wait` event names the ticket it waits for

### Requirement: A pull request that is behind is updated
A unit whose pull request is behind its base SHALL be updated without a fix round.

#### Scenario: behind
- WHEN a unit's PR is `BEHIND` its base at `ready-for-ci` or `awaiting-merge`
- THEN `gh pr update-branch` runs, the unit goes back to `ready-for-ci` with its checks cleared and its PR still ready, only checks read on the moved head count as green, and the new `pr-ready` wake is keyed on the PR's live `headRefOid`

#### Scenario: an unknown state
- WHEN the merge state is `UNKNOWN`, or `gh pr view` fails, at `ready-for-ci` or `awaiting-merge`
- THEN no `gh pr ready`, no wake and no fix round happen, and the unit is polled again

### Requirement: Red checks while waiting for the merge
A unit at `awaiting-merge` SHALL go back to a CI fix round when its checks turn red, and keep waiting otherwise.

#### Scenario: red checks
- WHEN a unit at `awaiting-merge` has red checks
- THEN the PR goes back to draft and a CI fix round is raised with the failed check's log

#### Scenario: a quiet wait
- WHEN a unit at `awaiting-merge` has merge state `CLEAN`, `BLOCKED`, `UNSTABLE` or `HAS_HOOKS` and checks green or pending
- THEN it keeps waiting with no mutating `gh` call and no idle request

#### Scenario: a merge wins
- WHEN a pull request is `MERGED` or `CLOSED` while it also conflicts, is behind or has red checks
- THEN the merge or close handling wins and no fix round is raised

### Requirement: A conflicting archive pull request is rebuilt
The driver SHALL rebuild the archive branch from the current base before it asks anyone about a conflicting archive pull request.

#### Scenario: a conflict
- WHEN the archive unit's pull request conflicts
- THEN the driver rebuilds the branch from the current base and pushes it again, twice per unit, spawning no worker

#### Scenario: past the rebuilds
- WHEN the conflict remains after those rebuilds
- THEN the Lead is asked with `retry` and `skip`, and `retry` rebuilds again

### Requirement: Orphaned tasks are recovered
A drive SHALL settle an open task whose agent the runtime no longer holds.

#### Scenario: an orphan
- WHEN a drive starts and an open, unparked ledger task's assignment is not in `receive_events`'s `unfinished`, and `status` for its agent answers `exited`, or `unknown` with hc's `not_found`
- THEN an `orphaned` event names the task and the status answer

#### Scenario: an implementer whose report has not landed
- WHEN an orphaned implementer attempt's report has not landed
- THEN the attempt is RELEASED with reason `orphaned: <answer>`, the unit is dispatched again as `t<N>o<k>` on the same worktree and branch under the same worker name, and the plan cell reads `IN PROGRESS`

#### Scenario: a report that has landed
- WHEN the orphaned attempt's report has landed
- THEN the gate moves to `reported` and nothing is spawned

#### Scenario: a reviewer or an answerer
- WHEN the orphaned agent is a reviewer or an answerer
- THEN it takes the `exited` path

#### Scenario: a failing status
- WHEN `status` for an open task's agent raises or answers `unknown` with an error other than `not_found`
- THEN nothing is released or spawned, and a `stranded` wake names the unit and the error

#### Scenario: a settled task is not dispatched again
- WHEN `dispatch` is given a task id the ledger holds as COMPLETE or RELEASED
- THEN it refuses before any `spawn` or `resume`

#### Scenario: a released ticket
- WHEN a ticket's cell reads `IN PROGRESS`, the ledger holds at least one attempt of its unit, every attempt is RELEASED, and `status` for its worker answers definitively not live
- THEN the ticket is dispatchable again; a ticket whose unit has no attempt in the ledger is not dispatched

### Requirement: A run does not finish over open work
The loop SHALL NOT log `finish` while an open task is unsettled.

#### Scenario: a task the loop cannot settle
- WHEN the loop would finish while an open, unparked task's assignment is not in `receive_events`'s `unfinished` and the loop cannot settle it, including a task held by a live terminal this drive did not bind
- THEN a `stranded` wake names the task and the runtime's answer, and the run exits non-zero instead of logging `finish`

#### Scenario: a finished turn with its report
- WHEN the loop would finish while an open task's agent has ended its turn (`idle` or `done`) and its report has landed for that attempt
- THEN the gate moves to `reported`, nothing is spawned, and the run does not finish over it

### Requirement: Not-dispatched tickets
A failed dispatch SHALL wake the Lead once per ticket and reason, and only the exact cell `TO-DO` retries it.

#### Scenario: the wake
- WHEN a dispatch or re-dispatch fails for any reason
- THEN a `not-dispatched` wake names the ticket, the reason and the way out, "set the ticket's Status cell back to exactly `TO-DO`", once per ticket and reason

#### Scenario: the retry
- WHEN the Lead sets the ticket's cell back to exactly `TO-DO`
- THEN the next round tries it again; any other value (for example `TO-DO · retry`) does not retry within the run, and a new drive reads a cell that starts with `TO-DO` as TO-DO

### Requirement: An answer resumes the same attempt
`answer` SHALL resume the worker on the same task id, and an answer SHALL name no other attempt of the unit.

#### Scenario: the resume
- WHEN the Lead answers a unit's request with `answer`
- THEN the worker is resumed on the same task id with the answer, no new attempt is created, and a report written after the answer under that id passes the gate

#### Scenario: a foreign attempt id
- WHEN `decide … answer` names an attempt id of the unit other than the request's `task` (the unit followed by a round letter `r`, `d`, `o`, `p` or `a` and a number, in any case, so `T1R1` names `t1r1`)
- THEN it exits 2, writes no decision, and names the id it expects; an uppercase form of the expected id is accepted, and one shared `attempt_pattern` recognises every suffix

### Requirement: One idle watchdog
The Lead SHALL be asked about a quiet agent only when its process is gone or it has shown no activity for `--idle-minutes` (default 60), never earlier and never twice.

#### Scenario: quiet for --idle-minutes
- WHEN a unit's agent state, gate and CI show nothing new for `--idle-minutes` and its agent is not reported `working`
- THEN the Lead is asked once; any change restarts the quiet time, and a shorter quiet time asks nobody

#### Scenario: a working agent
- WHEN `receive_events` reports a unit's agent with `runtime_state: working`
- THEN the idle watchdog does not count it until it has been `working` for `--working-minutes`, when the request says how long; the window is in memory and starts empty at each drive start

#### Scenario: a skipped unit
- WHEN the idle watchdog skips a unit (its gate is `requested`, `awaiting-merge` or parked)
- THEN that unit's working window and quiet time are cleared, so a unit that returns to `working` starts fresh

### Requirement: Not-started attempts reach the Lead
The drive SHALL act on the runtime's `not_started` attention verdict on the wait that delivers it, replacing a reviewer once and asking the Lead otherwise.

#### Scenario: a worker, or a reviewer already replaced
- WHEN `receive_events` reports `not_started` for a worker's assignment, or for a reviewer already replaced in the same review round
- THEN the Lead is asked naming the agent, the attempt, the runtime's own `next` sentence and the driver's way out (look at its terminal and, if it has finished, stop it and put a fresh agent on the round), and the unit is never logged `waiting` on that agent

#### Scenario: a reviewer's first not-started
- WHEN `receive_events` reports `not_started` for a reviewer not yet replaced in this review round
- THEN the reviewer is stopped, a fresh reviewer gets the first-review brief, and no request is written

#### Scenario: an attempt that advances
- WHEN a resumed attempt advances its turn and reports
- THEN no request is raised; a verdict on an assignment no step of the drive owns ends nothing, and the drive does not re-derive the verdict from screen or output freshness

### Requirement: A worker that ends without a report is resumed once
A worker whose process ended or whose turn needs a person without a report SHALL be resumed once with the reminder to hand it in, and the Lead SHALL be asked only when it happens again.

#### Scenario: the first end
- WHEN a worker's agent fails, exits or reports `unreported` or `error` without having handed in a report
- THEN the same agent is resumed with "You ended without a report; hand it in", and no request is written

#### Scenario: the second end
- WHEN the resumed worker ends without a report again
- THEN the Lead is asked

### Requirement: An agent whose turn ends without a hand-in is answered
A worker whose turn ends with no complete or blocked report SHALL be resumed once, and the Lead SHALL be asked when it happens again.

#### Scenario: a worker's turn ends without a hand-in
- WHEN a worker's turn ends while the runtime lists its assignment as working (`idle` or `done`) and no complete or blocked report has arrived for the attempt
- THEN the driver resumes it once with "You ended without a report; finish the task, then hand it in" and writes no request

#### Scenario: it ends again
- WHEN the resumed worker's turn ends again with no complete or blocked report
- THEN the Lead is asked once, naming the worker and the text of its last progress report

#### Scenario: a late reviewer complete
- WHEN a reviewer whose idle request is still undecided reports `complete`
- THEN its verdict is taken as for any reviewer and the request closes as resolved by the worker with a decision that says so; once the Lead has decided, a late `complete` is ignored

### Requirement: The ledger lock is bounded
The driver and every Lead command SHALL take the ledger lock through one helper and one deadline rule.

#### Scenario: a held lock
- WHEN the driver books a change while a Lead command holds the ledger lock
- THEN it waits with jittered backoff (0.2 s growing to 5 s) under one monotonic 60 s deadline that counts the lock waits and the sleeps alike, then books the change, and the drive does not exit

#### Scenario: one helper
- WHEN the driver and a Lead command both write the ledger
- THEN they take the lock through `ledger.locked` under the same deadline rule

### Requirement: Ledger kind marker
A ledger SHALL carry its kind before any file a worker reads exists.

#### Scenario: a new or unmarked ledger
- WHEN the orchestrator creates a ledger, or makes its next locked write to a ledger that lacks the marker
- THEN the ledger carries `"kind": "agent-orchestrator/ledger"` beside `version: 1`, on disk before the contract or a brief exists

#### Scenario: another kind
- WHEN the ledger is of another kind
- THEN it is refused

### Requirement: Lead reads are snapshots
A Lead read command SHALL read an unlocked snapshot, and any write it makes SHALL revalidate under the lock.

#### Scenario: a read that then writes
- WHEN `show`, the read half of `complete`, or `evidence` runs during a drive and then writes
- THEN the write takes the lock and revalidates against the current ledger, refusing with `the ledger changed since it was read` when the keys it decided on moved, and writes nothing

### Requirement: A crashed driver is visible
A driver that fails or is stopped by a signal SHALL log the crash, wake the Lead and exit non-zero, and `await` SHALL say so.

#### Scenario: a crash
- WHEN the ledger stays busy past the deadline, any other exception escapes the driver during startup, the loop or the finalization, or the driver receives SIGTERM or SIGHUP
- THEN the driver logs `crashed <reason>` (`crashed ledger busy >60s` for the ledger, `crashed signal SIGTERM` for a signal), writes a `crash` wake without taking the ledger lock, and exits non-zero; a `run` refused because another driver holds the run lock logs no crash

#### Scenario: await on a dead driver
- WHEN `await` runs while no driver holds the run lock and the run has not finished
- THEN it returns `crashed -> <log line>` when the driver logged a crash, and `driver gone without a crash log` when a driver started for the run and died without one; a wake the Lead has not seen is printed first, and a run whose driver has not started or holds the run lock is still awaited

### Requirement: A failed wait does not stop the driver
A failed runtime `receive_events` SHALL be logged and the loop SHALL go on, leaving a failure that persists to the idle watchdog.

#### Scenario: one failed wait
- WHEN the runtime refuses or fails a `receive_events` call
- THEN the driver logs `wait-failed` with the runtime's text and waits again on its next tick, with no crash

#### Scenario: wait keeps failing
- WHEN every `receive_events` call fails for `--idle-minutes`
- THEN the idle watchdog asks the Lead once, naming the last wait failure

### Requirement: A fresh spawn never lands on a live pane
The driver SHALL spawn a fresh agent under a name only when the runtime says no agent holds that name.

#### Scenario: status unknown
- WHEN the runtime's status for the name is `unknown` for a reason other than not found
- THEN no spawn runs and the unit is stranded naming the agent and the runtime's reason

#### Scenario: name free
- WHEN the runtime's status for the name is not found or exited
- THEN the fresh agent is spawned as before

### Requirement: Intents before sends
The driver SHALL book an intent before it spawns or resumes an agent.

#### Scenario: booking
- WHEN the driver is about to spawn or resume an agent (a first spawn, an attach to a live pane, a fix round's, an answers round's or a chase's hand-over, a payload repair)
- THEN it books an intent in the ledger's `intents` with a fresh UUID `operation_id` before it calls the runtime with it, and binds the intent to the assignment the runtime answers

#### Scenario: a runtime that refuses operation ids
- WHEN the runtime refuses operation ids
- THEN no unkeyed send is made, and the Lead gets a request (`retry` or `skip`); a first spawn gets the ticket's `not-dispatched` wake

### Requirement: A restart resolves open intents
A restarted driver SHALL look up an open intent before it acts on it.

#### Scenario: a known operation
- WHEN the driver restarts and an agent's intent is open, and `agent-runtime call operation` answers `absent`
- THEN it acts again under a new intent

#### Scenario: an adopted assignment
- WHEN the lookup answers `bound`, `working`, `blocked`, `decision`, `complete` or `failed`
- THEN the driver adopts that assignment without sending

#### Scenario: an unknown operation
- WHEN the lookup answers `pending`, `unknown`, an answer the driver does not know, or fails
- THEN it raises a Lead request ("the resume may or may not have reached <worker>: retry or skip") and sends nothing on its own, looking the key up once; the Lead's `retry` runs the held step again under a new intent, and any decision settles the held intent

### Requirement: A failed gate is booked once
A gate failure SHALL be booked in one ledger write before any git or gh call.

#### Scenario: a failing gate
- WHEN a gate fails
- THEN the round increment, the report's checkpoint, the next phase (a fix round, or the Lead's request past the cap) and the draft the pull request still owes (`fix.draft`) are booked in one ledger write, and a restart after a crash anywhere later counts the round once

### Requirement: Ledger invariants
A ledger write SHALL refuse a state that breaks an invariant.

#### Scenario: a broken ledger
- WHEN a ledger is written, or captured and read with `ledger check`, with a park carrying no release key, or a gate the driver does not know
- THEN the write is refused naming the invariant, the task and the way out, `agent-orchestrator ledger check` reports the same on a captured ledger with exit 2, and a ledger the driver itself finishes on passes

### Requirement: Request files are repaired
The driver SHALL rewrite an unusable request file from the ledger before it waits on the Lead.

#### Scenario: an empty request
- WHEN a unit's request file is missing or does not validate (a crash left it empty)
- THEN the driver writes it again from the ledger before it waits, so `decide` can still answer it; a readable request is never rewritten

### Requirement: Decisions match the request's contract
A decision SHALL be written in the contract version of the request it answers, and the driver SHALL refuse one it cannot read.

#### Scenario: the version follows the request
- WHEN the Lead answers an open request
- THEN the decision is written in the contract version of that request

#### Scenario: a mismatched decide --json
- WHEN `decide --json` names a contract version the request does not carry
- THEN the decision is refused naming both versions and the way out, and nothing is written

#### Scenario: an unreadable version
- WHEN the driver reads a decision whose contract version it does not read
- THEN it asks the Lead again naming the reason and the way out (restart the driver on the current code), and applies no decision

### Requirement: Archive retry needs ACCEPTED
A `retry` for the archive unit SHALL wait for the plan to be ACCEPTED.

#### Scenario: decide
- WHEN the Lead answers the archive unit with `retry` while the plan's state is not ACCEPTED
- THEN the decision is refused naming the state and the way out, the request stays open and no decision is written

#### Scenario: the driver
- WHEN the driver applies a `retry` for the archive unit while the plan's state is not ACCEPTED
- THEN it builds no archive and opens no pull request for that retry, and books a request for the Lead naming the state and the way out

### Requirement: Check tiers are read from the config
`.orchestrate/config.yaml` SHALL be able to declare `checks.fast`, `checks.affected` and `checks.full.run`.

#### Scenario: the keys
- WHEN the config carries a `checks` node
- THEN `checks.fast`, `checks.affected` and `checks.full.run` (strings) are read, each optional; an unknown key, or a placeholder in `affected` other than `{base}` and `{paths}`, is refused naming its dotted path and the fix

#### Scenario: no tiers
- WHEN `plan check` runs in a repo whose config declares no `checks` node
- THEN it prints one warning on stderr naming `.orchestrate/config.yaml` and the fields, exits 0, and workers are briefed with `--gate`, or the full-CI-gate default

### Requirement: A repository names the CI checks the verdict ignores
`.orchestrate/config.yaml` SHALL be able to name, under `ci.ignore`, the pull request checks that never decide whether a pull request's CI is green, pending or failed.

#### Scenario: the key
- WHEN the config carries `ci.ignore`
- THEN it is read as a non-empty list of non-empty check names; any other value is refused naming `ci.ignore` and the fix

#### Scenario: an ignored check fails
- WHEN a pull request's checks hold a failed or cancelled row whose name `ci.ignore` lists, and every other row passed or was skipped
- THEN its CI is green, and that row is in no fix round's evidence

#### Scenario: an ignored check is pending
- WHEN a pull request's only pending row is one whose name `ci.ignore` lists, and every other row passed or was skipped
- THEN its CI is green

#### Scenario: no key
- WHEN the config names no `ci.ignore`
- THEN every row `gh pr checks` prints counts, as before

### Requirement: Check tiers brief the worker
A ticket worker's required checks SHALL be the repository's check tiers, or the named gate alone.

#### Scenario: tiers
- WHEN a ticket worker is briefed in a repo whose config declares check tiers and the run names no `--gate`
- THEN its required checks are `checks.fast` and `checks.affected` with `{base}` rendered as the run's `--base` ref as given and `{paths}` as the ticket's paths, each shell-quoted and space-joined; the "Before you hand in, run:" line lists exactly those, one other line names `checks.full` as the check CI runs, and the brief no longer asks for the repository's full CI gate

#### Scenario: a named gate
- WHEN a run names `--gate` in a repo whose config declares check tiers
- THEN the required checks are the named gate commands alone and the tiers are not applied

#### Scenario: overlapping tiers
- WHEN `checks.fast`, the rendered `checks.affected` and `checks.full.run` render the same command, whitespace apart
- THEN the required checks list it once, the brief neither lists it twice nor tells the worker not to run it

#### Scenario: a distinct full
- WHEN `checks.fast` and the rendered `checks.affected` differ from `checks.full.run`
- THEN the assignment keeps `fast` and the rendered `affected` as its required checks, and a distinct `full` is named only as the whole suite CI runs

### Requirement: This repository declares check tiers
An orchestrate run in this repository SHALL be briefed with check tiers.

#### Scenario: the repo config
- WHEN an orchestrate run starts in this repository
- THEN its config declares `fast` as the unit suite, `affected` selecting through pytest-impacted from `{base}`, and `full` as the whole suite in parallel, and `plan check` prints no tiers warning

### Requirement: Workers run tests in the foreground
A brief that carries required checks SHALL say how to run them.

#### Scenario: the run discipline
- WHEN a worker receives a brief that carries its required checks
- THEN it tells the worker to run those checks and only the test files it wrote or changed, each in the foreground under a timeout, to read failures from that run and to re-run only the tests that failed, naming no runner, flag or file of any one repository

### Requirement: The reviewer brief gives one pass
The first-review brief SHALL give the reviewer's pass as numbered steps in one order, with every path it works from named.

#### Scenario: the pass
- WHEN a reviewer receives the brief for a unit's first review
- THEN the brief names the ticket's scenarios (the task file), the diff `base...head`, the implementer's report, the plan and the repository's rules files, and gives the pass in order: read the whole diff first; name what a user or caller would hit (wrong behaviour, data loss, a lost wake, a run that cannot finish or restart, a satisfied scenario no test proves, a test that still passes with the change reverted); judge the protection added or lost by test changes; read a library's or tool's documentation when a claim depends on it; make each finding one checkable claim about one quoted line

#### Scenario: the reviewer reads and judges only
- WHEN a reviewer receives the brief
- THEN it is told to run no command other than git reads, to leave formatting, lint, failing tests and conflicts to CI, and to hand in the verdict as the text of its `report` call

#### Scenario: the paths
- WHEN the brief is printed
- THEN every path it names is a file that exists or a collection with its number of files, with no glob over the unit's run directory

### Requirement: A re-review resumes the reviewer on the fix
A re-review SHALL go to the reviewer session that holds the change, with the fix diff and what the fix was asked to answer, and nothing else.

#### Scenario: the same session
- WHEN a unit that was reviewed reports again and its reviewer's pane is live
- THEN the same reviewer is resumed with `since..head` (the last reviewed commit to the reported head), the worker's report and the findings file of the round it answers; the message holds no instruction to re-read the whole change, and when the last verdict blocked it says to check each earlier finding against the fix

#### Scenario: a reviewer that is gone
- WHEN the reviewer's pane is gone at a re-review
- THEN a fresh reviewer gets the first-review brief, and a block it hands in gets a fix round like any first review

#### Scenario: still blocked
- WHEN a re-review of a unit whose last verdict blocked blocks again
- THEN the unit gets a fix round with the new findings, and the Lead is asked only when the unit's failed rounds pass the fix-round cap

### Requirement: Workers are briefed on the tdd skill
A worker's contract SHALL name the `tdd` skill and inline its admission rules for a backend with no skill loader.

#### Scenario: the worker
- WHEN a YAML plan's worker is briefed
- THEN its packet names the `tdd` skill and inlines that skill's admission and cost rules for a backend with no skill loader; its report carries no test cost and no scenario ID names a test

### Requirement: A drive parks on a plan it cannot use
A live drive SHALL park, not give up the plan, when it reads a plan it cannot use.

#### Scenario: the park
- WHEN a live drive reads a plan it cannot use (its bytes changed, it does not load, or it lost its `approval` span) and nothing is in flight
- THEN it records the park in its ledger under `park` (`cause`, `error`, the `digest` of the approval it holds and the `since` of the park), shows it in `attention.md`, wakes the Lead naming a way out that works (`plan approve --base` at the approval's own base, or the snapshot to restore from), and starts no new work while parked

#### Scenario: a repeated wake
- WHEN a drive has been parked for 15 minutes with nothing in flight
- THEN it wakes the Lead again naming the way out, and every 30 minutes until the park ends

#### Scenario: a lost approval span
- WHEN a live drive reads the plan it holds with no `approval` span
- THEN it recovers the approval from the snapshot it holds and keeps running, and the plan it reads is the approved one

#### Scenario: a re-approval
- WHEN the Lead runs `plan approve` on a plan whose `approval` span was lost while a drive held it
- THEN the re-approval succeeds at the approval's own base and the plan file carries its `approval` span again

#### Scenario: a run that ends parked
- WHEN a run ends while units are parked
- THEN the ledger and `attention.md` name the park, its cause and the way out, and the run's exit says the units are parked rather than that it had nothing to do

### Requirement: Pointers name one file
Every instruction the engine renders SHALL point at a file that exists, the file the reader writes, or a collection with its number of files.

#### Scenario: a pointer
- WHEN the engine renders an instruction for an agent or a person
- THEN each pointer names a file that exists, the file the reader is asked to write, or a collection with its number of files; no pointer is a glob, a bare directory to search, or a request for the newest file

#### Scenario: a pointer that resolves to nothing or several
- WHEN a pointer resolves to zero or several files
- THEN it is refused naming the pointer, the expected file and the way out

### Requirement: Launch hands over the Lead's environment
`launch` SHALL start the driver with the Lead's environment and leak no value.

#### Scenario: the environment
- WHEN `launch` starts the driver
- THEN the driver runs with the Lead's environment minus the pane and session variables (the terminal id, `CLAUDECODE`, `CLAUDE_CODE_*`), and no value is written to argv or logs: the environment travels in a mode 0600 file the pane deletes at start

### Requirement: Narration
The driver SHALL narrate a run on stderr, opening with a banner.

#### Scenario: a line
- WHEN the driver narrates a run
- THEN each line carries the time, the unit, the step (one of `narrate.STEPS`), a kind symbol and the text, the attempt last; colour is used only on a terminal with `NO_COLOR` unset; a `wait` the unit already said is repeated only every 5 minutes as `(still, Nm)`, and any other line of the unit resets it; run-dir paths are relative, the home is `~`, a GitHub PR URL is `#N`, and the text is cut at 200 characters

#### Scenario: the banner
- WHEN a drive starts
- THEN before any worker line the driver writes the `narrate.LOGO` wordmark, then the plan's slug and goal, its ticket count by status, the repository and base, `--max-workers`, the `--gate` commands when any, the route source and one line per class route (`backend · model · effort`, `effort by matrix` when the matrix decides) and one per step route

#### Scenario: the running engine
- WHEN a drive starts
- THEN its banner and additive `start` event field name the same engine identity sampled once for that launch: the loaded driver's source checkout revision when known, otherwise its package version or `unknown`, never the target repository's revision; an unavailable identity does not prevent launch

### Requirement: Usage rolls up
Usage figures SHALL be summed over a ticket's assignments and `null` when any assignment lacks them.

#### Scenario: the rollup
- WHEN `events.rollup` totals a ticket whose assignments reported usage dicts with different keys, or one of whose assignments never reported usage
- THEN each key is the sum over the ticket's assignments when every assignment reported it, and `null` when any did not; a ticket none of whose assignments reported usage stays `unknown`

#### Scenario: attempts
- WHEN the driver writes `attempts.jsonl`
- THEN each record is schema 3: `tokens` carries `input`, `output`, `cached`, `cache_write` and `reasoning`, the record carries `cost_usd`, and `counters.model_calls` and `counters.tool_calls` are summed from usage, each `null` when any of the attempt's assignments lacks it; `evidence-manifest.json` names the new fields

#### Scenario: a missing cost
- WHEN a ticket's worker reports usage with `cost_usd` and its reviewer reports usage without it
- THEN `metrics.json` and `attempts.jsonl` sum the tokens and calls with `cost_usd` null; when both report `cost_usd`, both files sum it

### Requirement: A message held behind an open request reaches the Lead
The driver SHALL wake the Lead the moment it holds a worker's message behind its unit's open request, and SHALL list the held message in that request.

#### Scenario: a message is held
- WHEN a worker sends a blocked or decision message while its unit has an open request
- THEN a `held` wake names the unit, the open request's number, the message kind and its text

#### Scenario: the open request lists it
- WHEN the Lead reads the open request after a message was held
- THEN the request file's `held` list carries that message's kind, text and arrival time

### Requirement: The playbook brief is rendered for a run
`orchestrate.py playbook brief <plan>` SHALL print the playbook agent's brief filled with the run's stalls and the paths of both playbooks and their pending copies.

#### Scenario: the brief carries the stalls and the paths
- WHEN the Lead runs `playbook brief` on a live or finished run
- THEN the printed brief holds, per unit with a request or a fact wake, its requests with the Lead's decisions and reasons, its held messages and its fact wakes, then the orchestration playbook's path, the repository playbook's path, and the path of each pending copy

#### Scenario: the repository playbook's path
- WHEN `.orchestrate/config.yaml` names `playbook: <path>`, or names none
- THEN the brief names that path, or `.orchestrate/playbook.md` when none is named, and says the file is empty when it does not exist

#### Scenario: rewrites chain within a run
- WHEN `playbook brief` runs and the run holds no pending copy of a playbook, or already holds one
- THEN the pending copy is seeded from the live playbook (empty when it is missing), or the one already there is kept unchanged

### Requirement: A finished run names its pending playbook rewrites
The run's finish summary SHALL name each pending playbook copy that differs from its live playbook, and SHALL leave the live playbook unchanged.

#### Scenario: a pending rewrite differs
- WHEN a run finishes holding a pending copy that differs from its live playbook
- THEN the finish summary names the pending path, the live path and the lines added and removed, and the live file is unchanged

#### Scenario: no rewrite
- WHEN a run finishes with no pending copy, or with one equal to its live playbook
- THEN the finish summary says nothing about playbooks

### Requirement: The orchestration playbook stays within its ceiling
The suite SHALL hold the shipped orchestration playbook to 250 lines and to categories that each carry Signs, Cause and Unblock.

#### Scenario: over the ceiling
- WHEN the shipped orchestration playbook holds more than 250 lines
- THEN the suite fails naming the line count and the ceiling

#### Scenario: a category without its parts
- WHEN a category of the shipped playbook lacks Signs, Cause or Unblock
- THEN the suite fails naming the category and the missing part

### Requirement: An unchanged head keeps its verdict
A unit that reports the head its last verdict judged SHALL keep that verdict instead of being reviewed again.

#### Scenario: a passing verdict carried
- WHEN a unit reports a head equal to the commit its last passing verdict reviewed
- THEN no reviewer is started and the unit goes on to CI with that verdict

#### Scenario: a blocking verdict carried
- WHEN a unit reports a head equal to the commit its last blocking verdict reviewed
- THEN no reviewer is started and the unit gets a fix round with that verdict's blocking findings, counted toward the fix-round cap

### Requirement: A rebase round carries the open review findings
A conflict fix round SHALL deliver the blocking findings of the unit's newest verdict when that verdict judged the head being rebased.

#### Scenario: findings on the rebased head
- WHEN a unit whose newest verdict blocked on its reported head gets a conflict fix round
- THEN the rebase brief lists that verdict's blocking findings beside the rebase item

#### Scenario: findings on an older head
- WHEN a unit whose newest verdict judged an older head than its reported one gets a conflict fix round
- THEN the rebase brief lists only the rebase item

### Requirement: An archive keeps a requirement a ticket already wrote
The archive SHALL count an added requirement that the spec already holds with the plan's text, and a removed requirement the spec no longer holds, as applied, and SHALL refuse an added one the spec holds with other text.

#### Scenario: the same text
- WHEN the spec already holds an added requirement's title with the text the plan renders for it, whitespace and scenario heading names aside
- THEN the archive leaves that block as it is, applies the plan's other changes, and raises no refusal for it

#### Scenario: a removal a ticket already made
- WHEN the spec no longer holds a removed requirement's title
- THEN the archive applies the plan's other changes and raises no refusal for it

#### Scenario: other text
- WHEN the spec holds an added requirement's title with text that differs from the plan's
- THEN the archive refuses naming that title, and writes nothing

#### Scenario: a plan check reads a written requirement
- WHEN `plan check` or `plan approve` reads a plan whose added requirement the spec already holds with the plan's text
- THEN it raises no problem for it

### Requirement: Every refused hand-in names every problem
A refused verdict, findings file or decision SHALL name every problem it holds in one refusal.

#### Scenario: a reviewer's verdict or a Lead's decision holds more than one problem
- WHEN a reviewer's verdict or a Lead's decision holds more than one problem
- THEN the refusal names each of them

### Requirement: A task brief lets the worker reach the change
The task brief SHALL start a worker from its ticket's paths without fencing it in, accept a mutation red for a scenario that already holds, and bound each check it runs.

#### Scenario: paths are a start
- WHEN a ticket's task brief is written
- THEN it lists the ticket's paths as where to start and says to edit any other file the change needs, and no line of it limits edits to those paths

#### Scenario: mutation red
- WHEN the contract, a task brief or a review brief is written
- THEN it says a scenario that already holds at the base takes as red its test's failing output under a temporary mutation of the code, labelled `mutation red`

#### Scenario: checks under a timeout
- WHEN a task brief names the checks to run
- THEN it says to run each under a timeout of a few times its usual run time, and to kill a check that hangs and report it `failed` with a reason

### Requirement: The contract says where each hand-in goes
The contract SHALL tell a worker where progress, choices, unrelated check failures and host refusals go, so that none of them reaches the Lead as a question.

#### Scenario: progress and choices
- WHEN the contract is written
- THEN it says progress goes in `report(kind=progress)`, a plain message is only for a question the worker needs answered, and a choice the Lead need not make is taken and listed in the report's `decisions`

#### Scenario: an unrelated failing check
- WHEN the contract is written
- THEN it says a check that fails for a cause the change did not touch is handed in COMPLETE with that check `failed` and a reason, never BLOCKED

#### Scenario: a host refusal
- WHEN the contract is written
- THEN it says that when the host refuses a push, a pull request or an install, the worker commits locally and hands in BLOCKED naming the command and the refusal

### Requirement: Selective test admission
The driver SHALL ask workers and reviewers to judge related tests together by the protection they add or preserve, without requiring a separate test for each scenario.

#### Scenario: a worker chooses evidence
- WHEN the contract and task brief are written
- THEN they ask for red evidence for each scenario, allow a test to prove several, and ask the worker to explain each changed group's protection and cost in the report's `notes`

#### Scenario: a reviewer judges a test change
- WHEN the reviewer receives the first-review brief
- THEN it directs the reviewer to compare changed and removed assertions with the still-valid baseline and the other candidates, treat duplication or cost alone as advisory with a concrete alternative, and block lost required protection

### Requirement: A fix round asks for the cause, not the instance
The briefs of a fix round SHALL ask for failing evidence for each finding being fixed and a search for the same pattern, and SHALL keep a Lead's ruling in the worker's report.

#### Scenario: red first and the pattern
- WHEN a review fix round's brief is written
- THEN it asks for failing test output for each finding before its fix, allowing a test to demonstrate several failures, and for a search of the code for the same pattern, the other places fixed or listed in the report's `notes`

#### Scenario: the ruling is kept
- WHEN a Lead's answer is sent to a worker
- THEN its brief tells the worker to copy the Lead's ruling into its report's `notes`

### Requirement: A re-review judges the fix
The re-review brief SHALL bound a block to the earlier findings and the fix's own changes, and SHALL treat a recorded Lead ruling as settled.

#### Scenario: what a re-review blocks on
- WHEN a re-review brief is written
- THEN it says to block only on an earlier finding that still holds or on a defect inside `since..head`, and to hand in anything else as advisory

#### Scenario: a ruling is settled
- WHEN a re-review brief is written
- THEN it says a Lead ruling in the worker's report `notes` is settled and is not raised again

### Requirement: A plan gap found in review goes to the Lead
A reviewer that finds the ticket leaves a behaviour undecided SHALL ask the Lead, and the driver SHALL raise no fix round for it.

#### Scenario: the brief says so
- WHEN a review brief is written
- THEN it says a behaviour the ticket and plan leave undecided is handed in as `report(kind=decision)` with the question, not as a finding

#### Scenario: the driver asks the Lead
- WHEN a reviewer hands in `report(kind=decision)` while its unit is at `reviewing`
- THEN the Lead is asked with the reviewer's question and no fix round is raised

### Requirement: A refused report names every problem
A refused report SHALL name every problem it holds in one refusal, and the contract's example SHALL hold only fields the worker fills.

#### Scenario: several problems
- WHEN a worker hands in a report with more than one problem
- THEN the refusal names each of them

#### Scenario: no driver-owned field in the example
- WHEN the contract is written
- THEN its report example holds neither `review_rounds` nor `usage`, and `Report` still accepts it

### Requirement: A worker waiting on a prompt is named as such
A worker whose terminal waits on a prompt SHALL reach the Lead as a terminal waiting on a prompt, not as a worker that reported blocked, in one request that lasts no longer than the prompt.

#### Scenario: `receive_events` reports a worker's assignment blocked by its terminal and the worker handed in no report
- WHEN `receive_events` reports a worker's assignment blocked by its terminal, the worker handed in no report, and no permission request of that worker is open
- THEN the request says its terminal waits on a prompt (a permission dialog or a login) and to read it with `hc read`, settle it, then answer or retry

#### Scenario: the prompt is gone
- WHEN the request is still open and its prompt closes, seen as the assignment `working` with a runtime state of working, idle or done, or as its permission request ending
- THEN the request is expired, the unit goes back to the step it was on, and one `expired` wake says the prompt is gone and to send no keys

#### Scenario: the waiting worker completes
- WHEN the assignment the request was raised for sends `complete` before the Lead decides
- THEN the request is resolved and the hand-in is read, not held

### Requirement: An idle unit waiting on CI says so
The idle request for a unit waiting on CI SHALL say what CI reported.

#### Scenario: the idle watchdog asks about a unit waiting for CI on a pull request with no checks reported
- WHEN the idle watchdog asks about a unit waiting for CI on a pull request with no checks reported
- THEN the request says no checks were reported on that pull request and names `--local-ci` and `skip` as ways out

### Requirement: The contract names the only hand-in
The contract SHALL tell a worker that its hand-in is the report JSON with status COMPLETE or BLOCKED, and that a progress report never ends its turn.

#### Scenario: the contract is written
- WHEN the contract is written
- THEN it says a progress report never ends the turn, and the hand-in is the report JSON with status COMPLETE or BLOCKED, never a PARTIAL status block

### Requirement: The Lead sends a note to a ticket's worker
`agent-orchestrator message <plan> <ticket> "<text>"` SHALL put the Lead's note in the inbox of the ticket's live worker through the run's driver.

#### Scenario: a note is saved
- WHEN the Lead runs `message` for a ticket whose live worker has not handed in
- THEN the command saves the note in the run's ledger and answers with the ticket, the worker and the note's id

#### Scenario: a note is delivered
- WHEN the driver starts a round or returns from its wait and a saved note has not been sent
- THEN it sends the note's text to the ticket's worker with the runtime's `message`, under the driver's own lead identity

#### Scenario: a note is logged
- WHEN a note is saved or sent
- THEN `events.jsonl` gains an event for that step naming the ticket and the note's id

### Requirement: A note that cannot reach its worker is refused
The `message` command SHALL refuse a note its ticket's worker cannot act on, save nothing and name the reason and the way out.

#### Scenario: no live worker
- WHEN the Lead runs `message` for a ticket that has no live worker
- THEN the command refuses, saying the ticket has no live worker

#### Scenario: an open permission dialog
- WHEN the Lead runs `message` while the worker's terminal shows a permission dialog
- THEN the command refuses, saying a dialog is open in that terminal and must be settled first

#### Scenario: the work is handed in
- WHEN the Lead runs `message` for a ticket whose hand-in the driver has accepted
- THEN the command refuses, naming the step the ticket is at

### Requirement: A hand-in goes back with an unread note
The driver SHALL return a valid hand-in to its worker with the text of every note it cannot show that worker has read, once per note.

#### Scenario: no sign the note was read
- WHEN a valid hand-in arrives from an assignment that has made no progress report since the note was sent
- THEN the driver resumes the same worker with the note's text and asks it to hand in again

#### Scenario: progress after the note
- WHEN a valid hand-in arrives from an assignment that made a progress report after the note was sent to it
- THEN the hand-in is gated as usual

#### Scenario: the note was already returned
- WHEN the worker hands in again after its hand-in went back with the note
- THEN the hand-in is gated as usual

### Requirement: A note leaves the ticket's state alone
A note SHALL neither answer a request nor count as a failure of the ticket.

#### Scenario: no count moves
- WHEN a hand-in goes back with a note
- THEN the ticket's fix round and refused hand-in counts are unchanged

#### Scenario: the return is logged
- WHEN a hand-in goes back with a note
- THEN `events.jsonl` gains a `note-returned` event naming the ticket and the note's id

#### Scenario: an open request
- WHEN the Lead runs `message` for a ticket whose worker has not handed in and whose request is open
- THEN the command's answer names the request that still needs `decide`

### Requirement: A saved note survives an interruption
A saved note SHALL stay owed to the ticket until a worker of that ticket has it.

#### Scenario: no driver is running
- WHEN the Lead runs `message` while the run has no driver and the ticket's worker is live
- THEN the command saves the note and its answer says the next launch delivers it

#### Scenario: a restart after the send
- WHEN a driver stops after it sent a note and before it recorded the send, and a new driver starts
- THEN the new driver sends the note under the same message id, so the worker's inbox holds it once

#### Scenario: a new attempt
- WHEN a new attempt of the ticket hands in while a note sent to an earlier attempt has no sign of being read
- THEN the hand-in goes back with that note

### Requirement: The Lead alone sends notes
Sending a note SHALL belong to the Lead of the run.

#### Scenario: a worker runs the command
- WHEN a spawned worker runs `message`
- THEN the command refuses, saying notes belong to the Lead

#### Scenario: the Lead has guidance mid-ticket
- WHEN a Lead that follows the orchestrate skill has guidance for a ticket its worker is still building
- THEN it runs `message` for that ticket instead of waiting for a review round

### Requirement: An implementer's shell prompt is judged before a person is asked
The permission hook SHALL judge a shell command's permission prompt only in the session of a run's current implementer, and SHALL leave every other prompt as it is.

#### Scenario: another session's prompt
- WHEN a shell command prompts in a session that is not a run's current implementer (a person's session, a reviewer, a worker a Lead spawned itself, a worker whose ticket moved on, or a native subagent)
- THEN the hook answers nothing and the normal prompt stays

#### Scenario: another tool's prompt
- WHEN the prompt is for anything other than a shell command
- THEN the hook answers nothing and the normal prompt stays

#### Scenario: a hook that cannot decide
- WHEN the hook fails, gets input it cannot read, or cannot read the run's state
- THEN it answers nothing and the normal prompt stays

### Requirement: Claude and Pi implementers get the same judgement
The hook SHALL judge a command by one set of rules, whichever harness asks.

#### Scenario: one command, two harnesses
- WHEN the same command in the same worktree prompts in a Claude implementer and in a Pi implementer
- THEN both get the same verdict with the same reason

#### Scenario: a path outside the project on Pi
- WHEN Pi asks about a path outside the project instead of a shell rule
- THEN the Pi link passes the prompt on unanswered

### Requirement: A delete inside the ticket's own folders is allowed
The hook SHALL allow `rm` only when every target is a plain path below the ticket's worktree or the session's own temporary folder.

#### Scenario: targets inside
- WHEN every target of an `rm` is a plain path below the ticket's worktree or the session's temporary folder
- THEN the hook allows the command

#### Scenario: a target outside
- WHEN a target leads outside both folders, through an absolute path, a `..` or a symlinked folder
- THEN the hook does not allow the command and marks it as one only a person may allow

#### Scenario: the folders themselves and `.git`
- WHEN a target is the worktree itself, the temporary folder itself, or lies in a `.git`
- THEN the hook does not allow the command and marks it as one only a person may allow

### Requirement: A reset that keeps every file is allowed on the ticket's branch
The hook SHALL allow `git reset` only when it changes no file and the ticket's own branch is checked out in the ticket's worktree.

#### Scenario: a soft or mixed reset
- WHEN an implementer runs a soft or mixed `git reset` in the ticket's worktree with the ticket's branch checked out
- THEN the hook allows the command

#### Scenario: a hard reset
- WHEN an implementer runs `git reset --hard`
- THEN the hook refuses it with a reason that names `git reset --soft` and restoring single files by name

#### Scenario: another branch, folder or configuration
- WHEN another branch is checked out, or the command points git at another folder or changes git's configuration
- THEN the hook does not allow the command

### Requirement: A force push is allowed only with a lease to the ticket's own branch
The hook SHALL allow a force push only when it uses `--force-with-lease` and its one destination is the ticket's own branch on the run's remote.

#### Scenario: a lease to the ticket's branch
- WHEN an implementer pushes with `--force-with-lease` and names the ticket's own branch as the only destination on the run's remote
- THEN the hook allows the command

#### Scenario: a plain force
- WHEN a push to the ticket's own branch forces without a lease, through `--force`, `-f` or a `+` before the branch
- THEN the hook refuses it with a reason that names `--force-with-lease`

#### Scenario: any other destination
- WHEN a force push names no destination, another branch, another remote, several branches or a deletion
- THEN the hook does not allow the command and marks it as one only a person may allow

### Requirement: A joined command is allowed only when every step is safe
The hook SHALL allow a command of several steps only when it can read every step and each step is safe on its own, and SHALL refuse any command it cannot fully read.

#### Scenario: every step is safe
- WHEN every step of a joined command is one the hook allows alone or one on its short list of harmless steps
- THEN the hook allows the whole command

#### Scenario: a step that is not safe
- WHEN the hook can read a joined command and one step is neither, such as a test run or a symlink made just before a delete
- THEN the hook refuses it with a reason that names that step and asks for each step as its own command

#### Scenario: a command the hook cannot read
- WHEN a command holds a variable, a substitution, a glob, a redirect, a heredoc, a loop or a wrapper that hides another command
- THEN the hook refuses it with a reason that names what it could not read and asks for the inner command on its own with plain paths

### Requirement: The command that will run is the one judged
The hook SHALL judge the command as it stands after every other hook has changed it.

#### Scenario: a rewritten command
- WHEN another hook rewrote the command before the prompt opened
- THEN the verdict is about the rewritten command

#### Scenario: the output filter
- WHEN a step carries the output filter `rtk` in front of a command the hook knows
- THEN the step gets the verdict of the command behind the filter

### Requirement: A command the hook leaves goes to the drive's Lead first
The hook SHALL hold a prompt it neither allows nor refuses while the run's Lead allows that one command once or refuses it with a reason.

#### Scenario: the Lead's request
- WHEN the hook neither allows nor refuses an implementer's command and a Lead may allow it
- THEN the Lead's request shows the exact command, the worker, its worktree and why the hook left it

#### Scenario: allow once
- WHEN the Lead answers `allow once`
- THEN that command runs, and the same command prompts the Lead again the next time

#### Scenario: a refusal
- WHEN the Lead answers `refuse` with a reason
- THEN the command does not run and the worker receives the reason

### Requirement: A Lead's answer reaches only the prompt it was written for
A permission answer SHALL count only from the run's own Lead or a person, and only for the open prompt its request describes.

#### Scenario: a prompt that is gone
- WHEN the Lead answers after that prompt has closed or another command has taken its place
- THEN the answer is refused, saying the prompt is gone, and no command is allowed

#### Scenario: someone else answers
- WHEN a spawned worker or the Lead of another run answers the request
- THEN the answer is refused, naming the run's Lead as the one who may answer

#### Scenario: nobody answers
- WHEN ten minutes pass without an answer
- THEN the hook lets go and the harness's own prompt is left for the person

### Requirement: Some commands only a person may allow
The engine SHALL NOT let a Lead allow a force push the hook did not allow or a command that reaches outside the ticket's folders.

#### Scenario: the request
- WHEN the hook leaves a force push, or a command that names a path outside the ticket's worktree and temporary folder
- THEN the Lead's request offers no `allow once` and says a person must answer in the worker's terminal

#### Scenario: an allow all the same
- WHEN a Lead still answers `allow once` to such a request
- THEN the answer is refused and no command is allowed

#### Scenario: production data
- WHEN a Lead that follows the orchestrate skill reads a request whose command touches production data
- THEN it hands the request to the user and does not answer `allow once`

### Requirement: Every permission decision is logged
The run SHALL keep one log line for every verdict of the hook and every answer of a Lead.

#### Scenario: a verdict
- WHEN the hook gives a verdict
- THEN the run's permission log gains a line with the time, the worker, the verdict, the rule and the programs the command runs, without the command's arguments

#### Scenario: a Lead's answer
- WHEN a Lead answers a permission request
- THEN the run's permission log gains a line with the request, the answer and the Lead's reason

#### Scenario: a log that cannot be written
- WHEN the log cannot be written
- THEN the hook allows nothing and the normal prompt stays
