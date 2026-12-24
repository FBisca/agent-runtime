// The Dispatcher section: its state, the weekly quota left, the triage jobs, the held slots, the queue and the
// operator's actions.
// It draws the answers it is handed and holds no timer. The actions are clicks only, never mod commands, so
// `herdr-app do` cannot press them.
//
// Input: `dispatcher` is the overview's dispatcher status (or `{error, way_out}`), `queue` what `queue --json` printed
// (null until read) and `run(command, args, options)` runs one command, as Herdr's `exec` does. `terminals()` lists
// Herdr's terminals and `open(target)` takes the operator to one.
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
  approval: ["!", "needs approval", "blocked"],
  completed: ["✓", "completed", "done"],
  blocked: ["✕", "blocked", "blocked"],
  failed: ["✕", "failed", "blocked"],
  cancelled: ["○", "cancelled", "muted"],
};
const RUNNING = new Set(["preparing", "collecting", "investigating", "approval"]);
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
const barLine = (name, share, value, colour) => h_flex().gap(8).items_center().child(name.w(52).flex_none())
  .child(div().flex_none().text_size(12).text_color(colour).child(blocks(share)))
  .child(div().flex_1().min_w(0).truncate().text_size(12).text_color(colour).child(value));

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
  const eligible = state === "eligible";
  row.child(barLine(name, left / 100, `${left}%${eligible ? "" : ` ${state ?? "unknown"}`}`, eligible ? t.done : t.blocked));
  const { resets_at: resets, window_minutes: minutes } = provider.observation.weekly;
  if (!resets || !minutes) return row;
  const rest = resets * 1000 - Date.now();
  const week = div().pl(10).text_size(12).text_color(t.dim).child("week");
  return row.child(barLine(week, rest / (minutes * 60000), spelled(rest), t.dim)
    .child(h_flex().flex_none().gap(8).items_center().text_size(12).text_color(t.dim)
      .child(weekTime(resets * 1000)).child(refreshIcon())));
}

/** One triage job by its issue and provider. It is a button only with an address the overview verified as the job's
 *  own child. */
function jobRow(job, onOpen, t) {
  const [glyph, word, tone] = PHASES[job.phase] ?? ["·", job.phase, "muted"];
  return h_flex().id(`job-${job.assignment_id}`).gap(8).items_center()
    .when(Boolean(job.address), (el) => el.cursor_pointer().hover((s) => s.bg(t.hover))
      .on_click((_event, cx) => onOpen(job.assignment_id, cx)))
    .child(div().flex_1().min_w(0).truncate().font_semibold().child(`${issueName(job)} · ${ROUTES[job.route] ?? job.route}`))
    .child(div().flex_none().text_size(12).text_color(colorOf(tone, t)).child(`${glyph} ${word}`));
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
function queueRows(answer, t) {
  const rows = v_flex().id("queue").gap(4);
  const queue = answer.queue;
  if (!queue) return rows.child(note(answer.way_out, t));
  const next = queue.next;
  const counts = Object.entries(queue.by_step ?? {}).map(([step, count]) => `${count} ${stepWord(step)}`);
  return rows
    .child(next
      ? h_flex().id("queue-next").gap(8).items_center()
        .child(div().flex_1().min_w(0).truncate().font_semibold().child(issueName(next)))
        .child(div().flex_none().text_size(12).text_color(t.muted).child(`next · ${stepWord(next.step)}`))
      : div().id("queue-next").text_size(12).text_color(t.dim).child("no next issue"))
    .when(counts.length > 0, (el) => el.child(div().id("queue-steps").text_size(12).text_color(t.dim).child(counts.join(" · "))));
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

  // Approval needs a real foreground terminal, never a button that supplies an answer.
  console(workspace, cx) {
    cx.spawn(async (cx) => {
      try {
        const { code, stdout, stderr } = await this.input.run("hc",
          ["run", "--bg", "--json", "--no-notify", "--cwd", workspace, COMMAND, "tui"], { timeout: TIMEOUT_MS });
        if (code !== 0) throw new Error(stderr || "could not open Dispatcher");
        const { address } = JSON.parse(stdout);
        if (!address) throw new Error("Dispatcher address missing");
        this.input.open(openTerminal(address));
      } catch (error) {
        this.announce({ text: String(error), failed: true }, cx);
      }
    });
  }

  jobActions(job, t) {
    const id = job.assignment_id;
    const actions = [];
    if (job.phase === "investigating" && job.held && !job.cancelled) {
      actions.push({ id: `stop-${id}`, label: "Stop", args: ["triage-stop", id] });
    }
    if (job.result) actions.push({ id: `result-${id}`, label: "Read proposal", args: ["triage-result", id] });
    return actions.map((action) => button(action.id, action.label,
      (_event, cx) => this.act({ ...action, shows: true }, cx), t));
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
    const actions = [...(HALTED.has(status.operator_intent) ? [RESUME] : [PAUSE, DRAIN]), REFRESH];
    const onRelease = (reservation, cx) => this.release(reservation, cx);
    return [
      ...Object.entries(status.providers ?? {}).map(([route, provider]) => quotaRow(route, provider, t)),
      ...(status.interactive_jobs ?? []).flatMap((job) => [
        jobRow(job, (assignment, cx) => this.open(assignment, cx), t), ...this.jobActions(job, t),
      ]),
      ...slotsOf(status).map((hold) => slotRow(hold, onRelease, t)),
      h_flex().id("dispatcher-actions").gap(6).flex_wrap().children(actions.map((action) =>
        button(action.id, action.label, (_event, cx) => this.act(action, cx), t))),
    ];
  }

  render() {
    const t = theme();
    const { dispatcher: status, queue } = this.input;
    return v_flex().id("dispatcher").gap(6).px(12).py(8)
      .child(h_flex().gap(8).items_center()
        .when(Boolean(this.input.headingInset), (el) => el.pr(this.input.headingInset))
        .child(div().flex_1().text_color(t.muted).child("Dispatcher"))
        .when(Boolean(status && !status.error), (el) => el.child(this.renderState(status, t))))
      .children(this.renderStatus(status, t))
      .when(Boolean(queue?.queue?.workspace), (el) => el.child(button("triage-console", "Start or review in Dispatcher",
        (_event, cx) => this.console(queue.queue.workspace, cx), t)))
      .when(this.outcomes.length > 0, (el) => el.child(v_flex().id("dispatcher-outcome")
        .children(this.outcomes.flatMap(({ text, failed }) =>
          text.split("\n").map((line) => note(line, t, failed ? t.blocked : t.dim))))))
      .when(Boolean(queue), (el) => el.child(queueRows(queue, t)));
  }
}
