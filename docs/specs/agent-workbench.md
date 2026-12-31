# Agent workbench

The workbench is a person's view of the dispatcher and every project's plans from one Herdr panel: the dispatcher, what needs the person, the active plans and, for an opened plan, its live workers, its pull requests to merge and its tickets. It has two halves. The read commands (`agent-dispatcher overview` and `queue`, `agent-orchestrator plans list`, `workbench plans` and `workbench plan`, all `--json`) read the dispatcher's status and the orchestrator's own plan loader and ledger, write nothing and guess no join. The Herdr mod in `herdr/agent-workbench/` draws the answers of `overview`, `queue` and `workbench plan`; its logic is in pure modules (`model.js`, `data.js`) that the repository suite runs under `node --test`. Beyond those reads the mod runs the operator's `agent-dispatcher` actions, and the only commands it gives Herdr are Open and the panel button's `layout.toggle`; it writes no file. The installer side of the mod is in [installer-contract.md](installer-contract.md).

## Requirements

### Requirement: Workbench plan slugs
`plans list` and `workbench plans` SHALL list a YAML plan under its `slug:` field, and a Markdown plan beside a YAML twin of the same stem SHALL NOT be listed.

#### Scenario: a dated file name
- WHEN a YAML plan file is `<date>-<name>.plan.yaml`
- THEN its `slug` is the plan's `slug:` field (the ledger key), not the file name; a YAML plan that does not parse keeps its file-derived slug

#### Scenario: a Markdown twin
- WHEN a `.plan.md` has a `.plan.yaml` of the same stem
- THEN only the YAML plan is listed; a Markdown plan with no twin is listed as legacy

### Requirement: Machine overview
`agent-dispatcher overview --json` SHALL print one JSON object with the dispatcher's status and the active plans of every repository on this machine, and write nothing.

#### Scenario: repositories from terminals and ledgers
- WHEN one repository is known only from an open terminal and another only from a run ledger, each with an active plan
- THEN both repositories are listed as projects with their plans

#### Scenario: a plan only in a worktree
- WHEN an active plan's file exists only in a worktree of a repository
- THEN the plan is listed under that repository with the path of that file

#### Scenario: one slug in several checkouts
- WHEN several checkouts of a repository hold the same plan slug
- THEN the plan is listed once, from the checkout whose copy has the newest activity

#### Scenario: a plan that Dispatcher built
- WHEN a build of Dispatcher's own stands for a plan, or its pull request was merged
- THEN the plan is not listed as one that waits for approval; one whose build was set aside without a merge is

### Requirement: Partial overview
The overview SHALL report what it could read when a part of it fails.

#### Scenario: a checkout that cannot be read
- WHEN the plans of one checkout cannot be read
- THEN the other projects' plans are listed and `errors` names that checkout with its reason

#### Scenario: a repository without plans
- WHEN a repository has no plans
- THEN it appears in neither `projects` nor `errors`

#### Scenario: no dispatcher status
- WHEN the dispatcher's status cannot be read
- THEN the plans are listed and the dispatcher's entry is its error with the way out

### Requirement: Levels of attention
Every thing that asks for the operator SHALL have one level, one word, one sentence and one lasting event name, which every screen and channel takes from `needs_you`.

#### Scenario: urgent
- WHEN work cannot go on without the operator: an agent asks, a start waits for approval, a run failed, a result or a plan holds a question, a merge did not go live, or an issue has `needs-decision` and no run speaks for it
- THEN its level is `urgent`, and its sentence says what it waits for

#### Scenario: high
- WHEN a plan or a result only waits for approval, a pull request for its merge, or what is live for the operator's look
- THEN its level is `high`

#### Scenario: nothing to ask
- WHEN the operator stopped or cancelled a run, a later run of its issue followed it, or a plan is being planned again
- THEN it is not in the list

#### Scenario: the order
- WHEN things of both levels wait
- THEN the urgent come first, and the oldest first within a level

#### Scenario: the name of an event
- WHEN the same thing is read again
- THEN its event name is the same, also when its end is learned later or a triage that died gives its place back, and it changes once it failed again, got ready again, its pull request began to conflict or it went live

#### Scenario: a card
- WHEN the operator opens a run
- THEN the first line of its card says its level or, where it asks for nothing, what it does

### Requirement: One list by level
The TUI SHALL list everything the dispatcher runs once, by its level: what needs the operator, what is ready for them, what works and what is over.

#### Scenario: each thing once
- WHEN runs ask, are ready, go on and are over
- THEN they stand in that order, an urgent one with its sentence, a ready one and one that goes on with its step and state, and then the last issues whose runs are over

#### Scenario: nothing asks
- WHEN nothing is urgent or ready
- THEN the screen says that nothing needs the operator

#### Scenario: a paused issue
- WHEN the operator opens an issue that waits for their decision
- THEN its card opens, with what the issue says and what can be done with it

#### Scenario: a pause that was lifted
- WHEN the issue's pause is lifted on GitHub, or the operator dismissed its question here
- THEN it leaves the list within minutes, or at once

### Requirement: Work moves while an agent works
The TUI SHALL mark what an agent works on with a mark that moves, on the main screen and on a run's card.

#### Scenario: an agent works
- WHEN a triage, a plan or a build goes on
- THEN its mark moves

#### Scenario: a machine is waited for
- WHEN what was merged is on its way to the people who use it
- THEN its mark stands still, until GitHub is not asked about it any more

### Requirement: Overview needs you
The overview SHALL carry a `needs_you` list of what waits for the operator, each item naming its project.

#### Scenario: what only the operator can do
- WHEN a ticket of an active plan is the operator's own step, its lead is not working, and every ticket in progress waits for a merge or an answer
- THEN `needs_you` holds an item with its project, plan and ticket

#### Scenario: the plan moves on without the operator
- WHEN a ticket of an active plan is the operator's own step while its lead is working or another ticket is in progress
- THEN `needs_you` holds no item for it

#### Scenario: the lead did not act
- WHEN an unanswered decision or a stopped driver is two minutes old and the lead's terminal is not working or is closed
- THEN `needs_you` holds an item for it with the time it has waited since

#### Scenario: the lead is on it
- WHEN an unanswered decision or a stopped driver is younger than two minutes, or the lead is working
- THEN `needs_you` holds no item for it

#### Scenario: what the plan's own row says
- WHEN a plan has a pull request to merge while its driver runs, or a file that does not load
- THEN its entry under `projects` carries it and `needs_you` holds no item for it

#### Scenario: only merges are left
- WHEN a stopped driver is two minutes old, the lead is not working, and every ticket that is not done waits for its merge
- THEN `needs_you` holds one item for the plan, which is ready and not urgent, in place of the stopped driver

#### Scenario: not yet started
- WHEN a plan only waits for approval or for its first start
- THEN `needs_you` holds no item for it

#### Scenario: a slot with no live terminal
- WHEN a worker slot is held, no live terminal holds its worker and no interactive triage job accounts for it
- THEN `needs_you` holds an item with that slot's reservation id

### Requirement: Overview lead
The overview SHALL say of each driven plan whether the agent that leads it is working.

#### Scenario: the lead's state
- WHEN the terminal that launched a plan's drive is working, at rest or closed
- THEN the plan's `lead` carries its address and the state `working`, `idle` or `gone`

#### Scenario: a lead that stopped
- WHEN the lead is at rest and `needs_you` holds a decision or a stopped driver of its plan, with more than merges left
- THEN its state is `stopped`

#### Scenario: a lead nobody can tell
- WHEN the ledger names no lead or the terminals cannot be listed
- THEN no state is claimed, and the plan's line counts its live agents instead

### Requirement: Plan running line
A driven plan SHALL show on the terminal screen and in the panel what its lead does, its live workers and its total time.

#### Scenario: a lead at work
- WHEN the lead is working
- THEN a three by three grid of dots turns clockwise beside `lead working`, and nothing moves in any other state

#### Scenario: something waits
- WHEN `needs_you` holds an item of the plan
- THEN the line says what is open

#### Scenario: a step of the operator's that holds nothing up yet
- WHEN a ticket is the operator's own step and `needs_you` holds no item of the plan
- THEN the line counts it as a step for them

#### Scenario: a row for each live worker
- WHEN a worker or reviewer of the plan has a live terminal
- THEN a row under the lead names its ticket, whether it builds, fixes or reviews, whether it works, waits or is blocked, and its time since it was last started

#### Scenario: opening a worker
- WHEN the operator opens a worker's row
- THEN the terminal screen shows that terminal's recent output, and the panel focuses the terminal

#### Scenario: total time
- WHEN a plan was driven
- THEN its time counts from the first launch until the plan is finished, waiting included

#### Scenario: a ticket's time
- WHEN a plan is open
- THEN each started ticket shows its time from its first attempt until it is done, and one not started names the tickets it comes after

### Requirement: Dispatcher TUI
`agent-dispatcher tui` SHALL draw the overview as one column for a phone-width terminal.

#### Scenario: the sections
- WHEN the overview has needs and plans in two projects
- THEN the screen shows Dispatcher, what asks for the operator by level, what works, the last issues that are over and the plans by project, in that order

#### Scenario: the card
- WHEN something asks for the operator
- THEN the border around the dispatcher's card is red for an urgent thing, amber for one that is ready, and dim otherwise

#### Scenario: a run under way
- WHEN an investigation, plan or build is under way
- THEN the screen checks the runs within half a second when the previous read has finished, without scanning projects more often

#### Scenario: a slow project scan
- WHEN Dispatcher opens or the operator runs a command while a project scan is pending
- THEN the controls and runs update independently, the next frame acknowledges a command without claiming success, and late results cannot undo a newer update or allow a duplicate start

#### Scenario: a message beside the screen
- WHEN the system writes to the error output while the screen is drawn or a conversation is shown
- THEN none of it appears over them

#### Scenario: a wide row
- WHEN a row is wider than the terminal
- THEN its name is shortened and its state stays whole on the same line

#### Scenario: loading or failing
- WHEN the overview is still loading or fails
- THEN the screen says so and keeps the last answer it had

#### Scenario: a weekly quota
- WHEN a route has a weekly reading
- THEN its row shows the quota left as a bar and a percentage, with its quota state unless that is eligible, and `today unknown` beside the week where only the day has no count

#### Scenario: the week of a quota
- WHEN a weekly reading says when its week resets
- THEN a line under the route shows how much of that week is left, as a bar and a time, and when it resets in the operator's time zone, with the date where the terminal is wide enough

### Requirement: Triage screen
The TUI SHALL show the local evidence report of one triage candidate as a card: its result, what to watch out for and what to do next.

#### Scenario: while it reads
- WHEN the operator opens triage and its evidence is still being collected
- THEN the card lists each step as done, under way or to come

#### Scenario: the answer
- WHEN the report has gaps, or Claude's quota holds
- THEN Watch out names each one and Next numbers what the operator can do about it

#### Scenario: collected only when asked
- WHEN the overview is read again while the triage screen is open
- THEN no evidence is collected until the operator presses refresh

### Requirement: Triage runs
The TUI and the panel SHALL list the triage runs and open each one.

#### Scenario: the list
- WHEN runs are over and ask for nothing
- THEN they stand with their issue, and that issue's screen has a row for each with its outcome and when it started

#### Scenario: the panel
- WHEN the panel lists the runs
- THEN they stand under a header of their own, with a row for each, and one line counts those without a proposal until the operator opens it

#### Scenario: a run that waits or goes on
- WHEN the operator presses Enter or Right on it
- THEN its own screen opens with what it asks or does and with its actions, and the same screen follows it to its end

#### Scenario: a fresh start
- WHEN the operator presses Clear below the list
- THEN every finished issue leaves the main screen, also after a restart, and opens from the history; one that goes on or waits for the operator stays, one that runs again comes back, and nothing of any run is removed

#### Scenario: a failed triage is set aside
- WHEN the operator presses Set aside on a triage that failed
- THEN it no longer asks for them, also after a restart, and it still opens from the history

#### Scenario: a run that is over
- WHEN the operator presses Enter or Right on it
- THEN the screen shows how it ended, when, how long it took and, without a proposal, why, and offers what can be read of it

#### Scenario: a run pressed in the panel
- WHEN the operator presses a run that is over in the panel
- THEN a terminal of its own opens with the reader on the run's proposal or, without one, on why it ended and its conversation

#### Scenario: a terminal that is not the run's
- WHEN the run's terminal is gone or another program has its address
- THEN none of that terminal is shown, no time is claimed for the run, and a kept proposal can still be read

### Requirement: History of the issues
The TUI SHALL list every issue that a triage, a plan or a build ran on, once, and open each of its runs.

#### Scenario: the last ones on the main screen
- WHEN runs are over
- THEN the last three issues that stand nowhere above and were not cleared each have their name, their steps and when the last run started, and one line opens the rest

#### Scenario: the history
- WHEN the operator presses `h` on the main screen
- THEN every issue stands under the day its last run started, what goes on first, with how each step stands, and with its repository where that is not the usual one

#### Scenario: a step that ran more than once
- WHEN one of its runs did what it was for and a later one did not
- THEN the step counts as done, unless a run of it goes on or asks for the operator

#### Scenario: a search
- WHEN the operator presses `/` and types
- THEN the issues whose number, title and repository hold every word stay, until Escape

#### Scenario: an issue
- WHEN the operator opens an issue, also one that is closed
- THEN its screen shows the last run of each step, the earlier ones once they are opened, and opens each

#### Scenario: a plan or a build that was set aside
- WHEN the operator opens it
- THEN what it left is there to read, and nothing of it can be approved, built, answered or started again

#### Scenario: an issue that no run named
- WHEN the history opens
- THEN GitHub is asked for its title once, and the title is kept with its triage

### Requirement: Text reader
The TUI SHALL open text that no longer changes in `bat`, highlighted, and return to the same place.

#### Scenario: what opens
- WHEN the operator opens a plan or its brief, a proposal, the conversation of a run that is over, or the checkouts that cannot be read
- THEN that text opens in the reader with its lines broken between words

#### Scenario: no bat
- WHEN `bat` is not installed
- THEN the text opens in `less`

### Requirement: TUI navigation
The TUI SHALL open what the operator selects and return, with arrow, Enter and Escape keys.

#### Scenario: right opens
- WHEN the operator presses Right on a plan, a live worker or a folded project
- THEN it opens, as with Enter

#### Scenario: right never acts
- WHEN the operator presses Right on a held triage slot
- THEN nothing runs

#### Scenario: left closes
- WHEN the operator presses Left on an opened screen, on a worker, on a plan or on an open project
- THEN the previous screen returns, the worker's plan is selected, the plan's project is selected, or the project folds

#### Scenario: a plan
- WHEN the operator presses Enter on a plan
- THEN the screen offers the plan and its brief to read, and shows its live workers, its pull requests to merge and its tickets

#### Scenario: a live worker
- WHEN the operator presses Enter on a live worker
- THEN the screen shows that terminal's recent output

#### Scenario: checkouts that cannot be read
- WHEN the operator presses Enter on the line that counts them
- THEN each checkout is shown with its reason

#### Scenario: a project
- WHEN the operator presses Enter on a project's name
- THEN its plans give way to their count until Enter is pressed on it again

#### Scenario: a folded project after a restart
- WHEN the operator folds or opens a project, leaves the TUI and starts it again
- THEN the project is as they left it

#### Scenario: folds that cannot be kept
- WHEN the operator folds a project and the TUI cannot save it
- THEN the project folds, and the screen says that it will not last and why

#### Scenario: going back
- WHEN the operator presses Escape on an opened screen
- THEN the previous screen returns with its selection

### Requirement: TUI actions
The TUI SHALL run the operator's actions through the dispatcher's own controls and show their outcome.

#### Scenario: pause, drain, resume and refresh quota
- WHEN the operator presses the key of pause, drain, resume or refresh quota
- THEN that one control runs

#### Scenario: the queue offers commands
- WHEN the TUI lists the next issue, counts and commands
- THEN Actions lists each command separately with ↳ pointing at the verb and its target or shortcut on the right, with bracketed control keys

#### Scenario: a refusal
- WHEN a control refuses
- THEN the screen shows its reason

#### Scenario: a long failure in the terminal
- WHEN a failure would fill the footer with a diagnostic
- THEN Dispatcher shows a short summary and offers the full text through ? or Ctrl+E, keeping d for drain and printable characters for issue search
- AND a confirmed Container refusal offers the recovery command, without assuming that an uncertain start failed

#### Scenario: releasing a held triage slot
- WHEN the operator presses Enter on a held triage slot
- THEN that reservation is reconciled

### Requirement: TUI program status
The TUI SHALL report its state to the terminal with OSC 7501, so that Herdr lists it as an agent.

#### Scenario: something is urgent
- WHEN something urgent asks for the operator, other than an event of a run already reported and since gone
- THEN it reports `blocked`

#### Scenario: something got ready
- WHEN nothing is to be reported as `blocked` and something is ready that was not reported yet
- THEN it reports `done`

#### Scenario: one more of the same level
- WHEN another urgent or ready thing comes while an earlier one of its level still waits
- THEN it reports `working` for a second and then the level again, once

#### Scenario: what was reported is not repeated
- WHEN what is urgent was settled and only what was already reported as ready is left
- THEN it does not report `done` again, also after a restart

#### Scenario: something is at work
- WHEN nothing is to be reported as `blocked` or `done`, and a slot is held or a triage, a plan or a build goes on
- THEN it reports `working`

#### Scenario: nothing to do
- WHEN nothing is to be reported as `blocked` or `done`, and nothing goes on
- THEN it reports `idle`

### Requirement: Workbench plan list
`workbench plans --json` SHALL print one JSON object with `schema_version` and one entry per plan, grouped, ordered and counted from the ledger and the plan file.

#### Scenario: an entry per plan
- WHEN it runs in a repository holding YAML and Markdown plans
- THEN each entry carries slug, format, path, state (the ledger's, else APPROVED or DRAFT from the approval block) and ticket counts by state; a Markdown plan carries `legacy: true` and no graph; a plan that does not load is an entry with an `error` and null state and counts, and the other plans are still listed

#### Scenario: groups and order
- WHEN plans are in every state
- THEN each entry's `group` is `active` (RUNNING, APPROVED never driven, DRAFT, or a plan that fails to load with no final ledger state) or `older` (ARCHIVED, ACCEPTED, a Markdown-only plan, or a plan that fails to load with a final ledger state); `last_activity` is the newest `at` in `events.jsonl`, else the plan file's mtime, else null; entries order active before older, newest activity first, null last

#### Scenario: what each agent does
- WHEN an active plan has a worker or a reviewer in its ledger
- THEN that agent's entry carries `step` (`build`, `fix` or `review`) and `since` (when that attempt or review round started, or null), and the agents of one ticket stand together in the plan's order

#### Scenario: who leads and since when
- WHEN an active plan was driven
- THEN its entry carries `lead` (`{address}` of the terminal that launched the drive, or null), `started_at` (the first launch), `finished_at` (when it was accepted, or null) and `asking` (`{ticket, since}` of each open request); any other plan carries nulls and an empty list

### Requirement: Workbench errors
The workbench commands SHALL report a missing repository, a missing plan directory and an ambiguous one as distinct JSON errors with the way out.

#### Scenario: no repository, no plans or several directories
- WHEN the commands run outside a repository, in one with no plan directory, or in one with several and no `.orchestrate/config.yaml` naming one as `plans.dir`
- THEN each is an error of its own kind (`not_a_repo`, `no_plans`, `ambiguous` naming every directory) with the way out (an explicit path or `--repo`), printed as one JSON object on stderr with stdout empty and exit status 2, never a crash and never an empty list standing in for an error

### Requirement: Ticket graph
`workbench plan <plan> --json` SHALL print every ticket with exactly its `blocked_by` edges and a topological layer, deterministically.

#### Scenario: layers and order
- WHEN it runs on an approved YAML plan
- THEN each ticket carries its `blocked_by` edges and a layer (0 for no blockers, else one more than its deepest blocker), tickets are ordered by layer then plan order, each carries its ledger state and reason, and two runs over the same inputs print byte-identical stdout

#### Scenario: a driven plan
- WHEN it runs on a plan that has been driven
- THEN the answer carries no `metrics` and no `run_dir`

### Requirement: Invalid plan refused
`workbench plan` SHALL refuse a plan the loader rejects, print no partial view and write nothing.

#### Scenario: a defective plan
- WHEN the plan file has a cycle, a duplicate ticket id, a reference to a missing ticket or malformed YAML
- THEN it exits non-zero with the loader's error naming the YAML path and the offending ids (`error.kind` is `invalid_plan`, `error.path` the file), as one JSON object on stderr with stdout empty

### Requirement: Approved snapshot drift
`workbench plan` SHALL show the approved snapshot of a plan edited after approval, with the drift marked.

#### Scenario: an edited plan
- WHEN the authored plan file changed after approval
- THEN the view shows the approved snapshot's tickets with `revision.drift: true` and both digests (`approved_digest`, `current_digest`); the ledger is read under the snapshot's slug and ticket ids, so plan and ticket states survive an edit of the slug or the tickets, in `workbench plan` and in the `workbench plans` listing; a draft has no approval to drift from

### Requirement: Held slot detail
`agent-dispatcher status --json` SHALL describe every held worker slot by the work that holds it.

#### Scenario: work that runs in a terminal
- WHEN a slot is held for work that runs in a terminal
- THEN its entry carries the repository, issue number, step, route, start time and terminal address

#### Scenario: a triage attempt
- WHEN a slot is held for a triage attempt, which has no terminal
- THEN its entry carries the same fields with a null address

### Requirement: Unreadable terminal records
`agent-dispatcher status --json` SHALL list every held worker slot when the terminal addresses cannot be read, and say why they are missing.

#### Scenario: the terminal records cannot be read
- WHEN the store that records terminal addresses exists and cannot be read
- THEN every held slot is still listed, with a null address and an `address_error` naming that store and the way out

### Requirement: Operator frontends
The dispatcher SHALL accept its operator's actions from Herdr App and from a terminal Herdr keeps alive.

#### Scenario: an ancestry through Herdr
- WHEN an action's process ancestry reaches the login session through Herdr App or herdr-core with no agent in it
- THEN the action is accepted

#### Scenario: the installed panel
- WHEN the operator presses Pause and then Resume in the installed panel
- THEN `agent-dispatcher status` reads paused and then running

#### Scenario: the phone
- WHEN the operator opens the TUI from Herdr Mobile's Inbox and pauses and resumes there
- THEN `agent-dispatcher status` reads paused and then running

### Requirement: Attempt history
`tickets[].attempts` SHALL list every ledger task of a ticket once, oldest first, and overwrite none.

#### Scenario: fix rounds and retries
- WHEN a ticket has several attempts (fix rounds, retries, orphans, reopens) and a review
- THEN the list carries `task_id`, `kind` (`worker` for the unit's own id, else `fix`, `retry`, `orphan`, `reopen` or `answer`), `status`, `started_at`, `finished_at`, `assignment_id`, `address`, `claimed` and `latest`, ordered by start time then ledger order; the newest is `latest`, no earlier attempt is dropped, another ticket's attempts are not mixed in, and an unmeasured time is null

### Requirement: Attempt addresses
An attempt's `address` SHALL be the runtime address the runtime returned, and null otherwise.

#### Scenario: a fallback is no address
- WHEN a ledger task holds no runtime address, or the fallback the driver wrote when the runtime returned none (the assignment id or the agent name)
- THEN `address` is null; it is never taken from a terminal name, another attempt or a timestamp, and a ledger written before the `address` field maps the fallback in `runtime_id` to null

#### Scenario: the driver records only what it got
- WHEN the runtime returns an address, or none
- THEN the driver records it on `agents[name].address` and on the task, or leaves both null, never the assignment id or the name

### Requirement: Issue queue on request
The dispatcher SHALL report the issue queue from GitHub only in its own command, `agent-dispatcher queue --json`.

#### Scenario: a workspace lists its repositories
- WHEN `agent-dispatcher queue --json` runs on a machine with a workspace whose config lists its repositories
- THEN it prints that workspace's `next` issue and its count of issues per step in `by_step`, each issue as its repository, number, step and reason, never its text

#### Scenario: no workspace lists its repositories
- WHEN `agent-dispatcher queue --json` runs and no workspace lists its repositories
- THEN `queue` is null and `way_out` names the config key to set and how to retry

### Requirement: Claimed versus verified
A ticket SHALL be `verified` only when it is COMPLETE; an attempt's `claimed` is the worker's own report.

#### Scenario: a worker says complete
- WHEN a worker reported complete but its ticket is not COMPLETE
- THEN the ticket shows `verified: false` and the attempt `claimed: true`; an attempt still running, or one that ended with no complete report, claims nothing

### Requirement: Workbench output is read-only
The workbench commands SHALL write nothing and print no report or message body or environment value.

#### Scenario: reading a repository
- WHEN any workbench command runs
- THEN nothing under the repository or the state directory is written, and the output holds no report or message bodies and no environment values

### Requirement: Needs me list
`workbench plans --json` SHALL carry a top-level `needs_me` list of what waits on a person in active plans.

#### Scenario: the kinds
- WHEN active plans wait on a person
- THEN `needs_me` holds `{plan, ticket, kind}` items for active plans only: `needs_you`, `driver_gone` (RUNNING, last `start` pid not alive, no later `finish`), `error` (an error event since the last start), `ready_to_approve` (a DRAFT that loads), `ready_to_drive` (APPROVED never driven), `fix_plan` (fails to load) and `lead_pending` (a request the ledger holds open and nobody has answered); no escalation reason, report or message text is printed

#### Scenario: a request that closed on its own
- WHEN a plan's change or its worker's hand-in closes a request without a decision
- THEN `needs_me` holds no `lead_pending` for it

#### Scenario: a gone driver
- WHEN a running plan's driver is gone with an open request and a logged error
- THEN `driver_gone` is listed and its `lead_pending` and `error` items are dropped, while `needs_you` stays; a plan whose driver is alive keeps all of them

### Requirement: Ticket agents
`workbench plan` and `workbench plans` SHALL list the agents the driver started, joined to tickets by the ledger's unit, never by name.

#### Scenario: agents on tickets and plans
- WHEN the ledger records agents for a ticket's unit
- THEN each ticket carries `agents` (`{name, role, address}`, `address` null when never bound, `[]` for none, an agent of no ticket on no ticket), and each plan in the listing carries `agents` (`{name, role, ticket, address}`) and `awaiting_merge` (`{ticket, pr}`); an older plan carries both empty

### Requirement: Driven plan outcome
The workbench commands SHALL read a plan driven by the real driver exactly, and write nothing.

#### Scenario: a fixture plan through the driver
- WHEN a fixture plan is driven with a fake runtime and `gh` (a ticket accepted end to end, a cycle, a ledger holding the address fallback) and read with the workbench commands
- THEN the slug is the plan field, the edges and layers are exactly `blocked_by`, the output is stable, a cycle is a scoped error, the attempt maps to its assignment and real address, the fallback maps to null, no report body appears, and the repository and state directory are byte-identical before and after

### Requirement: Mod plans and tickets
An opened plan SHALL show its live workers, its pull requests to merge and every ticket.

#### Scenario: the tickets
- WHEN a plan is opened
- THEN its tickets are listed in the order the command printed, each with its id, state and what it delivers

#### Scenario: a pull request to merge
- WHEN a ticket waits for its merge
- THEN its pull request is a row that opens only an https GitHub pull request URL

### Requirement: Mod failure states
The mod SHALL show a failure in its scope with the way out and draw no placeholder data.

#### Scenario: the overview fails
- WHEN the overview command is missing, fails, times out or prints no JSON
- THEN the panel shows that reason with the way out

#### Scenario: the dispatcher fails
- WHEN the overview carries an error in place of the dispatcher's status
- THEN the Dispatcher section shows it and the plans stay usable

#### Scenario: a plan fails to load
- WHEN a plan in the overview carries an error
- THEN it is a row with its error and no progress

#### Scenario: checkouts that cannot be read
- WHEN the overview names checkouts it could not read
- THEN one line counts them, and pressing it shows or hides each with its reason

### Requirement: Mod refresh
The mod SHALL refresh with at most one overview in flight, drop stale answers and write no file.

#### Scenario: changes and the fallback timer
- WHEN the run ledgers change while an overview is in flight
- THEN one more overview runs after it, however many changes arrived

#### Scenario: the queue
- WHEN the panel starts or the operator presses refresh
- THEN the queue is read once, and no timer or ledger change reads it

#### Scenario: a selected plan lives in a separate repository
- WHEN an opened plan's file lives in a separate plans repository
- THEN the mod passes the project's repository as `--repo` to `workbench plan`

### Requirement: Mod tests run under node
The repository suite SHALL run the mod's pure modules under `node --test` and fail when a scenario's node tests did not run.

#### Scenario: node tests from pytest
- WHEN the suite runs
- THEN each scenario's test requires that its node tests ran and none failed, and a missing `node` fails the test naming node instead of skipping

### Requirement: Dispatcher section
The panel's Dispatcher section SHALL show the dispatcher's state, slots, weekly quota and queue from the overview.

#### Scenario: paused or draining
- WHEN the operator has paused or drained the dispatcher
- THEN the state reads paused or draining instead of the mode

#### Scenario: a route with no weekly reading
- WHEN a route has a weekly reading and another has none
- THEN the first shows its percentage left, with its quota state unless that is eligible, and `today unknown` beside the week where only the day has no count, and the second reads `no reading`, never 0

#### Scenario: the week of a quota
- WHEN a weekly reading says when its week resets
- THEN a line under the route shows how much of that week is left, as a bar and a time, and the weekday and time it resets in the operator's time zone, followed by a reset icon

#### Scenario: the queue
- WHEN the queue has been read
- THEN the section shows the next issue with its step and the count per step under a header of their own, between the triage runs and the actions

### Requirement: Panel actions
The panel SHALL run the operator's actions through the dispatcher's own commands and show their outcome.

#### Scenario: pause, drain, resume and refresh quota
- WHEN the operator presses Pause, Drain, Resume or Refresh quota
- THEN the mod runs that one `agent-dispatcher` command

#### Scenario: a refusal
- WHEN the dispatcher refuses an action
- THEN the panel shows the dispatcher's own reason

#### Scenario: releasing a held triage slot
- WHEN the operator presses Release on a held triage slot
- THEN the mod runs `agent-dispatcher reconcile` with that slot's reservation id

### Requirement: Offered actions
The panel and the TUI SHALL offer only the actions that apply to what is shown.

#### Scenario: paused or draining
- WHEN the dispatcher is paused or draining
- THEN Resume is offered in place of Pause and Drain

#### Scenario: a slot that is not a triage attempt
- WHEN a held slot is not a triage attempt
- THEN no Release is offered for it

### Requirement: Live terminal join
The mod SHALL join a worker to Herdr's live terminals by its exact address only.

#### Scenario: live
- WHEN a worker's address is a live terminal
- THEN its row shows Herdr's status and an Open that runs `agent.focus` for that terminal

#### Scenario: not live
- WHEN a worker's address is null or is not a live terminal
- THEN its row offers no Open, even when another terminal has the same name

### Requirement: Panel button
The workbench layout's tab bar SHALL end with one icon that opens and closes the panel.

#### Scenario: the click
- WHEN the operator clicks the icon
- THEN the mod runs `layout.toggle` for the panel's column

#### Scenario: the icon
- WHEN the tab bar is drawn with the panel open or closed
- THEN the button is the mirror image of Herdr's sidebar icon with no text

### Requirement: Refresh button
The panel's refresh button SHALL be a line icon like those of the tab bar, with no text.

#### Scenario: home and an open plan
- WHEN home or an open plan is drawn
- THEN its refresh button holds the icon alone

### Requirement: Panel size
The shipped workbench layout SHALL dock the panel as its own column at the window's right edge.

#### Scenario: the column
- WHEN the shipped workbench layout is read
- THEN the panel is the last column of the window, 320 pixels wide and resizable between 260 and 520

#### Scenario: Files and Changes
- WHEN the shipped workbench layout is read
- THEN the side panel holds only Files and Changes

### Requirement: No Runtime section
The mod SHALL NOT list terminals that no attempt names.

#### Scenario: any screen
- WHEN any screen of the mod is drawn
- THEN there is no Runtime section

### Requirement: Workbench home
The panel SHALL show Dispatcher, Needs you and the active plans of every project, in that order.

#### Scenario: the sections
- WHEN the overview has needs and active plans in two projects
- THEN the three sections are drawn in order, with the plans grouped by project and newest activity first

#### Scenario: nothing needs the operator
- WHEN `needs_you` is empty
- THEN no Needs you section is drawn

#### Scenario: a collapsed project
- WHEN the operator presses a project's name
- THEN its plans give way to their count until the name is pressed again, also after Herdr restarts

#### Scenario: another space is shown
- WHEN the operator switches to another space
- THEN the panel keeps what it shows

### Requirement: Plan header
An open plan's header SHALL be a way back, the plan's name and one line of where it stands.

#### Scenario: the header
- WHEN a plan is open
- THEN the line under its name carries its project, state, tickets done of total and last activity
