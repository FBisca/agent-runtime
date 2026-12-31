// The Dispatcher section: its state, the weekly quota left and the held slots, then the triage runs, the next issue and
// the operator's actions, each under a header of its own.
// It draws the answers it is handed and holds no timer. The actions are clicks only, never mod commands, so
// `herdr-app do` cannot press them.
//
// Input: `dispatcher` is the overview's dispatcher status (or `{error, way_out}`), `queue` what `queue --json` printed
// (null until read) and `run(command, args, options)` runs one command, as Herdr's `exec` does. `terminals()` lists
// Herdr's terminals and `open(target)` takes the operator to one. `runsOpen` is whether the runs that ended without a
// proposal are listed, and `onRuns(cx)` turns that around.
import { View, div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { theme } from "herdr";
import { colorOf, refreshIcon } from "../ui.js";
import { openTerminal, spelled, weekTime } from "../model.js";

const COMMAND = "agent-dispatcher";
// A quota refresh waits up to a minute for the slowest collector.
const TIMEOUT_MS = 90000;
const HALTED = new Set(["paused", "draining"]);

const PAUSE = { id: "pause", label: "Pause", args: ["pause"] };
const DRAIN = { id: "drain", label: "Drain", args: ["drain"] };
const RESUME = { id: "resume", label: "Resume", args: ["resume"] };
const REFRESH = { id: "refresh-quota", label: "Refresh quota", args: ["quota", "refresh", "--provider", "all"], shows: true };

const ROUTES = { "claude-code": "Claude", "pi-openai": "OpenAI" };
// The queue's steps in the words that fit the column; any other step keeps its own name.
const STEPS = {
  "release-verification": "verify", "build-eligibility-check": "build", planning: "plan", "backlog-reassessment": "backlog",
};
const stepWord = (step) => STEPS[step] ?? step;
// An interactive triage job's phase as [glyph, word, tone], the same for every provider.
const PHASES = {
  preparing: ["◉", "preparing", "working"],
  collecting: ["◉", "collecting evidence", "working"],
  investigating: ["◉", "investigating", "working"],
  approval: ["!", "approve start", "blocked"],
  completed: ["✓", "completed", "done"],
  blocked: ["✕", "blocked", "blocked"],
  failed: ["✕", "failed", "blocked"],
  cancelled: ["○", "cancelled", "muted"],
};
const RUNNING = new Set(["preparing", "collecting", "investigating", "approval"]);
// The phases of a run that ended by itself or was stopped, with nothing left to settle.
const ENDED = new Set(["completed", "failed", "cancelled"]);
// What became of a proposal on GitHub, as [word, tone]; one that nothing is noted of is a "proposal".
const WAITS = ["not applied", "blocked"];
const UPDATES = {
  updated: ["updated", "done"], left: ["left as it was", "muted"], held: WAITS, failed: WAITS, unknown: WAITS,
};
const issueName = ({ repository, number }) => `${repository.split("/").pop()} #${number}`;

/** The percentage of the week left, or null: only a reading the dispatcher itself trusts is shown, and never as 0. */
const weeklyLeft = (provider) => {
  const used = provider.available ? provider.observation?.weekly?.used_percent : null;
  return Number.isFinite(used) ? Number((100 - used).toFixed(1)) : null;
};

const button = (id, label, onClick, t) => div().id(id).flex_none().px(10).py(3).rounded(6).border_1()
  .border_color(t.border).text_size(12).cursor_pointer().hover((s) => s.bg(t.hover)).on_click(onClick).child(label);

const note = (text, t, colour = t.dim) => div().text_size(12).text_color(colour).whitespace_normal().child(text);

/** A bar of ten blocks, `share` of them filled. */
const blocks = (share) => {
  const filled = Math.min(10, Math.max(0, Math.round(share * 10)));
  return "▰".repeat(filled) + "▱".repeat(10 - filled);
};

/** A name, a bar and its value, in the same columns on every line. */
const barLine = (name, share, value, colour, aside = "", dim = colour) => h_flex().gap(8).items_center().child(name.w(52).flex_none())
  .child(div().flex_none().text_size(12).text_color(colour).child(blocks(share)))
  .child(aside
    ? h_flex().flex_1().min_w(0).gap(4).text_size(12).child(div().flex_none().text_color(colour).child(value))
      .child(div().min_w(0).truncate().text_color(dim).child(aside))
    : div().flex_1().min_w(0).truncate().text_size(12).text_color(colour).child(value));

/** The share of the week's quota left, above the share of the week it must last. */
function quotaRow(route, provider, t) {
  const left = weeklyLeft(provider);
  const name = div().truncate().font_semibold().child(ROUTES[route] ?? route);
  const row = v_flex().id(`quota-${route}`).gap(2);
  if (left === null) {
    return row.child(h_flex().gap(8).items_center().child(name.flex_1().min_w(0))
      .child(div().text_size(12).text_color(t.dim).child("no reading")));
  }
  const state = provider.quota?.state;
  // Without a count for today the week's own reading still stands, and nothing asks for the operator.
  const today = (state ?? "unknown") === "unknown";
  const held = !today && state !== "eligible";
  row.child(barLine(name, left / 100, held ? `${left}% ${state}` : `${left}%`, held ? t.blocked : t.done,
    today ? "today unknown" : "", t.dim));
  const { resets_at: resets, window_minutes: minutes } = provider.observation.weekly;
  if (!resets || !minutes) return row;
  const rest = resets * 1000 - Date.now();
  const week = div().pl(10).text_size(12).text_color(t.dim).child("week");
  return row.child(barLine(week, rest / (minutes * 60000), spelled(rest), t.dim)
    .child(h_flex().flex_none().gap(8).items_center().text_size(12).text_color(t.dim)
      .child(weekTime(resets * 1000)).child(refreshIcon())));
}

/** A header with what it says at its end, and its rows, under a line that parts it from what stands above. */
const part = (id, title, said, rows, t) => v_flex().id(`part-${id}`).mx(-12).px(12).pt(8).mt(2).gap(2)
  .border_t(1).border_color(t.border)
  .child(h_flex().items_center().pb(2)
    .child(div().flex_1().text_color(t.muted).child(title))
    .child(div().flex_none().text_size(12).text_color(t.dim).child(said)))
  .children(rows);

/** A row that lights up to the panel's edges when it can be pressed; `press` is null when it cannot. */
const pressable = (id, press, t) => h_flex().id(id).mx(-8).px(8).py(3).gap(8).items_center().rounded(7)
  .when(Boolean(press), (el) => el.cursor_pointer().hover((s) => s.bg(t.hover)).on_click((_event, cx) => press(cx)));

const mark = (glyph) => div().w(12).flex_none().text_size(12).child(glyph);

const withoutProposal = (job) => ENDED.has(job.phase) && !job.result;

/** One triage run: how it stands, its issue and provider and, once it is over, how long ago that was. */
function jobRow(job, press, t) {
  const [glyph, phase, tone] = PHASES[job.phase] ?? ["·", job.phase, "muted"];
  const colour = colorOf(tone, t);
  const update = ENDED.has(job.phase) ? UPDATES[job.update?.state] : undefined;
  const [word, wordTone] = update ?? [job.result ? "proposal" : phase, tone];
  return pressable(`job-${job.assignment_id}`, press, t)
    .child(mark(glyph).text_color(colour))
    .child(div().flex_1().min_w(0).truncate().text_color(withoutProposal(job) ? t.dim : t.foreground)
      .child(`${issueName(job)} · ${ROUTES[job.route] ?? job.route}`))
    .child(div().flex_none().text_size(12).text_color(colorOf(wordTone, t)).child(word))
    // The times stand in a column of their own.
    .when(!RUNNING.has(job.phase), (el) => el.child(h_flex().w(52).flex_none().justify_end().text_size(12).text_color(t.dim)
      .child(job.ended_at ? spelled(Date.now() - job.ended_at * 1000) : "")));
}

/** The held slots drawn as slots. A running job's slot is its own row: releasing it is no substitute for a shutdown. */
function slotsOf(status) {
  const running = new Set((status?.interactive_jobs ?? []).filter((job) => RUNNING.has(job.phase))
    .map((job) => job.assignment_id));
  return (status?.unresolved_operations ?? []).filter((hold) => !running.has(hold.assignment_id));
}

/** Release is the triage attempt's alone: no other step's slot can be reconciled. */
function slotRow(hold, onRelease, t) {
  const name = hold.repository ? issueName(hold) : hold.assignment_id;
  const what = [hold.step && stepWord(hold.step), hold.route].filter(Boolean).join(" · ");
  return h_flex().id(`slot-${hold.reservation_id}`).gap(8).items_center()
    .child(div().flex_1().min_w(0).truncate().font_semibold().child(name))
    .child(div().flex_none().text_size(12).text_color(t.muted).child(what))
    .when(hold.step === "triage", (el) => el.child(button(`release-${hold.reservation_id}`, "Release",
      (_event, cx) => onRelease(hold.reservation_id, cx), t)));
}

/** `answer.queue` is null when no workspace lists its repositories; `answer.way_out` then says what to do. */
function nextPart(answer, t) {
  const queue = answer.queue;
  if (!queue) return part("next", "Next issue", "", [note(answer.way_out, t)], t);
  const next = queue.next;
  const counts = Object.entries(queue.by_step ?? {}).map(([step, count]) => `${count} ${stepWord(step)}`);
  return part("next", "Next issue", next ? stepWord(next.step) : "", [
    next
      ? div().id("queue-next").truncate().child(issueName(next))
      : div().id("queue-next").text_size(12).text_color(t.dim).child("no next issue"),
    ...(counts.length > 0 ? [div().id("queue-steps").text_size(12).text_color(t.dim).child(counts.join(" · "))] : []),
  ], t);
}

export default class DispatcherSection extends View {
  init(input) {
    this.input = input;
    this.outcomes = []; // one { text, failed, running } per press still worth showing
  }

  update(input) {
    this.input = input;
  }

  /** A new press's outcome, in place of the finished ones: a command still running keeps its line. */
  announce(outcome, cx) {
    this.outcomes = [...this.outcomes.filter(({ running }) => running), outcome];
    cx.notify();
    return outcome;
  }

  /** Every press runs its command: a slow one, such as a quota refresh, never holds back a Pause. */
  act({ label, args, shows = false }, cx) {
    const outcome = this.announce({ text: `${label}: running…`, failed: false, running: true }, cx);
    cx.spawn(async (cx) => {
      const settle = (text, failed = false) => {
        Object.assign(outcome, { text, failed, running: false });
        cx.notify();
      };
      try {
        const { code, stdout, stderr } = await this.input.run(COMMAND, args, { timeout: TIMEOUT_MS });
        // The dispatcher's own words: a refusal is on stderr, a quota route's failure on stdout.
        const said = [stderr, stdout].map((text) => text.trim()).filter(Boolean).join("\n");
        if (code !== 0) settle(`${label}: ${said || `exit ${code}`}`, true);
        // Pause, Drain and Resume print the whole status, which the section already shows.
        else settle(shows && said ? `${label}: done\n${said}` : `${label}: done`);
      } catch (error) {
        settle(`${label}: ${error?.message ?? error} — check \`${COMMAND} status\` in a terminal.`, true);
      }
    });
  }

  /** The slot is held by its id and looked up again at the press: the list may have changed since it was drawn. */
  release(reservation, cx) {
    const holds = slotsOf(this.input.dispatcher);
    if (!holds.some((hold) => hold.reservation_id === reservation && hold.step === "triage")) {
      this.announce({ text: "Release: that slot is no longer listed as held, so nothing ran.", failed: true }, cx);
      return;
    }
    this.act({ label: "Release", args: ["reconcile", reservation], shows: true }, cx);
  }

  /** The job is held by its assignment and checked again at the press: since it was drawn it may have ended, and its
   *  address may hold another terminal. */
  open(assignment, cx) {
    const job = (this.input.dispatcher?.interactive_jobs ?? []).find((one) => one.assignment_id === assignment);
    const there = job?.address && (this.input.terminals?.() ?? [])
      .some((one) => one.state === "live" && one.address === job.address && one.name === job.child);
    if (!there) {
      this.announce({ text: "Open: this job's own terminal is no longer there, so nothing was opened.", failed: true }, cx);
      return;
    }
    this.input.open(openTerminal(job.address));
  }

  /** Run a dispatcher command in a terminal of its own, made with `options`, and take the operator there. */
  inTerminal(options, args, cx) {
    cx.spawn(async (cx) => {
      try {
        const { code, stdout, stderr } = await this.input.run("hc",
          ["run", "--bg", "--json", "--no-notify", ...options, COMMAND, ...args], { timeout: TIMEOUT_MS });
        if (code !== 0) throw new Error(stderr || "could not open Dispatcher");
        const { address } = JSON.parse(stdout);
        if (!address) throw new Error("Dispatcher address missing");
        this.input.open(openTerminal(address));
      } catch (error) {
        this.announce({ text: String(error), failed: true }, cx);
      }
    });
  }

  // Approval needs a real foreground terminal, never a button that supplies an answer.
  console(workspace, cx) {
    this.inTerminal(["--cwd", workspace], ["tui"], cx);
  }

  /** What a run that is over left to read. Its terminal goes away with the reader. */
  read(assignment, cx) {
    this.inTerminal(["--rm"], ["triage-result", assignment, "--read"], cx);
  }

  /** One run, with Stop under it while it can be stopped. A running one opens only the address the overview verified as
   *  its own child. */
  runRows(job, t) {
    const id = job.assignment_id;
    let press = null;
    if (!RUNNING.has(job.phase)) press = (cx) => this.read(id, cx);
    else if (job.address) press = (cx) => this.open(id, cx);
    const stops = job.phase === "investigating" && job.held && !job.cancelled;
    const stop = (_event, cx) => this.act({ label: "Stop", args: ["triage-stop", id], shows: true }, cx);
    return [jobRow(job, press, t), ...(stops ? [h_flex().child(button(`stop-${id}`, "Stop", stop, t))] : [])];
  }

  /** Every run, but those that ended with no proposal fold into one line. */
  runsPart(jobs, t) {
    const earlier = jobs.filter(withoutProposal);
    const opened = Boolean(this.input.runsOpen);
    const fold = () => pressable("earlier", (cx) => this.input.onRuns(cx), t).text_size(12).text_color(t.dim)
      .child(mark(opened ? "▾" : "▸")).child(`${earlier.length} without a proposal`);
    return part("triage", "Triage runs", String(jobs.length), [
      ...jobs.filter((job) => !withoutProposal(job)).flatMap((job) => this.runRows(job, t)),
      ...(earlier.length > 0 ? [fold()] : []),
      ...(opened ? earlier.flatMap((job) => this.runRows(job, t)) : []),
    ], t);
  }

  actionsPart(status, workspace, t) {
    const actions = [...(HALTED.has(status.operator_intent) ? [RESUME] : [PAUSE, DRAIN]), REFRESH];
    return part("actions", "Actions", "", [
      h_flex().id("dispatcher-actions").pt(2).gap(6).flex_wrap()
        .children(actions.map((action) => button(action.id, action.label, (_event, cx) => this.act(action, cx), t)))
        .when(Boolean(workspace), (el) => el.child(button("triage-console", "Start triage",
          (_event, cx) => this.console(workspace, cx), t))),
    ], t);
  }

  renderState(status, t) {
    const halted = HALTED.has(status.operator_intent);
    const slots = status.slots_held ? ` · ${status.slots_held} held` : "";
    return div().id("dispatcher-state").flex_none().text_size(12).text_color(halted ? t.blocked : t.dim)
      .child(`${halted ? status.operator_intent : status.mode}${slots}`);
  }

  renderStatus(status, t) {
    if (!status) return [];
    if (status.error) {
      return [v_flex().id("dispatcher-error").gap(2).child(note(status.error, t, t.blocked)).child(note(status.way_out, t))];
    }
    const onRelease = (reservation, cx) => this.release(reservation, cx);
    return [
      ...Object.entries(status.providers ?? {}).map(([route, provider]) => quotaRow(route, provider, t)),
      ...slotsOf(status).map((hold) => slotRow(hold, onRelease, t)),
    ];
  }

  render() {
    const t = theme();
    const { dispatcher: status, queue } = this.input;
    const answered = Boolean(status && !status.error);
    const jobs = (answered && status.interactive_jobs) || [];
    return v_flex().id("dispatcher").gap(6).px(12).py(8)
      .child(h_flex().gap(8).items_center()
        .when(Boolean(this.input.headingInset), (el) => el.pr(this.input.headingInset))
        .child(div().flex_1().text_color(t.muted).child("Dispatcher"))
        .when(answered, (el) => el.child(this.renderState(status, t))))
      .children(this.renderStatus(status, t))
      .when(jobs.length > 0, (el) => el.child(this.runsPart(jobs, t)))
      .when(Boolean(queue), (el) => el.child(nextPart(queue, t)))
      .when(answered, (el) => el.child(this.actionsPart(status, queue?.queue?.workspace, t)))
      .when(this.outcomes.length > 0, (el) => el.child(v_flex().id("dispatcher-outcome")
        .children(this.outcomes.flatMap(({ text, failed }) =>
          text.split("\n").map((line) => note(line, t, failed ? t.blocked : t.dim))))));
  }
}
