// The Dispatcher section, mounted as Herdr mounts it: the answers go in as properties, what it draws is read back as
// text and buttons, and a press is a button's click. Herdr's UI modules do not exist under node, so elements are
// stand-ins that keep only their id, children and click.
import test from "node:test";
import assert from "node:assert/strict";
import { register } from "node:module";

const STUBS = {
  "gpui-kit": `
    export class View {}
    export function div() {
      const node = { id: null, kids: [], click: null };
      const element = new Proxy({}, {
        get(_, method) {
          if (method === "node") return node;
          return (...args) => {
            if (method === "id") node.id = args[0];
            if (method === "child") node.kids.push(args[0]);
            if (method === "children") node.kids.push(...args[0]);
            if (method === "on_click") node.click = args[0];
            if (method === "when") return args[0] ? args[1](element) : element;
            return element;
          };
        },
      });
      return element;
    }
    export const svg = div;`,
  "gpui-base": `export { div as h_flex, div as v_flex } from "gpui-kit";`,
  herdr: `export const theme = () => new Proxy({}, { get: (_, name) => name });`,
};

const HOOKS = `
  const STUBS = ${JSON.stringify(STUBS)};
  export async function resolve(specifier, context, next) {
    if (Object.hasOwn(STUBS, specifier)) return { url: "stub:" + specifier, shortCircuit: true };
    return next(specifier, context);
  }
  export async function load(url, context, next) {
    if (url.startsWith("stub:")) return { format: "module", source: STUBS[url.slice(5)], shortCircuit: true };
    return next(url, context);
  }`;
register("data:text/javascript," + encodeURIComponent(HOOKS));
const { default: DispatcherSection } = await import("../views/dispatcher.js");

// --- answers, as `status --json` and `queue --json` print them -------------------------------------------------------

const status = (extra = {}) => ({
  version: 1, mode: "disabled", operator_intent: "running", slots_held: 0, unresolved_operations: [], providers: {},
  ...extra,
});

// --- the mounted section -------------------------------------------------------------------------------------------

function mount({ dispatcher = status(), queue = null, run, terminals = [], runsOpen = false } = {}) {
  const calls = [];
  const opened = [];
  const tasks = [];
  const cx = { notify() {}, spawn: (body) => { tasks.push(body(cx)); } };
  const answer = run ?? (async () => ({ code: 0, stdout: "", stderr: "" }));
  const input = {
    dispatcher, queue, runsOpen,
    terminals: () => terminals,
    open: (target) => { opened.push(target); },
    run: (command, args, options) => { calls.push([command, ...args]); return answer(command, args, options); },
  };
  const section = new DispatcherSection();
  section.init(input, cx);
  const nodes = (element) => {
    if (typeof element !== "object") return [];
    return [element.node, ...element.node.kids.flatMap(nodes)];
  };
  const textOf = (element) => (typeof element !== "object" ? String(element) : element.node.kids.map(textOf).filter(Boolean).join(" "));
  const drawn = () => section.render(cx);
  const find = (id) => nodes(drawn()).find((node) => node.id === id);
  return {
    calls,
    opened,
    /** What Herdr's terminals() lists from now on. */
    lists(next) { terminals = next; },
    /** The text of the whole section, or of the element with this id (null when it is not drawn). */
    text(id) {
      if (!id) return textOf(drawn());
      const node = find(id);
      return node ? node.kids.map(textOf).filter(Boolean).join(" ") : null;
    },
    buttons: () => nodes(drawn()).filter((node) => node.click).map((node) => node.kids.map(textOf).filter(Boolean).join(" ")),
    /** The click of a button as drawn now, to press later. */
    button(id) {
      const node = find(id);
      assert.ok(node?.click, `no button ${id}`);
      return async () => {
        const earlier = tasks.length;
        node.click({}, cx);
        await Promise.all(tasks.slice(earlier));
      };
    },
    press(id) { return this.button(id)(); },
    update(next) { Object.assign(input, next); section.update({ ...input }); },
  };
}

// spec: Dispatcher section
test("the state reads paused or draining in place of the mode", () => {
  for (const [intent, word] of [["paused", "paused"], ["draining", "draining"], ["running", "disabled"], ["stopped", "disabled"]]) {
    const state = mount({ dispatcher: status({ operator_intent: intent }) }).text("dispatcher-state");
    assert.equal(state?.split(" · ")[0], word, `intent ${intent}`);
  }
});

// A route's entry: `weekly` is the percentage used, or null for a route with no reading it can trust.
const route = (weekly, state, extra = {}) => ({
  available: weekly !== null, reason: weekly === null ? "no-sample" : "ok",
  observation: weekly === null ? null : { weekly: { used_percent: weekly } },
  quota: { state }, ...extra,
});

// spec: Dispatcher section
test("a route with no weekly reading reads no reading, never 0", () => {
  const providers = {
    "claude-code": route(83, "held"),
    "pi-openai": route(null, "unknown"),
    // A reading too old to be trusted is not shown as one, and a short window alone is not a weekly reading.
    stale: route(40, "unknown", { available: false, reason: "sample-stale" }),
    short: route(1, "eligible", { observation: { short: { used_percent: 10 } } }),
    spent: route(100, "held"),
    uncounted: route(3, "unknown"),
  };
  const section = mount({ dispatcher: status({ providers }) });
  assert.equal(section.text("quota-claude-code"), "Claude ▰▰▱▱▱▱▱▱▱▱ 17% held");
  assert.equal(section.text("quota-pi-openai"), "OpenAI no reading");
  assert.equal(section.text("quota-stale"), "stale no reading");
  assert.equal(section.text("quota-short"), "short no reading");
  assert.equal(section.text("quota-spent"), "spent ▱▱▱▱▱▱▱▱▱▱ 0% held");
  assert.equal(section.text("quota-uncounted"), "uncounted ▰▰▰▰▰▰▰▰▰▰ 97% today unknown");
});

// spec: Dispatcher section
test("a weekly quota stands above how much of its week is left and when that resets", (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: new Date(2026, 11, 3, 10, 0) });
  const weekly = { used_percent: 11, window_minutes: 10080, resets_at: new Date(2026, 11, 9, 8, 5).getTime() / 1000 };
  const providers = { "claude-code": route(11, "eligible", { observation: { weekly } }) };
  const section = mount({ dispatcher: status({ providers }) });
  assert.equal(section.text("quota-claude-code"), "Claude ▰▰▰▰▰▰▰▰▰▱ 89% week ▰▰▰▰▰▰▰▰▱▱ 5d 22h Wed 08:05");
});

// spec: Dispatcher section
test("the next issue shows its step, with the count of each step", () => {
  const answer = (next, by_step) => ({ queue: { workspace: "/work", next, by_step }, way_out: null });
  const next = { repository: "acme/app", number: 986, step: "release-verification", reason: "verify" };
  const section = mount({ queue: answer(next, { triage: 32, "release-verification": 8, waiting: 7 }) });
  assert.equal(section.text("part-next"), "Next issue verify app #986 32 triage · 8 verify · 7 waiting");
  assert.equal(section.text("queue-next"), "app #986");
  assert.equal(section.text("queue-steps"), "32 triage · 8 verify · 7 waiting");
  assert.equal(mount({ queue: answer(null, { waiting: 2 }) }).text("queue-next"), "no next issue");
  // No workspace lists repositories: the way out, and no issue or count. Before the first read, nothing at all.
  const none = mount({ queue: { queue: null, way_out: "add `repositories` to a workspace config" } });
  assert.equal(none.text("part-next"), "Next issue add `repositories` to a workspace config");
  assert.equal(mount({ queue: null }).text("part-next"), null);
});

// spec: Offered actions
test("Resume stands in for Pause and Drain while paused or draining", () => {
  for (const intent of ["paused", "draining"]) {
    assert.deepEqual(mount({ dispatcher: status({ operator_intent: intent }) }).buttons(), ["Resume", "Refresh quota"], intent);
  }
  for (const intent of ["running", "stopped"]) {
    assert.deepEqual(mount({ dispatcher: status({ operator_intent: intent }) }).buttons(), ["Pause", "Drain", "Refresh quota"], intent);
  }
});

// spec: Panel actions
test("each control runs its one dispatcher command and shows that it finished", async () => {
  const cases = [
    ["running", "pause", "Pause", ["pause"]],
    ["running", "drain", "Drain", ["drain"]],
    ["paused", "resume", "Resume", ["resume"]],
    ["running", "refresh-quota", "Refresh quota", ["quota", "refresh", "--provider", "all"]],
  ];
  for (const [intent, id, label, args] of cases) {
    const section = mount({ dispatcher: status({ operator_intent: intent }) });
    await section.press(id);
    assert.deepEqual(section.calls, [["agent-dispatcher", ...args]], id);
    assert.match(section.text("dispatcher-outcome") ?? "", new RegExp(`^${label}: done`), id);
  }
});

// spec: Panel actions
test("a refused action shows the dispatcher's own reason", async () => {
  const refusal = "agent-dispatcher: Agent sessions cannot change operator intent. Run operator controls yourself.";
  const refused = mount({ run: async () => ({ code: 2, stdout: "", stderr: `${refusal}\n` }) });
  await refused.press("pause");
  assert.equal(refused.text("dispatcher-outcome"), `Pause: ${refusal}`);
  // A quota refresh reports each route's failure and its remedy on stdout.
  const quota = mount({ run: async () => ({ code: 2, stdout: "pi-openai: collector-failed (evidence: no-sample)\nRun codexbar.\n", stderr: "" }) });
  await quota.press("refresh-quota");
  assert.equal(quota.text("dispatcher-outcome"), "Refresh quota: pi-openai: collector-failed (evidence: no-sample) Run codexbar.");
  // A command that never ran has no reason of the dispatcher's: the host's, and where to look.
  const absent = mount({ run: async () => { throw new Error("agent-dispatcher: command not found"); } });
  await absent.press("drain");
  assert.match(absent.text("dispatcher-outcome"), /^Drain: agent-dispatcher: command not found .*agent-dispatcher status/);
});

// A held slot as `status --json` describes it.
const hold = (reservation_id, step, number) => ({
  reservation_id, assignment_id: `a-${number}`, repository: "acme/app", number, step, route: "claude-code",
  started_at: 1, address: null,
});
const held = (...holds) => status({ slots_held: holds.length, unresolved_operations: holds });
const RELEASED = "Released: r2 (stopped)\nIf `container list --all` still shows c1, remove it with `container delete c1`.\n";

// spec: Offered actions
test("only a held triage slot offers Release", () => {
  const section = mount({ dispatcher: held(hold("r1", "planning", 1), hold("r2", "triage", 2)) });
  assert.equal(section.text("slot-r1"), "app #1 plan · claude-code");
  assert.equal(section.text("slot-r2"), "app #2 triage · claude-code Release");
  assert.deepEqual(section.buttons(), ["Release", "Pause", "Drain", "Refresh quota"]);
  assert.equal(section.text("dispatcher-state"), "disabled · 2 held");
  // A runtime that does not describe its slots yet names them by assignment, and offers no Release.
  const bare = mount({ dispatcher: held({ reservation_id: "r9", assignment_id: "a-9", route: "pi-openai" }) });
  assert.equal(bare.text("slot-r9"), "a-9 pi-openai");
  assert.deepEqual(bare.buttons(), ["Pause", "Drain", "Refresh quota"]);
});

// spec: Panel actions
test("Release reconciles the reservation it was drawn for", async () => {
  const section = mount({
    dispatcher: held(hold("r1", "triage", 1), hold("r2", "triage", 2)),
    run: async () => ({ code: 0, stdout: RELEASED, stderr: "" }),
  });
  // The list is reordered between the draw and the press.
  const release = section.button("release-r2");
  section.update({ dispatcher: held(hold("r3", "triage", 3), hold("r2", "triage", 2), hold("r1", "triage", 1)) });
  await release();
  assert.deepEqual(section.calls, [["agent-dispatcher", "reconcile", "r2"]]);
  assert.equal(section.text("dispatcher-outcome"), `Release: done ${RELEASED.trim().replace("\n", " ")}`);
  // The slot is gone by the time of the press: nothing runs, and the section says so.
  const stale = section.button("release-r1");
  section.update({ dispatcher: held(hold("r3", "triage", 3)) });
  await stale();
  assert.equal(section.calls.length, 1);
  assert.equal(section.text("dispatcher-outcome"), "Release: that slot is no longer listed as held, so nothing ran.");
});

// spec: Panel actions
test("a control pressed while a quota refresh runs still runs its command", async () => {
  let finishRefresh;
  const section = mount({
    dispatcher: held(hold("r1", "triage", 1)),
    run: (_command, args) => (args[0] === "quota"
      ? new Promise((resolve) => { finishRefresh = resolve; })
      : Promise.resolve({ code: 0, stdout: "", stderr: "" })),
  });
  const refreshing = section.press("refresh-quota");
  const paused = section.press("pause");
  assert.deepEqual(section.calls.at(-1), ["agent-dispatcher", "pause"]);
  await paused;
  // The refresh is still running, so both outcomes show.
  assert.equal(section.text("dispatcher-outcome"), "Refresh quota: running… Pause: done");
  await section.press("release-r1");
  assert.deepEqual(section.calls.at(-1), ["agent-dispatcher", "reconcile", "r1"]);
  // A finished outcome gives way to the next press; the running one stays until it ends.
  assert.equal(section.text("dispatcher-outcome"), "Refresh quota: running… Release: done");
  finishRefresh({ code: 2, stdout: "", stderr: "agent-dispatcher: no route is configured" });
  await refreshing;
  assert.equal(section.text("dispatcher-outcome"), "Refresh quota: agent-dispatcher: no route is configured Release: done");
});

// spec: Dispatcher section
test("a dispatcher that cannot be read shows its error and offers no control", () => {
  const section = mount({ dispatcher: { error: "agent-dispatcher: storage is unavailable", way_out: "check the state directory" } });
  assert.equal(section.text("dispatcher-error"), "agent-dispatcher: storage is unavailable check the state directory");
  assert.equal(section.text("dispatcher-state"), null);
  assert.deepEqual(section.buttons(), []);
});

// An interactive triage job as `status --json` describes it.
const job = (assignment_id, phase, number = 7, route = "claude-code") => ({
  assignment_id, repository: "acme/app", number, route, phase,
});

// spec: Herdr triage visibility
test("a healthy triage job reads as working for either provider and offers no Release", async () => {
  const held = { ...hold("r1", "triage", 7), assignment_id: "a" };
  const running = (phase, route) => ({
    ...status({ slots_held: 1, unresolved_operations: [held] }), interactive_jobs: [job("a", phase, 7, route)],
  });
  const section = mount({ dispatcher: status({ slots_held: 1, unresolved_operations: [held] }) });
  // Drawn before the dispatcher said the hold is a running job's: pressed after, it releases nothing.
  const release = section.button("release-r1");
  for (const [phase, [glyph, word]] of [["preparing", "◉ preparing"], ["collecting", "◉ collecting evidence"],
    ["investigating", "◉ investigating"], ["approval", "! approve start"]].map(([phase, look]) => [phase, look.split(/ (.*)/)])) {
    for (const [route, provider] of [["claude-code", "Claude"], ["pi-openai", "OpenAI"]]) {
      section.update({ dispatcher: running(phase, route) });
      assert.equal(section.text("job-a"), `${glyph} app #7 · ${provider} ${word}`);
      assert.equal(section.text("slot-r1"), null, phase);
      assert.deepEqual(section.buttons(), ["Pause", "Drain", "Refresh quota"], phase);
    }
  }
  await release();
  assert.deepEqual(section.calls, []);
});

// spec: Herdr triage visibility
test("a finished triage job keeps its own outcome when its name is reused, and opens no terminal of another", async () => {
  // The same issue again and again: each assignment keeps its own outcome.
  const jobs = ["completed", "failed", "blocked", "cancelled", "investigating"].map((phase) => job(`was-${phase}`, phase));
  const held = { ...hold("r1", "triage", 7), assignment_id: "was-failed" };
  const section = mount({ dispatcher: { ...status({ unresolved_operations: [held] }), interactive_jobs: jobs }, runsOpen: true });
  assert.deepEqual(jobs.map(({ assignment_id }) => section.text(`job-${assignment_id}`)), [
    "✓ app #7 · Claude completed", "✕ app #7 · Claude failed", "✕ app #7 · Claude blocked",
    "○ app #7 · Claude cancelled", "◉ app #7 · Claude investigating",
  ]);
  // Only a run that is over is a button, to read it. A slot still held after the end keeps its Release.
  const plain = section.buttons().filter((label) => !label.includes("app #7"));
  assert.deepEqual(plain, ["Release", "▾ 3 without a proposal", "Pause", "Drain", "Refresh quota"]);
  assert.ok(!section.buttons().some((label) => /investigating/.test(label)));
});

// spec: Herdr triage visibility
test("a running job opens only its verified address, for as long as its own child is there", async () => {
  const running = { ...job("a", "investigating"), address: "t9", child: "claude-app-7-abc123" };
  const child = { address: "t9", name: "claude-app-7-abc123", state: "live" };
  const legacy = { ...hold("r1", "triage", 8) }; // its address is null
  const answer = (...jobs) => ({ ...status({ slots_held: 1, unresolved_operations: [legacy] }), interactive_jobs: jobs });
  const section = mount({ dispatcher: answer(running), terminals: [child] });
  assert.equal(section.text("job-a"), "◉ app #7 · Claude investigating");
  assert.deepEqual(section.buttons(), ["Release", "◉ app #7 · Claude investigating", "Pause", "Drain", "Refresh quota"]);
  await section.press("job-a");
  assert.deepEqual(section.opened, [{ command: "agent.focus", args: { terminal: "t9" } }]);

  // Drawn while it was there, pressed after its address passed to another terminal, ended or went.
  const open = section.button("job-a");
  for (const terminals of [[{ ...child, name: "a-replacement" }], [{ ...child, state: "exited" }],
    [{ ...child, address: "t8" }], []]) {
    section.lists(terminals);
    await open();
    assert.equal(section.opened.length, 1, JSON.stringify(terminals));
    assert.match(section.text("dispatcher-outcome"), /nothing was opened/);
  }
  section.lists([child]);
  section.update({ dispatcher: answer({ ...running, phase: "completed", address: null, child: null }) });
  await open();
  assert.equal(section.opened.length, 1);
});

// spec: Triage runs
test("the triage runs have a header, a row for each and one line for those without a proposal", (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: new Date(2026, 11, 3, 10, 0) });
  const ago = (minutes) => Date.now() / 1000 - 60 * minutes;
  const jobs = [
    { ...job("bad", "failed", 9), ended_at: ago(5) },
    job("on", "investigating", 8),
    { ...job("kept", "completed", 7, "pi-openai"), result: 1, ended_at: ago(308) },
    { ...job("empty", "completed", 6), ended_at: null },
  ];
  const section = mount({ dispatcher: status({ interactive_jobs: jobs }) });
  assert.equal(section.text("part-triage"), "Triage runs 4 ◉ app #8 · Claude investigating ✓ app #7 · OpenAI proposal 5h 08m ▸ 2 without a proposal");
  section.update({ runsOpen: true });
  assert.match(section.text("part-triage"), /▾ 2 without a proposal ✕ app #9 · Claude failed 5m ✓ app #6 · Claude completed$/);
  assert.equal(mount().text("part-triage"), null);
});

// spec: Issue update after triage
test("a proposal's row says what became of it on GitHub", () => {
  const states = ["updated", "left", "held", "failed", "unknown", undefined];
  const jobs = states.map((state, at) => ({
    ...job(`run-${at}`, "completed", at), result: 1, ended_at: null, update: state ? { state } : null,
  }));
  // Its run is still going, so nothing waits yet.
  jobs.push({ ...job("now", "investigating", 9), result: 1, update: { state: "held" } });
  const section = mount({ dispatcher: status({ interactive_jobs: jobs }) });
  assert.deepEqual(jobs.map(({ assignment_id: id }) => section.text(`job-${id}`).split("Claude ")[1].trim()),
    ["updated", "left as it was", "not applied", "not applied", "not applied", "proposal", "proposal"]);
});

// spec: Triage runs
test("a run that is over opens to be read in a terminal of its own", async () => {
  const jobs = [{ ...job("kept", "completed"), result: 1 }, job("bad", "failed")];
  let answer = { code: 0, stdout: '{"address":"t7"}', stderr: "" };
  const section = mount({ dispatcher: status({ interactive_jobs: jobs }), runsOpen: true, run: async () => answer });
  await section.press("job-kept");
  await section.press("job-bad");
  const read = (id) => ["hc", "run", "--bg", "--json", "--no-notify", "--rm", "agent-dispatcher", "triage-result", id, "--read"];
  assert.deepEqual(section.calls, [read("kept"), read("bad")]);
  assert.deepEqual(section.opened, Array(2).fill({ command: "agent.focus", args: { terminal: "t7" } }));
  answer = { code: 1, stdout: "", stderr: "hc: no core" };
  await section.press("job-kept");
  assert.equal(section.opened.length, 2);
  assert.match(section.text("dispatcher-outcome"), /hc: no core/);
});

// spec: Operate one investigation in Herdr
test("the panel opens Dispatcher for review and targets Stop by assignment", async () => {
  const active = { ...job("a", "investigating"), address: "t9", child: "pi-test", held: 1 };
  const section = mount({ dispatcher: status({ interactive_jobs: [active, job("b", "investigating")] }),
    queue: { queue: { workspace: "/plans" } },
    run: async () => ({ code: 0, stdout: '{"address":"t7"}', stderr: "" }) });
  await section.press("triage-console");
  assert.deepEqual(section.calls[0], ["hc", "run", "--bg", "--json", "--no-notify", "--cwd", "/plans", "agent-dispatcher", "tui"]);
  assert.equal(section.opened.length, 1);
  await section.press("stop-a");
  assert.deepEqual(section.calls.slice(1), [["agent-dispatcher", "triage-stop", "a"]]);
});
