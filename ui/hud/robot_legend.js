import { ROBOT_COLORS } from "../core/robot.js";
import { el } from "./shell.js";

export function robotName(kind, T) {
  return T(["codex", "gemini", "grok"].includes(kind) ? "robot_" + kind : "board_vendor_" + kind);
}

export function robotSwatch(kind) {
  const mark = el("i", "robot-swatch");
  mark.setAttribute("aria-hidden", "true");
  mark.style.backgroundColor = ROBOT_COLORS[kind];
  return mark;
}

export function createRobotLegend(T) {
  const node = el("div", "robot-legend");
  node.setAttribute("role", "group");
  node.hidden = true;
  let previous;
  function update(kinds, mode) {
    const present = new Set(kinds);
    const keys = Object.keys(ROBOT_COLORS).filter((kind) => present.has(kind));
    const caption = T("robot_lights");
    const signature = [mode, caption, ...keys].join("|");
    if (previous === signature) return;
    previous = signature;
    node.hidden = mode === "project" || !keys.length;
    node.replaceChildren();
    if (node.hidden) return;
    node.setAttribute("aria-label", T("set_robot_vendor"));
    for (const kind of keys) {
      const item = el("span", "robot-key");
      item.dataset.robotKind = kind;
      item.append(robotSwatch(kind), robotName(kind, T));
      node.append(item);
    }
    node.append(el("span", "robot-lights", caption));
  }
  return { node, update };
}
