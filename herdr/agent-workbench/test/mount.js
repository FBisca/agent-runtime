// The mod mounted as Herdr mounts it, under `node --test`. Herdr's UI modules do not exist there, so elements are
// stand-ins that keep their id, children and click, and `herdr` is one host the test drives: its commands, live
// terminals, spaces, timers and ledger watcher.
import assert from "node:assert/strict";
import { register } from "node:module";

const HOST = ["spaces", "panes", "exec", "watchFolder", "home", "theme", "terminals", "run", "layout", "props", "shared", "setShared", "checking"];

const STUBS = {
  "gpui-kit": `
    export class View {}
    function element(tag) {
      const node = { tag, id: null, kids: [], click: null, path: null, frames: null, at: {} };
      const self = new Proxy({}, {
        get(_, method) {
          if (method === "node") return node;
          return (...args) => {
            if (method === "id") node.id = args[0];
            if (method === "child") node.kids.push(args[0]);
            if (method === "children") node.kids.push(...args[0]);
            if (method === "on_click") node.click = args[0];
            if (method === "frames") node.frames = args[0];
            if (method === "left" || method === "top") node.at[method] = args[0];
            if (method === "when") return args[0] ? args[1](self) : self;
            return self;
          };
        },
      });
      return self;
    }
    export const div = () => element("div");
    export const svg = (path) => { const icon = element("svg"); icon.node.path = path; return icon; };`,
  "gpui-base": `export { div as h_flex, div as v_flex } from "gpui-kit";`,
  herdr: HOST.map((name) => `export const ${name} = (...args) => globalThis.herdr.${name}(...args);`).join("\n"),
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
const { default: Workbench } = await import("../main.js");

export const tick = async () => {
  for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setImmediate(resolve));
};

const space = (id, name, folder) => ({ id, name, folder, machine: null, active: true, tabs: [] });

/**
 * Mount one copy of the mod. `answers` gives each command's result by its first word (`overview`, `queue`, and `plan`
 * for `workbench plan`): an exec result, or a function of the call returning one or a promise of one. `shared` is what
 * Herdr keeps between restarts.
 */
export async function mount({ answers = {}, terminals = [], props = null, layout = null, checking = false, shared = new Map() } = {}) {
  const calls = [];
  const runs = [];
  const timers = [];
  let watching = null;
  const host = {
    spaces: [space("w1", "first", "/work/first")],
    terminals,
    layout,
  };
  globalThis.herdr = {
    spaces: () => host.spaces,
    panes: () => [],
    home: () => "/home/operator",
    theme: () => new Proxy({}, { get: (_, name) => name }),
    terminals: () => host.terminals,
    layout: () => host.layout,
    props: () => props,
    checking: () => checking,
    shared: (key) => shared.get(key),
    setShared: (key, value) => { shared.set(key, value); },
    run: (command, args) => { runs.push([command, args]); },
    watchFolder: () => new Promise((resolve) => { watching = resolve; }),
    exec: async (command, args, options) => {
      calls.push({ command, args, options });
      const key = args[0] === "workbench" ? args[1] : args[0];
      const answer = answers[key] ?? { code: 0, stdout: "", stderr: "" };
      return typeof answer === "function" ? answer({ command, args, options }) : answer;
    },
  };
  const cx = {
    notify() {},
    spawn: (body) => body(cx),
    timer: { every: (ms, body) => timers.push({ ms, body }) },
    new: (Class, input) => {
      const view = new Class(input);
      view.init?.(input, cx);
      return { view, set_props: (next) => view.update?.(next) };
    },
  };
  const view = new Workbench();
  view.init(props ?? undefined, cx);

  // A nested view is drawn where its entity sits.
  const resolve = (child) => (typeof child !== "object" ? child : child.node ? child : child.view.render(cx));
  const textOf = (child) => {
    const element = resolve(child);
    return typeof element !== "object" ? String(element) : element.node.kids.map(textOf).filter(Boolean).join(" ");
  };
  const walk = (child) => {
    const element = resolve(child);
    return typeof element !== "object" ? [] : [element.node, ...element.node.kids.flatMap(walk)];
  };
  const nodes = () => walk(view.render(cx));
  const find = (id) => nodes().find((node) => node.id === id);
  const inside = (node) => node.kids.map(textOf).filter(Boolean).join(" ");
  await tick();
  return {
    host,
    runs,
    nodes,
    /** The calls of one command, by the same key as `answers`. */
    calls: (key) => calls.filter(({ args }) => (args[0] === "workbench" ? args[1] : args[0]) === key),
    commands: () => calls.map(({ command, args }) => [command, ...args]),
    /** The text of the whole view, or of the element with this id (null when it is not drawn). */
    text(id) {
      if (!id) return textOf(view.render(cx));
      const node = find(id);
      return node ? inside(node) : null;
    },
    /** The ids drawn, in drawing order. */
    ids: () => nodes().map((node) => node.id).filter(Boolean),
    /** Every control drawn, as its id and its text. */
    buttons: () => nodes().filter((node) => node.click).map((node) => [node.id, inside(node)]),
    async press(id) {
      const node = find(id);
      assert.ok(node?.click, `no control ${id} in: ${textOf(view.render(cx))}`);
      node.click({}, cx);
      await tick();
    },
    /** Fire every timer of this period. */
    async fire(ms) {
      for (const timer of timers.filter((t) => t.ms === ms)) timer.body(cx);
      await tick();
    },
    async ledgerChanged() {
      watching?.(["/home/operator/.local/state/orchestrate/repo/plan.json"]);
      await tick();
    },
    tick,
  };
}
