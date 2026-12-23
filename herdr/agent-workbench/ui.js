// The look: every colour comes from the theme (`done` verified, `working` in progress, `blocked` attention, dim to do),
// and a glyph and a word always carry the state too, so no state is told by colour alone.
import { div } from "gpui-kit";
import { h_flex } from "gpui-base";
import { theme } from "herdr";

export function colorOf(tone, t = theme()) {
  return { done: t.done, working: t.working, blocked: t.blocked }[tone] ?? t.dim;
}

/** A small filled control that opens a plan or a pull request. */
export const chip = (text, t, onClick, id) => div().id(id).flex_none().px(6).py(1).rounded(4).text_size(11).bg(t.raised).text_color(t.muted)
  .cursor_pointer().hover((s) => s.bg(t.hover).text_color(t.foreground)).on_click(onClick).child(text);

/** A clickable text control. */
export const control = (id, label, onClick, t, active = false) =>
  div().id(id).flex_none().px(6).py(2).rounded(5).text_size(11).cursor_pointer()
    .text_color(active ? t.foreground : t.dim).when(active, (el) => el.bg(t.raised))
    .hover((s) => s.bg(t.hover).text_color(t.foreground)).on_click(onClick).child(label);
