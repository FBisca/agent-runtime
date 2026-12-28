# Plan contract

A plan is a `plan/2` YAML contract: the requirement changes it makes to one spec, with scenarios under each, and the tickets whose tests prove them. This capability covers checking, approving and re-approving a plan, gating its tickets, its lifecycle and ledger, archiving its change set into its spec, and holding every spec requirement to a test.

## Requirements

### Requirement: Plan format
`plan check` SHALL accept a plan only in the `plan/2` shape (`requirements: {added, modified, removed}` with plan-local scenario ids, and tickets) and SHALL refuse any other shape naming each defect and its fix.

#### Scenario: a defective plan is named defect by defect
- WHEN `plan check <plan.yaml>` reads a plan with an unknown or duplicate key, a missing required field, a duplicate id, a reference to an undeclared scenario or ticket, a dependency cycle, or a scenario carrying an `evidence:` block
- THEN it exits 2 naming each defect with its YAML path and the fix; a valid plan exits 0, and `plan schema` prints the closed `plan/2` JSON Schema (`additionalProperties: false` at the top level)

#### Scenario: a plan/1 plan names the conversion
- WHEN `plan check` reads a plan whose schema is `plan/1`, or that carries no schema
- THEN it refuses the plan whole, naming `plan/2` and the conversion: set `schema: plan/2` and move the top-level scenarios under the requirements they prove

#### Scenario: a Markdown plan is refused by run
- WHEN a Markdown plan is passed to `run`
- THEN it is refused naming the YAML format and `plan check`

### Requirement: Requirement changes fit the spec
`plan check` SHALL refuse a change set the plan's `spec` cannot take, naming the title, the spec file and the fix.

#### Scenario: an added title the spec holds
- WHEN a plan adds a requirement whose title already heads a `### Requirement:` block in its spec
- THEN `plan check` refuses it naming the title, the spec file and the fix (move it to `modified`, or rename it)

#### Scenario: a modified or removed title the spec lacks
- WHEN a plan modifies or removes a requirement whose title heads no block in its spec
- THEN `plan check` refuses it naming the title, the spec file and the fix (use the exact title from the spec, or add it)

#### Scenario: a change set that fits
- WHEN every added title is new to the spec and every modified or removed title is in it
- THEN `plan check` exits 0

### Requirement: Plan approval
`plan approve` SHALL bind the plan alone to its repository and base, run nothing, and make every later command refuse a plan whose bytes differ from what was approved.

#### Scenario: approve writes the approval and its snapshot
- WHEN `plan approve` runs on a valid plan
- THEN it writes `approval: {by, at, base, digest}` (the digest over the repository's identity, the base and the plan alone, the `approval` block excluded) and snapshots the plan under the state dir; it spawns no worker and makes no scratch worktree

#### Scenario: an edit after approval is refused
- WHEN the plan's YAML changes after approval, outside `approval`
- THEN `plan check` and `run` refuse it, naming the changed file and `plan approve`

#### Scenario: files beside the plan are outside the contract
- WHEN a file in the plan's folder other than plan.yaml changes
- THEN the approval holds: only plan.yaml is digested

### Requirement: Only the Lead approves
`plan approve` SHALL refuse a caller the runtime's dispatch store knows as a spawned worker, naming the reason and that approval is the Lead's, and write nothing.

#### Scenario: a worker runs plan approve
- WHEN a spawned worker runs `plan approve`, on an unapproved plan or on one a driver is running
- THEN it is refused naming the reason and the Lead, and nothing is written

### Requirement: Re-approval under a live driver
`plan approve` on an approved plan SHALL re-approve it at the approval's own base while a driver runs, and the drive SHALL adopt the new digest without restarting.

#### Scenario: the drive drains on the edit and continues on the new digest
- WHEN, while a driver runs, the Lead edits the approved plan (a running ticket's `paths` and a new ticket) and runs `plan approve <plan> --reason <why>`
- THEN the re-approval keeps the current approval's `base`, never `origin/main`, runs nothing and replaces the `approval` block keeping the author's comments; the same drive drains on the edit, wakes the Lead naming `plan approve`, records an `amended` event with the previous and new digest, and dispatches the new ticket only after it adopts the new digest

#### Scenario: a COMPLETE ticket is frozen
- WHEN the edit changes or drops a ticket the ledger marks COMPLETE, or changes the `when` or `then` of a scenario a COMPLETE ticket satisfies
- THEN the re-approval is refused naming each such ticket or scenario and the way out (add a new ticket), and nothing is written

#### Scenario: one re-approval at a time
- WHEN a re-approval runs while the driver holds the plan's run lock
- THEN it goes through on a lock of its own, so a second concurrent re-approval is refused naming the holder; it writes the approval snapshot before it replaces the plan file, so a driver reading in between sees either the previous approved plan or the new one

### Requirement: Drain on an unapproved edit
A live driver that reads a plan differing from its approved snapshot, or one that does not load, SHALL keep running on the last approved snapshot and start no worker attempt until the plan is re-approved or restored.

#### Scenario: the drive drains
- WHEN the live driver reads a plan whose YAML differs from its approved snapshot or does not load
- THEN it starts no worker attempt (first dispatch, fix round, redo, re-dispatch) while running attempts, reviews, CI watching and the COMPLETE-on-merge bookkeeping go on, and records one `drain` event and one `drain` wake naming the cause (with the load error, if any) and `plan approve`; an edit to the brief alone does not drain

#### Scenario: the drain ends
- WHEN a draining driver next reads the plan and it carries a valid approval matching its bytes, or its bytes are the approved ones again
- THEN the drain ends: an `amended` event and gating against the new contract, or a `drain` event with state `ended`; a drain has no timeout

### Requirement: A re-approval reaches running workers
When the drive adopts a re-approval that changes a ticket with an open attempt (its `paths`, `satisfies` or `delivers`, or the text of a scenario it satisfies or of that scenario's requirement), it SHALL hand that attempt's worker the new contract and leave every unchanged ticket alone.

#### Scenario: a changed ticket's worker gets its next packet
- WHEN the adopted re-approval changes the `paths`, `satisfies` or `delivers` of a ticket with an open attempt (working or parked)
- THEN the driver writes the attempt's next packet `task.v<n>.md`, sets the ledger's ownership reservation to the new paths, and resumes the same worker with a message naming that packet and saying its contract changed; a ticket the re-approval did not change is left alone

#### Scenario: a satisfied scenario's text changes
- WHEN the adopted re-approval changes only the `when`, `then` or `name` of a scenario a working ticket satisfies, or the `shall` of that scenario's requirement
- THEN the worker gets its next packet as for any changed ticket, and the packet's change note names that scenario with its old and new text

#### Scenario: a handed-in or waiting ticket changes
- WHEN the adopted re-approval changes a ticket whose attempt has handed in (reported, in review, reviewed, ready for CI or awaiting merge) or is waiting on an answer (requested or decided)
- THEN the attempt gets an `amended` fix round whose items name the changes and its next packet, taking the path a verify or review finding takes (a ready PR back to draft, then verify and a re-review against the adopted plan); an open request or decision of the attempt is closed by that round

### Requirement: A re-approval cannot drop a ticket with an open attempt
The `plan approve` command SHALL refuse a re-approval that drops a ticket the ledger holds an open attempt for, naming the ticket and the way out, and write nothing.

#### Scenario: a re-approval drops a ticket with an open attempt
- WHEN a re-approval drops a ticket that is not COMPLETE and has an open attempt in the ledger
- THEN it is refused naming the ticket and saying to restore it or release its attempt first, and nothing is written

### Requirement: Agent tickets hold a test path
`plan check` and `plan approve` SHALL refuse a plan in which an agent-owned ticket satisfies a scenario and none of its `paths` is a directory or a test file.

#### Scenario: a ticket with no test path
- WHEN an agent-owned ticket satisfies a scenario and none of its `paths` is a directory or a test file
- THEN the plan is refused naming the ticket, the scenarios it satisfies and the way out (add a test file, or a directory that holds its tests, to its `paths`), and no approval is written; a person-owned ticket is never linted

#### Scenario: what a test file is
- WHEN the lint decides whether a path is a test file
- THEN a path is a test file when its file name matches `test_*`, `*_test.*`, `*.test.*` or `*.spec.*`, or one of its directories is `tests`; `.orchestrate/config.yaml` may replace the patterns with `tests.patterns` (a list of file-name globs), and a non-list or empty value is refused naming its dotted path

#### Scenario: the driver's load does not lint
- WHEN the driver loads an approved plan the lint would refuse
- THEN the run proceeds: the lint runs in `plan check` and `plan approve` only

### Requirement: Scenario evidence
Verify SHALL pass a ticket report only when every scenario the ticket satisfies is mapped in `covers` to a test node `path::name` whose file exists and changed in the ticket and whose name its `red` excerpt contains, the one rule for every language.

#### Scenario: an unmapped or unchanged covering node
- WHEN a ticket report (contract 3) leaves a satisfied scenario unmapped in `covers`, or maps it only to test nodes whose file does not exist, did not change in the ticket, or whose name the scenario's `red` excerpt does not contain
- THEN verify fails the gate with a fix round naming the scenario, the node and the reason; one counting node is enough and the worker copies the name from the runner's failing output; nothing in the plan exempts a scenario, and CI green on the same head proves the tests pass

#### Scenario: a later round carries the ticket's evidence
- WHEN a fix or rebase round's report maps no scenario, or maps only some, in `covers` and `red`, including a report that is not contract 3
- THEN verify judges the ticket's evidence: the `covers` and `red` its earlier rounds handed in, merged scenario by scenario with the later round winning and the round's own mapping replacing them; every carried node is checked against the round's head like a new one, and a round that maps a scenario anew is judged on that mapping

#### Scenario: a missing red excerpt
- WHEN a report carries no `red` excerpt for a satisfied scenario
- THEN verify fails the gate with a fix round naming the scenario; the reviewer judges whether each excerpt is a genuine assertion failure of the behaviour, not an import error or a test that cannot fail

#### Scenario: paths that can hold no test
- WHEN the covers gate fails a report because the ticket's `paths` hold no test file or directory
- THEN the Lead's request says the ticket's paths can hold no test and tells it to edit the plan and re-approve it with `plan approve`; the lint and the gate decide it with one shared function

### Requirement: Ticket scope and plan integrity
Verify SHALL fail a ticket whose diff touches any file of its plan, and SHALL pass one whose diff touches a file another unfinished ticket lists in its `paths`, telling the Lead and never the worker; a ticket's `paths` are its starting map and the conflict map between tickets, never a fence.

#### Scenario: a file no ticket owns
- WHEN a ticket's diff touches a file outside its `paths` that no other unfinished ticket lists
- THEN verify passes the scope rule: a worker edits any file the change needs

#### Scenario: a file another unfinished ticket owns
- WHEN a ticket's diff touches a file outside its `paths` that another ticket, not COMPLETE in the ledger, lists in its `paths`, whether that ticket runs beside it or waits on it
- THEN verify passes the scope rule and the worker keeps the change with no fix round for it; the driver writes one `overlap` event to `events.jsonl` and one `warn` line to its pane per file and ticket, naming the file, that ticket and that the Lead may order the tickets or expect a merge conflict, and the plan close lists it with the run's notes; a path prefix is a directory, not a string prefix, and a file inside the ticket's own `paths` warns nothing

#### Scenario: a file of the plan
- WHEN a ticket's diff touches the plan file or any file of its plan folder
- THEN verify fails the gate naming the file and the integrity rule, even inside the ticket's paths

### Requirement: Plan discovery
Every plan command SHALL find plans and read the repository's `.orchestrate/config.yaml` the same way, creating nothing.

#### Scenario: plans list
- WHEN `plans list --json` runs with an explicit path, in a repo whose plans sit in one directory (`docs/plans/`, hidden `.plans/`, or the config's `plans.dir`, inside or outside the repository), in a repo with plan files in two directories, in a repo with a plan file outside all three (a test fixture), and in a repo with none
- THEN it lists the explicit plan; that directory's plans with their slugs; refuses naming both directories and the explicit-path way out unless the config names one of them; not the plan file outside them; an empty list; no directory or file is created

#### Scenario: the repo config
- WHEN any plan command (plans list, plan check, plan approve, run, status) reads `<repo>/.orchestrate/config.yaml`
- THEN it applies `plans.dir` and `archive.mode` (promote | discard), a relative path being under the repo root and `~` and absolute paths allowed; an unknown key or a bad mode fails the command naming its dotted path and the fix; a missing file means docs/plans and promote

#### Scenario: worktree setup
- WHEN the config holds `worktree.setup`, a non-empty command string
- THEN it is read as the command the driver runs once in each worktree it creates; a non-string or empty value, or an unknown key under `worktree`, fails the command naming its dotted path and the fix; absent means no setup

#### Scenario: a plan outside the repository
- WHEN a plan.yaml outside the repository is passed explicitly with `--repo` to `plan check`, `plan approve` and `run`
- THEN all three work, and nothing is written next to the plan except the approval block

### Requirement: A plan's repository is resolved in one place
With no `--repo`, every command that names a plan SHALL take the repository the plan belongs to from one resolver: the code repository the `repos` map of the plan file's repository names for the plan's first folder, else the plan file's repository.

#### Scenario: a plan in its code repository
- WHEN a command names a plan with no `--repo`, and the config of the repository holding the plan file declares no `repos`
- THEN the command takes the repository holding the plan file

#### Scenario: a plan in a plans repository
- WHEN `plan check`, `plan approve`, `launch`, `run`, `status`, `complete`, `reroute`, `playbook brief` or a `workbench` view names, with no `--repo`, a plan whose path relative to the repository holding it starts with a folder the `repos` map of that repository's config names
- THEN the command takes the git repository holding the mapped path: it reads that repository's config and keys the plan's state under it

#### Scenario: --repo wins
- WHEN a command names a plan with `--repo`
- THEN it takes that repository, and no `repos` map is read

#### Scenario: a folder with no entry
- WHEN the `repos` map of the repository holding the plan has no entry for the plan's first folder
- THEN the command refuses naming the folder, the map's entries and `--repo` as the way out

#### Scenario: a mapped path that is no repository
- WHEN the plan's `repos` entry names a path that does not exist or is not inside a git repository
- THEN the command refuses naming the entry, the path and the fix

#### Scenario: a plan outside the mapped repository's plans dir
- WHEN the mapped repository's `plans.dir` does not hold the plan
- THEN the command refuses naming the plan, that `plans.dir` and the fix

### Requirement: A plans repository's config declares its repositories
`.orchestrate/config.yaml` SHALL accept a `repos` node that maps a folder name to a code repository's path (relative to the config's repository, `~` or absolute), and a config that declares `repos` SHALL declare no other node.

#### Scenario: the map read
- WHEN the config holds `repos` with a string path for each folder name, and nothing else
- THEN the config loads, each name resolving to its path, and no node a code repository declares is asked for

#### Scenario: a malformed map
- WHEN `repos` is not a non-empty mapping, or a name is not one folder name, or a path is not a non-empty string
- THEN the command fails naming `repos` (or `repos.<name>`) and the fix

#### Scenario: repos beside other nodes
- WHEN the config declares `repos` beside any other node
- THEN the command fails naming the other node and that a config with `repos` holds nothing else

### Requirement: Plan layouts
Every command SHALL read a plan's files through one resolver, built from the plan path and the repository, that answers for both layouts: a folder plan (`<folder>/plan.yaml`) and a sibling plan (`X.plan.yaml` beside `X.plan.md`).

#### Scenario: one resolver answers for the layout
- WHEN any command reads, snapshots, guards or copies a plan's files
- THEN it asks the resolver (the kind, the folder, the contract files, a path's place relative to the repository, whether a path belongs to the plan, whether the folder may be deleted), and no other code derives the layout from the plan's file name

#### Scenario: a sibling plan
- WHEN a sibling plan is checked, approved, run, verified or archived, with or without a repo config
- THEN it behaves as a folder plan does and is listed beside folder plans, and an approval digest of a plan with no files beside it verifies

### Requirement: Archive mode
A folder plan SHALL declare how it archives (`archive: promote | discard`, defaulting to the repo config's `archive.mode`), a promoting plan SHALL name its `spec`, and a discarding plan SHALL sit directly under `plans.dir`.

#### Scenario: the archive key
- WHEN `plan check` reads a folder plan naming `archive: promote | discard`, or a sibling plan naming `archive`
- THEN the folder plan is accepted and the sibling plan is refused naming the key and the way out

#### Scenario: a promoting plan needs a spec
- WHEN `plan check` reads a folder plan that promotes, by its own key or the repo config, and names no `spec`
- THEN it refuses naming `spec` and the fix (set it, or `archive: discard`); a discard plan needs no `spec`

#### Scenario: a discard folder outside plans.dir
- WHEN `plan check` or `plan approve` reads a folder plan that discards and whose folder's resolved parent is not the resolved `plans.dir` (nested deeper, or reached through a symlink)
- THEN it refuses naming the folder, `plans.dir` and the fix; a folder directly under a `plans.dir` outside the repository passes

### Requirement: Archive applies the change set
When a promoting plan is ACCEPTED, the driver SHALL archive it with no agent by applying the plan's requirement changes to its spec and opening the archive pull request.

#### Scenario: the change set lands in the spec
- WHEN the driver writes the archive
- THEN in the archive worktree it appends each added requirement as a `### Requirement:` block with its scenarios, replaces each modified block whole (from its heading to the next heading), deletes each removed block, and deletes the plan's folder (a sibling plan's files are copied byte-identical instead); a missing spec file is created holding the added blocks alone

#### Scenario: the archive pull request
- WHEN the archive tree is written
- THEN the driver commits on `feat/<slug>-archive` with the plan's goal and each removed requirement's `why` in the commit message, pushes, runs `gh pr create`, and the plan is ARCHIVED when that pull request merges

#### Scenario: a change set the spec cannot take
- WHEN the spec at the base cannot take the change set (an added title it holds, a modified or removed title it lacks), or the archive pull request conflicts
- THEN the driver asks the Lead (`retry`, `skip`) naming the spec and the titles, before any commit or push, and spawns no worker

### Requirement: Discard archive
When a discarding plan is ACCEPTED, the driver SHALL delete its plan folder and mark it ARCHIVED with no archive worker, deleting only a folder directly under `plans.dir`.

#### Scenario: a discard plan outside the repository
- WHEN a discard plan kept outside the repository, with no spec, is approved, run and verified
- THEN no archive worker or pull request runs, the plan folder is gone, the ledger reads ARCHIVED, and origin's tree outside the ticket's paths is unchanged

#### Scenario: a discard plan tracked in the repository
- WHEN a discard plan's folder is tracked in the repository
- THEN it is deleted by a one-commit pull request that changes nothing else

#### Scenario: the deletion guard
- WHEN the driver is about to delete a plan folder (a discard, or the plan folder in a promote's archive tree) whose resolved parent is not the resolved `plans.dir`, checked again at the deletion itself, even when the config changed mid-run
- THEN it deletes nothing, the plan is not ARCHIVED, and the Lead is told the folder and `plans.dir`

### Requirement: Archive has no agent route
The driver SHALL refuse, before any spawn, a route config or `--route` override that names the `archive` or `gaps` step.

#### Scenario: a route naming the archive
- WHEN a route config or a `--route` override names the `archive` step, or the `gaps` step
- THEN the driver refuses before any spawn, naming the step and the fix (remove that route); the `implementer` and `reviewer` routes work

### Requirement: Plan lifecycle
A plan SHALL move APPROVED → RUNNING → ACCEPTED → ARCHIVED, ACCEPTED once every agent ticket is COMPLETE, with plan.yaml unchanged since approval.

#### Scenario: every agent ticket COMPLETE
- WHEN every agent ticket of a plan is COMPLETE
- THEN the plan is ACCEPTED: each ticket reached COMPLETE only through its gate and its pull request merged with CI green, so nothing is re-run

#### Scenario: a person ticket is open
- WHEN the agent tickets are COMPLETE while a person ticket is open
- THEN the plan is ACCEPTED, the archive does not start until every ticket is COMPLETE, and the run ends rather than wait on the person; after `complete`, the next run archives

#### Scenario: a plan driven to the end
- WHEN a plan (one ticket, or a small real plan driven by real agents in a scratch repository) is approved, launched, its work reaches the default branch and it archives
- THEN `status` history is APPROVED → RUNNING → ACCEPTED → ARCHIVED, plan.yaml is unchanged since approval, and `plan check` accepts its approval digest

### Requirement: Person tickets
The Lead SHALL close a person-owned ticket with `complete <plan> <T#> --note TEXT`, and the driver SHALL keep `attention.md` in step with the ledger.

#### Scenario: complete records the ticket
- WHEN `complete` runs for a person-owned ticket
- THEN its status becomes `COMPLETE <date> · <note>` and it is recorded in the ledger under the ledger lock, so a live driver keeps it; it is refused, naming why, for a caller the runtime does not verify as the Lead, an agent ticket, or an unknown ticket

#### Scenario: attention.md follows the ledger
- WHEN a person ticket is set COMPLETE and the driver runs again
- THEN the driver rewrites `attention.md` from the ledger on every tick: the completed ticket's line is gone, a ticket waiting is listed once, and a run with nothing waiting has the header only

### Requirement: Ledger and status
Each plan SHALL have one ledger per repository, and `status <plan> --json` SHALL report the run from it while plan.yaml stays byte-identical.

#### Scenario: status reads the ledger
- WHEN a plan runs through dispatch, a pause, a `decide` answer and a merge
- THEN plan.yaml stays byte-identical, and `status <plan> --json` reports the run dir, the plan state and its history, and each ticket's state, reason and PR, before and during the run

#### Scenario: one ledger per repository
- WHEN two repositories each run a plan with the same slug, and a ledger under the unkeyed `<state>/<slug>.json` path exists
- THEN each gets its own ledger under `<state>/<repo-key>/<slug>`, and the unkeyed ledger is imported once into the repository that owns it, never while a driver holds it

### Requirement: Ticket dispatch
An approved plan's agent tickets SHALL dispatch with the class, effort and model their rows set, in their blocking order.

#### Scenario: rows decide routes and order
- WHEN an approved plan is launched
- THEN each agent ticket dispatches on the route its row names, in blocking order, and the plan stays byte-identical

#### Scenario: the worktree is set up
- WHEN a ticket's worktree is created and the config names `worktree.setup`
- THEN the driver runs that command once through the shell with the worktree as its working directory and `ORCHESTRATE_MAIN_ROOT` set to the main checkout, before any worker starts, for at most 300 seconds; a non-zero exit or a timeout removes the worktree again (and the branch the dispatch made), starts no worker, and fails the dispatch as not-dispatched with the command's output in the ticket's status and wake

#### Scenario: the packet names the brief
- WHEN a ticket's task or review brief points at the plan
- THEN for a folder plan it names plan.yaml as the contract and the `brief.md` beside it (when it exists) for the decision log, interfaces and code touched; a legacy plan keeps its Decisions and Seams sections

### Requirement: Lead decisions
A request SHALL offer the Lead a typed menu, and `decide` SHALL take the Lead's answer as flags or as one JSON object, validated and written the same way.

#### Scenario: a request's menu
- WHEN the driver writes a request
- THEN it is contract 3: each menu option is `{action, summary, inputs}`, `inputs` mapping each input name to `{type, required}` (`reason` always, `answer` for `answer`); a contract 2 request with a string menu is read and decided too

#### Scenario: decide --json
- WHEN an agent Lead runs `decide <plan> <unit> --json <file|->` with a decision object
- THEN the decision is validated and written exactly as the flag form writes it and stdout is one JSON object naming the action; a refusal is one JSON object `{error, reason, way_out}` on stderr with exit 2 and nothing written

### Requirement: A decision reaches its worker
The driver SHALL hand the Lead's decision to the worker it concerns, and SHALL ask again when it cannot.

#### Scenario: a hand-over that fails
- WHEN the driver cannot apply the Lead's decision (the hand-over fails, e.g. the pane is blocked on a login)
- THEN the unit gets a new request naming the failure and the way out; a `complete` from the unit's worker that lands while that request is open is held, and the next decision acts on it without handing the unit over again

#### Scenario: an answer to the reviewer
- WHEN the Lead answers a request raised while the reviewer owed its verdict
- THEN the answer resumes the reviewer on its verdict, not the implementer; a reviewer whose pane is gone is replaced by a fresh reviewer told the answer and where its brief is

### Requirement: A new attempt keeps the higher class
A new attempt of a unit SHALL run on the higher of its last attempt's class and the class the routes compute now.

#### Scenario: a re-dispatch, a reserved attempt or a reopened unit
- WHEN the driver starts a new attempt of a unit that had one (an orphan re-dispatch, a reserved attempt, or a reopened parked unit)
- THEN the attempt's class is the higher of the last attempt's class and the one the routes compute now, with that class's model and effort

### Requirement: Spec coverage
`scripts/spec_coverage.py` SHALL hold every `### Requirement:` title in `docs/specs/*.md` to at least one tagged test, and every test tag to an existing title.

#### Scenario: a title with no tagged test
- WHEN a spec holds a requirement title that no test file tags (`@pytest.mark.spec("<title>")`, `describe("spec: <title>")` or a `spec: <title>` comment)
- THEN the script exits 1 naming the title and the way out (tag a test with `spec("<title>")`)

#### Scenario: a tag naming no title
- WHEN a test file tags a title no spec holds
- THEN the script exits 1 naming the tag and the way out (fix the tag to an existing title, or add the requirement)

#### Scenario: titles and tags match
- WHEN every title has a tag and every tag names a title
- THEN the script exits 0; a spec with no `### Requirement:` heading asks for nothing

### Requirement: Archived plans leave no state
The state dir SHALL hold only plans that are not yet archived: a driver start and `plan approve` SHALL delete every ledger that entered ARCHIVED at least 30 days ago with its lock, its run dir and the approval snapshots its digests name (the ledger's and every `amended` event's). It deletes nothing at the moment of archive and keeps a younger archived plan for inspection, so the finishing driver and `await` keep their run dir. A snapshot no ledger names (approved but not started, or superseded before any driver started) stays: no safe rule exists for it. The same sweep SHALL delete the local CI run dirs last written at least 30 days ago of every plan, archived or not.

#### Scenario: an archived plan is swept
- WHEN a driver starts or `plan approve` runs and the state dir holds a ledger that entered ARCHIVED 30 or more days ago
- THEN its ledger, lock, run dir and snapshots are gone

#### Scenario: a recently archived plan is kept
- WHEN the state dir holds a ledger that entered ARCHIVED less than 30 days ago
- THEN the sweep leaves its ledger, lock, run dir and snapshots, except its old local CI runs

#### Scenario: a plan not archived is kept
- WHEN the state dir holds a ledger in any other state, or a snapshot no ledger names
- THEN the sweep leaves them, except its old local CI runs

#### Scenario: an old local CI run is swept
- WHEN a plan in any state holds a local CI run dir last written 30 or more days ago
- THEN that run dir is gone and the rest of the plan stays; one with its worktree still in place, or of a plan whose lock is held or driver is live, is left

#### Scenario: a live archived plan is skipped
- WHEN an archived ledger's lock is held, or the newest `start` in its run dir names a live process
- THEN the sweep leaves it for the next one

### Requirement: A re-approval reaches an attempt between hand-overs
When the drive adopts a re-approval that changes a ticket whose attempt is between hand-overs (fix-pending or redo-pending), the driver SHALL write that attempt's next packet and refresh the ledger packet, so the next hand-over briefs the new contract.

#### Scenario: the adopted re-approval changes the paths, satisfies or delivers of a ticket whose attempt is in fix-pending or redo-pending
- WHEN the adopted re-approval changes the paths, satisfies or delivers of a ticket whose attempt is in fix-pending or redo-pending
- THEN the driver writes the attempt's next packet task.v<n>.md and the ledger packet holds the new paths, and no worker is resumed; the successor's hand-over names the new paths

### Requirement: A change the adoption cannot reach is logged
The driver SHALL record an event for every changed ticket with an open attempt that the adoption does not hand the new contract to.

#### Scenario: the adopted re-approval changes a ticket whose open attempt the adoption cannot reach (a parked attempt with no runtime id, a handed-in attempt with no report, or a gate no adoption path handles)
- WHEN the adopted re-approval changes a ticket whose open attempt the adoption cannot reach (a parked attempt with no runtime id, a handed-in attempt with no report, or a gate no adoption path handles)
- THEN the events log holds a repacket-skipped event naming the unit, the task, the gate and the reason, and no event for a ticket the re-approval left unchanged

### Requirement: An attempt does not advance on a superseded contract
The driver SHALL NOT mark an attempt ready for merge while its contract differs from the approved plan's ticket, and SHALL route it into an amended fix round instead.

#### Scenario: an attempt whose packet differs from the approved plan's ticket (its paths, satisfies, delivers, a satisfied scenario's text or that requirement's shall) passes CI and would advance to awaiting-merge
- WHEN an attempt whose packet differs from the approved plan's ticket (its paths, satisfies, delivers, a satisfied scenario's text or that requirement's shall) passes CI and would advance to awaiting-merge
- THEN no pr-ready wake is sent and the unit does not enter awaiting-merge; it gets an amended fix round naming the differences, and a ready PR goes back to draft
