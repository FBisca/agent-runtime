// The panel, mounted as Herdr mounts it: the command answers go in, what it draws is read back as text and controls,
// and a press is a control's click.
import test from "node:test";
import assert from "node:assert/strict";
import { mount, tick } from "./mount.js";
import { FALLBACK_MS, FLUSH_MS } from "../data.js";
import { OVERVIEW, QUEUE, DETAIL, GH, ago, driven, listed, need, ok } from "./fixtures.js";

const panel = (over = {}) => mount({
  ...over,
  answers: { overview: ok(OVERVIEW), queue: ok(QUEUE), plan: ok(DETAIL), ...over.answers },
});
const overview = (over) => ok({ ...OVERVIEW, ...over });
const oneProject = (...plans) => overview({ needs_you: [], projects: [{ name: "app", repo: "/work/app", plans }] });
const row = (repo, slug) => `plan-${repo}-${repo}/docs/plans/${slug}/plan.yaml`;

// spec: Mod failure states
test("an overview that cannot be read shows why with the way out, and no plans", async () => {
  const cases = [
    ["missing", () => { throw new Error("No such file or directory: agent-dispatcher"); }, /agent-dispatcher/, /install/i],
    ["failed", { code: 1, stdout: "", stderr: "agent-dispatcher: storage is unavailable\n" }, /storage is unavailable/, /overview --json/],
    // A build without the command: argparse prints its usage before the reason.
    ["old build", { code: 2, stdout: "", stderr: "usage: agent-dispatcher [-h]\n  ...\nagent-dispatcher: error: invalid choice: 'overview'\n" },
      /invalid choice/, /overview --json/],
    ["timeout", () => { throw new Error("exec timed out after 20000 ms"); }, /timed out/, /overview --json/],
    ["no JSON", { code: 0, stdout: "hello", stderr: "" }, /no JSON/, /update agent-dispatcher/],
    ["wrong JSON", ok({ schema_version: 1 }), /not .*answer/, /update agent-dispatcher/],
  ];
  for (const [name, answer, reason, wayOut] of cases) {
    const view = await panel({ answers: { overview: answer } });
    const shown = view.text("notice-panel") ?? "";
    assert.match(shown, reason, `${name}: ${view.text()}`);
    assert.match(shown, wayOut, name);
    assert.equal(view.text("plans"), null, name);
    assert.equal(view.text("needs-you"), null, name);
  }
});

// spec: Mod failure states
test("a dispatcher that cannot be read shows its error in the Dispatcher section and the plans stay usable", async () => {
  const dispatcher = { error: "storage is unavailable", way_out: "run `agent-dispatcher status`" };
  const view = await panel({ answers: { overview: overview({ dispatcher }) } });
  assert.equal(view.text("dispatcher-error"), "storage is unavailable run `agent-dispatcher status`", view.text());
  await view.press(row("/work/zulu", "runner"));
  assert.match(view.text("ticket-T1") ?? "", /one, over two lines/, view.text());
});

// spec: Mod failure states
test("a plan that does not load is a row with its error and no progress", async () => {
  const broken = listed("/work/app", "broken", {
    state: null, tickets: null, error: { kind: "invalid_plan", message: "cycle: T1 -> T2 -> T1" },
  });
  const view = await panel({ answers: { overview: oneProject(broken, listed("/work/app", "fine")) } });
  const shown = view.text(row("/work/app", "broken")) ?? "";
  assert.match(shown, /broken .*cycle: T1 -> T2 -> T1/, view.text());
  assert.doesNotMatch(shown, /\d\/\d|\bNaN\b|undefined|null/);
  assert.match(view.text(row("/work/app", "fine")), /3\/5/);
});

// spec: Mod failure states
test("checkouts the overview could not read are one line that opens to name each with its reason", async () => {
  const errors = [
    { checkout: "/work/app.worktrees/old", reason: "unknown config key `runner`" },
    { checkout: "/work/app.worktrees/older", reason: "unknown config key `acceptance`" },
    { checkout: null, reason: "the terminals cannot be listed — run `hc ls --all --json`" },
  ];
  const view = await panel({ answers: { overview: overview({ errors }) } });
  assert.match(view.text("unread-checkouts") ?? "", /2 checkouts can't be read/, view.text());
  assert.match(view.text("overview-errors") ?? "", /terminals cannot be listed/, "a failure of the machine is never folded");
  assert.doesNotMatch(view.text(), /unknown config key/);

  await view.press("unread-checkouts");
  const shown = view.text("overview-errors") ?? "";
  assert.match(shown, /\/work\/app\.worktrees\/old: unknown config key `runner`/, view.text());
  assert.match(shown, /\/work\/app\.worktrees\/older: unknown config key `acceptance`/);

  await view.press("unread-checkouts");
  assert.doesNotMatch(view.text(), /unknown config key/);
  assert.ok(view.text(row("/work/zulu", "runner")));
});

// spec: Mod failure states
test("a queue that cannot be read says why in the Dispatcher section", async () => {
  const stderr = "usage: agent-dispatcher [-h]\nagent-dispatcher: error: invalid choice: 'queue'\n";
  const view = await panel({ answers: { queue: { code: 2, stdout: "", stderr } } });
  assert.match(view.text("part-next") ?? "", /invalid choice: 'queue'.*agent-dispatcher queue --json/, view.text());
  assert.ok(view.text(row("/work/zulu", "runner")), "the plans are not the queue's");
});

// spec: Mod refresh
test("ledger changes while an overview is in flight get one more overview after it, however many they are", async () => {
  const waiting = [];
  const view = await panel({ answers: { overview: () => new Promise((resolve) => waiting.push(resolve)) } });
  assert.equal(view.calls("overview").length, 1);
  for (let change = 0; change < 3; change += 1) {
    await view.ledgerChanged();
    await view.fire(FLUSH_MS);
  }
  assert.equal(view.calls("overview").length, 1, "one in flight");
  waiting[0](ok(OVERVIEW));
  await tick();
  assert.equal(view.calls("overview").length, 2, "one follow-up");
  waiting[1](ok(OVERVIEW));
  await tick();
  assert.equal(view.calls("overview").length, 2);
});

// spec: Refresh button
test("the refresh button is a line icon with no text, on home and on an open plan", async () => {
  const view = await panel();
  const drawn = () => {
    const found = view.nodes().find((node) => node.id === "refresh");
    const icon = found.kids[0].node;
    return [found.kids.length, icon.tag, icon.path];
  };
  const expected = [1, "svg", "mods/agent-workbench/refresh.svg"];
  assert.deepEqual(drawn(), expected, "home");
  await view.press(row("/work/zulu", "runner"));
  assert.ok(view.nodes().some((node) => node.id === "back"), "the plan is open");
  assert.deepEqual(drawn(), expected, "an open plan");
});

// spec: Mod refresh
test("the queue is read on start and on refresh, never by a timer or a ledger change", async () => {
  const view = await panel();
  assert.equal(view.calls("queue").length, 1, view.commands().join("\n"));
  assert.match(view.text("queue-next") ?? "", /app #986/);
  await view.fire(FALLBACK_MS);
  await view.ledgerChanged();
  await view.fire(FLUSH_MS);
  await view.press(row("/work/zulu", "runner"));
  assert.equal(view.calls("queue").length, 1);
  assert.equal(view.calls("overview").length, 3, "the timer and the change each read the overview");
  await view.press("refresh");
  assert.equal(view.calls("queue").length, 2);
  await view.press("back");
  await view.press("refresh");
  assert.equal(view.calls("queue").length, 3);
});

// spec: Panel actions
test("an action is followed by a fresh overview, so the panel offers what applies now", async () => {
  let intent = "running";
  const view = await panel({
    answers: {
      overview: () => overview({ dispatcher: { ...OVERVIEW.dispatcher, operator_intent: intent } }),
      pause: () => { intent = "paused"; return { code: 0, stdout: "", stderr: "" }; },
    },
  });
  await view.press("pause");
  await view.fire(FLUSH_MS);
  assert.ok(view.buttons().some(([id]) => id === "resume"), view.text());
  assert.equal(view.calls("queue").length, 1);
});

// spec: Mod refresh
test("an opened plan is read with its project's repository even when its file is in a plans repository", async () => {
  const path = "/work/shared plans/chat.plan.yaml";
  // Two projects list the one file of a shared plans repository: the row pressed says whose run it is.
  const projects = ["zulu", "alpha"].map((name) => ({
    name, repo: `/work/${name}`, plans: [listed(`/work/${name}`, "chat", { path })],
  }));
  const view = await panel({ answers: { overview: overview({ needs_you: [], projects }) } });
  await view.press(`plan-/work/alpha-${path}`);
  const call = view.calls("plan").at(-1);
  assert.deepEqual(call?.args, ["workbench", "plan", path, "--json", "--repo", "/work/alpha"], view.text());
  assert.equal(call.options.cwd, "/work/alpha");
});

const worker = (name, address) => ({ name, role: "worker", ticket: "T1", address, step: "build", since: null });
const terminal = (address, name, status = "working") => ({ address, state: "live", name, status });

const openedRunner = async (agents, terminals) => {
  const view = await panel({ terminals, answers: { overview: oneProject(listed("/work/app", "runner", { agents })) } });
  await view.press(row("/work/app", "runner"));
  return view;
};

// spec: Live terminal join
test("a live worker's row shows Herdr's status and an Open that focuses its terminal", async () => {
  const view = await openedRunner([worker("runner-t1", "t9a")], [terminal("t9a", "Claude Code", "blocked")]);
  assert.match(view.text("worker-runner-t1") ?? "", /runner-t1 blocked Open/, view.text());
  await view.press("open-runner-t1");
  assert.deepEqual(view.runs, [["agent.focus", { terminal: "t9a" }]]);
});

// spec: Live terminal join
test("a worker with no address or one that is not live offers no Open, even when a terminal has its name", async () => {
  const view = await openedRunner(
    [worker("runner-t1", "t9c"), worker("runner-t2", null), worker("runner-t3", "t9a")],
    [terminal("t77", "runner-t1"), terminal("t78", "runner-t2"), terminal("t9a", "Claude Code")],
  );
  assert.deepEqual(view.buttons().filter(([id]) => id?.startsWith("open-")).map(([id]) => id), ["open-runner-t3"], view.text());
});

// spec: Workbench home
test("home draws Dispatcher, Needs you and every project's plans, in that order and as the command orders them", async () => {
  const view = await panel();
  const ids = view.ids();
  const order = ["dispatcher", "needs-you", "plans"].map((id) => ids.indexOf(id));
  assert.ok(order[0] >= 0 && order[0] < order[1] && order[1] < order[2], `${order}: ${view.text()}`);
  assert.deepEqual(ids.filter((id) => /^(project|plan)-/.test(id)), [
    "project-/work/zulu", row("/work/zulu", "runner"), row("/work/zulu", "chat"),
    "project-/work/alpha", row("/work/alpha", "gone"),
  ]);
  assert.match(view.text("project-/work/zulu"), /zulu/);
  assert.match(view.text("need-0"), /chat · T3 asks you/);
  assert.match(view.text("need-1"), /gone driver stopped/);
  assert.match(view.text(row("/work/zulu", "runner")), /runner running 3\/5/);
  assert.match(view.text(row("/work/zulu", "chat")), /chat 1 to merge 3\/5/);
  assert.match(view.text(row("/work/alpha", "gone")), /gone ready to start/);
  await view.press("need-0");
  assert.equal(view.calls("plan").at(-1).args[2], "/work/zulu/docs/plans/chat/plan.yaml");
});

// spec: Workbench home
test("a held slot needs the operator with its repository and opens no plan", async () => {
  const needs = [need("held_slot", "acme/app", null, { reservation_id: "r1" })];
  const view = await panel({ answers: { overview: overview({ needs_you: needs }) } });
  assert.match(view.text("need-0") ?? "", /acme\/app .*slot/, view.text());
  assert.ok(!view.buttons().some(([id]) => id === "need-0"));
});

// spec: Herdr triage visibility
test("a triage approval or blocker needs the operator by its issue and opens nothing", async () => {
  const needs = [
    need("triage_approval", "acme/app", null, { ticket: "#4", assignment_id: "a" }),
    need("triage_blocked", "acme/app", null, { ticket: "#5", assignment_id: "b" }),
    need("triage_held", "acme/app", null, { ticket: "#6", assignment_id: "c" }),
    need("plan_ready", "acme/app", null, { ticket: "#8", assignment_id: "d", word: "plan to approve" }),
  ];
  const view = await panel({ answers: { overview: overview({ needs_you: needs }) } });
  assert.equal(view.text("need-0"), "acme/app #4 approve start", view.text());
  assert.equal(view.text("need-1"), "acme/app #5 blocked", view.text());
  assert.equal(view.text("need-2"), "acme/app #6 approve result", view.text());
  assert.equal(view.text("need-3"), "acme/app #8 plan to approve", "it says the dispatcher's own word");
  assert.ok(!view.buttons().some(([id]) => id.startsWith("need-")));
});

// spec: Herdr triage visibility
test("a running triage job in the panel takes the operator to its own child", async () => {
  const running = {
    assignment_id: "a", repository: "acme/app", number: 7, route: "claude-code", phase: "investigating",
    address: "t9", child: "claude-app-7-abc123",
  };
  const dispatcher = { ...OVERVIEW.dispatcher, interactive_jobs: [running] };
  const terminals = [{ address: "t9", name: running.child, state: "live" }];
  const view = await panel({ answers: { overview: overview({ dispatcher }) }, terminals });
  await view.press("job-a");
  assert.deepEqual(view.runs, [["agent.focus", { terminal: "t9" }]]);
});

// spec: Workbench home
test("with nothing that needs the operator there is no Needs you section", async () => {
  const view = await panel({ answers: { overview: overview({ needs_you: [] }) } });
  assert.ok(view.ids().includes("plans"), view.text());
  assert.equal(view.text("needs-you"), null);
  assert.doesNotMatch(view.text(), /needs you/i);
  // With no plan anywhere the section says how one gets there.
  const none = await panel({ answers: { overview: overview({ needs_you: [], projects: [] }) } });
  assert.match(none.text("plans"), /\/start-planning/);
});

// spec: Workbench home
test("switching to another space keeps what the panel shows", async () => {
  const view = await panel();
  await view.press(row("/work/zulu", "runner"));
  const before = view.text();
  const read = view.commands().length;
  view.host.spaces = [{ id: "w2", name: "second", folder: "/work/second", machine: null, active: true, tabs: [] }];
  assert.equal(view.text(), before);
  await tick();
  assert.equal(view.commands().length, read, "nothing is read again for a space");
  assert.match(before, /one, over two lines/);
});

// spec: Mod refresh
test("the panel starts nothing while Herdr only checks the mod", async () => {
  const view = await panel({ checking: true });
  view.text();
  await view.fire(FALLBACK_MS);
  assert.deepEqual(view.commands(), []);
});

// spec: Workbench home
test("a project's plans fold behind their count when its name is pressed, and stay folded after a restart", async () => {
  const shared = new Map();
  const view = await panel({ shared });
  const plans = [row("/work/zulu", "runner"), row("/work/zulu", "chat")];
  assert.doesNotMatch(view.text("project-/work/zulu"), /2/, "an open project shows its plans, not their count");

  await view.press("project-/work/zulu");
  for (const each of [view, await panel({ shared })]) {
    assert.match(each.text("project-/work/zulu") ?? "", /zulu 2/, each.text());
    for (const id of plans) assert.equal(each.text(id), null, id);
    assert.ok(each.text(row("/work/alpha", "gone")), "another project keeps its plans");
    assert.match(each.text("needs-you"), /chat/, "what needs the operator is never folded");
  }

  await view.press("project-/work/zulu");
  for (const id of plans) assert.ok(view.text(id), id);
});

// spec: Triage runs
test("the runs without a proposal stay open after a restart once they were opened", async () => {
  const failed = { assignment_id: "a", repository: "acme/app", number: 7, route: "claude-code", phase: "failed" };
  const answers = { overview: overview({ dispatcher: { ...OVERVIEW.dispatcher, interactive_jobs: [failed] } }) };
  const shared = new Map();
  const view = await panel({ answers, shared });
  assert.equal(view.text("job-a"), null);
  await view.press("earlier");
  for (const each of [view, await panel({ answers, shared })]) assert.ok(each.text("job-a"), each.text());
  await view.press("earlier");
  assert.equal(view.text("job-a"), null);
});

const running = (lead, over = {}) => driven("/work/app", "runner", 21, lead, {
  agents: [worker("runner-t1", "t9a"), worker("runner-t2", "t9b"), worker("runner-t3", "t9c")], ...over,
});
const LIVE = [terminal("t9a", "one"), terminal("t9b", "two")];
const withNeeds = (plan, ...needs) => overview({ needs_you: needs, projects: [{ name: "app", repo: "/work/app", plans: [plan] }] });

// spec: Plan running line
test("a driven plan says what its lead does, what is open, and its total time", async () => {
  const yours = (count) => ({ tickets: { total: 5, by_state: { COMPLETE: 3, "needs you": count } } });
  const waits = (kind) => need(kind, "app", "runner", { ticket: "T1", since: ago(6) });
  const cases = [
    [running("working"), [], /runner 3\/5 .*lead working 21m$/],
    [running("idle"), [], /runner 3\/5 ◇ lead idle 21m$/],
    [running("stopped"), [waits("lead_pending")], /◇ lead stopped · decision open 21m$/],
    [running("gone"), [waits("driver_gone")], /✕ lead gone · driver stopped 21m$/],
    [running(null), [], /runner 3\/5 2 agents 21m$/],
    [running("idle", { awaiting_merge: [{ ticket: "T3", pr: GH(3) }] }), [], /lead idle · 1 to merge 21m$/],
    // A step of the operator's is only counted until it holds the plan up.
    [running("working", yours(1)), [], /lead working · 1 step for you 21m$/],
    [running("idle", yours(2)), [], /lead idle · 2 steps for you 21m$/],
    [running("idle", yours(1)), [waits("needs_you")], /lead idle · asks you 21m$/],
  ];
  for (const [plan, needs, line] of cases) {
    const view = await panel({ terminals: LIVE, answers: { overview: withNeeds(plan, ...needs) } });
    assert.match(view.text(row("/work/app", "runner")) ?? "", line, view.text());
    assert.equal(view.ids().includes("lead-grid"), plan.lead?.state === "working", "only a lead at work moves");
    await view.press(row("/work/app", "runner"));
    assert.match(view.text("header") ?? "", line.source.includes("lead") ? /lead/ : /2 agents 21m/, view.text());
  }
});

// spec: Plan running line
test("each live worker has a row under the lead with what it does and its time, and opens its terminal", async () => {
  const agent = (name, address, ticket, step, minutes) => ({ ...worker(name, address), ticket, step, since: minutes ? ago(minutes) : null });
  const plan = running("idle", { agents: [
    agent("one", "t9a", "T1", "fix", 5), agent("two", "t9b", "T1", "review", 1), agent("three", "t9c", "T2", "build", 64),
    agent("gone", "t9d", "T3", "build", 9), agent("four", "t9e", "T4", "build", 0),
  ] });
  const terminals = [
    terminal("t9a", "a", "done"), terminal("t9b", "b"), terminal("t9c", "c", "blocked"), terminal("t9e", "e", null),
  ];
  const view = await panel({ terminals, answers: { overview: withNeeds(plan) } });
  const at = (name) => `${row("/work/app", "runner")}-${name}`;
  assert.equal(view.text(at("one")), "◇ T1 fix waiting 5m", view.text());
  assert.equal(view.text(at("two")), "T1 review 1m");
  assert.equal(view.text(at("three")), "T2 build blocked 1h 04m");
  assert.equal(view.text(at("gone")), null, "a closed terminal has no row");
  assert.equal(view.text(at("four")), "T4 build");
  await view.press(at("two"));
  assert.deepEqual(view.runs, [["agent.focus", { terminal: "t9b" }]]);
  assert.ok(view.text(row("/work/app", "runner")), "the plans stay on screen");
});

// spec: Plan running line
test("the lead's grid lights one dot at a time as its brightest, clockwise", async () => {
  const view = await panel({ terminals: LIVE, answers: { overview: withNeeds(running("working")) } });
  const dots = view.nodes().filter((node) => node.frames);
  const step = (n) => dots.filter((dot) => dot.frames[n] === "●").map((dot) => `${dot.at.left / 5},${dot.at.top / 5}`);
  const clockwise = ["0,0", "1,0", "2,0", "2,1", "2,2", "1,2", "0,2", "0,1"];
  for (let n = 0; n < 8; n += 1) {
    const tail = [0, 1, 2, 3, 4].map((behind) => clockwise[(n - behind + 8) % 8]);
    assert.deepEqual(new Set(step(n)), new Set(tail), `step ${n}`);
  }
});

// spec: Overview needs you
test("what needs the operator says how long it waits and what the lead left undone", async () => {
  const cases = [
    ["lead_pending", "stopped", /^runner · T1 decision 6m The lead stopped without answering$/],
    ["driver_gone", "gone", /^runner · T1 driver stopped 6m The lead's terminal closed without restarting it$/],
    ["needs_you", "idle", /^runner · T1 asks you 6m$/],
  ];
  for (const [kind, lead, said] of cases) {
    const waits = need(kind, "app", "runner", { ticket: "T1", since: ago(6) });
    const view = await panel({ answers: { overview: withNeeds(running(lead), waits) } });
    assert.match(view.text("need-0") ?? "", said, view.text());
  }
});
