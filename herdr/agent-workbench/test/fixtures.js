// Answers as `agent-orchestrator workbench plans|plan --json` prints them (what the read commands guarantee).

export const REPO = "/work/agent-runtime";
const DIR = REPO + "/docs/plans/";

export const PLANS = {
  schema_version: 1,
  repo: REPO,
  plans: [
    // Printed first although its file is the oldest: the order is the command's (newest activity), not the file name's.
    {
      slug: "broken", format: "yaml", path: DIR + "2026-11-09-broken.plan.yaml", legacy: false,
      state: null, group: "active", last_activity: "2026-11-12T11:00:00+00:00", tickets: null,
      error: { kind: "invalid_plan", message: "cycle: T1 -> T2 -> T1" },
    },
    {
      slug: "agent-workbench", format: "yaml", path: DIR + "2026-11-11-agent-workbench.plan.yaml", legacy: false,
      state: "RUNNING", group: "active", last_activity: "2026-11-12T10:00:00+00:00",
      tickets: { total: 3, by_state: { COMPLETE: 1, "IN PROGRESS": 1, "TO-DO": 1 } },
    },
    {
      slug: "second", format: "yaml", path: DIR + "2026-11-10-second.plan.yaml", legacy: false,
      state: "APPROVED", group: "active", last_activity: "2026-11-10T09:00:00+00:00",
      tickets: { total: 1, by_state: { "TO-DO": 1 } },
    },
    {
      slug: "old-plan", format: "markdown", path: DIR + "2026-10-30-old-plan.plan.md", legacy: true,
      state: "ARCHIVED", group: "older", last_activity: "2026-10-30T09:00:00+00:00",
      tickets: { total: 3, by_state: { COMPLETE: 3 } },
    },
  ],
  needs_me: [
    { plan: "agent-workbench", ticket: "T2", kind: "needs_you" },
    { plan: "second", ticket: null, kind: "ready_to_drive" },
    { plan: "broken", ticket: null, kind: "fix_plan" },
  ],
};

export const WORKBENCH_PATH = DIR + "2026-11-11-agent-workbench.plan.yaml";
export const SECOND_PATH = DIR + "2026-11-10-second.plan.yaml";
export const BROKEN_PATH = DIR + "2026-11-09-broken.plan.yaml";

export const PLAN = {
  schema_version: 1,
  slug: "agent-workbench",
  format: "yaml",
  legacy: false,
  path: WORKBENCH_PATH,
  repo: REPO,
  goal: "From one native Herdr pane, a person sees a plan's real ticket graph",
  state: "RUNNING",
  revision: { approved: true, drift: false, approved_digest: "aaa111", current_digest: "aaa111" },
  counts: { total: 3, by_state: { COMPLETE: 1, "IN PROGRESS": 1, "TO-DO": 1 } },
  tickets: [
    {
      id: "T1", delivers: "`workbench plans` and\n`workbench plan`, read-only", blocked_by: [], layer: 0,
      state: "COMPLETE", reason: null, pr: "https://github.com/o/r/pull/1", verified: true,
      attempts: [{
        task_id: "t1", kind: "worker", status: "COMPLETE", started_at: "2026-11-11T10:00:00+00:00",
        finished_at: "2026-11-11T10:30:00+00:00", assignment_id: "a1", address: "t1sf", claimed: true, latest: true,
      }],
      gates: [{ scenario: "S1", phase: "ticket", result: "PASS", reason: null }],
    },
    {
      id: "T2", delivers: "Attempts, gates and outcome", blocked_by: ["T1"], layer: 1,
      state: "IN PROGRESS", reason: null, pr: null, verified: false, attempts: [], gates: [],
    },
    {
      id: "T3", delivers: "The mod foundation", blocked_by: ["T1", "T2"], layer: 2,
      state: "TO-DO", reason: null, pr: null,
    },
  ],
};

export const ok = (value) => ({ code: 0, stdout: JSON.stringify(value), stderr: "" });
// A refusal as the orchestrator prints it (agent-workbench spec): one JSON object on stderr, stdout empty, exit 2.
export const refusal = (kind, message, wayOut) => ({
  code: 2,
  stdout: "",
  stderr: JSON.stringify({ schema_version: 1, error: { kind, message, way_out: wayOut } }) + "\n",
});

export const GH = (n) => `https://github.com/acme/repo/pull/${n}`;
// Home as the CLI prints it today: one active plan with live and idle agents, PRs to merge, and one item of every Needs me kind that has an action.
export const HOME_NOW = Date.parse("2026-11-13T12:00:00+00:00");
export const HOME_PLANS = {
  schema_version: 1,
  repo: "/r",
  plans: [
    {
      slug: "alpha", format: "yaml", path: "/r/docs/plans/alpha/plan.yaml", legacy: false, state: "RUNNING",
      tickets: { total: 3, by_state: { COMPLETE: 1, "IN PROGRESS": 2 } }, group: "active",
      last_activity: "2026-11-13T11:57:00+00:00",
      agents: [
        { name: "alpha-t2", role: "worker", ticket: "T2", address: "t9a" },
        { name: "alpha-t1", role: "worker", ticket: "T1", address: "t9c" },
        { name: "alpha-t1-review", role: "reviewer", ticket: "T1", address: null },
      ],
      awaiting_merge: [{ ticket: "T3", pr: GH(3) }, { ticket: "T4", pr: "https://example.invalid/pull/4" }],
    },
  ],
  needs_me: [
    { plan: "alpha", ticket: "T2", kind: "lead_pending" },
    { plan: "alpha", ticket: "T1", kind: "needs_you" },
    { plan: "alpha", ticket: null, kind: "fix_plan" },
    { plan: "alpha", ticket: null, kind: "ready_to_drive" },
    { plan: "alpha", ticket: null, kind: "something_new" },
  ],
};
export const HOME_TERMINALS = [{ address: "t9a", state: "live", name: "Claude Code", status: "working", program: { agent: "claude" } }];

// ---- an open plan: its entry in `workbench plans` and its `workbench plan` answer ---------------------------------

export const LISTED = {
  slug: "alpha", format: "yaml", path: "/r/docs/plans/alpha/plan.yaml", legacy: false, state: "RUNNING",
  tickets: { total: 3, by_state: { COMPLETE: 1, "IN PROGRESS": 1, "TO-DO": 1 } }, group: "active",
  last_activity: "2026-11-13T11:57:00+00:00",
  agents: [
    { name: "alpha-t2", role: "worker", ticket: "T2", address: "t9a" },
    { name: "alpha-t1", role: "worker", ticket: "T1", address: "t9c" },
    { name: "alpha-t1-review", role: "reviewer", ticket: "T1", address: null },
  ],
  awaiting_merge: [{ ticket: "T1", pr: GH(1) }],
};
export const DETAIL = {
  schema_version: 1, slug: "alpha", state: "RUNNING", path: LISTED.path, counts: LISTED.tickets,
  tickets: [
    { id: "T3", state: "TO-DO", layer: 0, blocked_by: [], delivers: "three" },
    { id: "T1", state: "COMPLETE", layer: 0, blocked_by: [], delivers: "`one`, over\ntwo lines" },
    { id: "T2", state: "IN PROGRESS", layer: 1, blocked_by: ["T1"], delivers: "two" },
  ],
};
