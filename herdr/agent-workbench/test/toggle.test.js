// The tab bar's button, mounted as Herdr mounts it (props `{ toggle: true }`).
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { mount } from "./mount.js";

const PANEL = "workbench-panel";
const tree = (hidden) => ({
  id: "root", type: "row",
  children: [{ id: "work", type: "column", children: [] }, { id: PANEL, type: "column", hidden, children: [] }],
});
const button = (hidden) => mount({ props: { toggle: true }, layout: tree(hidden) });

// spec: Panel button
test("a click on the icon toggles the panel's column", async () => {
  const view = await button(false);
  const controls = view.buttons();
  assert.equal(controls.length, 1, view.text());
  await view.press(controls[0][0]);
  assert.deepEqual(view.runs, [["layout.toggle", { id: PANEL }]]);
  assert.deepEqual(view.commands(), [], "the button reads nothing");
});

// Herdr's own sidebar button (its workspace-chrome mod's sidebar.svg): a frame with the sidebar's edge at x = 9.5.
const HERDR_SIDEBAR = '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M9.5 4v16"/>';

// spec: Panel button
test("the button is the mirror image of Herdr's sidebar icon with no text, with the panel open or closed", async () => {
  // Mirrored in a 24 wide box: the frame is centred, so only the edge moves, to 24 - 9.5.
  const mirrored = HERDR_SIDEBAR.replace("M9.5 ", `M${24 - 9.5} `);
  for (const hidden of [false, true]) {
    const view = await button(hidden);
    assert.equal(view.text().trim(), "", `hidden ${hidden}: the button carries no text`);
    const icons = view.nodes().filter((node) => node.tag === "svg").map((node) => node.path);
    assert.deepEqual(icons, ["mods/agent-workbench/panel.svg"], `hidden ${hidden}`);
  }
  const drawn = readFileSync(new URL("../panel.svg", import.meta.url), "utf8");
  assert.ok(drawn.includes('viewBox="0 0 24 24"') && drawn.includes(mirrored), drawn);
});
