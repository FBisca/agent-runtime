import test from "node:test";
import assert from "node:assert/strict";
import { workersOf, liveTerminals } from "../model.js";

// A terminal as Herdr's terminals() describes it: address, state, parent, status, program. Local addresses are bare.
const term = (address, extra = {}) => ({
  address, state: "live", name: "agent " + address, parent: null, status: "working", cwd: "/work/agent-runtime",
  program: { key: "claude", name: "Claude Code", agent: true, shell: false }, ...extra,
});

const view = (addresses, live) =>
  workersOf(addresses.map((address, i) => ({ name: `alpha-t${i + 1}`, role: "worker", address })), live);

const local = (terminals) => liveTerminals(terminals, null);

test("S16 a worker whose address is a live terminal offers Open, which focuses that terminal", () => {
  const [a] = view(["t7"], local([term("t7"), term("t8")]));
  assert.equal(a.state, "live");
  assert.deepEqual(a.open, { command: "agent.focus", args: { terminal: "t7" } });
});

test("S16 a null address is unknown and offers no Open, whatever terminals are live", () => {
  const [a] = view([null], local([term("t7")]));
  assert.equal(a.state, "unknown");
  assert.equal(a.open, null);
  assert.match(a.word, /unknown/);
});

test("S16 an address that is no longer live, or no longer there, is not live and offers no Open", () => {
  const [ended, gone] = view(["t7", "t9"], local([term("t7", { state: "ended" })]));
  assert.equal(ended.state, "not live");
  assert.equal(ended.open, null);
  assert.equal(gone.state, "not live");
  assert.equal(gone.open, null);
});

test("S16 a remote space never joins a worker to a terminal: unknown, no Open, even for a bare address that is live here", () => {
  const live = liveTerminals([term("t7"), term("box/t7")], "box");
  const [a] = view(["t7"], live);
  assert.equal(a.state, "unknown");
  assert.equal(a.open, null);
});

test("S16 an answer read while terminals() is not available shows unknown, never not live", () => {
  const [a] = view(["t7"], undefined);
  assert.equal(a.state, "unknown");
  assert.equal(a.open, null);
});

test("S16 an address is matched exactly: t7 is not t70, and a name is never an address", () => {
  const [a] = view(["t7"], local([term("t70"), term("x", { name: "t7" })]));
  assert.equal(a.state, "not live");
});
