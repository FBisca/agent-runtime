# Orchestration playbook

How a Lead unblocks a unit that stalls, slows or loops. A category is generic: it names a kind of stall, the signs
the driver's facts and the run's files show for it, the cause underneath, and the unblock the Lead applies. Read
the facts, match them to one category's signs, apply its unblock, and sharpen that category in the pending copy so
the next Lead reads the sign it missed.

Four rules hold for every entry:
- Generic by name. An entry names the orchestrator's own tools (the engine's commands, the terminal tool, the run's
  files) and nothing else: no product, repository, language, framework, test runner, service, file or field. A stall
  only one repository's setup explains goes to that repository's playbook.
- One category per kind of stall, and a category splits when two of its cases need different unblocks. Entries
  about one ticket belong in that ticket's decision, not here.
- A defect of the driver is not a category: flag it with an issue draft for agent-runtime, where a fix repairs
  what exists.
- Rewrite, never append. The playbook stays within 250 lines, so an entry that grows displaces one that stopped
  firing.

## The worker waits on a live permission dialog

**Signs:** a request reading "is blocked and handed in no report: its terminal waits on a prompt"; `hc read` of the
worker still shows the dialog now (a self-expiring one counts down, "denies in"); several such requests in a row on
one unit (a read outside the checkout, a delete); the unit reports blocked again right after a resume. A
`requests 3` or time fact made of these is prompt delay, not a design gap. A dialog the Lead may not answer is
the next category.

**Cause:** the runtime reads the pane's own blocked status as a blocked assignment, so the report arrives blank and
carries none of the dialog's text; a resume into a dialog pane reads as a refusal. Some harnesses auto-deny after
about 60 s, often before the Lead reads the wake.

**Unblock:** read the command in the pane (`hc ls --table | grep <worker>` gives its terminal id `<t>`, then
`hc read <t>`). Approve it yourself only if it is a read-only lookup or the ticket's own check or commit inside its
worktree; anything else goes to the user. Send keys only while the dialog is on screen:
`hc read <t> | tail -4 | grep -q 'denies in' && hc keys <t> y`, re-read, and `y` again if it asks to confirm.
Session-wide (`s`, then `s` again to confirm) only for a test command the ticket will repeat. The driver expires
the request once the dialog is gone; `decide <plan> <unit> answer` only if it is still open. With several
self-expiring workers, run a background loop of `hc read` that tells you when "denies in" shows; it only notifies,
you still read and judge each command.

## The dialog is one only a person may answer

**Signs:** the "waits on a prompt" request, and the pane or the worker's session log shows a command the host keeps
for a person: a force push, or a command run through a second shell or an eval, often a timeout wrapped around a
piped check; the last progress report announces a force push; a `handover` "could not reach" quoting
`blocked (permission)` after an `answer`. Several units stalling on the same wrapper point at the repository's own
check: a pipe that every worker has to wrap.

**Cause:** the host holds the command's shape, whatever it does. The Lead cannot approve it, an unanswered dialog
denies itself after about 60 s, and nothing can be delivered to the pane while it is open. A check that is a
pipeline invites the wrapper: the worker needs a deadline around the pipe and has no plain way to write one.

**Unblock:** send no keys and do not `--force` the resume. Wait until `hc read` shows no dialog (one that does not
expire goes to the user), then `decide <unit> answer` naming a command the host does not hold; after a `handover`,
send the same answer again. A wrapped check: run its steps as separate plain commands, the deadline on the command
that does the work, never around a shell. Name this in the `answer` so the worker's next dialog does not repeat. A
pipe the repository's config names for every unit is a root cause: propose that the repository name one command
(a script) so there is nothing to wrap. A force push after a rebase: first confirm the remote branch has no commit
the rebase lacks, record the remote branch as merged without taking its changes, check the diff against the base
shows only the ticket's change, and push plainly. When only the held operation would do, ask the user; never
respell it to slip past the hold.

## The permission dialog closed before the Lead acted

**Signs:** an `expired` wake, or `hc read` shows no dialog behind a "waits on a prompt" request; stray letters in
the worker's input box; a finished worker with a prose `report.md` and no report JSON.

**Cause:** the dialog timed out or was settled, and the worker moved on without what it asked for.

**Unblock:** send no keys (clear any stray input). The driver expires the request and reads a COMPLETE itself. A
worker that finished without handing in is told to send the report JSON through `report`; a denied command it still
needs is named so it asks again while you watch. A force-push dialog that timed out: have the worker merge the base
and push plainly.

## A held message was answered before it arrived

**Signs:** a `held` fact names a message behind the open request; the request was decided while that message
waited; the worker's follow-up says the decision missed the point and repeats what it had already sent.

**Cause:** the driver holds a worker's blocked or decision message behind the unit's open request without waking
the Lead, and keeps the request as it was, so the Lead decides on information that has already been overtaken.

**Unblock:** read the unit's held messages since its request opened, and answer the request and the held message in
one decision that quotes both. A held message the decision already covers is dropped, not replayed.

## The same findings come back each round

**Signs:** review round 3 or later; the newest verdict repeats a finding an earlier round was asked to fix; a fix
round answered a different finding than the one raised; a re-review of the head a previous review already read.

**Cause:** a round that starts without the newest blocking findings, on the conflict, red-main or Lead-retry path,
so the delta re-review blocks on what was never delivered; or a re-review with no bound, raising new findings on
code it has already seen.

**Unblock:** retry with the newest findings quoted in full, "never delivered, fix them here", and one red test per
behaviour finding. Escalate only for a plan gap. A finding inside no changed file is accepted and filed as a
follow-up, not retried.

A re-review that blocks on a defect the previous fix round introduced (a lock fix that now nests the same lock) is
new and real, not a repeat: the same worker fixes it, the request names the test that shows it, and the worker
re-runs the nested path, not only the one the finding quotes.

## The report is refused one field at a time

**Signs:** three or more refusals on one unit; each refusal names one field; the worker reshapes its report round
after round and never hands in a different one; a small unit takes two refusals of the same field.

**Cause:** the validator reports its first problem only, so every other wrong field waits for the next round, and a
brief that leaves a field's shape implicit leaves the worker guessing.

**Unblock:** send the validator's own JSON from the refusal back, filled field by field, and have the worker report
it byte for byte. A second refusal on a small unit means the class was wrong: class it up rather than answer again.

## The brief leaves one detail open

**Signs:** a first or second "asked for a decision" request that names what the brief omits (a name, a URL or field
shape, a test seam, an issue link the repository requires) and proposes a choice; the proposal is additive and
follows an existing convention.

**Cause:** the plan decided the behaviour and left a spelling of it to the implementer.

**Unblock:** check the proposal against the plan and the code beside it, then `answer` approving or correcting it.
When another ticket or repository will read the choice, record it where that work is planned.

## The ticket reads what its provider has not shipped

**Signs:** a first or second "asked for a decision" request quoting what another repository or service publishes
today and naming the piece it lacks; the worker proposes a local workaround or asks for the contract.

**Cause:** the providing change is merged but not yet released, was never ticketed, or the plan assumed something
the provider never carried; the worker can only build against what is published.

**Unblock:** look for the providing change first. If a merged or open pull request carries it, `answer` with it as
the contract and tell the worker to build against that shape. If none exists and the piece is an additive sibling
of one already published, the Lead ships it in the provider, with the user's authority, and says so. If the
worker's local workaround is cheaper and keeps the repository's own rules, accept it. Never let the worker invent
the contract.

## A gate was cleared but the repository still says pending

**Signs:** a request quoting a tracked file (a status note, a checklist) that says an approval step is pending,
while the plan's ledger or the user shows it done; the worker will not proceed without confirmation.

**Cause:** the record in the checkout lags the approval, so the worker honours the stale record.

**Unblock:** `answer` with the evidence (who approved, date, pull request) and tell the worker to proceed and update
the tracked status in its change. If no evidence exists, it is the gate category below, not this one.

## The ticket asks for what the plan never decided

**Signs:** the third request or a later one on one unit (not counting permission-dialog requests); requests for a
new contract, endpoint or schema that the plan's behaviour does not settle, or for a file outside the ticket's
paths; the Lead answering design inside decisions; the worker asking for a decision the plan already made.

**Cause:** the ticket was under-specified when it was written, so its design is being invented decision by
decision, one review round behind, and piecemeal design never reaches the person who owns the plan.

**Unblock:** stop answering design in a decision. Amend the plan with the user (a grill, new decisions and
scenarios) or split the ticket, then retry against the amended plan. Answer the worker with the plan's decision,
not a fresh one.

## The unit waits on a gate nobody owns

**Signs:** a merge, an approval or a check the unit cannot move; an approval the plan never ticketed; the same
check red for every unit on the same base; CI reporting no checks at all, poll after poll; a job that never starts
a step.

**Cause:** the environment holds a condition the unit cannot change: a person's approval, a base that is red, a
repository whose CI is off, or a job the CI host never schedules.

**Unblock:** make the approval its own person ticket and mark the unit blocked until it lands; fix the base once
for every held unit; when CI supplies no checks, run with `--local-ci` or use `skip` rather than keep waiting.

## Two units wait on each other's merge

**Signs:** a second conflict on the same pull request; a sibling merged the files this unit changes, including a
worker's `decision` request saying the base advanced and touches them; the rebase round ran and conflicted again;
two tickets waiting on each other.

**Cause:** two tickets that change the same files were dispatched together, and a mechanical rebase settles text
but not a semantic conflict.

**Unblock:** a worker's notice before any conflict: `answer` "rebase onto the base and keep both behaviours".
Otherwise let the rebase round run once. On the second conflict, rebase by hand, or serialise the tickets in a
plan amendment so the later one starts after the earlier one merges.

## The driver stopped without finishing

**Signs:** no wake for longer than the driver's ticks; the pid from the last `start` is gone; a log that ends
without `finish`; workers orphaned minutes after a restart; a unit stranded on a terminal its old team owns.

**Cause:** a signal, a transient runtime error or a restart leaves the ledger and the terminals disagreeing, and a
dead driver sends no wake of its own.

**Unblock:** check the pid from the last `start`, then relaunch from a live terminal with the same arguments and no
reviewer mid-review. Stop the old unit's terminal by hand before a fresh spawn, or reroute to the arguments the
ledger recorded.

## The driver runs code older than main

**Signs:** an engine fix merged during the run, yet the driver still acts the old way: a refusal names a rule main
already changed, or the archive refuses what main's `plan check` accepts.

**Cause:** the driver loads the engine once, at start; a merge to main never reaches a running driver.

**Unblock:** wait until no agent is mid-turn (units awaiting merge, requested or parked), stop the driver's
pane, relaunch with the same arguments, then decide `retry` on the unit that hit the old code.

## A command or an agent hangs with no deadline

**Signs:** no usage movement for longer than a brief should need; a foreground check with no timeout; the idle
watchdog the only thing that eventually fires; a pane whose process is still running hours later.

**Cause:** a command with no deadline and an agent waiting on it, and nothing in the brief bounds the wait.

**Unblock:** read the pane, stop the hung process, and retry. Follow the brief: run each check under a timeout,
kill a hung check, and report it as failed. A hang alone is not a driver defect.

## The worker cannot show a red

**Signs:** a scenario that already holds at the base, so no pre-change failure exists; a guard, a refusal or a
documentation check the worker cannot make fail; the worker asking how to prove a behaviour that is already there.

**Cause:** the brief demands a pre-change failure for every satisfied scenario, and a scenario that holds at the
base has none.

**Unblock:** accept a mutation red: break the behaviour on purpose, watch the named test fail, restore it, and
label the evidence as mutation red in the report. Keep the demand for every scenario that does not hold yet.

## The machine cannot run the check

**Signs:** a check that fails before its own assertions; a full disk, a container engine that is down, a service
that never started; the same failure across unrelated units on one host.

**Cause:** the host lacks a resource or service the check needs.

**Unblock:** free the disk or start the service with the user's consent, then retry the unit. An environment
fault does not get an issue draft; only a driver defect does.

## The worker's host refuses a command

**Signs:** the worker hands in `BLOCKED`, naming the push, pull request or install command and quoting the
host's refusal.

**Cause:** the worker's host denies an operation the worker cannot authorize from its session.

**Unblock:** the Lead pushes from the worker's checkout, opens the draft pull request, and uses `answer` with
its URL.
