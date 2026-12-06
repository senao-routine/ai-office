import test from "node:test";
import assert from "node:assert/strict";
import tools from "./tools.json" with { type: "json" };
import { effortsFor, shortModelName, toolById } from "./tools.js";

test("道具とモデルの ID は一意で、正本の表示名を引ける", () => {
  const ids = tools.flatMap((tool) => [tool.id, ...tool.models.map((model) => model.id)]);
  assert.equal(new Set(ids).size, ids.length);
  for (const tool of tools) {
    assert.equal(toolById(tool.id), tool);
    for (const model of tool.models) assert.equal(shortModelName(model.id), model.short);
  }
  assert.equal(toolById("unknown-tool"), undefined);
});

test("道具の effort の列・各モデルの effort は道具の列の中・名前だけの道具には候補がない", () => {
  const claude = ["low", "medium", "high", "xhigh", "max"];
  const expected = { claude, codex: [...claude, "ultra"], openclaw: [], bot: [], antigravity: [] };
  for (const [id, efforts] of Object.entries(expected)) {
    const tool = toolById(id);
    assert.deepEqual(tool.efforts, efforts);
    assert.equal(tool.models.length, { claude: 4, codex: 3 }[id] ?? 0);
    for (const model of tool.models) {
      assert.ok(model.efforts.length > 0, `${model.id} の effort が空`);
      assert.equal(new Set(model.efforts).size, model.efforts.length, `${model.id} の effort が重なる`);
      for (const effort of model.efforts) assert.ok(efforts.includes(effort), `${model.id} の ${effort} が道具の列に無い`);
    }
  }
});

test("表の並びは重い順＝各道具の最後の行が最軽量。Codex の最軽量の行は ultra を持たない（自己申告と同じ・R144-M3-S2a）", () => {
  const codex = toolById("codex");
  const lightest = codex.models.at(-1);
  assert.ok(!lightest.efforts.includes("ultra"), "最軽量の行が ultra を持つ");
  for (const model of codex.models.slice(0, -1)) assert.ok(model.efforts.includes("ultra"), `${model.short} の ultra が消えた`);
});

test("1M の行（末尾 [1m]）は id が一意で、元の行が表にある", () => {
  const ids = tools.flatMap((tool) => tool.models.map((model) => model.id));
  const wide = ids.filter((id) => /\[1m\]$/i.test(id));
  assert.equal(new Set(wide).size, wide.length);
  for (const id of wide) assert.ok(ids.includes(id.replace(/\[1m\]$/i, "")), `${id} の元の行が無い`);
});

test("--permission-mode の閉じた正の一覧は Claude の行の欄だけ・権限の確認を飛ばす値と「-」で始まる値を持たない", () => {
  for (const tool of tools) {
    if (tool.id !== "claude") { assert.equal(tool.permissionModes, undefined, `${tool.id} に一覧がある`); continue; }
    const modes = tool.permissionModes;
    assert.ok(Array.isArray(modes) && modes.length > 0);
    assert.equal(new Set(modes).size, modes.length);
    for (const mode of modes) assert.ok(typeof mode === "string" && mode && !mode.startsWith("-") && mode !== "bypassPermissions", mode);
  }
});

test("effortsFor: 指定しないなら道具の列・モデルを選べばそのモデルの列・表に無い組は空", () => {
  const codex = toolById("codex");
  assert.deepEqual(effortsFor("codex"), codex.efforts);
  assert.deepEqual(effortsFor("codex", ""), codex.efforts);
  for (const model of codex.models) assert.deepEqual(effortsFor("codex", model.id), model.efforts);
  assert.ok(!effortsFor("codex", codex.models.at(-1).id).includes("ultra"));
  assert.deepEqual(effortsFor("codex", toolById("claude").models[0].id), [], "別の道具のモデル");
  assert.deepEqual(effortsFor("codex", "no-such-model"), []);
  assert.deepEqual(effortsFor("no-such-tool"), []);
  assert.deepEqual(effortsFor("shell"), []);
});

test("未知のモデルは ID を保ち、未取得なら空にする", () => {
  assert.equal(shortModelName("custom-model-preview"), "custom-model-preview");
  assert.equal(shortModelName(undefined), "");
  assert.equal(shortModelName(""), "");
});

test("末尾の [1m] は既知・未知のどちらにも 1M と添える", () => {
  const model = toolById("claude").models[0];
  assert.equal(shortModelName(`${model.id}[1m]`), `${model.short} 1M`);
  assert.equal(shortModelName("custom-model[1m]"), "custom-model 1M");
  assert.equal(shortModelName("custom[1m]-preview"), "custom[1m]-preview");
});
