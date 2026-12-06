import test from "node:test";
import assert from "node:assert/strict";
import tools from "./tools.json" with { type: "json" };
import { modelLights, robotKind, robotPaint, ROBOT_COLORS } from "./robot.js";
import { tintHash, tintIndex } from "./pxroom.js";

test("名簿の種類と別名を正規化し、未知の名前は中立にする", () => {
  for (const [vendor, kind] of Object.entries({ claude: "claude", codex: "codex", antigravity: "gemini",
    gemini: "gemini", " Grok ": "grok", bot: "bot", openclaw: "openclaw" })) assert.equal(robotKind(vendor), kind);
  for (const value of [undefined, null, "", "unknown", "constructor", "__proto__"]) assert.equal(robotKind(value), "other");
});

test("道具ごとのモデルの順を灯の数に写し、未登録のモデルは消灯する", () => {
  for (const { models } of tools.filter((tool) => tool.models.length)) {
    const lights = models.map(({ id }) => modelLights(id));
    assert.equal(lights[0], 3);
    if (lights.length > 1) assert.equal(lights.at(-1), 1);
    if (lights.length > 2) assert.ok(lights.includes(2));
    assert.deepEqual(lights, [...lights].sort((a, b) => b - a));
    assert.equal(modelLights(models[0].id + "[1m]"), 3);
  }
  for (const id of [null, "", "unknown"]) assert.equal(modelLights(id), 0);
});

test("プロジェクト色は衝突を解いた添字を保ち、体の上書きと灯を外す", () => {
  const palette = ["#123456", "#345678", "#56789a"];
  const tints = tintIndex(["a", "d"], palette.length);
  assert.equal(tintHash("a") % 3, tintHash("d") % 3);
  assert.notEqual(tints.get("a"), tints.get("d"));
  for (const index of tints.values()) {
    const model = tools[0].models[0].id;
    const paint = robotPaint("claude", model, "project", palette[index]);
    assert.equal(palette.indexOf(paint.tint), index);
    assert.equal(paint.shell, null);
    assert.equal(paint.lights, 0);
    assert.equal(robotPaint("claude", model, undefined, palette[index]).shell, ROBOT_COLORS.claude);
  }
});

test("種類の色はグレースケールでも明度の段を分ける", () => {
  const lightness = (color) => {
    const rgb = color.slice(1).match(/../g).map((v) => parseInt(v, 16) / 255)
      .map((v) => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    return 116 * Math.cbrt(rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722) - 16;
  };
  const levels = Object.values(ROBOT_COLORS).map(lightness).sort((a, b) => a - b);
  for (let i = 1; i < levels.length; i++) assert.ok(levels[i] - levels[i - 1] >= 7);
});
