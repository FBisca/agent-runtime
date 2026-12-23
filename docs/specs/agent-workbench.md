# Agent workbench

The workbench is a person's view of the orchestrator from one Herdr pane: the plans and, for an opened plan, its live workers, its pull requests to merge and its tickets. It has two halves. The read commands (`agent-orchestrator plans list`, `workbench plans`, `workbench plan`, `workbench totals`, all `--json`) read the orchestrator's own plan loader and ledger, write nothing and guess no join. The Herdr mod in `herdr/agent-workbench/` draws the answers of `workbench plans` and `workbench plan`; its logic is in pure modules (`model.js`, `data.js`) that the repository suite runs under `node --test`. The only commands the mod gives Herdr beyond the read verbs are Open and the panel button's layout commands; they change no file and no ledger. The installer side of the mod is in [installer-contract.md](installer-contract.md).

## Requirements

### Requirement: Workbench plan slugs
`plans list` and `workbench plans` SHALL list a YAML plan under its `slug:` field, and a Markdown plan beside a YAML twin of the same stem SHALL NOT be listed.

#### Scenario: a dated file name
- WHEN a YAML plan file is `<date>-<name>.plan.yaml`
- THEN its `slug` is the plan's `slug:` field (the ledger key), not the file name; a YAML plan that does not parse keeps its file-derived slug

#### Scenario: a Markdown twin
- WHEN a `.plan.md` has a `.plan.yaml` of the same stem
- THEN only the YAML plan is listed; a Markdown plan with no twin is listed as legacy

### Requirement: Workbench plan list
`workbench plans --json` SHALL print one JSON object with `schema_version` and one entry per plan, grouped, ordered and counted from the ledger and the plan file.

#### Scenario: an entry per plan
- WHEN it runs in a repository holding YAML and Markdown plans
- THEN each entry carries slug, format, path, state (the ledger's, else APPROVED or DRAFT from the approval block) and ticket counts by state; a Markdown plan carries `legacy: true` and no graph; a plan that does not load is an entry with an `error` and null state and counts, and the other plans are still listed

#### Scenario: groups and order
- WHEN plans are in every state
- THEN each entry's `group` is `active` (RUNNING, APPROVED never driven, DRAFT, or a plan that fails to load with no final ledger state) or `older` (ARCHIVED, ACCEPTED, a Markdown-only plan, or a plan that fails to load with a final ledger state); `last_activity` is the newest `at` in `events.jsonl`, else the plan file's mtime, else null; entries order active before older, newest activity first, null last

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
- THEN `needs_me` holds `{plan, ticket, kind}` items for active plans only: `needs_you`, `driver_gone` (RUNNING, last `start` pid not alive, no later `finish`), `error` (an error event since the last start), `ready_to_approve` (a DRAFT that loads), `ready_to_drive` (APPROVED never driven), `fix_plan` (fails to load) and `lead_pending` (last escalation of a unit with no later decision or merged stop); no escalation reason, report or message text is printed

#### Scenario: a gone driver
- WHEN a running plan's driver is gone and its log holds an unanswered escalation and an error
- THEN `driver_gone` is listed and its `lead_pending` and `error` items are dropped, while `needs_you` stays; a plan whose driver is alive keeps all of them

### Requirement: Run metrics
`workbench plan --json` SHALL carry `run_dir` and a `metrics` block computed read-only from the run's event log.

#### Scenario: a driven plan
- WHEN the plan has a run directory
- THEN `metrics` carries `wall_seconds` (each drive from `start` to its `finish` or last event), `first_pass_rate`, `errors.by_gate` and `errors.last` (at most 120 characters), per ticket `elapsed_seconds`, `phases.work|review|ci|merge`, `fix_rounds`, `review_rounds`, `findings` (by source and kind), `ci_failures`, `escalations` by cause, `model` and `tokens` (null when unmeasured), and `timeline` segments; a plan never driven has null `run_dir` and `metrics`; an open phase has no end and no duration

#### Scenario: the merge wait
- WHEN a ticket's task waits at the awaiting-merge gate until the driver sees its merge
- THEN its metrics carry a `merge` phase for that wait, `ci` ends where it starts, and the timeline lane ends with a `merge` segment at the merge

### Requirement: Ticket agents
`workbench plan` and `workbench plans` SHALL list the agents the driver started, joined to tickets by the ledger's unit, never by name.

#### Scenario: agents on tickets and plans
- WHEN the ledger records agents for a ticket's unit
- THEN each ticket carries `agents` (`{name, role, address}`, `address` null when never bound, `[]` for none, an agent of no ticket on no ticket), and each plan in the listing carries `agents` (`{name, role, ticket, address}`) and `awaiting_merge` (`{ticket, pr}`); an older plan carries both empty

### Requirement: Weekly totals
`workbench totals --json` SHALL sum the tickets merged in the last seven days into five cards, with last week's cards and the change.

#### Scenario: the cards
- WHEN it runs over a repository's plans
- THEN `window.days` is 7 and `cards` carries `merged`, `first_pass_rate` (merged with no fix round), `escalations`, `tokens` `{input, output, measured, tickets}` over the measured merged tickets and `median_ticket_seconds` (dispatch to merge); an archived plan counts what it merged in the window; a plan never driven, an unmerged ticket and anything before the window count for nothing; with nothing merged the rate and median are null and tokens is `{null, null, 0, 0}`, never a guess

#### Scenario: last week
- WHEN it runs
- THEN `previous` holds the five cards over the seven days before the window (`window.previous` names them; a plan's log is read even when last written before this window) and `change` per card is `(now - previous) / previous` (tokens over output), null when last week's value is null or 0, so a first week has every change null

#### Scenario: a stable answer
- WHEN the answer gains fields
- THEN `schema_version` stays 1 and every field it carried keeps its name, shape and value, but `merged.by_day`, which lists every date with its `by_plan`; it writes nothing and prints no escalation text

### Requirement: Totals dashboards
`workbench totals --json` SHALL carry each card's dashboard detail.

#### Scenario: the detail
- WHEN it runs
- THEN `time` holds `steps` (work, review, ci, merge: each `{median, max, p90}`) and the five slowest tickets (`time.tickets`, at most twelve, each with `plan`, `ticket`, `pr`, `seconds` and `phases`, an unmeasured phase null); `merged` holds `by_day` and its tickets `{plan, ticket, pr, merged_at}`; `first_pass` holds `by_plan`, the `fixed` tickets `{plan, ticket, fix_rounds, findings, reasons}`, `by_reason` and `rounds` (merged tickets by fix rounds `"0"`, `"1"`, `"2"`, `"3+"`); `escalations` holds `by_cause`, `by_plan`, `by_plan_cause` and the ten `latest`, newest first, each with `unit` (the ticket id, or the unit's own name with `ticket` null) and no reason text; `tokens` holds `by_plan`, `by_model` and the ten `top` merged tickets

### Requirement: Totals series
`workbench totals --json` SHALL carry a per-day series for every card.

#### Scenario: a week with quiet days
- WHEN it sums a week with merges, escalations and quiet days
- THEN `merged`, `first_pass`, `escalations`, `tokens` and `time` each carry `by_day`: every UTC date the window touches (eight when it starts mid-day), oldest first, every date present, so the days sum to the card; merged days carry `count` and `by_plan`, escalation days `count` and `by_cause`, and a day with nothing merged has `rate`, `output` and `median` null, never 0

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

#### Scenario: a command fails
- WHEN the workbench command fails, times out, prints no JSON, returns a scoped plan error, or finds no plans
- THEN the mod shows that state scoped to the plan or project with the way out (for no plans, `/start-planning`) and other plans stay usable; a plan that does not load is a row with its error and no progress, and a failed plan fetch is that plan's error and leaves the list and the other plans as they were

### Requirement: Mod refresh
The mod SHALL refresh with at most one fetch in flight, drop stale answers and write nothing.

#### Scenario: changes and the fallback timer
- WHEN the selected plan's ledger or run directory changes (the watcher marks the view dirty and a 2-second flush turns any number of changes into one fetch) or the 30-second fallback timer fires
- THEN the mod fetches with a fixed argv (no shell, the plan path one argument) in the space folder, at most one fetch in flight, drops any answer older than the latest request, and runs only `workbench plans` and `workbench plan`

#### Scenario: a selected plan lives in a separate repository
- WHEN a plan listed for the shown project lives in a separate plans repository
- THEN the mod passes the listing's repository as `--repo` to `workbench plan`, so detail reads the same ledger as the list and shows the run's actual progress

### Requirement: Mod tests run under node
The repository suite SHALL run the mod's pure modules under `node --test` and fail when a scenario's node tests did not run.

#### Scenario: node tests from pytest
- WHEN the suite runs
- THEN each scenario's test requires that its node tests ran and none failed, and a missing `node` fails the test naming node instead of skipping

### Requirement: Live terminal join
The mod SHALL join an agent to Herdr's live terminals by its exact address only.

#### Scenario: live, not live and unknown
- WHEN the mod joins an agent to the live terminals
- THEN an address that is a live terminal is `live` with Herdr's status and an Open that runs `agent.focus` for that terminal; a local address that is no longer live is `not live`; a null address, no `terminals()` to ask, or a space on another machine is `unknown`; the last two and `not live` offer no Open, and a terminal with the same name elsewhere is never used

### Requirement: Panel button
The workbench layout's tab bar SHALL have a Workbench button that opens and closes the side panel on the workbench.

#### Scenario: the button
- WHEN the workbench layout is shown
- THEN its tab bar has a Workbench button beside Herdr's Files and Changes (drawn by the mod, props `{ toggle: true }`): a click opens the panel on the workbench or closes it when it shows the workbench, with `layout.select`, `layout.show` and `layout.hide`; a layout whose side panel holds no workbench gets no button, and the button adds `workbench` once to `workspace.panels`, after the person's own choices

### Requirement: Panel size
The shipped workbench layout SHALL let a weight-1 panel fill the work area.

#### Scenario: the layout
- WHEN the shipped workbench layout is installed
- THEN its panel keeps `size.px` 520 and `min` 280 and has no `max`

### Requirement: No Runtime section
The mod SHALL NOT list terminals that no attempt names.

#### Scenario: any screen
- WHEN any screen of the mod is drawn
- THEN there is no Runtime section

### Requirement: Workbench home
The mod SHALL open on a home of Needs me, the active plans and the older plans.

#### Scenario: the home screen
- WHEN the mod opens on a repository with plans
- THEN home draws the header with refresh, Needs me, the active plans in the command's order (each with how recently it moved, its live agents, the count of the others and its PRs to merge as `#n` links), and one collapsed "N older" line that expands to the older plans

#### Scenario: Needs me shows explicit requests
- WHEN the plans answer includes both requests for an answer and plan or driver notices
- THEN Needs me shows one row per `needs_you` or `lead_pending` request, in the command's order within each plan, each with its own glyph and an Answer action; other notices do not add rows and all plans remain listed as before

#### Scenario: navigation
- WHEN the person opens the mod, a plan, and goes back
- THEN the mod opens on home, a plan opens over it, back returns home, and there is no plan picker
### Requirement: Plan header
An open plan's header SHALL be a way back, the plan's name and one line of where it stands.

#### Scenario: the header
- WHEN a plan is open
- THEN the line under its name carries its project, state, tickets done of total and last activity
