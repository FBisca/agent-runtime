import test from "node:test";
import assert from "node:assert/strict";
import { homeView, initialNav, navigate, liveTerminals, olderLabel, relativeTime } from "../model.js";
import { HOME_PLANS, HOME_TERMINALS, HOME_NOW } from "./fixtures.js";

// Answers as `workbench plans --json` print them; terminals as Herdr's terminals() lists them.
const PR = "https://example.invalid/pull/3";

const PLANS = {
  schema_version: 1,
  repo: "/r",
  plans: [
    {
      slug: "alpha", format: "yaml", path: "/r/docs/plans/alpha/plan.yaml", legacy: false, state: "RUNNING",
      tickets: { total: 3, by_state: { COMPLETE: 1, "IN PROGRESS": 2 } }, group: "active",
      last_activity: "2026-11-13T10:00:00+00:00",
      agents: [
        { name: "alpha-t2", role: "worker", ticket: "T2", address: "t9a" },
        { name: "alpha-t2-review", role: "reviewer", ticket: "T2", address: "t9b" },
        { name: "alpha-t1", role: "worker", ticket: "T1", address: "t9c" },
        { name: "alpha-t4", role: "worker", ticket: "T4", address: null },
      ],
      awaiting_merge: [{ ticket: "T3", pr: PR }],
    },
    {
      slug: "beta", format: "yaml", path: "/r/docs/plans/beta/plan.yaml", legacy: false, state: "RUNNING",
      tickets: { total: 1, by_state: { "IN PROGRESS": 1 } }, group: "active",
      last_activity: "2026-11-13T09:00:00+00:00", agents: [], awaiting_merge: [],
    },
    {
      slug: "old", format: "yaml", path: "/r/docs/plans/old/plan.yaml", legacy: false, state: "ARCHIVED",
      tickets: { total: 1, by_state: { COMPLETE: 1 } }, group: "older",
      last_activity: "2026-10-01T09:00:00+00:00", agents: [], awaiting_merge: [],
    },
  ],
  needs_me: [
    { plan: "beta", ticket: null, kind: "driver_gone" },
    { plan: "alpha", ticket: "T5", kind: "lead_pending" },
    { plan: "alpha", ticket: "T2", kind: "lead_pending" },
  ],
};

// alpha-t1's ledger address t9c is not live; a terminal that merely carries its name lives at another address.
const TERMINALS = [
  { address: "t9a", state: "live", name: "Claude Code", status: "working", program: { agent: "claude" } },
  { address: "t9b", state: "live", name: "Claude Code", status: "done", program: { agent: "claude" } },
  { address: "t77", state: "live", name: "alpha-t1", status: "working", program: { agent: "claude" } },
];

const live = () => liveTerminals(TERMINALS, null);

test("S7 home gives Needs me one row per plan, the active plans with their workers, the PRs to merge and the older count", () => {
  const home = homeView(PLANS, live());
  assert.deepEqual(home.needs.map((n) => [n.plan, n.items.map((i) => [i.ticket, i.kind])]), [
    ["alpha", [["T5", "lead_pending"], ["T2", "lead_pending"]]],
  ]);
  assert.equal(home.needs[0].path, "/r/docs/plans/alpha/plan.yaml", "a row opens the plan it names");
  assert.ok(home.needs[0].items.every((i) => i.title && i.wayOut));
  assert.deepEqual(home.active.map((p) => p.slug), ["alpha", "beta"]);
  assert.deepEqual(home.active[1].workers, []);
  assert.deepEqual(
    home.active[0].workers.map((w) => [w.name, w.role, w.ticket, w.state, w.status, w.open?.args.terminal ?? null]),
    [
      ["alpha-t2", "worker", "T2", "live", "working", "t9a"],
      ["alpha-t2-review", "reviewer", "T2", "live", "done", "t9b"],
      ["alpha-t1", "worker", "T1", "not live", null, null],
      ["alpha-t4", "worker", "T4", "unknown", null, null],
    ],
  );
  assert.deepEqual(home.active[0].prs, [{ ticket: "T3", link: null, linkText: "#3" }]);
  assert.equal(home.older.count, 1);
  assert.deepEqual(home.older.rows.map((r) => r.slug), ["old"]);
  assert.equal(olderLabel(1, false), "1 older ▸");
  assert.equal(olderLabel(1, true), "1 older ▾");
});

test("S7 without Herdr's terminals every worker is unknown, never not live, and a plan with no needs or older plans has none to show", () => {
  const home = homeView({ ...PLANS, plans: PLANS.plans.slice(0, 2), needs_me: [] }, null);
  assert.deepEqual(home.active[0].workers.map((w) => w.state), ["unknown", "unknown", "unknown", "unknown"]);
  assert.deepEqual(home.needs, []);
  assert.equal(home.older.count, 0);
});

test("S8 the mod opens on home, a plan opens over it, and back returns home", () => {
  const home = initialNav();
  assert.deepEqual(home, { screen: "home" });
  const plan = navigate(home, { type: "plan", path: "/r/docs/plans/alpha/plan.yaml" });
  assert.deepEqual(plan, { screen: "plan", path: "/r/docs/plans/alpha/plan.yaml" });
  assert.deepEqual(navigate(plan, { type: "back" }), home);
  assert.deepEqual(navigate(plan, { type: "open" }), home, "reopening the panel lands on home");
});

test("S8 back on home stays home, and an action the mod does not know changes nothing", () => {
  assert.deepEqual(navigate({ screen: "home" }, { type: "back" }), { screen: "home" });
  const plan = { screen: "plan", path: "/p" };
  assert.deepEqual(navigate(plan, { type: "nonsense" }), plan);
});

// spec: Workbench home
test("S14 home Needs me shows answer requests, not plan or driver notices", () => {
  const notices = ["driver_gone", "error", "ready_to_approve", "unverified"].map((kind) =>
    ({ plan: "alpha", ticket: null, kind }));
  const plans = { ...HOME_PLANS, needs_me: [...notices, ...HOME_PLANS.needs_me] };
  const home = homeView(plans, null, HOME_NOW);
  assert.deepEqual(home.needs.flatMap((n) => n.items).map((i) => [i.kind, i.glyph, i.action]), [
    ["lead_pending", "⚑", "Answer"], ["needs_you", "?", "Answer"],
  ]);
  const quiet = homeView({ ...plans, needs_me: notices }, null, HOME_NOW);
  assert.deepEqual(quiet.needs, []);
  assert.deepEqual(quiet.active.map((p) => p.slug), home.active.map((p) => p.slug));
});

test("S14 home's plans carry how recently they moved, their live agents, the count of the others and their PRs to merge", () => {
  const home = homeView(HOME_PLANS, liveTerminals(HOME_TERMINALS, null), HOME_NOW);
  const alpha = home.active[0];
  assert.equal(alpha.recency, "active 3m ago");
  assert.deepEqual(alpha.live.map((w) => w.name), ["alpha-t2"]);
  assert.equal(alpha.idle, 2);
  assert.deepEqual(alpha.prs, [
    { ticket: "T3", link: "https://github.com/acme/repo/pull/3", linkText: "#3" },
    { ticket: "T4", link: null, linkText: "#4" },
  ], "a PR opens only when it is a GitHub pull request");
  // Without Herdr's terminals none is known live: all of them are the others.
  const blind = homeView(HOME_PLANS, null, HOME_NOW).active[0];
  assert.deepEqual([blind.live, blind.idle], [[], 3]);
});

test("S14 home's plan with no activity time, no agents and no PR has no recency, none live and nothing to merge", () => {
  const bare = { ...HOME_PLANS, plans: [{ ...HOME_PLANS.plans[0], last_activity: null, agents: [], awaiting_merge: [] }] };
  const plan = homeView(bare, null, HOME_NOW).active[0];
  assert.deepEqual([plan.recency, plan.live, plan.idle, plan.prs], [null, [], 0, []]);
  const day = { ...HOME_PLANS, plans: [{ ...HOME_PLANS.plans[0], last_activity: "2026-11-10T09:00:00+00:00" }] };
  assert.equal(homeView(day, null, HOME_NOW).active[0].recency, "last active Tue 10 Nov");
});

// A plan's recency on home and in an open plan's line is read through this.
test("S14 home reads time as minutes, hours, then the day", () => {
  const end = "2026-11-13T12:00:00+00:00";
  assert.equal(relativeTime("2026-11-13T11:59:50+00:00", end), "1m ago");
  assert.equal(relativeTime("2026-11-13T11:00:01+00:00", end), "59m ago");
  assert.equal(relativeTime("2026-11-13T11:00:00+00:00", end), "1h ago");
  assert.equal(relativeTime("2026-11-12T12:00:01+00:00", end), "23h ago");
  assert.equal(relativeTime("2026-11-12T12:00:00+00:00", end), "Thu 12 Nov");
  assert.equal(relativeTime("2026-11-11T10:00:00+00:00", null), "Wed 11 Nov");
  assert.equal(relativeTime(null, end), null);
  assert.equal(relativeTime("not a time", end), null);
});
