// The tab bar's one icon for the panel: the mirror image of Herdr's own sidebar button, and no text.
import { div, svg } from "gpui-kit";
import { h_flex } from "gpui-base";

export function toggleView({ t, onToggle }) {
  return h_flex().size_full().items_center().justify_center().bg(t.chrome).border_b(1).border_color(t.border)
    .child(div().id("panel-toggle").size(26).flex_none().flex().items_center().justify_center().rounded(6)
      .cursor_pointer().text_color(t.muted).hover((s) => s.bg(t.hover).text_color(t.foreground))
      // The tab bar moves the window: the button keeps its own press.
      .on_mouse_down("left", (_e, cx) => cx.stop_propagation()).on_click((_e, cx) => onToggle(cx))
      .child(svg("mods/agent-workbench/panel.svg").size(15)));
}
