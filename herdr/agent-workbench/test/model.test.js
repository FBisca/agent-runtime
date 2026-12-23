import test from "node:test";
import assert from "node:assert/strict";
import { readPlan, planRow, notice, initialNav, navigate, relativeTime } from "../model.js";
import { PLANS, ok, refusal } from "./fixtures.js";

// spec: Mod failure states
test("a plan read that answers something else is an error, with no placeholder data", () => {
  const answer = readPlan(ok(PLANS));
  assert.equal(answer.error.kind, "no_json");
  assert.ok(answer.error.wayOut);
  assert.equal(answer.value, undefined);
});

// spec: Mod failure states
test("a scoped plan error keeps the CLI's kind and way out, and names the plan", () => {
  const answer = readPlan(refusal("invalid_plan", "cycle: T1 -> T2", "fix the plan file and run plan check"));
  assert.equal(answer.ok, false);
  assert.equal(answer.error.kind, "invalid_plan");
  const shown = notice(answer.error, { plan: "broken" });
  assert.deepEqual(shown.scope, { kind: "plan", name: "broken" });
  assert.match(shown.message, /cycle/);
  assert.match(shown.wayOut, /plan check/);
  assert.equal(shown.tone, "blocked");
});

// spec: Mod plans and tickets
test("a plan's row has its state and progress, and a Markdown plan has no graph to open", () => {
  const [broken, yaml, , legacy] = PLANS.plans.map(planRow);
  assert.deepEqual([yaml.state, yaml.progress, yaml.selectable], ["RUNNING", { done: 1, working: 1, blocked: 0, total: 3 }, true]);
  assert.equal(legacy.selectable, false);
  assert.equal(broken.progress, null, "null counts are not zero progress");
  assert.equal(broken.selectable, true, "its error is shown in place when it is opened");
});

// spec: Plan header
test("the panel opens on home, a plan opens over it, and back returns home", () => {
  const home = initialNav();
  assert.deepEqual(home, { screen: "home" });
  const plan = navigate(home, { type: "plan", repo: "/r", path: "/r/docs/plans/alpha/plan.yaml" });
  assert.deepEqual(plan, { screen: "plan", repo: "/r", path: "/r/docs/plans/alpha/plan.yaml" });
  assert.deepEqual(navigate(plan, { type: "back" }), home);
  assert.deepEqual(navigate(home, { type: "back" }), home);
  assert.deepEqual(navigate(plan, { type: "nonsense" }), plan);
});

// A plan's recency in an open plan's line is read through this.
// spec: Plan header
test("time reads as minutes, hours, then the day", () => {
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
