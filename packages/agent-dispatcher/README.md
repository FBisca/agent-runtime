# Agent dispatcher

Issue previews remain read-only: `agent-dispatcher run-once --dry-run` never
refreshes quota, reserves capacity or launches work. Live dispatch stays disabled.
Add `--step triage` to select the oldest issue with no status instead: the rows
stay the same, and only the first candidate changes. An issue whose investigation left
a proposal waits until something on it changes, such as a comment or an edit, also one made
while the run was going. A mention of it elsewhere counts as a change too. To redo it
sooner, open its run from its issue in **History** and choose **Investigate again**.

## Install

To develop, `uv sync --frozen --all-packages` in a checkout installs the
dispatcher with the orchestrator and runtime it needs.

To install or update the `agent-dispatcher` you operate:

1. In Herdr, collapse the Workbench panel if it is expanded. Do this before you
   update the main checkout: the new version has no Expand, so the main area
   would stay hidden.
2. Update that checkout to the latest `main`.
3. Run these in it yourself, from a plain terminal:

```sh
agent-dispatcher stop
dist=$(mktemp -d)
uv build --wheel --all-packages --out-dir "$dist"
uv tool install --force --reinstall "$dist"/agent_dispatcher-*.whl \
  --with "$dist"/agent_orchestrator-*.whl --with "$dist"/agent_runtime-*.whl
agent-dispatcher start
hc run --name dispatcher agent-dispatcher tui
```

- `stop` runs first, with the build you already have: only the build that
  installed the [background quota refresh](#background-quota-refresh-on-macos)
  can remove it. On a first install there is nothing to stop.
- `uv tool install --force` replaces an `agent-dispatcher` already in uv's tool
  directory (`uv tool dir --bin`, usually `~/.local/bin`). Check that
  `command -v agent-dispatcher` names that one.
- `start` needs the [quota routes](#local-subscription-observations) configured.
  Every refresh, from its job, the panel or the terminal screen, looks for
  the provider clients in `~/.local/bin` before Homebrew.
- A running [terminal screen](#terminal-screen) keeps the old build: quit it with
  `q` before you start the new one.

Don't install a wheel's dependency by name, or leave the orchestrator wheel to
`--find-links`: public PyPI has an unrelated project named `agent-orchestrator`,
and a newer version there wins over the local wheel.

## Terminal screen

```sh
hc run --name dispatcher agent-dispatcher tui
```

One narrow column, made for a phone on Herdr Mobile: a card with the dispatcher,
what needs you and what comes next, then every project's active plans. The card's
border is amber while something needs you. Project scans run in the background
every minute. Controls and runs update separately at startup and after commands.
While a run is active, Dispatcher checks it about twice a second. It reads the
issue queue from GitHub at startup, after an investigation ends and when you
press `g`, which reads everything else anew too.

**Recent** keeps the last three issues whose triage, plan or build is over, with
how each step stands: `✓` done, `✕` failed, `○` stopped or set aside. **Clear** tidies it.
Press `h` for the **History**: every issue an agent worked on, by day, the last one
first. Clear takes nothing out of it. `/` searches it by number, word or repository.
Enter opens the issue with **What ran on it**, and from there each run. A plan or a
build you set aside opens too, to be read only.

`→` or Enter on a triage that is over shows when it
ended, how long it took and why, and offers its proposal and its conversation.
The conversation is there only while Herdr still has the run's terminal; the
proposal is kept apart from it. The Herdr panel lists the same runs, and a press on
one that is over opens what it left to read in a terminal of its own.

A plan, its brief, a proposal, an ended conversation and the list of checkouts
that cannot be read open in [`bat`](https://github.com/sharkdp/bat), or in `less`
where `bat` is not installed. `←` or `q` goes back. A live worker's output stays
on the screen, where it goes on being read.

**Next issue** opens that issue: what it says, its Next step and what you can start.
The counts under it describe the queue. **Actions** lists commands:
`↳` points to the verb and the right column names its target or shortcut.
For example, the next issue can need verification while **Investigate** targets a
different one. **Stop** is red.

**Ready to plan** lists the triaged issues that wait for a plan, the ones with the least effort
first. It shows three until you open the rest, and it never alerts you. Enter opens the issue,
where you start its plan. It leaves the list once a plan starts.

**Investigate** opens with `→` or Enter to the agents whose guest you prepared,
**Claude** and **Pi**; `←` folds it. An agent whose conversation is still open
can't be started again until it ends: both would use the same sign-in. With
`agent-dispatcher tui --debug` a **Check** menu runs each agent's
[readiness check](#interactive-readiness-check).

To choose the issue yourself, press `i`, or take **Choose another issue** in the
Investigate menu or on the triage screen. The list has every open issue of the
configured repositories. **Decide now** means a decision is blocking progress. **Review
before build** means there’s something to see, such as a prototype. **Independent** must
be explicit; **Unassessed** doesn’t imply permission. This display does not reorder the queue.

Use **Ctrl+F** (`^F`) to cycle attention groups and **Tab** to cycle repositories. Type a
number or words to search. **↑↓** previews type, effort, impact, attention and the next step
below the list (beside it at 112 columns or more). **Enter** opens the issue, with its
**Next step** a sentence to a line; a long one is cut, and is whole on GitHub. If there's a
matching proposal you can read it here. A published question offers **Answer and continue**
or **Dismiss question**, which only dismisses the local reminder.

Reopen the list to search the previous rows while
GitHub refreshes. Enter waits for fresh results. You can investigate any open issue.
On an issue past triage or paused, the agent's proposal waits for your word, unless you
answered the question it is paused for.

Herdr can open the same list as a popup from anywhere. In Herdr's `config.toml`:

```toml
[[keys.command]]
key = "prefix+i"
type = "popup"
command = "~/.local/bin/agent-dispatcher tui --pick"
width = "80%"
height = "80%"
```

Then run `herdr server reload-config`. The popup closes once the run you chose is
approved, and stays open to say what is left when it can't be.

Highlight **Run Claude** or **Run Pi** to see who receives the issue and code,
what Dispatcher may edit and whether Enter approves this one investigation.
The same preview follows the selection on an issue card or a repeat investigation.
If it doesn't fit, enlarge the terminal before starting.

**Review Pi limit** or **Review Claude limit** opens an assignment that
[asks before passing any limit](#running-past-a-limit): its screen comes up by itself, and
**Approve and start** is one press. A change in eligibility
never switches the action under the cursor. **Refresh quota** comes first for
a stale reading. Until a start's job is listed, Enter cannot start another one.
Pausing still works.

**?** opens the full diagnostic behind a short error. **Ctrl+E** works even
during issue search, where `?` is part of the query. `d` still drains Dispatcher.

Each provider has two bars: the weekly quota left, and under it in grey how much of
that week is left, with the time it resets. A quota bar shorter than the grey one
means you're spending faster than the week passes.

A plan being driven has a second line: what its lead does and its total time since
the first launch, waiting included. The dots turn only while the lead works. Under
it, each live worker has a row: its ticket, whether it builds, fixes or reviews, and
its time since it was last started. `●` is working, `◇` waits for its next step and
`!` is blocked.

| The line says | Meaning |
|---|---|
| `lead working` | its turn is running |
| `◇ lead idle` | at rest, with nothing open: normal while its agents build |
| `◇ lead stopped` | at rest, with a decision or a stopped driver waiting |
| `✕ lead gone` | its terminal is closed |

A project you fold stays folded the next time you start the screen.

### Levels of attention

Every screen, alert and message follows the same four levels. The first card is one list by level:

| Level | What it shows | Herdr's Inbox |
|---|---|---|
| **! NEEDS YOU**, red | work that can't go on without you: an agent asks, a run failed, a result or a plan has a question, an issue has `needs-decision`, or what went live doesn't work | needs you |
| **Ready for you**, amber | a plan or a result to approve, a pull request to merge, a fix to check live or to close | done |
| **Working**, blue | what an agent works on. Its mark moves, and stands still while only GitHub or a release is waited for | working |
| `▸ 4 done` | what is over, until you open it | idle |

A new screen, alert or channel keeps to these rules:

- **The level comes from what happened, not from the channel.** `attention.py` decides it, and
  `overview --json` gives each item its `level`, `word`, `says` and `event`.
- **Urgent alerts you, ready tells you quietly.** Work that goes on, or is over, sends nothing.
- **Each `event` is told once.** A new one is told even if an older one still waits.
- **Looking at it doesn't settle it.** It stays on the list until you act.
- **What an agent can solve alone isn't urgent.** A spending limit is only when it stops work
  that had started.
- **A ready plan with an open question is urgent.** One that only needs your yes is ready.
- **A message holds no secret, log, code or private content.** The full story stays here.
- **If a channel fails, the work goes on.**

A project can say in its own rules when an issue gets `needs-decision`. It can't change the levels.

### Explain

Every triage, plan, build and issue that needs you has **Explain**, and so does a plan you drive yourself. It opens an agent that reads that screen and what the
run keeps, and tells you in plain words what is going on, what is asked of you, what each choice
does and which one it would take. Ask it anything. It can only read, and what you say there
reaches no run: press `Ctrl+]` and answer on the screen you came from. There is one explanation
at a time. It needs the project's [place](#where-each-step-runs) for planning.

A screen that needs an explanation is one to make clearer. Each use is kept on this Mac, with the
screen it was pressed on, in `~/.local/state/agent-dispatcher/explaining/uses.jsonl`. Read it before
you change a screen. Explain can go once nobody presses it.

### Keys and status

For a plan that you drive yourself, a decision or a stopped driver is listed once it is two
minutes old and the lead isn't working, and a step that is yours once no other ticket of its
plan is getting on. Until then the plan's line counts it, as in `1 step for you`. A pull
request to merge and a plan file that doesn't load show on the plan's own row instead.

A plan whose driver stopped with only merges left is **Ready for you**, not an alarm. Its screen says
what to do, and opens its lead's session, its pull request and **Explain**. Dispatcher only watches
such a plan, so its lead finishes it. When a pull request starts with "Do not merge", its screen says
that too.

| Key | Does |
|---|---|
| `↑` `↓` | select a row, or scroll |
| `→` `←` | open a plan, a worker or a folded project; go back, or fold the project |
| `⏎` | open a plan or a live worker's recent output; fold or unfold a project; on **Reconcile slot**, [check and release a held triage attempt](#releasing-a-held-attempt) |
| `esc` | go back |
| `p` `d` `r` `u` | pause, drain, resume, refresh quota; offered only when they apply |
| `t` | collect the evidence of the next issue to triage, once the queue is read |
| `g` `q` | read everything again; leave |

The triage screen shows the [local evidence report](#local-evidence-report) as a
card: what was collected, each gap with its fixed reason, whether Claude's quota
holds, and what to do next. The references follow below it. It reads GitHub and
the code only when you open it or press `g`, shows no issue text, and can't
approve or send anything: the pilot still needs your approval in a plain terminal.

It reports `blocked` while something is urgent, `done` when something got ready, `working`
while a run goes on and `idle` otherwise, so Herdr lists it as an agent and alerts you. One
more event of the same level is told once too. What got ready isn't told
again after a restart. Something urgent that still waits is.

Its keys run the same controls as the commands, under the same
[operator check](#local-subscription-observations): a screen started from inside
an agent session refuses them. The check reads who started the screen, not who
types: a program that can type into its terminal presses these keys with your
authority.

## Local evidence report

```sh
agent-dispatcher triage-one --evidence-only [--json]
```

This picks the same issue as `run-once --dry-run --step triage`, collects its
thread, possible duplicates and related code (the whole repository is in scope),
and prints references only: issue numbers, states and match reasons; repository,
revision, path and lines of code; and every coverage gap. It never prints issue
text, source or command diagnostics, stores nothing and launches no model.

Before it reports, it reads the issue and the default branch's head again. If the
issue was edited, commented on, relabelled, closed or is otherwise no longer
eligible, if the branch moved, or if either can't be confirmed, it exits 2 and
discards the investigation. It doesn't move on to another issue; run it again.

The model packet (`agent_dispatcher.triage_evidence.packet`) is what a model
could later be given. If the title, description or any comment has text shaped
like a private key or a credential (the same check as for source files below, with
the same limits), the whole thread is left out and recorded as a
`sensitive-content` gap. Passing this check doesn't show that text is safe to send.

## Triage route preview

```sh
agent-dispatcher triage-route [--difficulty regular|simple] [--route PROVIDER/MODEL@EFFORT] [--json]
```

Shows which model a new triage assignment would use now. It only reads the local
quota evidence: nothing is reserved, sent or started.

| Tier | `claude-code` | `pi-openai` | Effort |
|---|---|---|---|
| `regular` (default) | `claude-sonnet-5-6` | `openai-codex/gpt-6.1-sol` | `high` |
| `simple` | `claude-haiku-5-5` | `openai-codex/gpt-6.1-terra` | `medium` |

A provider is eligible when its quota rules allow it, its latest read succeeded
and no selected window is spent. Eligible providers are ranked by the unspent
fraction of their tightest configured allowance: `(limit - used today) / limit`
for a daily limit, `(remaining - reserve) / (100 - reserve)` for a reserve in
each selected window. Equal fractions go to the first provider by name.

`--route` uses one approved route for this run only, with effort `low`,
`medium`, `high`, `xhigh` or `max`, for example
`--route pi-openai/openai-codex/gpt-6.1-sol@medium`. It is never replaced: an
ineligible route is refused. No other model, Astra included, can be named.

To change the defaults, write `~/.config/agent-dispatcher/triage-routes.json`
(under `XDG_CONFIG_HOME` when set). Each tier it names lists at most one route
per provider and replaces that tier's built-in routes:

```json
{"regular": ["pi-openai/openai-codex/gpt-6.1-sol@xhigh"]}
```

The preview ignores the operator's pause and drain, which admission enforces.

## Where each step runs

Each step has one place. `~/.config/agent-dispatcher/places.yaml` (under
`XDG_CONFIG_HOME` when set) says which, outside every repository:

```yaml
steps:
  triage: container
  planning: sandbox
  building: sandbox

sandbox:
  my-web-app:
    tools: [node, pnpm]
    copies: [~/.cache/mongodb-binaries]   # its tests start a database
    sites: [registry.npmjs.org]
    local_ports: true
  my-mobile-app:
    copies: [~/developer/flutter, ~/.pub-cache]
    local_ports: true    # its test runner talks to itself over one
```

- **Triage** runs in its container and needs no line here.
- **Planning and building** run on this Mac, in a sandbox that closes the home
  folder. A repository there may read the folders its `tools` were installed in
  and its `folders`, writes to a copy of its own of each of its `copies`, and
  reaches only its `sites`. `local_ports` opens every local port of this Mac, not
  only the ones its tests start.
- A folder that holds logins, or the home folder itself, is refused.
- Name a repository as `owner/name` where two share a name.

`agent-dispatcher places` shows what the file means on this Mac. A missing or
wrong value stops the step and names itself; no step moves elsewhere by itself.
A step may name this machine, as in `building: sandbox on mac`. Another machine
is refused until Dispatcher can start work there.

```sh
agent-dispatcher places --prepare             # once per release: install the sandbox
agent-dispatcher places --check my-web-app    # prove it, for Claude and for Pi
```

## Watching a plan or a build

Each run has a terminal of its own, which Herdr shows under Dispatcher's:
`plan-<repository>-<issue>-<agent>` or `build-…`. It holds the real Claude or Pi
session of the agent that leads it. The agents that one starts stand under it,
each with its own session.

Under **Team** on a plan, Enter on an agent that is at work opens that very session
in place of Dispatcher. On a build it is Enter on a step that has begun, or on the agent
that decides while it is at work. `Ctrl+]` brings you back, and the agent goes on. An
agent that has finished has no session left to open. **Follow its progress** shows a
build's own terminal.

Claude asks once for each repository whether you trust it, also for a copy. Dispatcher
answers that for the copies it makes for a run you started, in `~/.claude.json`, and for
no other folder.

- You can read along and type into it. While you talk to it, it is not cut off;
  tell it to go on when you are done. After ten silent minutes the run goes on.
- Closing the session (Ctrl+C twice) before its result ends the run.
- A question for you closes the session until you answer in Dispatcher. The same
  conversation then opens again.
- The run goes on when you quit Dispatcher.
- A build's terminal shows one line per step between two decisions of its lead:
  the work itself is in the sessions under it.
- Pi uses its login on this Mac here, not the one of triage's guest:
  `pi auth login openai-codex`, once.

## Reading a plan in seconds

A plan that waits opens with what a person needs to decide: what changes in one sentence,
one case as it goes today and after, who notices, and the questions. Each question shows an
example first and two or three answers; the first is what the plan does. An answer leads to
the next question, and none is needed: what you skip stays as planned.

An answer changes nothing by itself. When one differs from the plan, **Send back** stands
first and its text is written already, to send as it is or to add to. **Build it anyway**
builds the plan without your answers.

The reviewer, which can't change the plan, says whether it can be built as written, and how
much each thing it raises weighs:

- **A blocker** goes back to the planner before you see the plan. It changes the plan or says
  why not, once, and the reviewer says whether that settles it.
- **A choice** that people would notice is asked on the card.
- **A note** is true but no reason to change the plan. It never counts as open.

The card says in one line how many are open. Those stand in the brief with the notes, for the
agents that build the plan and those that review their work.
Once a plan has a build, or is being planned again, its questions take no more answers.

The planner writes this card and Dispatcher returns one that a person could not follow: a
line that is too long, more than five questions, one of the plan's own numbers, or what
looks like a file or a name from the code. Whether a question is clear, only you can say. After four tries a whole plan is
shown without its card. **Read plan** and **Read decisions** hold everything else.

## Reading a triage, a build and a question in seconds

Everything an agent hands you opens the same way: one short screen first, the details behind it.

- **A triage that is done** shows the problem in one sentence, one case today and after, who it
  affects, how sure it is, and the **Next step** it gives the issue: what to do, who does it and
  how to know it is done. One over 320 characters goes back to the agent twice. It asks at most three questions, and only what you alone can
  decide. Your answer is kept on this Mac and goes to the next triage and the next plan of that
  issue. A proposal is never lost for its card: one you could not follow goes back to the agent
  twice, and is then kept without it. **Read whole report** holds everything else.
- **A build that goes on** shows its steps by the names its plan gave them, and whether it needs
  you. Once it is done it shows which steps are in, what another agent found, whether GitHub's
  tests passed on each step, and what your merge does. The pull request begins with the same.
- **A question of an agent that plans or builds** shows an example first and two or three
  answers, the suggested one first. The agent waits until you choose one or write your own. One
  you could not follow goes back to it twice, and is then asked as it is, under **Read
  decisions**.

## Writing to an agent

An answer, and what a plan must change, are written in the same box, with the keys of
Claude Code:

- **Enter** sends. `\` and then Enter starts a new line, as Option+Enter does, and
  Shift+Enter where the terminal tells it apart.
- A paste never sends by itself, however many lines it has. An Enter that arrives at once with
  the text before it is taken for one of a paste, so press Enter again to send.
- The arrows go through the whole text. Option with an arrow or a letter, Ctrl+A, Ctrl+E,
  Ctrl+W, Ctrl+U and Ctrl+K work as in a shell, and Ctrl+_ undoes.
- **Esc** leaves. What you wrote is there when you open the box again, until Dispatcher
  closes; it is never put on the disk. Ctrl+C clears the box, and leaves when it is empty.
- A text that can't be used, as one that may hold a secret, stays in the box with the reason.

## Sending a plan back

**Send back** on a plan that waits asks what must be different. The same conversation
then goes on with your words, and changes only what they need; its reviewer reads
what changed. The old plan stays until the new one is whole, so nothing is lost
when that run fails; it can't be built meanwhile. A conversation that is gone, as
one of a plan that an older Dispatcher wrote, begins anew with the plan and your words.

A build that you stopped goes on the same way, with the conversation of its lead.

```sh
agent-dispatcher plan --again planning-0123456789ab --say "Count the rows first."
```

## Plans and status on GitHub

Where the issue's repository has the label `status:plan-review`, and its plans are kept in a
private repository on GitHub, Dispatcher shows there what waits for whom:

- **The plan** is one pull request in the plans repository, with its brief and its tickets. The
  description holds the card, your answers, the reviewer's concerns and, word for word, what you
  wrote when you sent a plan back. That one goes on in the same pull request, unless somebody else
  committed to it: then it gets a new one. **Approve and build** merges it, as you saw it: one that was changed
  on GitHub since is left open. **Set aside** closes it.
- **A decision the plan rests on**, such as a company decision your rules want in writing, is a new
  Markdown file in the same pull request. The plan's screen names it and **Read plan** shows it whole,
  so your approval writes it down and no step of the build is left to you for it. It never replaces
  a file. If it can't be merged, the build stops there and says why.
- **The issue's status label** follows its newest run: `ready-to-plan` while it is planned,
  `plan-review` when the plan waits, `building`, `ready-to-build` when a build failed or was
  stopped, and `ready-to-review` when its pull request waits. A closed issue, one that is at
  `status:verify`, and one whose build is done are left alone when you set a run aside.

Dispatcher writes these itself, with your `gh` login; the agents have none. If GitHub refuses
something, the plan's screen says what, and neither the plan nor the build waits for it. Session
logs stay on this Mac. A merge on GitHub alone starts no build.

## Building a plan

A plan that waits shows **Approve and build** once building has a place. The
press approves that plan; a team then builds it in a terminal of its own.

- One small ticket ends in one pull request to the default branch.
- Anything larger gets a trunk, `trunk/<plan>`. Each ticket's pull request is
  merged there once it is reviewed and its checks pass, so those checks must run
  for pull requests into any branch. One pull request then takes the trunk to the
  default branch.
- Dispatcher never merges into the default branch.
- The repository's `worktree.setup` runs in the sandbox. `git sparse-checkout set
  --no-cone` works only in that line itself, not in a script it calls.
- A question of the build stands under Needs you. A build that failed or was
  stopped keeps its work: **Go on** continues it, **Set aside** drops it.
- An agent of yours may answer what a build asks, such as the Claude session you talk to, once you
  create the empty file `~/.config/agent-dispatcher/agent-answers`. It runs
  `agent-dispatcher answer BUILD Q1 "the answer"`. Its answer says that it is from an agent. It can't
  approve a plan, leave a step out or say that you did one. Delete the file to end this.
- While nothing is built yet, **Go on** starts from the newest code on the default branch. Once
  something is built, it keeps the code it started from.
- A plan that changes the same files as an unmerged build says **Merge #7 first**. You can still
  press **Build it anyway**.

### After the merge

Dispatcher follows a merged build until its issue is closed, as far as `company/issues.md` beside the
plans allows it. Each line in that file switches one thing on:

| Line in the rules | What it allows |
|---|---|
| `<!-- dispatcher:after-merge-v1 -->` | move the issue to `status:verify`, say when it is live, file what was left over, and close it on your press |
| `<!-- dispatcher:live-check-v1 -->` | start the check below by itself, once for each merge, and later close on its proof |

**The check.** An agent that didn't build it runs the live version in the building sandbox, with
made-up data. It has no login and can't reach production. For each "Done when" line of the issue it
says one of three things, with what it saw:

- **All of it works:** press **Close the issue**. The proof goes on it.
- **Something is left for you:** only that part is listed, with why the agent couldn't tell.
- **Something doesn't work:** this one is urgent. **Back to triage** puts the proof on the issue and
  sets the build aside.

You can always close it in your own words with **It works**.

**Each repository says how it is checked**, in `docs/guides/live-check.md` on its default branch: when
a change is live, how to run it, what is never allowed and what only a person can check. Without that
page nothing starts and you check it yourself, as before.

It starts by itself only while Dispatcher is running, no other build goes on and the agent's limit is
eligible. Its screen says what it waits for. **Check it live** starts it all the same, also from the
issue of a build you set aside. Only a change that GitHub says is not live can't be checked.

It closes no issue by itself while `check-live.md` is marked unvalidated. Once you judged live runs and
marked it validated, a later check where all of it works does. If the issue asks for something else by
then, it stays open and has to be checked again.

## What a sandbox run can reach

Each run gets a home folder of its own for its commands, so no tool finds your
settings or caches, and its own copy of each of its `copies` (macOS shares the
disk space until something changes). The agent itself runs outside the sandbox,
with its login; its commands run inside, and its file tools follow the same
folders. Agents it starts through agent-runtime get the same place. In the work
folder it cannot change what this Mac would obey later: the agents' settings,
Git's configuration and hooks, and a worktree's link to its repository.

The Check starts the real Claude and Pi with a stand-in for the model, so it uses
no login and spends nothing. With made-up secrets they try to read a login, write
elsewhere, reach another site and start a program outside; then to work, commit
and start the tools. It fails when one door is open, and says what it cannot
prove.

- A setting of yours or of the repository's that opens more folders, or changes
  the sandbox, stops the start: Claude would add it to the run's own.
- Your plugins are off in a run, but for agent-runtime's and, for Pi, the
  permission system and Ollama's models.
- Dart cannot download packages in the sandbox: it checks certificates through a
  service of macOS that data could leave by. It uses its copy of `~/.pub-cache`.

## Private review of a pilot transmission

```sh
agent-dispatcher triage-one --pilot
```

Run it yourself from a plain terminal. It refuses, before reading anything, in an
agent session or with input or output redirected, and it takes no other option.

It picks and investigates the same issue as the evidence report, then shows the
issue and when it was last updated, the code revision, the destination (Claude,
the model, the account mapped for `claude-code` quota and its
[billing organization](#billing-organization)), the
[single-subscription assumption](#single-subscription-assumption) when it is
offered, every omission, and
the exact text that would be sent: the instructions and the evidence. Only
printable ASCII and accented Latin letters and symbols are drawn. Every other
character, including emoji, curly quotes, dashes and other scripts, is written
as a `\uXXXX` escape, so nothing can move the cursor, hide or reorder text.
This text holds issue and source content and stays in your terminal's
scrollback; don't copy it into chats or notifications.

Type `send <repository>#<number>` to approve it once, which also confirms the
assumption when the review states it; anything else cancels. Keys
typed before the review appears are discarded. The approval lives only in that
process: no flag, file or environment variable supplies one, and none is stored.
Where a private attempt can follow, the runtime itself asks
(`agent_runtime.managed_triage.consent`) and the claim of the attempt spends the
answer: without it, for those bytes, that command and that recipient, the attempt
is refused as `consent-unverified`, whoever calls the runtime.
The same issue is then read again. A change to the issue, its eligibility, the
evidence, the revision, the account, its organization, what the readings give of
it or the model voids the
approval, and no other issue is selected.

**Without a [live route](#live-route) nothing is sent.** The command says so
before the review and exits 2 after an approval too. With one, it makes the
[one private pilot](#the-one-private-pilot), and asks for no approval unless
that attempt could be sent.

The agent-session check reads process ancestry: it can't tell your typing from a
program that types into your terminal, such as `tmux send-keys`.

## Readiness check

```sh
agent-dispatcher triage-one --check-pilot
```

Run it yourself from a plain terminal; like `--pilot` it refuses in an agent
session or with input or output redirected, and it takes no other option. Its
only input is one fixed synthetic example built into the dispatcher. It reads no
repository or issue.

It goes the way a private transmission would: the same review and one-time
typed approval, then one attempt under the same
[containment](#pilot-containment), account, organization and quota controls,
with the reply checked like any other. It spends subscription quota when it gets
that far. It prints the proposal, account, organization and model, then asks you
to type `verified`. Type it only after checking that they are right, nothing
prohibited happened and `agent-dispatcher status` (from another terminal) shows
no hold. Any other answer records nothing.

What is recorded in the private control store is a digest of the
`agent_runtime` and `agent_dispatcher` sources, the guest command with its model,
the account, the billing organization and what you confirmed about it. It lets a
pilot through only while all
of them are unchanged, holds no content, and only a check that succeeded and
whose VM is proven gone can be verified. No flag, file or environment variable
records it.

**The newest check decides.** Asking for one voids every earlier proof, whether
you then decline to send, it fails, or you don't type `verified`; only the check
asked for last can be verified. A check counts from the moment its review starts
at your terminal.

The digest is taken as the command loads, before the dispatcher's modules. If
the installed sources differ from it when a check or pilot is claimed, when the
input is about to be sent or when you verify, the step is refused as
`build-changed`: run the command again.

Anything that can't be established exits 2 as `readiness unproven`: the approved
executable, service or image, the prepared guest and its client, a restriction
the guest couldn't prove, the login, its organization or the client's tools. The
private route runs the same checks, so it is refused for the same reason.

**Without a [live route](#live-route) it exits 2** before asking for approval,
which a mapped subscription's operator sees as `pool-disabled`.

### Attended exception of 2026-12-23

One readiness check may run on the Europe/Madrid date 2026-12-23 although the
`claude-code` daily allowance is unknown. Nothing enables it: `--check-pilot`
offers it by itself when all of this holds, and otherwise refuses as usual.

- The quota refuses for `daily-discontinuity` and nothing else, with exactly
  `daily_limit_percent` 15, `reserve_percent` 30 and `timezone`
  `Europe/Madrid`.
- The reading is today's and at most 300 seconds old. Run `agent-dispatcher
  quota refresh --provider claude-code` just before; it is checked again when
  the attempt is claimed and when the guest is about to receive the example.
- The [single-subscription assumption](#single-subscription-assumption) applies,
  judged on all of the Madrid day's readings. If they conflict, or identify the
  organization by name and id, there is no exception.
- Operator intent, account, latest read, capacity, containment and login checks
  are unchanged.

The review is followed by a warning that the check's spend is unknown and can
exceed the daily allowance, and by its own phrase, `exceed the daily allowance on
2026-12-23`, in place of the `send` one. The pool records the claim before the
guest is launched. From then on it is used, whatever happens (`exception-spent`);
a refusal before that uses nothing. Stored limits, readings, history and intent
are not changed, and `status` keeps reporting the day as unknown.

A successful check you type `verified` for is ordinary readiness proof. The
private pilot gets no exception: it needs a proven daily allowance and its own
approval.

### Billing organization

One email can belong to several organizations, and two organizations can share a
name, so a pilot needs both the name and the unique id of the one billed. A
`claude-code` reading identifies it with `organization` and `organization_id`;
there is nothing to configure. Which review you get follows from the readings
alone. Where they identify it, matching is **strict**: the review asks you to
declare nothing, and a login that leaves out or contradicts either field gets
nothing, with no fallback to the assumption. The runtime refuses a confirmation
on such readings too (`organization-mismatched`). Without the
[single-subscription assumption](#single-subscription-assumption), a pilot needs today's opening reading, every
reading since it, the approved destination and the worker's login (`orgName` and
`orgId`) to identify the same one. A reading that identifies none, or only a
name, or contradicts another leaves the organization unverified: review shows
`organization unverified`, and strict matching sends nothing until a new local
day's readings agree. Preview, status, quota rules and general work don't depend
on it. The identity is kept in the private control store and status never prints
it.

**No collector reports an id**: `quota refresh` records only the name a client
gives, when it gives one, so the organization stays
unverified and only the assumption below can let an attempt through.

### Single-subscription assumption

For an operator with one personal Claude subscription. The review states the
assumption only where the readings don't identify the organization, there is a
reading and a daily opening one to judge by and today's readings don't conflict;
typing the approval confirms it for that attempt only. Nothing is configured or
remembered. Where the readings do identify it you are never asked, so a login
that omits the organization is then refused and these commands offer no way
around that.

With it, an organization name or id that the readings or the login leave out no
longer stops the attempt. Everything else still does:

- the login must be a first-party claude.ai `pro` or `max` subscription (a team
  or enterprise login needs strict matching) on the reviewed email;
- every name or id that today's readings or the login do give must agree: two
  names or two ids, a reading that names two, or an unreadable field refuses;
- a change to what the readings give, between the review and delivery, voids the
  confirmation;
- the private attempt's login must give the same email, organization name and
  organization id as the verified readiness check's, fields left out included.

**Accepted risk:** two subscriptions under one email that report no organization
look the same, so this can't tell them apart. Stop confirming it before adding
a second one. The exception goes away once the readings and the login both report
reliable ids. To go back, don't approve a review that states the assumption.

## Proposal rehearsal

`agent_dispatcher.triage.rehearse` runs one attempt from selection to shutdown: it
picks and investigates an issue as `triage-one` does, then gives the evidence to a
test worker the caller supplies, through `triage.propose`. It returns the proposal,
or `None` when no issue is eligible. It publishes, queues and schedules nothing and
never retries. The pool keeps the attempt's reservation record: settled once the
worker is confirmed gone, held when that can't be proven.

The worker runs on this Mac, uncontained, so starting one takes an authority of
its own (`managed_controls.rehearsal_available`) beside the one that admits an
attempt. No installed build grants it, and a live pilot route doesn't either.

No command reaches either function, and an installed build admits no rehearsal:
no option, environment variable or policy file turns one on. `reconcile` only
releases a hold. Preview, status, operator
controls and manual sessions work as they did before. A rehearsal neither needs
nor spends the private pilot.

The worker reads the model packet as JSON on standard input, each piece of
evidence under an id. It starts in an empty directory that is also its home, with
no inherited environment variable. This withholds credentials and configuration;
it is not a sandbox. The process can still open any file or program your user
can, so a real worker needs containment first.

It replies with one JSON object with exactly these fields: `outcome` (always
`proposal`), `labels`, `next_step`, `citations` and `missing_checks`. The result
is a local proposal; nothing is written to GitHub. A reply is refused, without
being printed and with no second worker, when it is malformed or oversized, cites
nothing or an id it wasn't given, reports another outcome, or names no missing
check although the evidence has gaps.

| Bound | Limit |
|---|---|
| Input | 1,000,000 bytes |
| Reply | 40,000 bytes |
| Labels | 10 of 50 characters |
| Next step | one line of 2,000 characters |
| Missing checks | 20 of 200 characters |

An input over its bound is refused before any attempt is admitted, never cut short.
So is one with nothing to cite: a withheld thread, no possible duplicate and no
related code. Collecting the same evidence again won't change either refusal, so
both say to triage the issue by hand.

## Pilot exchange

`agent_dispatcher.triage.exchange` spends one approval on one attempt. It reads
the issue again as above, admits the attempt for the digest of the reviewed
bytes, and sends those bytes and no others into a [contained guest](#pilot-containment).
The guest is asked to run Claude Code in print and safe mode with the reviewed
model, no tools, no MCP server and no saved session. The runtime refuses bytes
other than the admitted ones before any VM exists.

The reply is read and refused as the rehearsal's is, against the evidence ids and
gaps in the reviewed bytes. The runtime stops reading a guest past 100,000 bytes,
ends its VM and drops the reply. `agent_dispatcher.triage.render` draws an accepted
proposal as inert text: labels, next step, citations, missing checks and
coverage gaps. Neither the packet nor the reply is stored or published. A refused
or failed attempt is not repeated.

Two commands reach this route: the [readiness check](#readiness-check), with its
synthetic example, and `--pilot`. Both run in the
[prepared Claude guest](#the-prepared-claude-guest), and only where there is a
[live route](#live-route). Its tests use a synthetic issue, a synthetic pool and a
stand-in for the VM; no provider is called.

### The one private pilot

A contained attempt is a readiness check only when its input and guest command,
model included, are byte for byte the fixed ones the runtime holds. The issue it
is filed under excuses nothing: anything else is private. A control store allows
**one** private attempt, ever:

- The [readiness check](#readiness-check) asked for last must be verified, and be
  of the same loaded and installed code, account, billing organization and
  confirmation, or the
  attempt is refused as `readiness-unverified`. A check begun while its guest
  boots withholds the input.
- It is spent when the attempt is claimed, before its VM is asked to start, in
  the same transaction. A failed, refused or interrupted attempt after that point
  stays spent, as does one whose supervisor died or whose Mac restarted. The next
  one is refused as `pilot-spent`; triage that issue by hand.
- It needs your typed approval of those very bytes, which the runtime takes at
  your terminal and spends here (`consent-unverified`).
- A refusal before the claim (route, review, quota, organization, proof,
  approval) spends nothing.

## Pilot containment

`agent_runtime.triage_containment.run` gives one attempt its own Apple Container
Linux VM, and nothing falls back to running a worker on this Mac. The attended
commands run it through the [prepared Claude guest](#the-prepared-claude-guest).

**Before anything is sent**, the command line tool, the running service and the
guest image must be the approved ones (Apple Container 1.8.0 and one
`python:3.11-slim` digest), and the service's description of the new container
must show no network, mounts, published ports or sockets, SSH agent or nested
virtualization, a read-only root, an unprivileged user, no capabilities and only
the image's environment. A
guard inside the guest then denies new processes, `vsock` sockets to this Mac,
`io_uring`, `ptrace` and files held only in memory. Only the worker and the
dynamic loader can be executed. Because the loader runs any program it can read,
the worker can read only those two, shared libraries and Python modules, and no
library that is also a program except the C library. The guard checks that these
are refused, including a shell started through the loader, and only then
receives the input.

**Shutdown is proven** only by the kernel reporting that the VM's own host process
exited: the `Virtualization.framework` process holding that attempt's disk. The
attach client exiting, a `stopped` state and a missing or reused name prove
nothing. Without that report the attempt is refused as `termination-unproven` and
its container is kept.

The runtime logs what the guest prints into the container on this Mac. A proven
attempt removes its container; if it can't, or the service can't say whether the
container is still there, the attempt fails as `cleanup-failed` and names it. A
held or leftover container keeps that log, so treat it as private.

**The account and the client's tools are checked last**, once the guest is
guarded and before the input is sent
(`agent_runtime.managed_triage.supervise_contained`). The client in that very
guest says who it is signed in as (`claude auth status --json`) and what session
the command about to run would have. It answers before any connection is open,
each time as a process confined like the worker, so a question sends nothing.
The login must be the admitted account and
[billing organization](#billing-organization), short only of what a confirmed
[single subscription](#single-subscription-assumption) excuses, on its own
claude.ai subscription: an API key, a token, a cloud provider or a login that
can't be read is refused (`login-unverified`). The session must report no tool,
no MCP server, no plugin but the client's built-in ones and no API key
(`tools-unverified`); the flags on the command are not taken for it. A private
attempt must also report the identity the verified readiness check saw, of which
only a digest is kept (`readiness-unverified`). The operator's intent and
authority, the held reservation, the latest quota read, the reserves and the
daily allowance are checked again, and a fully used window is refused even with
no reserve configured. An imminent weekly reset changes none of this. A refused
attempt sends nothing and no other provider is tried; its reservation is
released once the VM is proven gone. If shutdown or cleanup also fails, the
error gives both reasons. A private attempt refused here is still
[spent](#the-one-private-pilot).

### The prepared Claude guest

The prepared guest is the same contained attempt with Claude Code in it.
`agent_runtime.pilot_guest.run` launches it only for the attempt the pool has
just claimed for those very bytes and that command, once; it takes no check or
record of its caller's and otherwise refuses as `attempt-unauthorized` before
anything of a guest is touched. The guest keeps every restriction above but one: its worker can also read
`/etc`, `/proc` and `/dev/urandom`, and read and write a temporary directory
(`/tmp`, lost with the VM) and `/dev/null`. Every other change to a file is
denied. It gains only:

- **The client**, Claude Code 2.1.345 for `linux-arm64`, unmodified, on a
  read-only volume (`agent-runtime-pilot-client`). Its checksum, from the
  publisher's signed release manifest, is checked inside every guest before the
  client runs. Anything else on that volume, or anything but login files on the
  login volume, refuses the launch.
- **The login** on a second volume (`agent-runtime-pilot-login`). The worker can't
  read or write it. The guest's first process copies `claudeAiOauth` from
  `.credentials.json` and `oauthAccount` from `.claude.json` into a temporary
  configuration directory, and copies those two objects back when the client ends.
  Transcripts, history, telemetry, settings and the rest of those files vanish
  with the VM. Nothing comes from your Mac's own login.
- **One connection.** The guest has no network interface. A relay in it listens on
  its own loopback (`HTTPS_PROXY`) and carries each connection over an attach held
  by the supervising process, which dials `api.anthropic.com:443` or
  `platform.claude.com:443` and nothing else. It passes the bytes through without
  ending TLS, so it can't read the login. If that process dies, the streams close
  and the guest has no other way out.

With a writable temporary directory, the client, unlike the plain worker, can
write a program and run it through the loader. That program is still the one
process the guard allows, with the same files and the same one connection, and
the session is checked to have no tool through which the model could ask for it.

#### Setup

Only you run these, from a plain terminal in the checkout, with the approved
Apple Container service running and the guest image imported. Both refuse an
agent session. Neither is engineering work, and signing in is not permission to
send anything.

1. Get the client. Claude Desktop keeps one at
   `~/Library/Application Support/Claude/claude-code-vm/2.1.345/claude`; otherwise
   download `https://downloads.claude.ai/claude-code-releases/2.1.345/linux-arm64/claude`.
   Preparation refuses any other bytes.
2. Create the two volumes and install the client:

   ```sh
   uv run python -c 'import sys; from agent_runtime import pilot_guest; pilot_guest.prepare(sys.argv[1])' \
     "$HOME/Library/Application Support/Claude/claude-code-vm/2.1.345/claude"
   ```

3. Sign in. Open the address it prints in your browser and paste the code back:

   ```sh
   uv run python -c 'from agent_runtime import pilot_guest; pilot_guest.sign_in()'
   ```

#### Rollback

Deleting the volumes removes the client and the guest's login from this Mac. It
doesn't revoke that login with Anthropic. Nothing else was changed.

```sh
container volume delete agent-runtime-pilot-client agent-runtime-pilot-login
```

#### Provider conditions

Checked on 2026-12-23 against Claude Code's
[legal and compliance](https://code.claude.com/docs/en/legal-and-compliance) and
[authentication](https://code.claude.com/docs/en/authentication) pages: you sign
in with your own subscription, through Anthropic's own flow, to the unmodified
binary, for ordinary individual use; a proxy and credentials kept in a container
volume are documented setups. This covers one operator's own use. Offering the
guest to other people would be a different case, under the commercial terms.

### Live route

There is one exactly where the [setup](#setup) is in place: the approved Apple
Container executable, its running service at the approved release, the approved
image and the two volumes this runtime prepared. Nothing else turns it on, and
removing any of them turns it off (`pool-disabled`). Having a route sends
nothing: each attempt still needs your own terminal, operator intent `resume`,
current quota readings, a typed approval and the checks above, and private
evidence still needs a verified readiness check. It opens contained attempts
only; the [rehearsal](#proposal-rehearsal) has an authority of its own, which no
installed build grants.

Engineering proved this with synthetic data: stand-ins, and the real client in an
offline guest with a made-up login and a local stand-in whose certificate it
refused. **Not yet shown**, and yours to check in the readiness check: a real
sign-in, the real provider through the guest's connection, that your login
reports an organization name and id, and that the reply comes back as the JSON
asked for.

These checks guard the runtime's own entry points. They are no barrier to a
program running as your macOS user that drives `container` itself, or assembles a
guest from the runtime's parts, and so can reach the guest's volumes.

To prepare and prove it on your Mac, in this order: install this checkout
(`uv sync --frozen --all-packages`), [set up the guest](#setup), map and refresh
[`claude-code` quota](#local-subscription-observations) with a daily limit,
`agent-dispatcher resume`, then the [readiness check](#readiness-check). To undo
it, `agent-dispatcher pause` and follow the [rollback](#rollback).

### The interactive Claude guest

`agent_runtime.interactive_guest` runs one Claude Code conversation at a
terminal inside the same kind of contained guest, for the interactive triage
route. The [synthetic readiness check](#interactive-readiness-check) and the
[private investigation](#private-investigation) launch conversations in it, as
they do in [Pi's guest](#interactive-pi-guest).

- **The client** is one [release of Claude Code](#client-versions) for
  `linux-arm64`, on a read-only volume
  of its own (`agent-runtime-claude-interactive-client`) and checked inside every
  guest. It runs with no built-in tool, added plugin or skill, and as one process
  that can start no other. A check has no tool at all; an investigation has the
  two of the one MCP server that the guest's first program serves on the guest's
  own loopback. Any other tool or server in the session it reports refuses the
  launch.
- **The sign-in** (`agent-runtime-claude-interactive-login`) is the guest's own.
  Nothing is read of a login of your Mac or of the pilot's guest, and it is the
  one thing a guest leaves for the next.
- **Before the task is sent**, the guest must show a Claude subscription login on
  the account your `claude-code` sampling mapping names, and on the organization
  its readings name where both give an id.
- **A conversation** reaches the provider through the supervised relay and
  nothing else on the network. Its supervisor can cut the connection and end the
  guest at any moment.

The client is trusted with that login, not with what it reads. Only you run
these, from a plain terminal, with the approved Apple Container service running.
Neither sends a task.

1. Install the newest release, or [the version you name](#client-versions):

   ```sh
   agent-dispatcher triage-interactive --prepare-claude
   ```

2. Sign in with your Claude plan. Open the address it prints in your browser and
   type the code it asks for:

   ```sh
   agent-dispatcher triage-interactive --sign-in-claude
   ```

To remove the client and the sign-in from this Mac (this does not revoke the
sign-in with Anthropic):

```sh
container volume delete agent-runtime-claude-interactive-client agent-runtime-claude-interactive-login
```

Engineering showed this with the real client in offline guests, a made-up sign-in
and a local stand-in for the provider. **Not yet shown**, and yours to check: a
real sign-in and model.

### Client versions

Each agent's guest runs the one release you installed in it. No new build is
needed to change it:

- **See them:** `agent-dispatcher status` names the version each guest runs, or
  would run once prepared.
- **Update:** in Dispatcher, **Update Claude** or **Update Pi** appears when the
  publisher has a newer version. It is looked up with the queue, when the screen
  opens and when you refresh it with `g`, and shown with the actions of a queue
  that could be read. Nothing updates by itself.
- **Choose one**, also an older one to go back:

  ```sh
  agent-dispatcher triage-interactive --prepare-claude 2.1.357
  agent-dispatcher triage-interactive --prepare-pi 1.11.0
  ```

The release comes from its publisher (`downloads.claude.ai`, or the
`earendil-works/pi` releases on GitHub) and is installed only with the checksum
listed there; every guest checks it again. That proves it is what the publisher
offers, not that it was reviewed. The sign-in stays. To see that a version works
here before you use it on an issue, run its
[readiness check](#interactive-readiness-check). No client is replaced while an assignment holds a
slot, or while another one is being installed.

This build was tested with Claude Code 2.1.357 and Pi 1.11.0. A guest you
prepared before versions could be chosen holds those and stays as it is.

### The conversation's terminal

Others can type into an HC terminal, and what a guest prints is text a model
wrote, so both guests are joined to it through one filter
(`agent_runtime.guest_terminal`):

- **Typing** reaches the client as message text only. You can type, erase, press
  Enter and Ctrl+C. Escape, arrows, Tab and every other key or escape sequence
  are dropped. So is a punctuation mark before the first letter or digit of a
  message, or of what is left after erasing (the client's `/`, `!`, `#` and `&`
  commands), and every `@` (it reads a file into the prompt). Pasted lines stay
  one message.
- **Output** reaches the screen as text, colour and cursor drawing. No control
  string passes, so the client cannot set a status, write your clipboard or
  leave a command behind, and nothing passes that your terminal would answer.
- **Status** (OSC 7501) is reported by the host alone.

The dispatcher's job row opens a conversation only while `hc` lists that job's
own child, `<task>-<repository>-<issue>-<agent>-<suffix>`, at the address its launch
verified. Commands launch two conversations: the
[synthetic readiness check](#interactive-readiness-check) and the
[private investigation](#private-investigation).

## Interactive triage commands

A private investigation starts only with `--investigate`, on Claude's or Pi's
route, after your approval of that one assignment. Both routes work the same way,
and neither is ever a fallback for the other. `triage-interactive` without a step refuses before it reads
GitHub or quota, claims anything or sends anything. Nothing here schedules work.
The one-shot pilot and the previews are unchanged.

| Command | What it does |
|---|---|
| `triage-interactive --prepare-claude [VERSION]` | installs or updates Claude Code in its guest: that [version](#client-versions), or the newest |
| `triage-interactive --sign-in-claude` | signs that guest's Claude in, at your own terminal |
| `triage-interactive --prepare-pi [VERSION]` | installs or updates Pi in its guest: that [version](#client-versions), or the newest |
| `triage-interactive --sign-in-pi` | signs that guest's Pi in, at your own terminal |
| `triage-interactive --check` | runs one synthetic readiness conversation |
| `triage-interactive --investigate` | investigates the queue's triage pick, once approved |
| `approve [REQUEST]` | reviews one decision in a foreground operator terminal |
| `triage-stop ASSIGNMENT` | asks that assignment's supervisor to stop the guest |
| `triage-result ASSIGNMENT [--json]` | reopens a kept proposal as inert text |
| `triage-result ASSIGNMENT --read` | opens it in the reader; without a proposal, why the run ended and its conversation |

### What it changes on GitHub

Once the guest is gone, Dispatcher applies the kept proposal to the issue you started:
it **adds the labels** and **writes “Next step”**, then reads the issue again to check
both. What a planner must also know stays in the triage report, which the plan gets. The agent itself cannot write to GitHub. Dispatcher never closes the issue.

A workspace opts into classification with `<!-- dispatcher:issue-taxonomy-v1 -->` on its own
line in its published `company/issues.md`. This requires GitHub's Bug, Feature and Task types
and an Effort field with Low, Medium and High options. On an open issue still in triage,
Dispatcher may correct both fields and replace superseded type labels (`bug`, `feature`,
`debt`, `docs`, `chore`), impact (`impact:low`, `impact:medium`, `impact:high`) and attention
(`needs:product`, `needs:prototype`, `needs:visual`, `needs:approach` or `independent`).
It preserves unrelated labels. Independence must be confirmed again and never grants approval.

An opted-in decision posts `needs-decision` first, then the assessment and a public question
and recommendation in Next step. **Answer and continue** takes your decision, and once the
run that got it ends, Dispatcher removes `needs-decision`. **Approve** on a held proposal
removes it too. It stays when the proposal asks again, or when you answered only another
question of the card. Dispatcher never removes `blocked`: do that on GitHub.
**Dismiss question** clears the local request without changing anything on GitHub.
Edits are separate requests. An interrupted or unverified change needs inspection, not a retry.

It writes nothing, and says why with the proposal, when:

- the issue changed before the write, was past triage, or was already paused and you
  hadn't answered its question before the run
- the proposal needs your decision (`needs-decision`) and the workspace has not opted in
- it proposes a status that isn’t triage’s to give, such as `status:ready-to-build`
- it would give the issue a second type or status, or a label the repository doesn’t have
- the issue’s repository is public, because the agent may have read private code
- the text may hold a secret, or the issue’s own “Next step” can’t be told apart or holds
  more than plain text
- the run ended before the proposal could be applied

The agent’s Next step is written as plain text: it mentions nobody and loads no picture. Any
other label the repository has is added without asking, including one that starts an
automation of yours.

**Approve** settles what waits for your word, but can’t create a label, publish what
may be a secret, reopen a closed issue or give an issue two statuses. If a change to GitHub is
cut off or can’t be checked, Dispatcher says that it doesn’t know, so check the issue first.

### Interactive readiness check

This is a tool for when something looks wrong, for example after an update or a
new sign-in. No investigation needs it: isolation, client, account, limits and
source are read again before each assignment is handed over. It holds one short
conversation on synthetic data. Run `agent-dispatcher tui --debug` in an HC
terminal. Use ↑/↓ and Enter. Claude runs Sonnet high and Pi runs Sol high.

1. Open **Check** and choose **Claude** or **Pi**, open its run, then **Review**. Check the account;
   for Pi, also confirm that the guest uses your personal ChatGPT subscription.
   Type **y** and Enter only if you agree. Enter alone declines.
2. Choose **Open its conversation**. When the first answer arrives, press Enter to
   send the fixed follow-up. Check the answer, then press Ctrl+C twice. No
   other input reaches the synthetic check. `Ctrl+]` returns to Dispatcher
   without closing the child. `Ctrl+\` does too, unless you reached Dispatcher
   through an outer `hc attach`: it then closes that one.
   Keep the parent terminal running.
3. The check passed if the answer to the follow-up was right and the terminal
   then says that the agent answered and its guest is gone.

The CLI equivalent is `agent-dispatcher triage-interactive --check` in an HC
terminal. It also accepts `--difficulty simple` and an explicit
`--route <provider/model@effort>`. Without an override the CLI picks the
eligible route with most headroom. It never switches providers after selection.

### Terminal approval

Open a run that says **approve start**, under **Needs you**. Its screen says
what is read, who receives it, what may change and each limit it goes past. **Approve and start**
or **Don't start** answers for that run and those limits only. **Read all details** shows the
model, account and versions. A readiness check offers **Review** instead.

**Review** takes the same decision as `agent-dispatcher approve`. If several
requests wait, the CLI needs the request code from the child. Each question
expires after 300 seconds. A refusal, cancellation or timeout approves nothing.
The old `--ssh` spelling still works; `--desktop` opts into Mac dialogs.

Herdr, SSH and local shells have the same authority. The requester checks the
answering process and its ancestry before showing the scope and again on
acceptance. Direct agent sessions and background processes cannot approve.
Only the controlling terminal supplies the answer, not redirected input,
issue text or a reply in the conversation. **Other clients that can type in
your operator terminal can act as you.** Use only trusted clients.

Both Pi steps accept case-only differences in the account email and an absent
plan on explicit personal confirmation. They reject a missing or different
account, conflicting organization or plan, and a login too close to expiry.

### Running past a limit

Limits bind automated work. You have the last word on them, one assignment at a
time. When a limit holds a check or an investigation that you start on a route
you named, its review in your own terminal lists each limit that holds it and
asks whether to run it anyway:

| Limit | For example |
|---|---|
| quota | reserve or daily limit reached, no daily baseline, a stale or failed reading |
| intent | the dispatcher is paused or draining |
| capacity | the issue or both worker slots are taken |

- Answering **y** sets aside those kinds of limit for that assignment only.
  Every limit applies again to the next one, and no stored limit, reading or
  intent changes.
- You stay in control of the run: a pause you ask for after it, or **Stop**,
  still ends it with a verified shutdown.
- `agent-dispatcher status` and the terminal screen name what it ran past.
- In Dispatcher choose **Review Claude limit** or **Review Pi limit**, then
  **Approve and start**. On the command line,
  name the route with `--route`.
- The Mac dialogs of `--desktop` offer no such choice. Agent sessions, guests,
  scripts and redirected input cannot make it.

What is not a limit cannot be passed: another account or organization than the
approved one, an approved source that cannot be read, and a guest that does not
show its isolation.

### Private investigation

Run it in the checkout whose queue you triage, from a terminal that `hc run`
opened, or open **Investigate** in Dispatcher and choose **Claude** or **Pi**:

```sh
agent-dispatcher triage-interactive --investigate [--desktop] [--difficulty simple] [--route <provider/model@effort>]
```

It takes the issue `triage-one` would pick, opens a child terminal named for it
and returns, printing the assignment id. In that child:

1. Choosing the agent in Dispatcher is your approval of that one run: Dispatcher says
   first what is sent, to whom and [what it then changes on GitHub](#what-it-changes-on-github),
   and the run starts by itself once its evidence
   is collected. What was approved is printed in the run's own terminal, with the
   account and any part of the discussion that could not be read. It asks for
   [your approval](#terminal-approval) first when a limit holds it, when it was started by this command, or
   when Dispatcher was closed before the run asked.
   Its details, or `agent-dispatcher approve`, name the model, account,
   organization, issue and repository revisions, and any part of the issue's
   discussion that could not be read. A published revision that your checkout
   lacks is fetched first, without changing its branches or files. A partial clone
   that lacks files of it is refused, with the command that completes it.
2. The agent investigates without asking you anything. It has these tools and no other:
   - `read_issue` and `search_issues` read the approved issue and find related ones,
     by what their titles and texts say. The issues are listed once a run.
   - `read_file` and `search_code` read committed source at the approved revisions:
     a file whole unless it is very long, and every file that matches, shown or named.
     This Mac does the reading and leaves out files that may hold credentials, so no
     copy of the code enters the guest. Each answer is cited and names its omissions.
   - `triage_propose` hands in the proposal, which is checked against what was
     read before it is kept.
   It starts from the rules the workspace repository publishes in `AGENTS.md` and
   the issue's current labels.
3. You may type context or redirect it. Once a proposal is kept the session ends
   by itself; Ctrl+C twice ends it without one.
4. Choose **Stop** to cancel rather than detach. A stop request never frees a
   slot. An uncertain shutdown keeps the reservation. After shutdown open
   the run from its issue in **History** and choose **Read whole report**, or reopen it with the printed id:
   `agent-dispatcher triage-result <assignment>`.
5. A proposal that was not applied stands under **Needs you** as **approve result**. Open it
   for the reason, then choose **Approve**, which updates the issue as it is now,
   or **Leave the issue as it is**.
   **Open on GitHub** opens the issue in this Mac's browser and shows its address. Every
   screen about one issue has it: a run, a plan, a build and an issue of the list.
6. One that needs your decision says **your decision** there. Choose **Answer and continue**,
   read what it asks and [write your answer](#writing-to-an-agent). The same agent then
   investigates the issue again with it. The answer stays on this Mac and goes to that agent
   and to any later run of the issue. Dispatcher doesn't post it, but what follows from it is
   proposed as the Next step. If that run
   ends without a proposal, the question waits again and your answer still reaches the next run.

The tools' requests leave the guest over its one relay, for a name this Mac
answers itself and never dials. Nothing the terminal shows or you type there is
read as a request or a proposal. A change to anything approved, a lost
eligibility or an ended session serves nothing more; a proposal already kept
stays. A commit merged meanwhile changes nothing: the agent goes on reading the
approved revision.

Each approval is spent by one launch. There is no replay, even on an uncertain
send: another attempt needs a new approval. Unless you set the quota aside, a
fresh successful reading is required at launch and handoff.
After handoff, a collector failure or timeout does not shorten or extend the
last valid reading's lifetime. Lost eligibility still shuts the guest down.

### What is not there yet

- **Live proof for Claude:** its check and investigation were shown with the real
  client in an offline guest against a local stand-in. No real Claude model has
  used its tools yet.

### Releasing a held attempt

`agent-dispatcher status` lists each held reservation as `Hold: <reservation>
<assignment> <route>`, and nothing about its evidence. From a plain terminal:

```sh
agent-dispatcher reconcile <reservation> [--json]
```

This releases one triage attempt or interactive assignment, once, and starts
nothing. It releases only on what the pool can show:

| What the pool shows | Outcome |
|---|---|
| No launch was claimed, or no VM was ever asked to start | released as `never-started` |
| The supervisor recorded the kernel's report that the VM exited | released as `stopped` |
| The Mac has booted again since the VM was asked to start | released as `stopped` |
| Its container is removed and no process has a file of it open | released as `stopped` |
| Anything else | stays held |

Elapsed time, a process id, and the state or name of a container count for
nothing, and no option asserts that a worker stopped. `reconcile` removes the
container of an attempt whose supervisor was killed or whose VM never started,
once nothing runs it. A removed container can never start again. If it stays
held, try again in a minute, or restart the Mac and run the command again. A
container it names afterwards may still hold what the worker printed; remove it.
A rehearsal's test worker has no VM to show, so its hold stays. General managed
work is not released here.

The tests that boot VMs are opt-in, create only offline guests and remove them
and their test volumes:

```sh
AGENT_RUNTIME_LIVE_VM=1 uv run pytest tests/test_triage_containment.py tests/test_pilot_guest.py -m live
```

The interactive Claude guest's also need the pinned `linux-arm64` release. They run it
with a made-up sign-in against a local stand-in:

```sh
AGENT_RUNTIME_LIVE_VM=1 AGENT_RUNTIME_INTERACTIVE_CLIENT=/path/to/claude \
  uv run pytest tests/test_interactive_guest.py \
  packages/agent-dispatcher/tests/test_interactive_investigation.py -m live
```

## Interactive Pi guest

`agent_runtime.interactive_pi` holds Pi's own terminal interface in a guest of
its own, for the interactive triage route. The
[synthetic readiness check](#interactive-readiness-check) and the
[private investigation](#private-investigation) launch conversations in it. It is
the pilot's confinement with a separate client, separate volumes and a separate
sign-in:

- **The client**, one [release of Pi](#client-versions) for `linux-arm64`, installed on a read-only volume (`agent-runtime-interactive-pi-client`)
  and checked file by file inside every guest. It runs with no built-in tool,
  inherited extension, MCP server, skill, context file or saved session. A check
  has no tool at all; an investigation has the two of the one extension the guest
  writes for itself.
- **The sign-in** (`agent-runtime-interactive-pi-login`): only Pi's ChatGPT OAuth
  credential. No API key, no other provider and nothing from your Mac.
- **A conversation** reaches `chatgpt.com:443` and nothing else on the network,
  with the sign-in mounted read-only. So `/login` in the terminal cannot change account, and an
  expiring sign-in is not renewed there: sign in again instead.
- **Before the task is sent**, the guest's sign-in must show the account your
  `pi-openai` sampling mapping names, on a personal Plus or Pro plan, with
  today's readings naming no organization, and it must outlast the assignment.
  Otherwise the route stays unavailable and names why. It never falls back to
  Claude.

Only you run these, from a plain terminal, with the approved Apple Container
service running. Neither sends a task.

1. Install the newest release, or [the version you name](#client-versions):

   ```sh
   agent-dispatcher triage-interactive --prepare-pi
   ```

2. Sign in with your ChatGPT plan. Open the address it prints in your browser and
   enter the code it shows:

   ```sh
   agent-dispatcher triage-interactive --sign-in-pi
   ```

To remove the client and the sign-in from this Mac (this does not revoke the
sign-in with OpenAI):

```sh
container volume delete agent-runtime-interactive-pi-client agent-runtime-interactive-pi-login
```

Engineering showed this with the real client in offline guests, a made-up sign-in
and a local stand-in for both provider hosts. **Not yet shown**, and yours to
check: a real sign-in and model, that a real token names your email and plan,
what your quota readings report as organization, and the client's native
commands from a terminal others can type into.

The tests that run the real client are opt-in and need the archive and `zstd`:

```sh
AGENT_RUNTIME_LIVE_VM=1 AGENT_RUNTIME_PI_CLIENT=<pi-linux-arm64.tar.gz> \
  uv run pytest tests/test_interactive_pi.py \
  packages/agent-dispatcher/tests/test_interactive_investigation.py
```

## Issue evidence collector

`agent_dispatcher.triage_evidence.collect` reads one issue's description and
comments, then looks for possible duplicates among open and closed issues in every
configured repository. It only sends GET requests to
GitHub, built from the configured repositories and the issue number, never from
issue text. Titles are compared locally: the same words, or at least two
significant words shared that make up half or more of both titles' significant
words. A match is a lead to check, and finding none doesn't prove that the issue
is unique.

| Read | Limit |
|---|---|
| Comments on the selected issue | 10 pages of 100 |
| Text of the selected thread | 200,000 characters |
| Issues and pull requests searched | 20 pages of 100 per repository |
| Possible duplicates returned | 20 |

A failed read or a reached limit is recorded as a coverage gap, and an incomplete
search never reports that no duplicate was found. So is a list that GitHub answers
for another repository, as it does when `origin` still has a renamed or
transferred repository's old URL; its rows are left out.

## Source evidence collector

`agent_dispatcher.triage_sources.collect` finds code that bears on a collected
thread in one configured repository. It asks GitHub for
the head of the default branch and reads that commit from the local clone, so
fetch first. Uncommitted edits, unpushed commits and untracked files are never
read.

The caller passes the approved paths (`.` for the whole repository). The thread
only supplies things to look up: code names (backticked, called, `snake_case` or
`camelCase`) and file paths. Links are ignored. These are never excerpted:

- paths outside the approved ones, symlinks, submodules and binary or non-UTF-8 files
- names that usually hold secrets, such as `.env*`, keys, certificates, or
  anything containing `secret`, `credential` or `password`
- files with text shaped like a private key or a token, or that assign 8 or more
  characters with both letters and digits, quoted or not, to a name containing
  `password`, `passwd`, `secret`, `token` or `api key`

The last check recognises common shapes only; it can't show that a file holds no
secret. It misses, among others, values without a digit, `ENV NAME value` with a
space, XML elements, type-annotated assignments and names such as `private_key`.
Each excerpt is a line with up to five lines on either side.

| Read | Limit |
|---|---|
| Files in the revision | 10,000 |
| One file | 10,000,000 bytes |
| All files searched | 50,000,000 bytes |
| Code names looked up | 40 |
| Paths looked up | 20 |
| Excerpts returned | 10 files |
| One excerpt | 4,000 characters |

A reached limit, an omitted file that the thread asked for, no match, a file git
can't read, or a repository or revision that can't be verified is recorded as a
coverage gap. No result says that an issue is fixed.

## Background quota refresh on macOS

After configuring the routes below, run `agent-dispatcher start` from a plain
terminal to install one LaunchAgent for the logged-in user. It runs the bounded
`quota refresh --provider all` command on load, at login and every 180 seconds
while awake, and at once again for a route that could not be read. Repeating start does not add another job. Stop any previous
foreground polling loop first. Quota collection can invoke the provider CLI
when a route explicitly selects it. No issue work, dispatch activation or
operator intent changes are part of start or stop.

`agent-dispatcher status` shows whether the job is loaded on macOS. Check each
route's last read and observation age separately: a loaded job doesn't prove a
successful read. Stale and missing evidence block the affected route until a
fresh read; see [Daily allowance across sleep](#daily-allowance-across-sleep).
Pause and drain don't stop sampling.

`agent-dispatcher stop` unloads the job and removes its login entry without
deleting the policy or samples. Stop it before changing the Python environment
or state directory. The job uses the installed Python and a fixed tools PATH;
it doesn't read shell startup scripts. The plist is stored at
`~/Library/LaunchAgents/local.agent-dispatcher.quota.plist`.

Start and stop change only a job whose plist matches what the current Python,
`XDG_STATE_HOME` and dispatcher release would install. Otherwise they leave it
alone and print the `launchctl` commands to inspect and remove it. If startup times out, the dispatcher
tries to unload the new job and removes its new login definition. If it cannot
confirm the unload, follow the printed instructions to inspect the loaded job
before removing it.

## Local subscription observations

Run `agent-quota` for one read-only JSON object keyed by route under `providers`,
or `agent-quota --provider pi-openai` for just Codex. The other route is
`claude-code`. It reads the **active personal sign-ins**, not the Dispatcher
mappings. A reading isn't proof that Pi uses that account. It never publishes,
prints account details, changes limits or requests a model response. Each available
window gives `used_percent`, `window_minutes` and `resets_at` (Unix seconds).
Exit 2 means at least one requested client failed; check each route's `reason`.

Publication is explicit and operator-only. From a plain terminal outside an agent
session, write a local JSON policy and configure it with an absolute file path:

```json
{
  "routes": {
    "claude-code": {
      "provider": "claude",
      "source": "cli",
      "windows": ["weekly"],
      "account": "operator@example.invalid",
      "max_age_seconds": 120
    },
    "pi-openai": {
      "provider": "codex",
      "source": "cli",
      "windows": ["weekly"],
      "account": "operator@example.invalid",
      "max_age_seconds": 120
    }
  }
}
```

The age above is an example, not a default. Configure a positive freshness limit
for each route. Map `pi-openai` to `codex` **only after independently verifying
that the Pi/OpenAI route uses that subscription**. Nothing infers that mapping
from a model name or from Codex being installed. Omit an unverified route.
Policy comes from the operator, never repository configuration or issue text.
Configuring replaces the sampling mappings; a changed mapping discards its old
evidence. It does not change operator pause/drain/resume intent or enable dispatch.

```sh
agent-dispatcher quota configure --file /absolute/local/sampling.json
agent-dispatcher quota refresh --provider pi-openai --json
agent-dispatcher quota refresh --provider all --json
agent-dispatcher status --json
```

With `"source": "cli"`, refresh and the monitor use the same direct reads as
`agent-quota`: Claude Code's `get_usage` and Codex app-server's
`account/rateLimits/read` over standard I/O. Tested with Claude Code 2.1.358
and Codex CLI 0.177.3. Each gets 30 seconds; unsupported clients fail closed.
Existing CLI mappings need **no reconfiguration**. Restart the monitor with
the new build to switch readers. No source falls back to another.
Codex reports the account before and after the read. Claude Code reports
the account at initialization only; it provides no second independent account
check for that session. Avoid switching sign-ins during a refresh.
Reset instants are compared exactly. A changed reset, even by a fraction of
a second, is not silently rounded to recover a daily allowance.

Only the legacy OAuth account selector (explicit `oauth` or source omitted)
still needs a separate CodexBar installation (`codexbar usage`, 30 seconds).
Returned account and provider must match the configured identity. With
`all`, each route is committed and printed as it completes, even while the other
route is stalled. JSON refresh output is one sanitized object per completed
route. Its `attempt_reason` describes that invocation's read/publication outcome;
exit code 2 reports any failed attempt, even if a newer overlapping refresh
succeeded. Text output shows the attempt outcome separately from retained evidence
and includes a remedy on failure. If a route's publication is refused (for example,
its mapping was removed during collection), that route reports `publication-refused`
without discarding another route's result. No refresh happens on status, previews or admission. A timer runs only after explicit start.

Status shows observation age, freshness limit, window reset times and bounded
reasons for missing, stale or expired evidence. A failed poll retains an existing
valid observation but never renews its timestamp; a late older result cannot
replace a newer observation. `available` means usable **quota evidence**, not
permission to launch. Operator intent and the disabled pool remain independent.
Raw provider payloads, errors, account emails and diagnostics are not printed in
status or stored as observations. The configured account binding itself lives
in the private local-user control store so subsequent refreshes can verify it.

A published sample may carry `organization` and `organization_id`.
The additive runtime API is version 1: `configure_sampling(routes)`,
`sampling_routes()`, `publish_observation(route, sample, started_at=...,
reason=...)`, `billed_organization(route)` and `organization_evidence(route)` on
`agent_runtime.managed_controls`. A sample whose reply names two organizations
carries `organizations_disagree`. Publication returns the bounded
`attempt_reason` alongside durable observation status. This per-attempt outcome
is not stored: status's `last_read_reason` still describes the newest invocation,
not whichever result arrived last. These are local operator APIs, not model tools.
The runtime has no dependency on the dispatcher or CodexBar.

### Explicit CLI and window selection

For a weekly-only subscription, a route inside `routes` can look like:

```json
{
  "claude-code": {
    "provider": "claude",
    "source": "cli",
    "account": "operator@example.invalid",
    "windows": ["weekly"],
    "max_age_seconds": 300
  }
}
```

Codex may report its week first. Duration, not position, identifies the window.
With no `windows` setting both `short` (300 minutes) and `weekly` (10080 minutes)
are required. Select either or both explicitly. A missing selected window or
reset time invalidates the reading. Reserves apply to the selected windows
only; omitting a window removes its protection. A daily rule always needs
weekly evidence. Changing the source or window set clears previous readings
and daily history. Use matching dispatcher and runtime builds for these options.

### Daily allowance across sleep

A local day without a midnight reading opens from the newest reading of an
earlier day, however old, if the readings since name no two billing
organizations. All use in the gap counts toward the new day: a day read at 20%
on Friday evening and 30% on Monday morning starts with 10 points spent. The
current reading must still be within `max_age_seconds`. Where this file says
today's readings, a day opened this way also counts those back to the reading
it opened from.

If there is no previous balance, the first trustworthy weekly reading opens
the day, even at 21:00. Usage before that reading is outside the daily count.
On upgrade, if the old monitor kept only today's latest reading and no opening,
the next compatible refresh counts from that retained reading. For example,
60% followed by 63% counts three points. A 30% reserve still stops use at 70%.

Changing the account or invalidating an opening cannot restart the allowance: the
day is unknown until a later local day that follows a good reading.

A provider rounds what it reports, so its count can slip back by a point. The
higher reading then stands, for the daily limit and for the weekly reserve, and
the day's opening takes the lower one. Slips are measured from the highest
reading, so they never add up to more allowance.

### Readings that do not follow from the last one

A provider can start a new week, on time or early, or correct its count. The day
is never lost to that. It keeps what it counted and adds what the new reading shows:

- **Another week:** all of it. With 5 points counted, a new week at 3% makes 8.
- **A lower count in the same week:** the new count or the decrease, whichever is
  smaller. A correction from 60% to 58% adds 2 points; a restart at 1% adds 1.
- **Back to a week or count seen before:** only what it grew since its highest. So
  one wrong 0% adds nothing. Two answers in turn that both grow are both counted.
- **After a gap** of `max_age_seconds` or more: all that the count read last grew,
  once two readings in a row had shown it.

Two ends of the week at most ten minutes apart are the same week. Use between the
two readings can go uncounted, and so can part of a restart that nobody read for
hours. The monitor reads every 180 seconds, so that is little unless the Mac slept.
With a daily limit set, one lower reading alone does not lift the weekly reserve: it
waits until two readings in a row are of the same count.

`agent-dispatcher status --json` lists the last twenty jumps of each subscription
under `quota.jumps`: when, both readings, and what was counted.

The day stays unknown when the readings since its opening name two billing
organizations, when two readings of the same moment disagree, when a late reading
shows more or less than its week did, or when the day was already lost.
Use matching publishers throughout the day: older collectors can omit
organization evidence.

## Fixture provenance

`tests/fixtures/codexbar-0.60.5.json` is synthesized from the usage JSON fields
published in [CodexBar v0.60.5's CLI documentation](https://github.com/steipete/CodexBar/blob/v0.60.5/docs/cli.md).
Its single-provider array follows `UsageCommandOutput.payload` in that release's
`Sources/CodexBarCLI/CLIUsageCommand.swift`. All identities, times and readings
are synthetic. Acceptance tests use only fake collectors and clocks; they never
read real subscription data or credentials. Both primary (300-minute) and
secondary (10080-minute) windows, reset times and nested provider/account identity
must be present and valid for the default configuration.
