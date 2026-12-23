// Answers as `agent-orchestrator workbench plan` and `agent-dispatcher overview|queue --json` print them.

export const REPO = "/work/agent-runtime";
const DIR = REPO + "/docs/plans/";

const PLAN_PATH = DIR + "2026-11-11-agent-workbench.plan.yaml";

// Plan entries as a listing prints them: one that does not load, one driven, one approved and one Markdown.
export const PLANS = {
  schema_version: 1,
  repo: REPO,
  plans: [
    {
      slug: "broken", format: "yaml", path: DIR + "2026-11-09-broken.plan.yaml", legacy: false,
      state: null, group: "active", last_activity: "2026-11-12T11:00:00+00:00", tickets: null,
      error: { kind: "invalid_plan", message: "cycle: T1 -> T2 -> T1" },
    },
    {
      slug: "agent-workbench", format: "yaml", path: PLAN_PATH, legacy: false,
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
};

export const PLAN = {
  schema_version: 1,
  slug: "agent-workbench",
  format: "yaml",
  legacy: false,
  path: PLAN_PATH,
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
export const HOME_NOW = Date.parse("2026-11-13T12:00:00+00:00");
export const HOME_TERMINALS = [{ address: "t9a", state: "live", name: "Claude Code", status: "working", program: { agent: "claude" } }];

// ---- an open plan: its entry in the overview and its `workbench plan` answer ---------------------------------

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

// ---- `agent-dispatcher overview --json` and `queue --json` --------------------------------------------------------

export const listed = (repo, slug, over = {}) => ({
  slug, format: "yaml", path: `${repo}/docs/plans/${slug}/plan.yaml`, legacy: false, state: "RUNNING",
  tickets: { total: 5, by_state: { COMPLETE: 3, "IN PROGRESS": 2 } }, group: "active",
  last_activity: "2026-11-13T11:00:00+00:00", agents: [], awaiting_merge: [], ...over,
});
/** The moment `minutes` before now, as a ledger writes it. */
export const ago = (minutes) => new Date(Date.now() - minutes * 60000 - 1000).toISOString();
/** A plan whose drive was launched `minutes` ago, with its lead in the state named. */
export const driven = (repo, slug, minutes, lead, over = {}) => listed(repo, slug, {
  started_at: ago(minutes), finished_at: null, lead: lead && { address: "lead", state: lead }, ...over,
});
export const need = (kind, project, plan, over = {}) => ({
  kind, project, plan, ticket: null, since: null, reservation_id: null, ...over,
});
// Two projects in the order the command prints them (newest activity first), which is not the alphabet's.
export const OVERVIEW = {
  schema_version: 1,
  dispatcher: {
    version: 1, mode: "disabled", operator_intent: "running", slots_held: 0, unresolved_operations: [], providers: {},
  },
  needs_you: [
    need("needs_you", "zulu", "chat", { ticket: "T3" }),
    need("driver_gone", "alpha", "gone"),
  ],
  projects: [
    {
      name: "zulu", repo: "/work/zulu",
      plans: [listed("/work/zulu", "runner"), listed("/work/zulu", "chat", { awaiting_merge: [{ ticket: "T3", pr: GH(3) }] })],
    },
    { name: "alpha", repo: "/work/alpha", plans: [listed("/work/alpha", "gone", { state: "APPROVED" })] },
  ],
  errors: [],
};
export const QUEUE = {
  queue: {
    workspace: "/work",
    next: { repository: "acme/app", number: 986, step: "release-verification", reason: "verify" },
    by_step: { triage: 32, "release-verification": 8 },
  },
  way_out: null,
};
