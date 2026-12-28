// The mod's pure logic: reads an answer of `agent-dispatcher overview|queue --json` or `agent-orchestrator workbench plan`
// and turns it into what the views draw. Nothing here touches Herdr, the clock or the machine, so `node --test` runs
// it. The order and nulls are the commands' (the mod renders, it does not recompute them); what is decided here is how
// an answer, or the lack of one, reads.

// ---- reading an answer --------------------------------------------------------------------------------------

const WAY_OUT = {
  failed: "Run the command in a terminal to see the error: agent-orchestrator workbench plan <plan> --json",
  timeout: "The command took too long. Run it in a terminal to see why, then refresh with ↻",
  not_started:
    "agent-orchestrator did not start: install it (sh install.sh) and make sure it is on the PATH Herdr runs with",
  no_json: "The command printed something that is not a workbench answer: update agent-orchestrator, then refresh with ↻",
};

/** The ways out of one `agent-dispatcher` read. */
const dispatcherWays = (verb) => {
  const run = `agent-dispatcher ${verb} --json`;
  return {
    failed: `Run \`${run}\` in a terminal to see the error, then refresh with ↻`,
    timeout: `The command took too long. Run \`${run}\` in a terminal to see why, then refresh with ↻`,
    not_started:
      "agent-dispatcher did not start: install it (packages/agent-dispatcher/README.md) and make sure it is on the PATH Herdr runs with",
    no_json: `\`${run}\` printed something the panel cannot read: update agent-dispatcher, then refresh with ↻`,
  };
};

const failure = (kind, message, wayOut) => ({ ok: false, error: { kind, message, wayOut: wayOut || WAY_OUT[kind] } });

const firstLine = (text) => (String(text ?? "").split("\n").map((l) => l.trim()).find(Boolean) ?? "").slice(0, 240);

// A command's own error line (`agent-x: why`) says more than what an argument parser prints above it.
const reasonLine = (text) => firstLine(String(text ?? "").split("\n").find((l) => /^agent-[a-z]+: /.test(l)) ?? text);

/** What a run of one of those commands amounts to. `result` is exec's `{code, stdout, stderr}`, or `{thrown}` with the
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
    if (result.code !== 0) return failure("failed", reasonLine(result.stderr) || "exit status " + result.code, ways.failed);
    return failure("no_json", "the command printed no JSON", ways.no_json);
  }
  if (result.code !== 0) return failure("failed", reasonLine(result.stderr) || "exit status " + result.code, ways.failed);
  if (!value || typeof value !== "object" || !shaped(value)) {
    return failure("no_json", "the JSON is not this command's answer", ways.no_json);
  }
  return { ok: true, value };
}

const isObject = (v) => Boolean(v) && typeof v === "object" && !Array.isArray(v);
const isOverview = (v) => isObject(v.dispatcher) && [v.needs_you, v.projects, v.errors].every(Array.isArray);

export const readOverview = (result) => read(result, isOverview, dispatcherWays("overview"));
export const readQueue = (result) => read(result, (v) => "queue" in v, dispatcherWays("queue"));
export const readPlan = (result) => read(result, (v) => Array.isArray(v.tickets));

const TITLE = {
  not_a_repo: "Not a repository",
  invalid_plan: "This plan does not load",
  no_snapshot: "The approved plan is missing",
  no_such_plan: "No such plan",
  legacy_plan: "A legacy plan has no ticket graph",
  failed: "The command failed",
  timeout: "The command timed out",
  not_started: "The command did not start",
  no_json: "The command printed no answer",
};

/** An error as the mod shows it, in the place it belongs to: `{plan: name}`, or the whole panel. */
export function notice(error, scope = {}) {
  return {
    scope: scope.plan !== undefined ? { kind: "plan", name: scope.plan } : { kind: "panel", name: "overview" },
    kind: error.kind,
    title: TITLE[error.kind] ?? "The workbench cannot show this",
    message: error.message,
    wayOut: error.wayOut,
    tone: "blocked",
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

// ---- a plan as a row ----------------------------------------------------------------------------------------

/** A plan's entry as a row. A Markdown plan is `legacy` and has no graph to open; a plan that did not load keeps its
 *  error and no progress. */
export function planRow(p) {
  return {
    path: p.path,
    slug: p.slug,
    state: p.state ?? null,
    look: planState(p.state),
    progress: progressOf(p.tickets),
    error: p.error ?? null,
    selectable: p.format === "yaml" && !p.legacy,
  };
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
      step: a.step ?? null,
      since: a.since ?? null,
      open: terminal.open,
    };
  });
}

// ---- time and pull requests ---------------------------------------------------------------------------------

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
// This runtime has no Intl: a day is worded by hand, in UTC like every day the CLI returns.
const dayName = (ms) => { const d = new Date(ms); return `${WEEKDAYS[d.getUTCDay()]} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`; };

/** The weekday and time of a moment (ms) on the operator's own clock. */
export function weekTime(ms) {
  const at = new Date(ms);
  const two = (n) => String(n).padStart(2, "0");
  return `${WEEKDAYS[at.getDay()]} ${two(at.getHours())}:${two(at.getMinutes())}`;
}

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

/** How long from `since` to `until` (ms), in at most two units; empty for a moment nothing recorded. */
export function lasted(since, until) {
  const at = Date.parse(since ?? "");
  return Number.isFinite(at) ? spelled(until - at) : "";
}

/** A length of time (ms) in at most two units. */
export function spelled(ms) {
  const minutes = Math.max(0, Math.floor(ms / 60000));
  if (minutes < 60) return minutes ? `${minutes}m` : "<1m";
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ${String(minutes % 60).padStart(2, "0")}m`;
  return `${Math.floor(hours / 24)}d ${hours % 24}h`;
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

/** How recently a plan moved: `active 3m ago`, `active 3h ago`, then `last active <day>`; null when it has no time. */
function recencyOf(iso, now) {
  const when = relativeTime(iso, new Date(now).toISOString());
  if (when === null) return null;
  return when.endsWith(" ago") ? `active ${when}` : `last active ${when}`;
}

// ---- home: what needs the operator and every project's plans ------------------------------------------------

// What each kind of `needs_you` item says in an answer without the dispatcher's own `word`.
const NEEDS = {
  needs_you: "asks you",
  lead_pending: "decision",
  driver_gone: "driver stopped",
  held_slot: "slot held, no live terminal",
  triage_approval: "approve start",
  triage_blocked: "blocked",
  triage_held: "approve result",
};
// What a lead that will not act left behind; the operator's own step has no such line.
const UNDONE = { lead_pending: "without answering", driver_gone: "without restarting it" };

// How a lead's state reads. Only one at work moves.
const LEADS = {
  working: { word: "lead working", tone: "lead", glyph: null, moves: true },
  idle: { word: "lead idle", tone: "muted", glyph: "◇", moves: false },
  stopped: { word: "lead stopped", tone: "blocked", glyph: "◇", moves: false },
  gone: { word: "lead gone", tone: "broken", glyph: "✕", moves: false },
};
const mergeWord = (n) => `${n} to merge`;

// How a live worker's state reads under its plan. One at work needs no word.
const RESTING = { word: "waiting", tone: "muted", glyph: "◇" };
const WORKERS = { working: { word: null, tone: "lead", glyph: null }, blocked: { word: "blocked", tone: "blocked", glyph: null }, done: RESTING, idle: RESTING };

/** The live workers of a driven plan, as its rows under the lead name them. */
const workerLines = (listed, live, now) => workersOf(listed.agents, live).filter((w) => w.state === "live").map((w) => ({
  name: w.name,
  does: [w.ticket, w.step].filter(Boolean).join(" "),
  ...(WORKERS[w.status] ?? { word: null, tone: "muted", glyph: null }),
  time: lasted(w.since, now),
  open: w.open,
}));

/** A driven plan's line: what its lead does, what is open, and the time since its first launch. Null for a plan that was
 *  never driven or is finished. Its live workers are counted where no rows name them, or no lead is known. */
export function runningLine(listed, needs, live, now, { counted = true } = {}) {
  if (!listed.started_at || listed.finished_at) return null;
  const working = workersOf(listed.agents, live).filter((w) => w.state === "live").length;
  const merges = list(listed.awaiting_merge).length;
  const kind = needs[0]?.kind;
  const lead = LEADS[listed.lead?.state] ?? null;
  const open = kind === "lead_pending" ? "decision open" : kind && (needs[0].word ?? NEEDS[kind] ?? kind);
  const yours = listed.tickets?.by_state?.["needs you"] ?? 0;
  const said = [
    open ?? (working && (counted || !lead) ? `${working} agent${working === 1 ? "" : "s"}` : null),
    yours && !open ? `${yours} step${yours === 1 ? "" : "s"} for you` : null,
    merges ? mergeWord(merges) : null,
  ].filter(Boolean).join(" · ");
  return { lead, said, time: lasted(listed.started_at, now) };
}

const needsOf = (overview, project, slug) => overview.needs_you.filter((n) => n.project === project && n.plan === slug);

// The states a person reads as what comes next.
const STATE_WORDS = { DRAFT: "needs approval", APPROVED: "ready to start" };

/** A plan's one word on home: its pull requests to merge, else its live workers, else its state. A driven plan has none:
 *  its running line says it. */
function standing(listed, row, live, running, needs) {
  const merges = list(listed.awaiting_merge).length;
  if (row.error) return { word: "error", tone: "broken" };
  if (running) return { word: null, tone: needs.length ? "blocked" : "lead" };
  if (merges) return { word: mergeWord(merges), tone: "blocked" };
  const working = workersOf(listed.agents, live).filter((w) => w.state === "live").length;
  if (working) return { word: `${working} live`, tone: "working" };
  return { word: STATE_WORDS[row.state] ?? String(row.state ?? "unknown").toLowerCase(), tone: "muted" };
}

/** `overview` is the command's answer and `live` is `liveTerminals(...)`. Projects, plans and needs keep the command's
 *  order. A plan is opened by its repository and its path together: a shared plans repository lists one file under
 *  several projects. */
export function homeView(overview, live = null, now = Date.now()) {
  const projects = overview.projects.map((project) => ({
    name: project.name,
    repo: project.repo,
    plans: project.plans.map((listed) => {
      const row = planRow(listed);
      const { done, total } = row.progress ?? {};
      const waiting = needsOf(overview, project.name, listed.slug);
      const running = runningLine(listed, waiting, live, now, { counted: false });
      return {
        ...row,
        ...standing(listed, row, live, running, waiting),
        running,
        workers: running ? workerLines(listed, live, now) : [],
        lead: listed.lead?.state ?? null,
        counts: row.progress ? `${done}/${total}` : null,
        open: row.selectable ? { repo: project.repo, path: listed.path } : null,
      };
    }),
  }));
  const needs = overview.needs_you.map((item) => {
    const project = projects.find((p) => p.name === item.project);
    const plan = project?.plans.find((p) => p.slug === item.plan);
    const left = { stopped: "The lead stopped", gone: "The lead's terminal closed" }[plan?.lead];
    return {
      name: item.plan ? [item.plan, item.ticket].filter(Boolean).join(" · ")
        : [item.project ?? "unknown repository", item.ticket].filter(Boolean).join(" "),
      word: [item.word ?? NEEDS[item.kind] ?? item.kind, lasted(item.since, now)].filter(Boolean).join(" "),
      why: left && UNDONE[item.kind] ? `${left} ${UNDONE[item.kind]}` : null,
      open: plan?.open ?? null,
    };
  });
  // An old checkout stays unreadable for months, so all of them take one line until it is opened.
  const unread = overview.errors.filter((e) => e.checkout).map((e) => `${e.checkout}: ${e.reason}`);
  const errors = overview.errors.filter((e) => !e.checkout).map((e) => `this machine: ${e.reason}`);
  return { needs, projects, errors, unread, unreadWord: `${unread.length} checkout${unread.length === 1 ? "" : "s"} can't be read` };
}

/** The listed plan the person opened, with its project's name and repository; null when it is no longer listed. */
export function listedPlan(overview, { repo, path }) {
  const project = overview.projects.find((p) => p.repo === repo);
  const plan = project?.plans.find((p) => p.path === path);
  return plan ? { plan, project: project.name, needs: needsOf(overview, project.name, plan.slug) } : null;
}

// ---- an open plan: where it stands, its live workers, its pull requests to merge and every ticket ----------------

/** A ticket's time from its first attempt until it is done, and what an unstarted one comes after. */
function ticketTime(ticket, done, now) {
  const attempts = list(ticket.attempts);
  if (!attempts.length) {
    const after = list(ticket.blocked_by).filter((id) => !done.has(id));
    return { time: "", after: stateLook(ticket.state).key === "todo" && after.length ? `after ${after.join(", ")}` : null };
  }
  const finished = Date.parse(attempts.at(-1).finished_at ?? "");
  const until = done.has(ticket.id) ? finished : now;
  // A finished ticket whose end nobody wrote down has no time, never a growing one.
  return { time: Number.isFinite(until) ? lasted(attempts[0].started_at, until) : "", after: null };
}

/** `listed` is the plan's entry in the plans answer and `detail` its own `workbench plan` answer, null until it is read
 *  (the tickets are null too: none are drawn from a guess). The header line, the workers and the pull requests are the
 *  listing's; the tickets are the detail's, in the order the command printed them. */
export function openedPlan(listed, detail, { project, live = null, now = Date.now(), needs = [] }) {
  const progress = progressOf(listed.tickets);
  const done = new Set(list(detail?.tickets).filter((t) => stateLook(t.state).key === "done").map((t) => t.id));
  const line = [
    project,
    listed.state ? String(listed.state).toLowerCase() : "unknown",
    progress ? `${progress.done}/${progress.total} done` : "tickets unknown",
    recencyOf(listed.last_activity, now) ?? "activity unknown",
  ].join(" · ");
  return {
    title: listed.slug,
    line,
    running: runningLine(listed, needs, live, now),
    workers: workersOf(listed.agents, live).filter((w) => w.state === "live"),
    merges: mergesOf(listed),
    tickets: detail && detail.tickets.map((t) => ({
      id: t.id, look: stateLook(t.state), delivers: summaryOf(t.delivers), ...ticketTime(t, done, now),
    })),
  };
}

// ---- navigation ---------------------------------------------------------------------------------------------

/** Where the mod opens: on home. There is no plan picker. */
export const initialNav = () => ({ screen: "home" });

/** A plan opens over home; back returns to it. An action the mod does not know changes nothing. */
export function navigate(nav, action) {
  switch (action?.type) {
    case "plan": return { screen: "plan", repo: action.repo, path: action.path };
    case "back": return initialNav();
    default: return nav;
  }
}

// ---- the tab bar's panel button -----------------------------------------------------------------------------

/** The column of the shipped workbench layout that holds the panel. */
export const PANEL_COLUMN = "workbench-panel";
/** The Herdr command the button runs. It is data so a test can read it; the mod runs it. */
export const togglePanel = () => ({ command: "layout.toggle", args: { id: PANEL_COLUMN } });
