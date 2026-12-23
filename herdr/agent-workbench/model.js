// The mod's pure logic: reads an answer of `agent-orchestrator workbench ... --json` and turns it into what the
// views draw. Nothing here touches Herdr, the clock or the machine, so `node --test` runs it. The order and nulls are the orchestrator's (the mod renders, it does not recompute them); what is decided here is
// how an answer, or the lack of one, reads.

// ---- reading an answer --------------------------------------------------------------------------------------

const WAY_OUT = {
  failed: "Run the command in this folder to see the error: agent-orchestrator workbench plans --json",
  timeout: "The command took too long. Run it in this folder to see why, then refresh with ↻",
  not_started:
    "agent-orchestrator did not start: install it (sh install.sh) and make sure it is on the PATH Herdr runs with",
  no_json: "The command printed something that is not a workbench answer: update agent-orchestrator, then refresh with ↻",
};

const failure = (kind, message, wayOut) => ({ ok: false, error: { kind, message, wayOut: wayOut || WAY_OUT[kind] } });

const firstLine = (text) => (String(text ?? "").split("\n").map((l) => l.trim()).find(Boolean) ?? "").slice(0, 240);

/** What a run of the workbench command amounts to. `result` is exec's `{code, stdout, stderr}`, or `{thrown}` with the
 *  message of the rejection (it could not start, timed out, the machine was unreachable). `shaped` says whether
 *  the JSON is the answer of this command. */
function read(result, shaped, ways = WAY_OUT) {
  if (result.thrown !== undefined) {
    const kind = /time(d)?[ -]?out/i.test(result.thrown) ? "timeout" : "not_started";
    return failure(kind, firstLine(result.thrown) || kind, ways[kind]);
  }
  const parse = (text) => {
    try {
      return JSON.parse(String(text ?? "").trim());
    } catch {
      return undefined;
    }
  };
  const isRefusal = (v) => Boolean(v && typeof v === "object" && v.error && typeof v.error === "object");
  const value = parse(result.stdout);
  // The orchestrator prints a refusal as one JSON object on stderr with stdout empty; read it from either stream.
  const refused = isRefusal(value) ? value : result.code !== 0 ? parse(result.stderr) : undefined;
  if (isRefusal(refused)) {
    const { kind, message, way_out: wayOut } = refused.error;
    return failure(kind || "failed", String(message ?? kind ?? "the command refused"), wayOut || ways[kind || "failed"]);
  }
  if (value === undefined) {
    if (result.code !== 0) return failure("failed", firstLine(result.stderr) || "exit status " + result.code, ways.failed);
    return failure("no_json", "the command printed no JSON", ways.no_json);
  }
  if (result.code !== 0) return failure("failed", firstLine(result.stderr) || "exit status " + result.code, ways.failed);
  if (!value || typeof value !== "object" || !shaped(value)) {
    return failure("no_json", "the JSON is not a workbench answer", ways.no_json);
  }
  return { ok: true, value };
}

export const readPlans = (result) => read(result, (v) => Array.isArray(v.plans));
export const readPlan = (result) => read(result, (v) => Array.isArray(v.tickets));

const TITLE = {
  no_plans: "No plans",
  not_a_repo: "Not a repository",
  ambiguous: "Several plan directories",
  invalid_plan: "This plan does not load",
  no_snapshot: "The approved plan is missing",
  no_such_plan: "No such plan",
  legacy_plan: "A legacy plan has no ticket graph",
  failed: "The workbench command failed",
  timeout: "The workbench command timed out",
  not_started: "The workbench command did not start",
  no_json: "The workbench command printed no answer",
};

/** An error as the mod shows it, in the place it belongs to: `{plan: name}` or `{project: name}`. */
export function notice(error, scope) {
  const plan = scope.plan !== undefined;
  const empty = error.kind === "no_plans";
  return {
    scope: { kind: plan ? "plan" : "project", name: plan ? scope.plan : scope.project },
    kind: error.kind,
    title: TITLE[error.kind] ?? "The workbench cannot show this",
    message: error.message,
    wayOut: empty ? "Write one with /start-planning, and it shows here." : error.wayOut,
    tone: empty ? "muted" : "blocked",
  };
}

// ---- states -------------------------------------------------------------------------------------------------

const norm = (state) => String(state ?? "").toUpperCase().replace(/[-_\s]+/g, " ").trim();

const LOOKS = {
  COMPLETE: { key: "done", word: "complete", glyph: "✓", tone: "done" },
  RELEASED: { key: "done", word: "released", glyph: "✓", tone: "done" },
  "IN PROGRESS": { key: "working", word: "in progress", glyph: "◉", tone: "working" },
  BLOCKED: { key: "blocked", word: "blocked", glyph: "✕", tone: "blocked" },
  "TO DO": { key: "todo", word: "to do", glyph: "○", tone: "muted" },
};

/** How a ticket's state reads. A state the mod does not know is shown as its own text, never mapped to a known one. */
export function stateLook(state) {
  const known = LOOKS[norm(state)];
  if (known) return known;
  return { key: "unknown", word: state ? String(state).toLowerCase() : "unknown", glyph: "·", tone: "muted" };
}

const PLAN_TONE = { RUNNING: "working", APPROVED: "working", INTEGRATING: "working", ACCEPTED: "done", BLOCKED: "blocked" };

/** A plan's state: its own word (unknown ones pass through) and a tone. */
export const planState = (state) => ({ word: state ?? "unknown", tone: PLAN_TONE[norm(state)] ?? "muted" });

/** Ticket counts by state as a bar's numbers, or null when nothing measured them. */
export function progressOf(counts) {
  if (!counts || typeof counts.total !== "number") return null;
  const out = { done: 0, working: 0, blocked: 0, total: counts.total };
  for (const [state, n] of Object.entries(counts.by_state ?? {})) {
    const key = stateLook(state).key;
    if (key in out) out[key] += n;
  }
  return out;
}

// ---- the plan list ------------------------------------------------------------------------------------------

/** The plans as rows, in the order the command printed them (active before older, newest activity first: the
 *  orchestrator's order, not recomputed here). A Markdown plan is `legacy` and has no graph to open; a plan that did
 *  not load keeps its error and no progress. `group` is null when the answer does not say. */
export function planRows(plans) {
  return (plans ?? []).map((p) => ({
    path: p.path,
    slug: p.slug,
    format: p.format,
    legacy: Boolean(p.legacy),
    state: p.state ?? null,
    group: p.group ?? null,
    look: planState(p.state),
    progress: progressOf(p.tickets),
    error: p.error ?? null,
    selectable: p.format === "yaml" && !p.legacy,
  }));
}

/** The older line's words: collapsed until the person opens it. */
export const olderLabel = (count, open) => `${count} older ${open ? "▾" : "▸"}`;

// The CLI also reports plan and driver notices. Only requests for an answer belong in the person's inbox.
/** @type {Map<string, (ticket: string) => {glyph: string, title: string, wayOut: string}>} */
const ANSWER_REQUESTS = new Map([
  ["needs_you", (t) => ({ glyph: "?", title: `${t} needs you`, wayOut: `Open ${t}'s worker and answer in its terminal` })],
  ["lead_pending", (t) => ({ glyph: "⚑", title: `${t} waits on its Lead`, wayOut: `Answer ${t}'s Lead escalation in its terminal` })],
]);

const needsItem = (item, rows) => {
  const describe = ANSWER_REQUESTS.get(item.kind);
  if (!describe) return [];
  return [{
    plan: item.plan,
    ticket: item.ticket ?? null,
    kind: item.kind,
    path: rows.find((r) => r.slug === item.plan && r.selectable)?.path ?? null,
    action: "Answer",
    ...describe(item.ticket ?? "a ticket"),
  }];
};

/** Needs me, the active plans and the older ones as rows, from a plans answer. `olderLine(open)` is null when no plan
 *  is older, else its label and the rows it lists (none while collapsed). An answer that carries no `group` has nothing
 *  to fold away, so every plan is listed active. */
export function planSections(answer) {
  const rows = planRows(answer?.plans);
  const older = rows.filter((r) => r.group === "older");
  const active = rows.filter((r) => r.group !== "older");
  const needsMe = (Array.isArray(answer?.needs_me) ? answer.needs_me : []).flatMap((i) => needsItem(i, rows));
  const olderLine = (open) => (older.length ? { label: olderLabel(older.length, open), rows: open ? older : [] } : null);
  return { needsMe, active, older, olderLine };
}

export const summaryOf = (delivers) => String(delivers ?? "").replace(/`/g, "").replace(/\s+/g, " ").trim();

const list = (v) => (Array.isArray(v) ? v : []);

// ---- live terminals --------------------------------------------------------------------------------------------

/** The command that takes a person to a terminal. It is data so a test can read it; the view runs it. */
export const openTerminal = (address) => ({ command: "agent.focus", args: { terminal: address } });

/** What `terminals()` says is live in the shown space's machine, or null when it was not asked. A worker's address
 *  is the one the runtime returned and it records no machine, so a space on another machine joins nothing. */
export function liveTerminals(terminals, machine) {
  if (!Array.isArray(terminals)) return null;
  const live = new Map();
  for (const t of terminals) if (t && t.state === "live" && typeof t.address === "string") live.set(t.address, t);
  return { machine: machine ?? null, live };
}

/** Where a worker's terminal stands. `live` is a terminal in `terminals()` at exactly its address; a null address, a
 *  remote space or no terminals() at all is `unknown` (we cannot tell), and only a local address that is not live is
 *  `not live`. Only `live` offers Open. */
function workerTerminal(address, live) {
  const unknown = (why) => ({ state: "unknown", word: "unknown", why, open: null });
  if (address === null || address === undefined) return unknown("the runtime returned no address for this worker");
  if (!live) return unknown("Herdr's terminals are not available");
  if (live.machine !== null) return unknown("this space is on another machine");
  if (live.live.has(address)) return { state: "live", word: "live", why: null, open: openTerminal(address) };
  return { state: "not live", word: "not live", why: "no live terminal has this address", open: null };
}

// ---- space scope: where the workbench runs its commands ---------------------------------------------------------

/** The folder the workbench queries for a space: the live cwd of its first terminal, not the space's static start
 *  folder. Herdr names an unnamed space for where its first terminal is now (SpaceInfo.name), so a terminal that cd'd
 *  into another repo makes the start folder wrong: the workbench would label one repo and query another (the rastro-ai
 *  label over investing-portfolio's empty plans). `panes` is Herdr's local panes(); a remote space's terminals are not
 *  in it, so a remote space keeps its start folder. Null space yields null. */
export function spaceScope(space, panes) {
  if (!space) return null;
  const machine = space.machine ?? null;
  const folder = (machine === null ? firstTerminalFolder(space, panes) : null) ?? space.folder;
  return { folder, machine };
}

/** The first terminal's live cwd: the first terminal pane of the space's first tab. A mod pane (terminal null) is not
 *  a terminal; a pane whose tab is not this space's belongs to another space. Null when no terminal pane reports a cwd. */
function firstTerminalFolder(space, panes) {
  if (!Array.isArray(panes) || !Array.isArray(space.tabs)) return null;
  const rank = new Map(space.tabs.map((t) => [t.id, t.index ?? 0]));
  let best = null;
  for (const p of panes) {
    if (!p || p.terminal == null || typeof p.cwd !== "string" || !p.cwd) continue;
    const r = rank.get(p.tab);
    if (r === undefined) continue;
    if (best === null || r < best.rank) best = { rank: r, cwd: p.cwd };
  }
  return best ? best.cwd : null;
}

/** An agent as a row names it: the ledger's name and role, and where its terminal stands. The terminal is joined by the
 *  address the ledger recorded and nothing else, never by a name (a terminal with the same name elsewhere is another
 *  agent). `status` is Herdr's, only for a live one; Open only for a live one. */
export function workersOf(agents, live) {
  return (Array.isArray(agents) ? agents : []).map((a) => {
    const terminal = workerTerminal(a.address ?? null, live);
    return {
      name: a.name,
      role: a.role ?? null,
      ticket: a.ticket ?? null,
      address: a.address ?? null,
      state: terminal.state,
      word: terminal.word,
      status: terminal.state === "live" ? (live.live.get(a.address)?.status ?? null) : null,
      open: terminal.open,
    };
  });
}

// ---- home: Needs me, the active plans with their workers, the PRs to merge, the older line ---------------------

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
// This runtime has no Intl: a day is worded by hand, in UTC like every day the CLI returns.
const dayName = (ms) => { const d = new Date(ms); return `${WEEKDAYS[d.getUTCDay()]} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`; };

/** When a thing happened, read against `end`: `5m ago`, `3h ago`, then the day. */
export function relativeTime(iso, end) {
  const at = Date.parse(iso ?? "");
  if (!Number.isFinite(at)) return null;
  const to = Date.parse(end ?? "");
  if (!Number.isFinite(to)) return dayName(at);
  const seconds = (to - at) / 1000;
  if (seconds < 3600) return `${Math.max(1, Math.floor(seconds / 60))}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return dayName(at);
}

/** The URL of a GitHub pull request, only when it is exactly `https://github.com/<owner>/<repo>/pull/<n>`: the one thing
 *  a chip opens. Anything else is shown and never opened. */
export function prLink(url) {
  if (typeof url !== "string") return null;
  const match = /^https:\/\/github\.com\/([A-Za-z0-9][A-Za-z0-9-]*)\/([A-Za-z0-9._-]+)\/pull\/[0-9]+$/.exec(url);
  return match && match[2] !== "." && match[2] !== ".." ? url : null;
}

/** How a PR reads: `#n` from the URL's number, and the link only when `prLink` accepts it. */
function prOf(pr) {
  if (typeof pr !== "string" || !pr) return { link: null, linkText: null };
  const number = /\/pull\/([0-9]+)\/?$/.exec(pr)?.[1];
  return { link: prLink(pr), linkText: number ? `#${number}` : pr.slice(0, 24) };
}

const mergesOf = (listed) => list(listed?.awaiting_merge).map((m) => ({ ticket: m.ticket, ...prOf(m.pr) }));

/** Needs me as one row per plan, in the order each plan first appears, each holding that plan's items in order. */
function needsRows(items) {
  const rows = [];
  for (const item of items) {
    let row = rows.find((r) => r.plan === item.plan);
    if (!row) rows.push((row = { plan: item.plan, path: item.path, items: [] }));
    row.items.push({
      ticket: item.ticket, kind: item.kind, glyph: item.glyph, action: item.action, title: item.title, wayOut: item.wayOut,
    });
  }
  return rows;
}

/** How recently a plan moved: `active 3m ago`, `active 3h ago`, then `last active <day>`; null when it has no time. */
function recencyOf(iso, now) {
  const when = relativeTime(iso, new Date(now).toISOString());
  if (when === null) return null;
  return when.endsWith(" ago") ? `active ${when}` : `last active ${when}`;
}

/** What the mod opens on. `plans` is the command's answer, `live` is `liveTerminals(...)` and `now` the clock (ms) a
 *  plan's recency reads against. Workers are joined to Herdr's terminals only at their exact address; a plan lists its
 *  live ones and counts the others. */
export function homeView(plans, live = null, now = Date.now()) {
  const sections = planSections(plans);
  const byPlan = new Map(list(plans?.plans).map((p) => [p.slug, p]));
  const plan = (row) => {
    const raw = byPlan.get(row.slug);
    const workers = workersOf(raw?.agents, live);
    return {
      ...row,
      workers,
      live: workers.filter((w) => w.state === "live"),
      idle: workers.filter((w) => w.state !== "live").length,
      recency: recencyOf(raw?.last_activity, now),
      prs: mergesOf(raw),
    };
  };
  return {
    needs: needsRows(sections.needsMe),
    active: sections.active.map(plan),
    older: { count: sections.older.length, rows: sections.older.map(plan) },
  };
}

// ---- an open plan: where it stands, its live workers, its pull requests to merge and every ticket ----------------

/** `listed` is the plan's entry in the plans answer and `detail` its own `workbench plan` answer, null until it is read
 *  (the tickets are null too: none are drawn from a guess). The header line, the workers and the pull requests are the
 *  listing's; the tickets are the detail's, in the order the command printed them. */
export function openedPlan(listed, detail, { project, live = null, now = Date.now() }) {
  const progress = progressOf(listed.tickets);
  const line = [
    project,
    listed.state ? String(listed.state).toLowerCase() : "unknown",
    progress ? `${progress.done}/${progress.total} done` : "tickets unknown",
    recencyOf(listed.last_activity, now) ?? "activity unknown",
  ].join(" · ");
  return {
    title: listed.slug,
    line,
    workers: workersOf(listed.agents, live).filter((w) => w.state === "live"),
    merges: mergesOf(listed),
    tickets: detail && detail.tickets.map((t) => ({ id: t.id, look: stateLook(t.state), delivers: summaryOf(t.delivers) })),
  };
}

// ---- navigation ---------------------------------------------------------------------------------------------

/** Where the mod opens: on home. There is no plan picker. */
export const initialNav = () => ({ screen: "home" });

/** A plan opens over home; back returns to it. An action the mod does not know changes nothing. */
export function navigate(nav, action) {
  switch (action?.type) {
    case "plan": return { screen: "plan", path: action.path };
    case "open":
    case "back": return initialNav();
    default: return nav;
  }
}

// ---- the tab bar's Workbench button -------------------------------------------------------------------------

// Herdr's own tabs mod draws a button for Files and Changes only, so the workbench layout puts this mod beside it
// (props `{ toggle: true }`) to open and close the side panel on the workbench the same way theirs do.
export const WORKBENCH_PANEL = "workbench";
const HERDR_PANELS = ["files", "changes"];

function findNode(node, id) {
  if (node?.id === id) return node;
  for (const child of node?.children ?? []) {
    const found = findNode(child, id);
    if (found) return found;
  }
  return null;
}

/** Whether the panel shows the workbench, or null when the layout has no panel holding it. */
function showingWorkbench(root) {
  const panel = findNode(root, "panel"), body = findNode(root, "panel-body");
  if (!panel || !(body?.children ?? []).some((c) => c.id === WORKBENCH_PANEL)) return null;
  return { on: !panel.hidden && body.active === WORKBENCH_PANEL };
}

/** The button's state and the Herdr commands a click runs, or null when the layout has no panel holding the workbench. */
export function panelToggle(root) {
  const shown = showingWorkbench(root);
  if (!shown) return null;
  const { on } = shown;
  const commands = on
    ? [["layout.hide", { id: "panel" }]]
    : [["layout.select", { stack: "panel-body", child: WORKBENCH_PANEL }], ["layout.show", { id: "panel" }]];
  return { on, commands };
}

// Herdr's tabs mod restores each space's panel only when it is in `workspace.panels` and hides it otherwise, so a
// workbench missing from that list closes on every space switch and on launch.
/** The panel list with the workbench added after the person's own, or null when it is already there. */
export function panelsWith(panels) {
  const list = Array.isArray(panels) ? panels : HERDR_PANELS;
  return list.includes(WORKBENCH_PANEL) ? null : [...list, WORKBENCH_PANEL];
}
