// An open plan's body: its live workers, its pull requests to merge and every ticket. Every word is the model's
// (`openedPlan`); this only lays it out.
import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { chip, colorOf, control } from "../ui.js";

const row = (id) => h_flex().id(id).gap(8).items_center().px(4).py(3).text_size(12);
const dot = (color) => div().w(7).h(7).flex_none().rounded_full().bg(color);

/** `view` is the model's `openedPlan`; `ctx` is `{t, onOpen, onLink}`. */
export function planBody(view, ctx) {
  const { t, onOpen, onLink } = ctx;
  return v_flex().id("plan").gap(2).p(12)
    .children(view.workers.map((w) => row(`worker-${w.name}`)
      .child(dot(t.working))
      .child(div().flex_1().min_w(0).truncate().text_color(t.foreground).child(w.name))
      .child(div().flex_none().text_color(t.dim).child(w.status ?? "live"))
      .child(control(`open-${w.name}`, "Open", (_e, cx) => onOpen(w.open, cx), t))))
    // A PR with no GitHub link is shown and not opened.
    .children(view.merges.map((m, i) => row(`merge-${i}`)
      .child(dot(t.blocked))
      .child(div().flex_1().min_w(0).truncate().text_color(t.foreground).child(`${m.ticket} ready to merge`))
      .when(Boolean(m.link), (el) => el.child(chip(m.linkText, t, (_e, cx) => onLink(m.link, cx), `pr-${i}`)))
      .when(Boolean(!m.link && m.linkText), (el) => el.child(div().flex_none().text_color(t.dim).child(m.linkText)))))
    .children((view.tickets ?? []).map((k) => h_flex().id(`ticket-${k.id}`).gap(8).items_start().px(4).py(5).text_size(12)
      .child(div().w(14).flex_none().text_color(colorOf(k.look.tone, t)).child(k.look.glyph))
      .child(v_flex().flex_1().min_w(0).gap(1)
        .child(h_flex().gap(6).child(div().font_semibold().child(k.id)).child(div().flex_1().text_color(t.dim).child(k.after ?? k.look.word))
          .when(Boolean(k.time), (el) => el.child(div().flex_none().text_color(t.dim).child(k.time))))
        .child(div().whitespace_normal().text_color(k.look.key === "done" ? t.dim : t.foreground).child(k.delivers)))));
}
