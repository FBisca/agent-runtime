// Agent workbench: home (what needs the person, the active plans) and a plan's workers, pull requests and tickets, from
// the orchestrator's own loader and ledger, in one Herdr pane.
// It follows the shown space, runs only the read-only `agent-orchestrator workbench` commands (see data.js) and
// writes nothing. What a screen says is the model's (model.js); the views only draw what it hands them.
import { View } from "gpui-kit";
import { v_flex } from "gpui-base";
import { spaces, exec, watchFolder, home, theme, terminals, run, layout as herdrLayout, props, shared, setShared, panes } from "herdr";
import { createData, watchLoop, FALLBACK_MS, FLUSH_MS } from "./data.js";
import { planRows, homeView, openedPlan, initialNav, navigate, notice, liveTerminals, panelToggle, panelsWith, prLink, spaceScope } from "./model.js";
import { headerView } from "./views/header.js";
import { homeScreen } from "./views/home.js";
import { planBody } from "./views/plan.js";
import { noticeView, loadingView } from "./views/notices.js";
import { toggleView } from "./views/toggle.js";

// The orchestrator's ledger and run directories live under here; a change in any of them is a reason to refresh.
const STATE_DIR = "/.local/state/orchestrate";

// The button and panel are separate views; reopening must also reset a panel Herdr kept alive.
const PANEL_OPEN = "agent-workbench.panel_open";

const activeSpace = () => spaces().find((s) => s.active) ?? null;

const runAll = (commands) => { for (const [command, args] of commands) run(command, args); };

// The one thing the mod opens: a GitHub pull request, and only a URL `prLink` accepts.
const openPr = (url, cx) => { if (prLink(url)) cx.open_url(url); };

export default class AgentWorkbench extends View {
  init(initial, cx) {
    // The tab bar's button is this mod too (props `{ toggle: true }`): it fetches nothing and watches nothing.
    this.toggle = Boolean((initial ?? props())?.toggle);
    if (this.toggle) return;
    this.data = createData({ exec });
    this.nav = initialNav();
    this.panelOpen = shared(PANEL_OPEN);
    this.olderOpen = false;
    this.spaceKey = null;
    this.syncSpace();
    this.fetch(cx);
    cx.timer.every(FALLBACK_MS, (cx) => this.fetch(cx));
    cx.timer.every(FLUSH_MS, (cx) => this.flush(cx));
    cx.spawn(async () => watchLoop(watchFolder, home() + STATE_DIR, () => this.data.touch()));
  }

  // The refresh runs inside the task of its caller: its answers notify through that task's own context.
  fetch(cx) {
    cx.spawn(async (cx) => {
      await this.data.refresh(() => cx.notify());
      cx.notify();
    });
  }

  flush(cx) {
    cx.spawn(async (cx) => {
      await this.data.flush(() => cx.notify());
    });
  }

  // Follows the shown space; a different space or first-terminal repo is a different folder, so nothing held for the
  // last one is shown. The folder is the first terminal's live cwd (spaceScope), not the space's static start folder.
  syncSpace() {
    const space = activeSpace();
    const scope = spaceScope(space, space ? panes() : []);
    const key = scope ? `${space.id}\u0000${scope.folder}\u0000${scope.machine ?? ""}` : null;
    if (key === this.spaceKey) return false;
    this.spaceKey = key;
    this.nav = initialNav();
    this.project = space?.name ?? null;
    this.machine = scope?.machine ?? null;
    if (scope && !this.data.setScope(scope)) this.data.show(this.nav);
    return true;
  }

  renderToggle() {
    const missing = panelsWith(shared("workspace.panels"));
    if (missing) setShared("workspace.panels", missing);
    const toggle = panelToggle(herdrLayout());
    const onToggle = (cx) => {
      if (!toggle.on) {
        const previous = shared(PANEL_OPEN);
        setShared(PANEL_OPEN, (typeof previous === "number" ? previous : 0) + 1);
      }
      runAll(toggle.commands);
      cx.notify();
    };
    return toggleView(toggle, { t: theme(), onToggle });
  }

  // Opens a plan, or goes back home. What was fetched for the screen left is old, so the data follows the nav.
  go(action, cx) {
    this.nav = navigate(this.nav, action);
    this.data.show(this.nav);
    this.fetch(cx);
    cx.notify();
  }

  render(cx) {
    if (this.toggle) return this.renderToggle();
    const panelOpen = shared(PANEL_OPEN);
    const reopened = panelOpen !== this.panelOpen;
    this.panelOpen = panelOpen;
    if (this.syncSpace()) this.fetch(cx);
    else if (reopened) this.go({ type: "open" }, cx);
    const t = theme();
    const root = v_flex().id("agent-workbench").size_full().min_h(0).overflow_hidden().bg(t.background)
      .text_color(t.foreground).text_size(13);
    const state = this.data.state();
    const project = this.project ?? "no space";
    if (!this.spaceKey) return root.child(loadingView("No space is shown.", t));

    const header = (plan) => headerView(plan, {
      t, project, loading: state.plans.status === "loading",
      onBack: (cx) => this.go({ type: "back" }, cx),
      onRefresh: (cx) => this.fetch(cx),
    });

    if (state.plans.status === "loading") return root.child(header(null)).child(loadingView("Looking for plans…", t));
    if (state.plans.status === "error") {
      return root.child(header(null)).child(noticeView(notice(state.plans.error, { project }), t));
    }
    const { plans, repo } = state.plans.value;
    const rows = planRows(plans);
    if (!rows.length) {
      const none = { kind: "no_plans", message: "No plans in " + project, wayOut: null };
      return root.child(header(null)).child(noticeView(notice(none, { project }), t));
    }
    const body = () => v_flex().id("body").flex_1().min_h(0).overflow_y_scrollbar();
    // terminals() is live: render runs again when Herdr's terminals change, so nothing here polls it.
    const live = liveTerminals(terminals(), this.machine);
    const onOpen = (open, cx) => { run(open.command, open.args); cx.notify(); };

    const listed = this.nav.screen === "plan" ? plans.find((p) => p.path === this.nav.path) ?? null : null;
    if (this.nav.screen === "plan" && !listed) {
      // The plan left the list while it was open (its file is gone): home is where its way back goes.
      this.nav = initialNav();
      this.data.show(this.nav);
      this.fetch(cx);
    }
    if (!listed) {
      const handlers = {
        onPlan: (path, cx) => this.go({ type: "plan", path }, cx),
        onOlder: (cx) => { this.olderOpen = !this.olderOpen; cx.notify(); },
        onOpen,
        onLink: openPr,
      };
      return root.child(header(null)).child(body().child(homeScreen(homeView(state.plans.value, live), this.olderOpen, handlers, t)));
    }
    const plan = state.plan;
    // The plan's project is the repository the plans were listed for.
    const view = openedPlan(listed, plan?.status === "ok" ? plan.value : null,
      { project: repo?.split("/").filter(Boolean).pop() ?? project, live });
    const content = body().child(planBody(view, { t, onOpen, onLink: openPr }));
    if (!plan || plan.status === "loading") content.child(loadingView("Loading " + listed.slug + "…", t));
    else if (plan.status === "error") content.child(noticeView(notice(plan.error, { plan: listed.slug }), t));
    return root.child(header(view)).child(content);
  }
}
