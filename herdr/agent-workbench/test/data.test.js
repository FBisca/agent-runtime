import test from "node:test";
import assert from "node:assert/strict";
import { createData, watchLoop, FALLBACK_MS, TIMEOUT_MS, QUEUE_TIMEOUT_MS } from "../data.js";
import { OVERVIEW, QUEUE, PLAN, REPO, ok, refusal } from "./fixtures.js";

const tick = () => new Promise((resolve) => setImmediate(resolve));

// An exec whose answers the test settles by hand.
function harness() {
  const calls = [];
  const exec = (command, args, options) => new Promise((resolve) => {
    calls.push({ command, args, options, resolve });
  });
  return { calls, exec, verbs: () => calls.map((c) => (c.args[0] === "workbench" ? c.args[1] : c.args[0])) };
}

const chosen = (slug) => ({ repo: REPO, path: `${REPO}/docs/plans/${slug}/plan.yaml` });

// Answers every call as it appears until the run ends.
async function settleAll(h, run) {
  let finished = false;
  run.then(() => { finished = true; });
  while (!finished) {
    await tick();
    for (const call of h.calls) {
      if (call.settled) continue;
      call.settled = true;
      call.resolve(ok({ overview: OVERVIEW, queue: QUEUE, workbench: PLAN }[call.args[0]]));
    }
  }
}

// spec: Mod refresh
test("only the three reads ever run, each with a fixed argv and its own time limit", async () => {
  const h = harness();
  const data = createData({ exec: h.exec });
  await settleAll(h, data.refresh());
  await settleAll(h, data.readQueue());
  data.select(chosen("one"));
  await settleAll(h, data.refresh());
  assert.deepEqual(h.calls.map((c) => [c.command, ...c.args]), [
    ["agent-dispatcher", "overview", "--json"],
    ["agent-dispatcher", "queue", "--json"],
    ["agent-dispatcher", "overview", "--json"],
    ["agent-orchestrator", "workbench", "plan", chosen("one").path, "--json", "--repo", REPO],
  ]);
  assert.deepEqual(h.calls.map((c) => c.options.timeout), [TIMEOUT_MS, QUEUE_TIMEOUT_MS, TIMEOUT_MS, TIMEOUT_MS]);
});

// spec: Mod refresh
test("a path with spaces or shell syntax is one argv element, never parsed by a shell", async () => {
  const h = harness();
  const data = createData({ exec: h.exec });
  const path = "/work/my plans/$(touch pwned); rm -rf x.plan.yaml";
  data.select({ repo: REPO, path });
  await settleAll(h, data.readPlan());
  assert.deepEqual(h.calls[0].args, ["workbench", "plan", path, "--json", "--repo", REPO]);
});

// spec: Mod refresh
test("an answer for a plan no longer open is dropped, and the plan opened meanwhile is read next", async () => {
  const h = harness();
  const data = createData({ exec: h.exec });
  data.select(chosen("first"));
  const run = data.readPlan();
  await tick();
  data.select(chosen("second"));
  data.readPlan();
  assert.equal(h.calls.length, 1, "one in flight");
  h.calls[0].resolve(ok({ ...PLAN, slug: "first" }));
  await tick();
  assert.equal(data.state().plan.status, "loading", "the slow answer for the first plan is not shown for the second");
  assert.equal(h.calls[1].args[2], chosen("second").path);
  h.calls[1].resolve(ok({ ...PLAN, slug: "second" }));
  await run;
  assert.equal(data.state().plan.value.slug, "second");
  data.select(chosen("first"));
  assert.equal(data.state().plan.status, "loading", "the dropped answer was not kept either");
});

// spec: Mod failure states
test("a failing plan read is scoped to that plan and leaves the overview and the other plans", async () => {
  const h = harness();
  const data = createData({ exec: h.exec });
  data.select(chosen("broken"));
  const run = data.refresh();
  await tick();
  h.calls[0].resolve(ok(OVERVIEW));
  h.calls[1].resolve(refusal("invalid_plan", "cycle: T1 -> T2", "fix the plan file"));
  await run;
  assert.equal(data.state().overview.status, "ok");
  assert.equal(data.state().plan.error.kind, "invalid_plan");
  assert.equal(data.state().plan.value, undefined);
  data.select(chosen("fine"));
  await settleAll(h, data.readPlan());
  assert.equal(data.state().plan.status, "ok");
  data.select(chosen("broken"));
  assert.equal(data.state().plan.error.kind, "invalid_plan", "its error is still the broken plan's own");
});

// spec: Mod refresh
test("changes seen by the watcher are flushed as one read, and nothing runs when nothing changed", async () => {
  const h = harness();
  const data = createData({ exec: h.exec });
  data.touch(); data.touch(); data.touch();
  assert.equal(h.calls.length, 0, "a change only marks the panel dirty");
  await settleAll(h, data.flush());
  assert.deepEqual(h.verbs(), ["overview"]);
  await settleAll(h, data.flush());
  assert.deepEqual(h.verbs(), ["overview"], "nothing changed: no read");
});

// spec: Mod refresh
test("the watch loop reports every change of the folder until the watch ends, and the fallback is 30 seconds", async () => {
  assert.equal(FALLBACK_MS, 30000);
  let changes = 0;
  let watches = 0;
  const watch = async () => {
    watches += 1;
    if (watches > 2) throw new Error("watch ended");
    return ["/state/x"];
  };
  await watchLoop(watch, "/state", () => { changes += 1; });
  assert.equal(changes, 2);
});
