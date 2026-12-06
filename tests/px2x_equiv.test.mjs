import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { snapshot } from "../tools/px2x_snapshot.mjs";

const old = JSON.parse(readFileSync(new URL("./fixtures/px2x/v1.json", import.meta.url)));
const now = snapshot();

test("512×288 の家具・足元・通路と描画単位", () => {
  assert.deepEqual([now.constants.ROOM.w, now.constants.ROOM.h], [512, 288]);
  assert.ok(old.constants.graph.edges.length > 0);
  assert.deepEqual(now.constants, old.constants);
  assert.deepEqual(now.unchanged, old.unchanged);
});

test("固定ワールド6件の全員の区分・座標・空席", () => {
  assert.equal(Object.keys(old.layouts).length, 6);
  assert.ok(Object.values(old.layouts).every((l) => l.actors.length > 0));
  assert.deepEqual(now.layouts, old.layouts);
});

test("入場・散歩・用事を同じ時刻で再現する", () => {
  assert.ok(["life", "errands"].every((k) => old.motion[k].some((p) => p.away)));
  assert.deepEqual(now.motion, old.motion);
});

test("窓・端末画素比・パンごとの CSS 矩形", () => {
  assert.equal(old.rectangles.length, 180);
  assert.deepEqual(now.rectangles, old.rectangles);
});
