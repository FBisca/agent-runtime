# Agent dispatcher

Issue previews remain read-only: `agent-dispatcher run-once --dry-run` never
refreshes quota, reserves capacity or launches work. Live dispatch stays disabled.

## Local subscription observations

Sampling is explicit and operator-only. From a plain terminal outside an agent
session, write a local JSON policy and configure it with an absolute file path:

```json
{
  "routes": {
    "claude-code": {
      "provider": "claude",
      "account": "operator@example.invalid",
      "max_age_seconds": 120
    },
    "pi-openai": {
      "provider": "codex",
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

Install CodexBar separately. Each refresh runs an independent `codexbar usage`
command, restricted to the configured provider/account and the OAuth source (no
provider CLI fallback). Each command has a 30-second collection timeout. With
`all`, each route is committed and printed as it completes, even while the other
route is stalled. JSON refresh output is one sanitized object per completed
route. Its `attempt_reason` describes that invocation's read/publication outcome;
exit code 2 reports any failed attempt, even if a newer overlapping refresh
succeeded. Text output shows the attempt outcome separately from retained evidence
and includes a remedy on failure. If a route's publication is refused (for example,
its mapping was removed during collection), that route reports `publication-refused`
without discarding another route's result. No refresh happens on status, previews,
admission or a timer.

Status shows observation age, freshness limit, window reset times and bounded
reasons for missing, stale or expired evidence. A failed poll retains an existing
valid observation but never renews its timestamp; a late older result cannot
replace a newer observation. `available` means usable **quota evidence**, not
permission to launch. Operator intent and the disabled pool remain independent.
Raw provider payloads, errors, account emails and diagnostics are not printed in
status or stored as observations. The configured account binding itself lives
in the private local-user control store so subsequent refreshes can verify it.

The additive runtime API is version 1: `configure_sampling(routes)`,
`sampling_routes()` and `publish_observation(route, sample, started_at=...,
reason=...)` on `agent_runtime.managed_controls`. Publication returns the bounded
`attempt_reason` alongside durable observation status. This per-attempt outcome
is not stored: status's `last_read_reason` still describes the newest invocation,
not whichever result arrived last. These are local operator APIs, not model tools.
The runtime has no dependency on the dispatcher or CodexBar.

## Fixture provenance

`tests/fixtures/codexbar-0.60.5.json` is synthesized from the usage JSON fields
published in [CodexBar v0.60.5's CLI documentation](https://github.com/steipete/CodexBar/blob/v0.60.5/docs/cli.md).
Its single-provider array follows `UsageCommandOutput.payload` in that release's
`Sources/CodexBarCLI/CLIUsageCommand.swift`. All identities, times and readings
are synthetic. Acceptance tests use only fake collectors and clocks; they never
read real subscription data or credentials. Both primary (300-minute) and
secondary (10080-minute) windows, reset times and nested provider/account identity
must be present and valid before a sample is usable.
