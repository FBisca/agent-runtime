// An open plan's header: a way back, its name and one line of where it stands.
import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { control, runningRow } from "../ui.js";

export function headerView(plan, ctx) {
  const { t, onBack, onRefresh } = ctx;
  return v_flex().id("header").flex_none().gap(4).px(12).py(8).border_b(1).border_color(t.border)
    .child(h_flex().gap(8).items_center()
      .child(control("back", "←", (_e, cx) => onBack(cx), t))
      .child(div().flex_1().min_w(0).text_size(15).font_semibold().truncate().child(plan.title))
      .child(control("refresh", "↻", (_e, cx) => onRefresh(cx), t)))
    .child(div().text_size(11).text_color(t.dim).truncate().child(plan.line))
    .when(Boolean(plan.running), (el) => el.child(runningRow(plan.running, t)));
}
