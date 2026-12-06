import test from "node:test";
import assert from "node:assert/strict";
import { evidenceCheer, projectBadge, projectBadges } from "./room_details.js";

test("一度届いた成功だけを1.2秒祝う。揺れ・古い証拠・歩行・退場・確認待ち・止め絵は再生しない", () => {
  const a = { evidenceAt: 100, evidence: { kind: "tested", ago: 1 }, zone: "desk" };
  const first = evidenceCheer(a, null, 20, true, true);
  assert.equal(first.since, 20);
  assert.equal(evidenceCheer(a, first, 21.1, true, true).since, 20);
  assert.equal(evidenceCheer({ ...a, evidenceAt: 102 }, first, 21.2, true, true).since, null);
  for (const [extra, stationary, live] of [[{ leaving: true }, true, true], [{ attention: true }, true, true],
    [{ zone: "queue" }, true, true], [{}, false, true], [{}, true, false], [{ evidence: { kind: "tested", ago: 121 } }, true, true]]) {
    const skipped = evidenceCheer({ ...a, ...extra }, null, 20, stationary, live);
    assert.equal(skipped.since, null);
    assert.equal(evidenceCheer(a, skipped, 21, true, true).since, null);
  }
});

test("同じ希望のプロジェクトも8件までは異なる印。追加と並べ替えで既存の印を保つ", () => {
  const keys = ["a", "i", "q", "y", "A", "I", "Q", "Y"];
  const before = projectBadges(keys.slice(0, 3));
  const all = projectBadges(keys.toReversed(), before);
  assert.equal(new Set(keys.map((k) => projectBadge(k, all))).size, 8);
  for (const k of before.keys()) assert.equal(projectBadge(k, before), projectBadge(k, all));
});
