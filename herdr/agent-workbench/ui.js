// The look: every colour comes from the theme (`done` verified, `working` in progress, `blocked` attention, `lead` an
// agent leading a plan, `broken` what cannot go on by itself, dim to do),
// and a glyph and a word always carry the state too, so no state is told by colour alone.
import { div, svg } from "gpui-kit";
import { h_flex } from "gpui-base";
import { theme } from "herdr";

export function colorOf(tone, t = theme()) {
  return { done: t.done, working: t.working, blocked: t.blocked, lead: t.ansi4, broken: t.ansi1 }[tone] ?? t.dim;
}

/** A small filled control that opens a plan or a pull request. */
export const chip = (text, t, onClick, id) => div().id(id).flex_none().px(6).py(1).rounded(4).text_size(11).bg(t.raised).text_color(t.muted)
  .cursor_pointer().hover((s) => s.bg(t.hover).text_color(t.foreground)).on_click(onClick).child(text);

/** A clickable text control. */
export const control = (id, label, onClick, t, active = false) =>
  div().id(id).flex_none().px(6).py(2).rounded(5).text_size(11).cursor_pointer()
    .text_color(active ? t.foreground : t.dim).when(active, (el) => el.bg(t.raised))
    .hover((s) => s.bg(t.hover).text_color(t.foreground)).on_click(onClick).child(label);

/** The circling arrow, of one size wherever it stands. */
export const refreshIcon = () => svg("mods/agent-workbench/refresh.svg").size(14).flex_none();

/** The button that reads everything again, like the tab bar's own icons. Its icon is inset by 6 on every side. */
export const refreshButton = (onRefresh, t) => div().id("refresh").size(26).flex_none().flex().items_center()
  .justify_center().rounded(6).cursor_pointer().text_color(t.muted)
  .hover((s) => s.bg(t.hover).text_color(t.foreground)).on_click((_e, cx) => onRefresh(cx)).child(refreshIcon());

// The eight outer dots of a three by three grid, clockwise from the top left, as [column, row].
const RING = [[0, 0], [1, 0], [2, 0], [2, 1], [2, 2], [1, 2], [0, 2], [0, 1]];
const GAP = 5;
const DOT = 4;
const GRID = 2 * GAP + DOT;
const STEP_MS = 130;
// How bright the head is, then each dot of the tail behind it. A dot no step lights keeps the last one.
const FADE = [1, 0.8, 0.6, 0.45, 0.3];
const REST = 0.22;

/** Three by three dots whose bright one runs clockwise with a fading tail: a lead at work.
 *
 *  Herdr animates an element's text by itself and redraws nothing else, so each level of brightness is a text of its own
 *  over the resting dot, lit in its one step of eight; all of them share Herdr's clock. */
export function leadGrid(t) {
  const at = ([column, row], opacity) => div().absolute().left(column * GAP).top(row * GAP).w(DOT).h(DOT).opacity(opacity);
  const rest = (place, opacity) => at(place, opacity).rounded_full().bg(t.ansi4);
  const lit = RING.flatMap((place, index) => FADE.map((opacity, behind) => {
    const frames = RING.map((_, step) => (step === (index + behind) % RING.length ? "●" : " "));
    // A bare number would be a multiple of the text's size, and the dot would fall out of the grid.
    return at(place, opacity).flex().items_center().justify_center().text_size(5).line_height(`${DOT}px`).text_color(t.ansi4)
      .frames(frames, STEP_MS).child(frames[0]);
  }));
  return div().id("lead-grid").relative().flex_none().w(GRID).h(GRID)
    .children(RING.map((place) => rest(place, REST))).child(rest([1, 1], 0.45)).children(lit);
}

// As wide as the grid, so that the words of every plan start at one place.
const leadMark = (lead, t) => h_flex().flex_none().w(GRID).justify_center().text_color(colorOf(lead.tone, t)).child(lead.glyph);

/** What a plan's lead does, as the model's `runningLine` words it, with the total time at the end. */
export function runningRow(line, t) {
  const { lead, said, time } = line;
  return h_flex().gap(6).items_center().text_size(12)
    .when(Boolean(lead), (el) => el
      .child(lead.moves ? leadGrid(t) : leadMark(lead, t))
      .child(div().flex_none().text_color(colorOf(lead.tone, t)).child(lead.word)))
    .child(div().flex_1().min_w(0).truncate().text_color(t.dim).child(lead && said ? `· ${said}` : said))
    .child(div().flex_none().text_color(t.foreground).child(time));
}
