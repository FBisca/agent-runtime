import test from "node:test";
import assert from "node:assert/strict";
import { openedPlan, liveTerminals } from "../model.js";
import { GH, HOME_NOW, HOME_TERMINALS, LISTED, DETAIL } from "./fixtures.js";

const at = (over = {}) => ({ project: "repo", live: liveTerminals(HOME_TERMINALS, null), now: HOME_NOW, ...over });

// spec: Mod plans and tickets
test("S40 plan lists its tickets in the order the command printed, each with its id, state and what it delivers", () => {
  const { tickets } = openedPlan(LISTED, DETAIL, at());
  assert.deepEqual(tickets.map((t) => [t.id, t.look.word, t.delivers]), [
    ["T3", "to do", "three"],
    ["T1", "complete", "`one`, over two lines".replace(/`/g, "")],
    ["T2", "in progress", "two"],
  ]);
  assert.equal(openedPlan(LISTED, null, at()).tickets, null, "no tickets are drawn before the plan is read");
});

test("S40 plan shows its live workers with Herdr's status and Open, and no others", () => {
  assert.deepEqual(openedPlan(LISTED, DETAIL, at()).workers.map((w) => [w.name, w.status, w.open.args.terminal]), [
    ["alpha-t2", "working", "t9a"],
  ]);
  assert.deepEqual(openedPlan(LISTED, DETAIL, at({ live: null })).workers, []);
});

// spec: Mod plans and tickets
test("S41 plan rows each pull request to merge and opens only an https GitHub pull request URL", () => {
  const prs = [GH(1), "http://github.com/acme/repo/pull/2", "https://example.invalid/pull/3", null];
  const listed = { ...LISTED, awaiting_merge: prs.map((pr, i) => ({ ticket: `T${i + 1}`, pr })) };
  assert.deepEqual(openedPlan(listed, DETAIL, at()).merges.map((m) => [m.ticket, m.linkText, m.link]), [
    ["T1", "#1", GH(1)],
    ["T2", "#2", null],
    ["T3", "#3", null],
    ["T4", null, null],
  ]);
  for (const bad of [
    "http://github.com/a/b/pull/1", "https://github.com.evil/a/b/pull/1", "https://user@github.com/a/b/pull/1",
    "https://github.com/../b/pull/1", "https://github.com/a/../pull/1", "https://github.com/a/b/issues/1",
    "https://github.com/a/b/pull/1?x=1", "https://github.com/a/b/pull/1/files", "https://github.com/a/b/pull/1#x",
    "https://github.com/a/b/pull/1\n", "javascript:alert(1)", "file:///etc", undefined, 7,
  ]) {
    const [row] = openedPlan({ ...LISTED, awaiting_merge: [{ ticket: "T1", pr: bad }] }, DETAIL, at()).merges;
    assert.equal(row.link, null, String(bad));
  }
});

// spec: Plan header
test("S57 plan's line carries its project, state, tickets done of total and last activity", () => {
  const head = openedPlan(LISTED, DETAIL, at());
  assert.deepEqual([head.title, head.line], ["alpha", "repo · running · 1/3 done · active 3m ago"]);
  assert.equal(openedPlan(LISTED, null, at()).line, head.line, "the listing says it before the plan is read");
});

test("S57 plan's line says unknown for what the listing does not carry", () => {
  const bare = { ...LISTED, state: null, tickets: null, last_activity: null };
  assert.equal(openedPlan(bare, null, at()).line, "repo · unknown · tickets unknown · activity unknown");
});

// spec: Plan running line
test("each started ticket shows its time until it was done, and one not started what it comes after", () => {
  const before = (minutes) => new Date(HOME_NOW - minutes * 60000).toISOString();
  const attempt = (begun, end) => ({ started_at: before(begun), finished_at: end === null ? null : before(end) });
  const ticket = (id, state, attempts, blocked_by = []) => ({ id, state, attempts, blocked_by, delivers: id });
  const detail = { ...DETAIL, tickets: [
    // Its second attempt goes on: the time is the ticket's, not the attempt's.
    ticket("T1", "IN PROGRESS", [attempt(21, 10), attempt(9, null)]),
    ticket("T2", "COMPLETE", [attempt(100, 90), attempt(89, 36)]),
    ticket("T3", "TO-DO", [], ["T1", "T2"]),
    ticket("T4", "TO-DO", [], ["T2"]),
    ticket("T5", "COMPLETE", [attempt(100, null)]),
  ] };
  assert.deepEqual(openedPlan(LISTED, detail, at()).tickets.map((t) => [t.id, t.time, t.after]), [
    ["T1", "21m", null], ["T2", "1h 04m", null], ["T3", "", "after T1"], ["T4", "", null], ["T5", "", null],
  ]);
});
