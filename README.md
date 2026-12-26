<div align="center">

# agent-runtime

**Take coding work from an issue to a pull request with a team of agents. You make the decisions.**

Powered by [Herdr Core](https://herdr.dev/core/)

[![ci](https://github.com/FBisca/agent-runtime/actions/workflows/ci.yml/badge.svg)](https://github.com/FBisca/agent-runtime/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)
[![specs: tested](https://img.shields.io/badge/specs-every%20requirement%20tested-brightgreen.svg)](docs/specs/)

[Quick start](#quick-start) · [Runtime](#agent-runtime-1) · [Orchestrator](#agent-orchestrator) · [Dispatcher](#agent-dispatcher) · [Docs](#documentation)

</div>

![Three tools, powered by Herdr: agent-dispatcher is the control panel, agent-orchestrator drives an approved plan, agent-runtime starts the workers in Claude Code, Codex and Pi. Herdr Core keeps their terminals alive, and the Herdr app lets you watch and take over](docs/assets/overview.png)

One coding agent is easy to run. With five, you become the one who copies prompts between terminals,
checks who is stuck and remembers what was reviewed. This repo has three tools that take over that work.
Each needs only the ones below it, so you can start with the first and stop there.

| | What it is | Use it when |
|---|---|---|
| **[agent-runtime](#agent-runtime-1)** | An MCP server that lets one agent start, message and hear back from others | You want Codex to review what Claude wrote, without leaving Claude |
| **[agent-orchestrator](#agent-orchestrator)** | A driver, in plain Python, that takes an approved plan through build, review and CI | The work is several tickets, and you don't want to supervise each one |
| **[agent-dispatcher](#agent-dispatcher)** | A terminal control panel over your issues, plans, agents and quotas | You have several projects going and want one place to decide |

## agent-runtime

**One agent can talk to agents in any harness.** Works with any coding agent that speaks MCP; tested with Claude Code, Codex and Pi.

![A lead agent calls spawn, message and receive_events on agent-runtime, which runs Claude Code, Codex and Pi workers, or another lead with its own team; reports and messages come back as tool results and are kept in SQLite](docs/assets/architecture.png)

- **Mix agents.** Ask Claude and Codex the same question, have one review the other, or hand the boring parts to a cheaper model.
- **Leads can start leads.** When work continues in another repository, your lead starts a second one there. It runs its own team, and messages back the decisions it can't settle alone.
- **Get results, not screens.** A worker hands in its report through a tool, and the lead gets it as a tool result. Nobody polls or reads a terminal.
- **Durable.** Assignments, reports, messages and tasks live in a local SQLite store. Retries are safe, and a `/clear` or a server restart loses nothing.
- **Stay in control.** Hooks and the server decide who may spawn, message or stop. Each worker starts with only its own provider's credentials.
- **No Python dependencies.** The runtime uses the standard library only.

Ask in plain words, and your agent makes the calls:

| You say | Your agent calls |
|---|---|
| "Ask Codex to review this diff" | `spawn(cli="codex", task=…)`, then `receive_events()` |
| "Have Claude and Codex both try this" | two `spawn`s, one `receive_events()` |
| "Tell the reviewer to also check tests" | `message(to="codex-review", text=…)` |
| "Start a lead in the API repo for the other half" | `spawn(kind="lead", cwd=…, task=…)` |
| "What is it doing?" | `status(name=…)` |

![A Claude lead delegating one question to a Claude judge and a Codex judge](docs/assets/demo.gif)

<p align="center"><em>A Claude lead asks a Claude judge and a Codex judge the same question, then merges their verdicts (<a href="docs/assets/demo.mp4">full-quality MP4</a>).</em></p>

<details>
<summary><b>All ten tools</b></summary>

| Tool | What it does |
|---|---|
| `spawn` | Start a worker on a task, or another lead, in its own pane |
| `receive_events` | Return pending reports, messages and attention events; wait for new events only when none are ready and more can arrive |
| `message` | Send text to a teammate or the lead |
| `resume` | Give an idle or finished worker another assignment |
| `report` | (worker) Send progress or the result to the lead |
| `task` | Shared team tasks with dependencies and atomic claims |
| `stop` | End a worker once its work is accepted |
| `status` | Diagnostic: a worker's state |
| `list` | Diagnostic: the workers you started |
| `collect` | Diagnostic: read a worker's screen when no report arrived |

Upgrading from `wait`? Use `receive_events` with the same arguments. Rename tool-specific settings such as `[mcp_servers.agent-runtime.tools.wait]` in Codex. Existing `agent-runtime call wait` scripts still work.

</details>

The tools reach every agent through one MCP server. Hooks in Claude Code (and in Codex, where you turn them on) and an extension in Pi add what a tool can't do: they keep a lead from ending its turn with reports unread, and Pi's extension also wakes an idle lead. More in [Usage](docs/usage.md) and [Architecture](docs/architecture.md).

## agent-orchestrator

**Code drives the plan, agents write the code.** The driver is a program, not a prompt: which ticket is next, whether a review passed and what happens after a red CI run are decided the same way every time.

![An approved plan goes to the driver, which for every ticket runs build, then review and CI together; findings go back to the builder, and a ticket that passes waits for your merge](docs/assets/orchestrator.png)

- **Red first, or it doesn't count.** Each scenario in the plan must map to a test that the ticket changed, with the output of that test failing before the fix. The driver checks this itself.
- **Reviewed by another agent.** Every ticket gets a review while its CI runs. Blocking findings and CI failures go back to the builder until both pass.
- **Built to be interrupted.** Each run has a ledger on disk. Stop the driver, restart it, and it goes on from there.
- **Quiet until it's stuck.** The lead is asked only when a ticket can't go on, with the evidence and a menu of actions. You merge the pull requests.
- **The right model for each ticket.** Routes choose the CLI, model and effort by ticket size, and separately for building and reviewing.
- **Specs that stay true.** When the plan is done, its requirements are written into the living spec.

**What it saved us:** on one day, in one repository and from one plan, tickets cost **$4.83 each** with the orchestrator and **$32.07 each** with hand-run subagents. That is five tickets, not a study, and cheaper model routing explains much of it. The [method and data](evals/method-cost/README.md) are in the repo.

## agent-dispatcher

**One screen for every project, agent and decision.** It fits a phone, so you can approve a plan from the sofa.

![Dispatcher's main screen with quotas, what needs you, the next issue and running plans, beside a plan waiting for approval that shows today, after, who it affects and one question](docs/assets/dispatcher.png)

<p align="center"><em>Dispatcher's own screens, drawn with sample data.</em></p>

- **From issue to pull request.** Pick an issue and agents investigate it, plan it and build it. You approve in between, and you merge at the end.
- **Decide in seconds.** Each plan opens with what changes, one case today and after, who notices, and the few questions only you can answer.
- **See who is doing what.** Every running plan shows its agents, their step and their time. Open an agent's live session, type to it, and leave it working.
- **Know what quota is left.** Each subscription shows what is left of its week next to how much of the week is left.
- **Contained.** Triage runs in a container, planning and building in a sandbox. Nothing starts without you, and it never merges into your default branch.

> [!NOTE]
> Dispatcher is the youngest of the three. It runs on macOS, and its agents' prompts are still **unvalidated**: no live run has been evaluated yet. Read what it proposes before you approve it.

Everything it does is in the [Dispatcher guide](packages/agent-dispatcher/README.md).

## Built on Herdr

Every agent here runs in a real terminal that [Herdr Core](https://herdr.dev/core/) keeps alive. Close your window and the work goes on.

Open the [Herdr app](https://herdr.dev/) on your desktop or [phone](https://herdr.dev/mobile/) to watch any agent, type to it or take over. The app is optional: Core is all the three tools need.

## Quick start

You need Python 3.11+, Claude Code, Codex or Pi, and Herdr Core, which brings the `hc` command:

```sh
curl -fsSL https://releases.herdr.dev/core/install.sh | sh   # macOS and Linux
```

### 1. The runtime

**Claude Code**

```
/plugin marketplace add FBisca/agent-runtime
/plugin install agent-runtime@agent-runtime
```

**Codex**

```sh
git clone https://github.com/FBisca/agent-runtime.git
cd agent-runtime && ./install.sh   # prints the block to paste into ~/.codex/config.toml
```

**Pi:** run `./install.sh --components runtime,pi`, then follow [Pi](docs/pi.md).

The installer never writes, reads or prints a harness's configuration or credentials. It prints the
block for you to add, and `./install.sh uninstall --components <list>` removes only what it made.

Now open your agent inside an `hc` terminal and say *"Ask Codex to review this diff"*.

### 2. The orchestrator

It runs from a checkout, with [uv](https://docs.astral.sh/uv/) and an authenticated `gh`:

```sh
git clone https://github.com/FBisca/agent-runtime.git   # skip it if you have one
cd agent-runtime && uv sync --frozen --all-packages
export AGENT_RUNTIME_HOME="$PWD"
```

Say which models to use in a [route file](packages/agent-orchestrator/src/agent_orchestrator/models.md), and add the
[agent-skills](https://github.com/FBisca/agent-skills#install) that write and launch plans. Then, in your
own repository, `start-planning` turns a feature into a plan for you to approve, and `orchestrate` builds it.

### 3. The dispatcher

Follow its [install steps](packages/agent-dispatcher/README.md#install), then open it:

```sh
hc run --name dispatcher agent-dispatcher tui
```

## Documentation

| Page | What's in it |
|---|---|
| [Install](docs/install.md) | Requirements, Claude Code, Codex, Codex lead hooks |
| [Usage](docs/usage.md) | Worker roles, launch flags, CLI profiles for other providers, `agent-runtime call` |
| [Pi](docs/pi.md) | Pi as a lead and a worker, host policy, model routing |
| [Dispatcher](packages/agent-dispatcher/README.md) | The control panel: screens, keys, sandboxes, quotas |
| [Architecture](docs/architecture.md) | Components, hooks and the Stop guard, adding a host or a server |
| [Specs](docs/specs/) | The living contracts: every requirement, traced to a test |
| [Contributing](CONTRIBUTING.md) | How it is built, running the tests |

## License

[MIT](LICENSE). The Herdr logo comes from [herdrdev/herdr](https://github.com/herdrdev/herdr), under Apache 2.0.
