// Home: the Dispatcher section, then what needs the operator (nothing when nothing does), then every project's plans.
// A plan opens over home: the model's navigation. Every word is the model's (`homeView`).
import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { colorOf, control, runningRow } from "../ui.js";

/** The mounted Dispatcher section with the panel's refresh control at the end of its heading. */
export const dispatcherArea = (section, { t, onRefresh }) => v_flex().flex_none().relative().border_b(1).border_color(t.border)
  .child(section)
  .child(control("refresh", "↻", (_e, cx) => onRefresh(cx), t).absolute().top(6).right(8));

const heading = (text, count, t, colour = t.dim) => h_flex().px(12).pt(8).pb(2).items_center()
  .child(div().flex_1().text_color(t.muted).child(text))
  .child(div().text_size(12).text_color(colour).child(String(count)));

const dot = (color) => div().w(7).h(7).flex_none().rounded_full().bg(color);

const line = (id, open, onPlan, t) => h_flex().id(id).mx(4).px(8).py(4).gap(8).items_center().rounded(7)
  .when(Boolean(open), (el) => el.cursor_pointer().hover((s) => s.bg(t.hover)).on_click((_e, cx) => onPlan(open, cx)));

function needsSection(needs, onPlan, t) {
  return v_flex().id("needs-you").pb(4).border_b(1).border_color(t.border)
    .child(heading("Needs you", needs.length, t, t.blocked))
    .children(needs.map((item, i) => line(`need-${i}`, item.open, onPlan, t)
      .child(v_flex().flex_1().min_w(0).gap(1)
        .child(h_flex().gap(8).items_center()
          .child(dot(t.blocked))
          .child(div().flex_1().min_w(0).truncate().child(item.name))
          .child(div().flex_none().text_size(12).text_color(t.blocked).child(item.word)))
        .when(Boolean(item.why), (el) => el.child(div().pl(15).text_size(11).text_color(t.dim).whitespace_normal()
          .child(item.why))))));
}

// The name gives way, so where the plan stands stays whole.
function planLine(repo, plan, onPlan, t) {
  const colour = colorOf(plan.tone, t);
  const top = h_flex().gap(8).items_center()
    .child(dot(colour))
    .child(div().flex_1().min_w(0).truncate().when(Boolean(plan.running), (el) => el.font_semibold()).child(plan.slug))
    .when(Boolean(plan.word), (el) => el.child(div().flex_none().text_size(12).text_color(colour).child(plan.word)))
    .when(Boolean(plan.counts), (el) => el.child(div().flex_none().text_size(12).text_color(t.dim).child(plan.counts)));
  return line(`plan-${repo}-${plan.path}`, plan.open, onPlan, t)
    .child(v_flex().flex_1().min_w(0).gap(1)
      .child(top)
      .when(Boolean(plan.running), (el) => el.child(div().pl(15).child(runningRow(plan.running, t))))
      .when(Boolean(plan.error), (el) => el.child(div().pl(15).text_size(11).text_color(colour).whitespace_normal()
        .child(plan.error.message))));
}

// A row of its own and not part of the plan's, whose click opens the plan. A press focuses the worker's terminal.
function workerLine(id, worker, onOpen, t) {
  const colour = colorOf(worker.tone, t);
  return h_flex().id(id).mx(4).pl(35).pr(8).py(2).gap(6).items_center().rounded(7).text_size(12).cursor_pointer()
    .hover((s) => s.bg(t.hover)).on_click((_e, cx) => onOpen(worker.open, cx))
    .child(h_flex().w(10).flex_none().justify_center()
      .child(worker.glyph ? div().text_color(colour).child(worker.glyph) : dot(colour)))
    .child(div().flex_none().text_color(t.muted).child(worker.does))
    .child(div().flex_1().min_w(0).truncate().text_color(colour).child(worker.word ?? ""))
    .child(div().flex_none().text_color(t.dim).child(worker.time));
}

const planLines = (repo, plan, { onPlan, onOpen }, t) => [
  planLine(repo, plan, onPlan, t),
  ...plan.workers.map((worker) => workerLine(`plan-${repo}-${plan.path}-${worker.name}`, worker, onOpen, t)),
];

function plansSection(projects, { onPlan, onOpen, onProject, folded }, t) {
  const count = projects.reduce((total, project) => total + project.plans.length, 0);
  return v_flex().id("plans").pb(8)
    .child(heading("Plans", count, t))
    .when(count === 0, (el) => el.child(div().px(12).py(4).text_size(12).text_color(t.dim).whitespace_normal()
      .child("No active plans. Write one with /start-planning, and it shows here.")))
    .children(projects.flatMap((project) => {
      const closed = folded.includes(project.repo);
      const name = h_flex().id(`project-${project.repo}`).px(12).pt(8).pb(2).gap(6).items_center().text_size(12)
        .text_color(t.dim).cursor_pointer().hover((s) => s.text_color(t.muted))
        .on_click((_e, cx) => onProject(project.repo, cx))
        .child(closed ? "▸" : "▾")
        .child(div().flex_1().min_w(0).truncate().child(project.name))
        .when(closed, (el) => el.child(div().flex_none().child(String(project.plans.length))));
      return closed ? [name] : [name, ...project.plans.flatMap((plan) => planLines(project.repo, plan, { onPlan, onOpen }, t))];
    }));
}

// What the overview could not read, so a missing project is never silent.
function errorsSection({ errors, unread, unreadWord }, { unreadOpen, onUnread }, t) {
  const text = (words, colour) => div().text_color(colour).whitespace_normal().child(words);
  return v_flex().id("overview-errors").gap(4).mx(12).mb(8).pt(8).border_t(1).border_color(t.border).text_size(11)
    .children(errors.map((error) => text(error, t.blocked)))
    .when(unread.length > 0, (el) => el.child(h_flex().id("unread-checkouts").gap(6).text_color(t.dim).cursor_pointer()
      .on_click((_e, cx) => onUnread(cx))
      .child(unreadOpen ? "▾" : "▸")
      .child(unreadWord)))
    .children(unreadOpen ? unread.map((line) => text(line, t.muted)) : [])
    .when(errors.length > 0 || unreadOpen, (el) => el.child(text("Fix what each one names, then refresh with ↻", t.dim)));
}

/** `home` is the model's `homeView`; `shown` says what is folded or open in it, and what a press does. */
export function homeScreen(home, shown, t) {
  return v_flex().id("home")
    .when(home.needs.length > 0, (el) => el.child(needsSection(home.needs, shown.onPlan, t)))
    .child(plansSection(home.projects, shown, t))
    .when(home.errors.length + home.unread.length > 0, (el) => el.child(errorsSection(home, shown, t)));
}
