import tools from "./tools.json" with { type: "json" };

// 体の色と凡例の印は同じ表から引く。並びは凡例の読み順にする。
export const ROBOT_COLORS = Object.freeze({
  claude: "#554378", codex: "#e2bc65", gemini: "#3d9090", grok: "#dce9af",
  openclaw: "#96566d", bot: "#8fa4c2", other: "#1f2231",
});

export function robotKind(vendor) {
  const key = typeof vendor === "string" ? vendor.trim().toLowerCase() : "";
  if (key === "antigravity") return "gemini";
  return Object.hasOwn(ROBOT_COLORS, key) ? key : "other";
}

// 各道具の先頭と末尾を両端に取り、間を最寄りの段に丸める。
const ranks = new Map(tools.flatMap(({ models }) => models.map(({ id }, index) =>
  [id, 3 - Math.round(2 * index / Math.max(1, models.length - 1))])));

export function modelLights(model) {
  return typeof model === "string" ? ranks.get(model.replace(/\[1m\]$/i, "")) ?? 0 : 0;
}

export function robotPaint(kind, model, mode, projectTint) {
  if (mode === "project") return { shell: null, tint: projectTint, lights: 0 };
  return { shell: ROBOT_COLORS[kind], tint: ROBOT_COLORS[kind], lights: modelLights(model) };
}
