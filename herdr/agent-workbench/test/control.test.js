import test from "node:test";
import assert from "node:assert/strict";
import * as model from "../model.js";
import { workersOf, liveTerminals } from "../model.js";

// Terminals as Herdr's terminals() lists them. Herdr's own name for a terminal need not be the ledger's.
const TERMINALS = [
  { address: "t9a", state: "live", name: "Claude Code", status: "working", program: { agent: "claude" } },
  { address: "t9b", state: "live", name: "Claude Code", status: "done", program: { agent: "claude" } },
  // a terminal that merely carries the ledger's name for T1, at another address
  { address: "t77", state: "live", name: "alpha-t1", status: "working", program: { agent: "claude" } },
];

test("S10 a ticket names its worker and reviewer by the ledger's name, live only at their exact address, Open when live", () => {
  const live = liveTerminals(TERMINALS, null);
  const ticket = {
    id: "T2",
    agents: [
      { name: "alpha-t2", role: "worker", address: "t9a" },
      { name: "alpha-t2-review", role: "reviewer", address: "t9b" },
    ],
  };
  const [worker, reviewer] = workersOf(ticket.agents, live);
  assert.deepEqual({ name: worker.name, role: worker.role, state: worker.state, status: worker.status },
    { name: "alpha-t2", role: "worker", state: "live", status: "working" });
  assert.deepEqual(worker.open, { command: "agent.focus", args: { terminal: "t9a" } });
  assert.deepEqual({ name: reviewer.name, role: reviewer.role, state: reviewer.state, status: reviewer.status },
    { name: "alpha-t2-review", role: "reviewer", state: "live", status: "done" });
  assert.deepEqual(reviewer.open, { command: "agent.focus", args: { terminal: "t9b" } });
});

test("S10 an agent whose address is gone is not live even when a terminal elsewhere has its name, and one with no address is unknown", () => {
  const live = liveTerminals(TERMINALS, null);
  const [gone] = workersOf([{ name: "alpha-t1", role: "worker", address: "t9c" }], live);
  assert.equal(gone.state, "not live");
  assert.equal(gone.word, "not live");
  assert.equal(gone.status, null);
  assert.equal(gone.open, null);
  const [unbound] = workersOf([{ name: "alpha-t4", role: "worker", address: null }], live);
  assert.equal(unbound.state, "unknown");
  assert.equal(unbound.open, null);
});

test("S10 without Herdr's terminals every agent is unknown, never not live", () => {
  const [w] = workersOf([{ name: "alpha-t2", role: "worker", address: "t9a" }], null);
  assert.equal(w.state, "unknown");
  assert.equal(w.open, null);
});

test("S11 the Runtime section is gone from the mod", () => {
  assert.equal(typeof model.runtimeAgents, "undefined");
  assert.equal(typeof model.runtimeNote, "undefined");
});
test("S10 an answer that carries no agents has no worker rows", () => {
  const live = liveTerminals(TERMINALS, null);
  assert.deepEqual(workersOf([], live), []);
  assert.deepEqual(workersOf(undefined, live), []);
});
