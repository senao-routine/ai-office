import assert from "node:assert/strict";
import test from "node:test";
import { floorCardCoversActor, floorLayout } from "./floor_layout.js";
import { ROOM, roomLayout, SLOTS } from "./pxroom.js";

function people(count, allWorking = false) {
  const states = ["working", "working", "waiting", "waiting", "working", "resting"];
  const agents = Array.from({ length: count }, (_, i) => {
    const session = "floor-" + String(i).padStart(2, "0");
    return { id: session, session, state: allWorking ? "working" : states[i % 6], attention: !allWorking && i % 6 === 2 };
  });
  return roomLayout({ agents }).actors.sort((a, b) =>
    Number(b.attention) - Number(a.attention) || a.session.localeCompare(b.session));
}

function separated(a, b) {
  return a.x + a.w + 4 <= b.x || b.x + b.w + 4 <= a.x || a.y + a.h + 4 <= b.y || b.y + b.h + 4 <= a.y;
}

function checkGeometry(plan, actors, width, height) {
  const { pins, docked, scale, left, top } = plan;
  assert.deepEqual(new Set([...pins.keys(), ...docked]), new Set(actors.map((a) => a.session)));
  assert.equal(pins.size + docked.length, actors.length);
  const boxes = [...pins.values()];
  const obstacles = actors.flatMap((a) => [a, SLOTS[a.zone][a.slot]])
    .map(({ x, y }) => ({ x: left + (x - 1) * scale, y: top + (y - 2) * scale,
      w: (ROOM.robot.w + 2) * scale, h: (ROOM.robot.h + 2) * scale }));
  for (const [i, b] of boxes.entries()) {
    assert.ok(b.x >= 0 && b.y >= 0 && b.x + b.w <= width && b.y + b.h <= height);
    assert.ok([...boxes.slice(i + 1), ...obstacles].every((r) => separated(b, r)));
    if (b.tier === "medium") assert.ok(b.w <= ROOM.desk.pitchX * scale - 4 && b.h === 56);
  }
  if (boxes.some((b) => b.tier === "wide")) assert.ok(boxes.every((b) => b.tier === "wide") && !docked.length);
}

test("五つの窓寸法で一人から二十人まで、席・他の札・窓の縁を避ける", () => {
  // 横幅・窓の高さ・上下の帯の合計を順に並べる。
  for (const [w, h, bars] of [[390, 360, 128], [680, 480, 88], [1280, 720, 88], [1440, 900, 88], [1920, 1080, 88]]) {
    for (let n = 1; n <= 20; n++) {
      const actors = people(n), height = h - bars;
      const plan = floorLayout(actors, w, height);
      checkGeometry(plan, actors, w, height);
      if (plan.docked.length) {
        const remaining = height - Math.min(128, Math.ceil(height / 3));
        checkGeometry(floorLayout(actors, w, remaining), actors, w, remaining);
      }
    }
  }
});

test("十八人の仕事が二行に入り、大きい窓では十二人まで四行を保つ", () => {
  for (const bars of [80, 88, 96]) {
    const actors = people(18), plan = floorLayout(actors, 1440, 900 - bars);
    assert.equal(actors.length, 18);
    assert.ok([...plan.pins.values()].filter((b) => b.tier === "medium").length >= 17);
    for (const allWorking of [false, true]) {
      for (let n = 1; n <= 12; n++) {
        const wide = floorLayout(people(n, allWorking), 1920, 1080 - bars);
        assert.equal([...wide.pins.values()].filter((b) => b.tier === "wide").length, n);
      }
    }
  }
  const crowded = floorLayout(people(30), 1280, 720);
  assert.ok([...crowded.pins.values()].some((b) => b.tier === "medium"));
  assert.ok([...crowded.pins.values()].some((b) => b.tier === "compact"));
});

test("移動中のロボに札がかかったときは席と現在位置の両方を空ける", () => {
  const actors = people(6), plan = floorLayout(actors, 1440, 812);
  assert.equal(floorCardCoversActor(plan, actors), false);
  const box = plan.pins.get(actors[0].session);
  const moving = [{ ...actors[0], x: Math.round((box.x + box.w / 2 - plan.left) / plan.scale),
    y: Math.round((box.y + box.h / 2 - plan.top) / plan.scale) }, ...actors.slice(1)];
  assert.equal(floorCardCoversActor(plan, moving), true);
  const next = floorLayout(moving, 1440, 812);
  checkGeometry(next, moving, 1440, 812);
  assert.equal(floorCardCoversActor(next, moving), false);
});
