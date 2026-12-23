import test from "node:test";
import assert from "node:assert/strict";
import {
  readPlans, readPlan, planRows, notice, planSections, spaceScope,
} from "../model.js";
import { PLANS, WORKBENCH_PATH, ok, refusal } from "./fixtures.js";

const rows = () => planRows(readPlans(ok(PLANS)).value.plans);

test("S12 plans list YAML with state and progress and Markdown marked legacy, active before archived, newest first", () => {
  const list = rows();
  assert.deepEqual(list.map((r) => r.slug), ["broken", "agent-workbench", "second", "old-plan"]);
  const yaml = list[1];
  assert.equal(yaml.state, "RUNNING");
  assert.deepEqual(yaml.progress, { done: 1, working: 1, blocked: 0, total: 3 });
  assert.equal(yaml.legacy, false);
  assert.equal(yaml.selectable, true);
  const legacy = list[3];
  assert.equal(legacy.legacy, true);
  assert.equal(legacy.selectable, false, "a Markdown plan has no graph to open");
});

test("S13 a command that fails, times out, prints no JSON or the wrong JSON is an error of its kind with a way out", () => {
  const failed = readPlans({ code: 1, stdout: "", stderr: "agent-orchestrator: boom\nTraceback" });
  assert.equal(failed.ok, false);
  assert.equal(failed.error.kind, "failed");
  assert.match(failed.error.message, /boom/);
  assert.ok(failed.error.wayOut);
  const slow = readPlans({ thrown: "exec timed out after 20000 ms" });
  assert.equal(slow.error.kind, "timeout");
  assert.ok(slow.error.wayOut);
  const missing = readPlans({ thrown: "No such file or directory: agent-orchestrator" });
  assert.equal(missing.error.kind, "not_started");
  assert.match(missing.error.wayOut, /agent-orchestrator/);
  assert.equal(readPlans({ code: 0, stdout: "hello", stderr: "" }).error.kind, "no_json");
  assert.equal(readPlans({ code: 0, stdout: JSON.stringify({ nothing: 1 }), stderr: "" }).error.kind, "no_json");
  assert.equal(readPlan({ code: 0, stdout: JSON.stringify(PLANS), stderr: "" }).error.kind, "no_json");
  for (const bad of [failed, slow, missing]) assert.equal(bad.value, undefined, "no placeholder data is drawn");
});

test("S13 a scoped plan error keeps the CLI's kind and way out, and names the plan", () => {
  const answer = readPlan(refusal("invalid_plan", "cycle: T1 -> T2", "fix the plan file and run plan check"));
  assert.equal(answer.ok, false);
  assert.equal(answer.error.kind, "invalid_plan");
  assert.equal(answer.error.wayOut, "fix the plan file and run plan check");
  const shown = notice(answer.error, { plan: "broken" });
  assert.deepEqual(shown.scope, { kind: "plan", name: "broken" });
  assert.match(shown.message, /cycle/);
  assert.match(shown.wayOut, /plan check/);
  assert.equal(shown.tone, "blocked");
});

test("S13 no plans is shown for the project with /start-planning, a plain refusal keeps its own way out", () => {
  const none = readPlans(refusal("no_plans", "no plan files in /r", "pass an explicit plan path or --repo R"));
  const shown = notice(none.error, { project: "agent-runtime" });
  assert.deepEqual(shown.scope, { kind: "project", name: "agent-runtime" });
  assert.match(shown.wayOut, /\/start-planning/);
  assert.equal(shown.tone, "muted", "an empty project is not a fault");
  const outside = readPlans(refusal("not_a_repo", "not a repository", "run the command inside a repository"));
  assert.match(notice(outside.error, { project: "x" }).wayOut, /inside a repository/);
});

test("S13 a plan that does not load is a row with its error; the other plans stay selectable", () => {
  const list = rows();
  const broken = list.find((r) => r.slug === "broken");
  assert.equal(broken.error.kind, "invalid_plan");
  assert.equal(broken.progress, null, "null counts are not zero progress");
  assert.equal(broken.selectable, true, "its error is shown in place when it is selected");
  assert.equal(list.filter((r) => r.selectable && !r.error).length, 2);
});

const answer = () => readPlans(ok(PLANS)).value;

test("S30 Needs me comes first with the way to act on each item, in the order the command printed them", () => {
  const { needsMe } = planSections(answer());
  assert.deepEqual(needsMe.map((n) => [n.plan, n.ticket, n.kind]), [
    ["agent-workbench", "T2", "needs_you"],
  ]);
  for (const item of needsMe) {
    assert.ok(item.title && item.wayOut, item.kind + " says what and the way to act");
  }
  assert.match(needsMe[0].wayOut, /T2/, "the way out names the ticket");
  assert.equal(needsMe[0].path, WORKBENCH_PATH, "an item opens the plan it names");
});

test("S30 active plans follow in the command's order, then one collapsed older line that expands to the older plans", () => {
  const { active, older, olderLine } = planSections(answer());
  assert.deepEqual(active.map((r) => r.slug), answer().plans.filter((p) => p.group === "active").map((p) => p.slug));
  assert.deepEqual(active.map((r) => r.slug), ["broken", "agent-workbench", "second"], "not the file-name order");
  assert.deepEqual(older.map((r) => r.slug), ["old-plan"]);
  assert.equal(olderLine(false).label, "1 older ▸");
  assert.equal(olderLine(false).rows.length, 0, "collapsed: no older plan is listed");
  assert.equal(olderLine(true).label, "1 older ▾");
  assert.deepEqual(olderLine(true).rows.map((r) => r.slug), ["old-plan"]);
});

test("S30 no older plans means no older line, and an answer without needs_me or group still lists every plan", () => {
  const only = { ...answer(), plans: PLANS.plans.slice(0, 2), needs_me: undefined };
  const s = planSections(only);
  assert.equal(s.olderLine(false), null);
  assert.deepEqual(s.needsMe, []);
  const bare = planSections({ plans: PLANS.plans.map(({ group, ...p }) => p) });
  assert.equal(bare.active.length, 4, "no group is told: nothing is hidden behind a collapsed line");
  assert.equal(bare.olderLine(false), null);
});

// ---- space scope: the workbench queries the repo the space shows, not its start folder ----

const ws = (over = {}) => ({
  id: "w1", index: 1, name: "rastro-ai", named: false,
  folder: "/Users/fbisca/developer/investing-portfolio", machine: null, branch: "main",
  active: true, status: null,
  tabs: [{ id: "w1:t1", index: 1, active: true, panes: 1 }, { id: "w1:t2", index: 2, active: false, panes: 1 }],
  ...over,
});
const pn = (over = {}) => ({
  pane: "w1:p1", terminal: "t1", tab: "w1:t1", title: "zsh",
  cwd: "/Users/fbisca/developer/rastro-ai", branch: "main", status: null, app: null,
  program: {}, focused: true, zoomed: false, movable: true, ...over,
});

test("S31 scope follows the first terminal's live cwd, not the space's static start folder", () => {
  // The reported bug: the space is named for rastro-ai (its first terminal cd'd there) but its start
  // folder is investing-portfolio, so the workbench queried the wrong repo and showed no_plans.
  const scope = spaceScope(ws(), [pn()]);
  assert.equal(scope.folder, "/Users/fbisca/developer/rastro-ai");
  assert.equal(scope.machine, null);
});

test("S31 scope falls back to the start folder when no terminal pane reports a cwd", () => {
  assert.equal(spaceScope(ws(), []).folder, "/Users/fbisca/developer/investing-portfolio");
  assert.equal(spaceScope(ws(), [pn({ cwd: null })]).folder, "/Users/fbisca/developer/investing-portfolio");
});

test("S31 scope skips mod panes and other spaces' panes for the first terminal", () => {
  const panes = [
    pn({ pane: "w1:p0", terminal: null, mod: "agent-workbench", cwd: null }), // a mod pane is not a terminal
    pn({ pane: "w9:p1", tab: "w9:t1", cwd: "/elsewhere" }),                    // another space
    pn({ pane: "w1:p1", terminal: "t1", cwd: "/Users/fbisca/developer/rastro-ai" }),
  ];
  assert.equal(spaceScope(ws(), panes).folder, "/Users/fbisca/developer/rastro-ai");
});

test("S31 scope uses the first tab's terminal even when a later tab is focused", () => {
  const panes = [
    pn({ pane: "w1:p2", tab: "w1:t2", terminal: "t2", cwd: "/later", focused: true }),
    pn({ pane: "w1:p1", tab: "w1:t1", terminal: "t1", cwd: "/first", focused: false }),
  ];
  assert.equal(spaceScope(ws(), panes).folder, "/first");
});

test("S31 a remote space keeps its start folder and machine; no space yields null", () => {
  const remote = ws({ machine: "box", folder: "/remote/repo" });
  assert.deepEqual(spaceScope(remote, [pn()]), { folder: "/remote/repo", machine: "box" });
  assert.equal(spaceScope(null, [pn()]), null);
});
