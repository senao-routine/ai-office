import tools from "./tools.json" with { type: "json" };

const modelNames = new Map(tools.flatMap(({ models }) => models.map(({ id, short }) => [id, short])));

export function toolById(id) {
  return tools.find((tool) => tool.id === id);
}

/**
 * 選び口の effort の候補（R144-M3-S2a）: モデルを選んだらそのモデルの列・指定しない（""）なら道具の列。どちらも道具の列の中だけ・表の並びのまま。
 * 表に無い道具・モデルは空（サーバーの office_tools.check と同じ約束＝選べない組を画面に出さない）。
 */
export function effortsFor(toolId, modelId = "") {
  const tool = toolById(toolId);
  if (!tool) return [];
  const model = modelId ? tool.models.find((m) => m.id === modelId) : null;
  if (modelId && !model) return [];
  return (model ? model.efforts : tool.efforts).filter((effort) => tool.efforts.includes(effort));
}

export function shortModelName(id) {
  if (typeof id !== "string" || !id) return "";
  const base = id.replace(/\[1m\]$/i, "") || id;
  const name = modelNames.get(base) ?? base;
  return base === id ? name : `${name} 1M`;
}
