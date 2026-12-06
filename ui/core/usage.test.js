import assert from "node:assert/strict";
import { test } from "node:test";
import { formatUsageReset, usageRows } from "./usage.js";

const generatedAt = 1754000000;
const rowsFor = (...providers) => usageRows({ generatedAt, providers });

test("週だけの Claude と主・副が逆順の Codex を、実測窓だけで並べる", () => {
  const rows = rowsFor(
    { id: "codex", plan: "pro", windowMinutes: 10080, usedPercent: 3,
      secondary: { windowMinutes: 300, usedPercent: 0 } },
    { id: "claude", subscription: { sevenDay: { pct: 61.4, resetsAt: generatedAt + 9000 } } });
  assert.deepEqual(rows, [
    { tool: "claude", windows: [{ kind: "week", pct: 61, resetsAt: generatedAt + 9000, stale: false }] },
    { tool: "codex", plan: "pro", windows: [
      { kind: "5h", pct: 0, resetsAt: null, stale: false },
      { kind: "week", pct: 3, resetsAt: null, stale: false }] },
  ]);
});

test("推定・従量課金・欠けた値・未知の窓は使用枠に含めない", () => {
  assert.deepEqual(rowsFor({ id: "claude", pace: { pct: 83 }, subscription: { fiveHour: { pct: null } } },
    { id: "codex", windowMinutes: 1440, usedPercent: 90, secondary: { windowMinutes: 300 } },
    { id: "openai", pct: 91 }), []);
  assert.deepEqual(usageRows(null), []);
});

test("Claude の取得時点と Codex の元ファイルの時刻から、15 分以上前の実測を示す", () => {
  const board = { generatedAt, providers: [
    { id: "claude", subscription: { fiveHour: { pct: 42 }, staleSec: 899 } },
    { id: "codex", status: "stale", windowMinutes: 10080, usedPercent: 80, sourceMtime: generatedAt - 1800 },
  ] };
  assert.equal(usageRows(board)[0].windows[0].stale, false);
  const [claude, codex] = usageRows(board, generatedAt + 1);
  assert.equal(claude.windows[0].stale, true);
  assert.equal(claude.staleMinutes, 15);
  assert.equal(codex.windows[0].stale, true);
  assert.equal(codex.staleMinutes, 30);
});

test("使用率を整数の 0〜100 に収め、丸めだけでは注意・利用停止にしない", () => {
  for (const [used, pct] of [[-5, 0], [42.6, 43], [79.9, 79], [80, 80], [99.9, 99], [104, 100]]) {
    assert.equal(rowsFor({ id: "codex", secondary: { windowMinutes: 300, usedPercent: used } })[0].windows[0].pct, pct);
  }
});

test("戻る時刻は近ければ相対時間、翌日以降の遠い時刻は現地の曜日と時刻", () => {
  const thursday = new Date(2026, 10, 19, 9, 0).getTime() / 1000;
  assert.equal(formatUsageReset(thursday, thursday - 172800, "ja"), "木 9:00");
  assert.equal(formatUsageReset(thursday, thursday - 7200, "ja"), "2 時間後");
  assert.equal(formatUsageReset(thursday, thursday - 7200, "en"), "in 2 hours");
  assert.equal(formatUsageReset(thursday, thursday - 30, "ja"), "1 分後");
  assert.equal(formatUsageReset(null, thursday, "ja"), "");
  assert.equal(formatUsageReset(thursday, thursday + 60, "ja"), "");
});
