// Agent workbench: the panel at the window's right edge. Home is the dispatcher, what needs the operator and every
// project's active plans, from `agent-dispatcher overview --json`; a plan opens over it with its live workers, pull
// requests to merge and tickets. It shows this computer, whatever space is shown, and writes nothing (see data.js).
// What a screen says is the model's (model.js); the views only draw what it hands them.
import { View } from "gpui-kit";
import { v_flex } from "gpui-base";
import { exec, watchFolder, home, theme, terminals, run, props, shared, setShared, checking } from "herdr";
import { createData, watchLoop, FALLBACK_MS, FLUSH_MS } from "./data.js";
import { homeView, listedPlan, openedPlan, initialNav, navigate, notice, liveTerminals, togglePanel, prLink } from "./model.js";
import DispatcherSection from "./views/dispatcher.js";
import { headerView } from "./views/header.js";
import { homeScreen, dispatcherArea } from "./views/home.js";
import { planBody } from "./views/plan.js";
import { noticeView, loadingView } from "./views/notices.js";
import { toggleView } from "./views/toggle.js";

// The orchestrator's ledger and run directories live under here; a change in any of them is a reason to refresh.
const STATE_DIR = "/.local/state/orchestrate";

// The repositories whose plans the operator folded. Herdr keeps it, so the mod still writes no file.
const FOLDED = "workbench.folded";
// Whether the triage runs that ended without a proposal are listed. Herdr keeps this too.
const RUNS_OPEN = "workbench.runs-open";

// The one thing the mod opens: a GitHub pull request, and only a URL `prLink` accepts.
const openPr = (url, cx) => { if (prLink(url)) cx.open_url(url); };

export default class AgentWorkbench extends View {
  init(initial, cx) {
    // The tab bar's button is this mod too (props `{ toggle: true }`): it fetches nothing and watches nothing.
    this.toggle = Boolean((initial ?? props())?.toggle);
    if (this.toggle) return;
    this.data = createData({ exec });
    this.nav = initialNav();
    this.unreadOpen = false;
    // An action changes what the overview says, so it is read again; the queue is not.
    this.command = (command, args, options) => exec(command, args, options).finally(() => this.data.touch());
    this.section = cx.new(DispatcherSection, this.sectionInput());
    // `herdr-app check` runs init for real: nothing may start there.
    if (checking()) return;
    this.refresh(cx);
    cx.timer.every(FALLBACK_MS, (cx) => this.fetch(cx));
    cx.timer.every(FLUSH_MS, (cx) => this.flush(cx));
    cx.spawn(async () => watchLoop(watchFolder, home() + STATE_DIR, () => this.data.touch()));
  }

  sectionInput() {
    const { overview, queue } = this.data.state();
    // A queue that could not be read takes the place of the dispatcher's own "no queue" answer and its way out.
    const failed = queue.status === "error" ? { queue: null, way_out: `${queue.error.message} — ${queue.error.wayOut}` } : null;
    return {
      dispatcher: overview.status === "ok" ? overview.value.dispatcher : null,
      queue: queue.status === "ok" ? queue.value : failed,
      run: this.command,
      terminals: () => terminals(),
      open: ({ command, args }) => run(command, args),
      runsOpen: Boolean(shared(RUNS_OPEN)),
      onRuns: (cx) => { setShared(RUNS_OPEN, !shared(RUNS_OPEN)); this.changed(cx); },
      headingInset: 24, // room for the refresh control drawn over the section's heading
    };
  }

  // Answers are applied inside the task of the caller: they notify through that task's own context.
  changed(cx) {
    this.section.set_props(this.sectionInput());
    cx.notify();
  }

  fetch(cx) {
    cx.spawn(async (cx) => {
      await this.data.refresh(() => this.changed(cx));
    });
  }

  /** Start and the refresh control: the only two reads of the queue. */
  refresh(cx) {
    this.fetch(cx);
    cx.spawn(async (cx) => {
      await this.data.readQueue(() => this.changed(cx));
    });
  }

  flush(cx) {
    cx.spawn(async (cx) => {
      await this.data.flush(() => this.changed(cx));
    });
  }

  renderToggle() {
    const onToggle = (cx) => {
      const { command, args } = togglePanel();
      run(command, args);
      cx.notify();
    };
    return toggleView({ t: theme(), onToggle });
  }

  // Opens a plan, or goes back home.
  go(action, cx) {
    this.nav = navigate(this.nav, action);
    this.data.select(this.nav.screen === "plan" ? this.nav : null);
    if (this.nav.screen === "plan") {
      cx.spawn(async (cx) => {
        await this.data.readPlan(() => cx.notify());
      });
    }
    cx.notify();
  }

  render() {
    if (this.toggle) return this.renderToggle();
    const t = theme();
    const root = v_flex().id("agent-workbench").size_full().min_h(0).overflow_hidden().bg(t.chrome)
      .text_color(t.foreground).text_size(13);
    const state = this.data.state();
    const onRefresh = (cx) => this.refresh(cx);
    const dispatcher = () => dispatcherArea(this.section, { t, onRefresh });
    if (state.overview.status === "loading") {
      return root.child(dispatcher()).child(loadingView("Reading the dispatcher and plans…", t));
    }
    if (state.overview.status === "error") {
      return root.child(dispatcher()).child(noticeView(notice(state.overview.error), t));
    }
    const overview = state.overview.value;
    // terminals() is live: render runs again when Herdr's terminals change, so nothing here polls it.
    const live = liveTerminals(terminals(), null);
    const onOpen = (open, cx) => { run(open.command, open.args); cx.notify(); };
    const body = () => v_flex().id("body").flex_1().min_h(0).overflow_y_scrollbar();

    const listed = this.nav.screen === "plan" ? listedPlan(overview, this.nav) : null;
    if (this.nav.screen === "plan" && !listed) {
      // The plan left the list while it was open: home is where its way back goes.
      this.nav = initialNav();
      this.data.select(null);
    }
    if (!listed) {
      const onPlan = (plan, cx) => this.go({ type: "plan", ...plan }, cx);
      const onUnread = (cx) => { this.unreadOpen = !this.unreadOpen; cx.notify(); };
      const folded = shared(FOLDED) ?? [];
      const onProject = (repo, cx) => {
        setShared(FOLDED, folded.includes(repo) ? folded.filter((other) => other !== repo) : [...folded, repo]);
        cx.notify();
      };
      const shown = { onPlan, onOpen, onUnread, onProject, folded, unreadOpen: this.unreadOpen };
      // The opened runs can be longer than the window, so everything scrolls as one.
      return root.child(body().child(dispatcher()).child(homeScreen(homeView(overview, live), shown, t)));
    }
    const plan = state.plan;
    const view = openedPlan(listed.plan, plan?.status === "ok" ? plan.value : null, { project: listed.project, needs: listed.needs, live });
    const content = body().child(planBody(view, { t, onOpen, onLink: openPr }));
    if (!plan || plan.status === "loading") content.child(loadingView("Loading " + listed.plan.slug + "…", t));
    else if (plan.status === "error") content.child(noticeView(notice(plan.error, { plan: listed.plan.slug }), t));
    const header = headerView(view, { t, onBack: (cx) => this.go({ type: "back" }, cx), onRefresh });
    return root.child(header).child(content);
  }
}
