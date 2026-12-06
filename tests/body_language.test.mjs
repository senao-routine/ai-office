// 実際の部屋の状態更新と、描画に渡るスキンの骨を計る（WebGL は不要）。
import assert from "node:assert/strict";
import { test } from "node:test";
import * as THREE from "../ui/vendor/three/three.module.min.js";
import { agent, world, scene } from "./_iso_scene.mjs";
import { waitWavePhase } from "../ui/core/anim.js";
import { sampleClip } from "../ui/core/clip.js";
const { clipFor, createRigKit } = await import("../ui/iso/rigbot.js");
const { makeSkeleton } = await import("../ui/iso/robot.js");
const clips2 = (await import("../ui/iso/gen/robot_clips2.js")).default;

function kitFor(t) {
  const material = new THREE.MeshBasicMaterial();
  const kit = createRigKit({ shell: material }, new THREE.Scene());
  t.after(() => { kit.dispose(); material.dispose(); });
  return kit;
}

function room(t) {
  const s = scene();
  s.rigKit = kitFor(t);
  t.after(() => { for (const a of s.actors.values()) a.rig.dispose(); });
  return s;
}
const playing = a => clipFor(a.rigKind, a.rigFrame?.seated);

test("6 本だけを収録し、出勤・タップ・証拠・応答・退勤を実イベントの尺で終える", t => {
  assert.deepEqual(Object.keys(clips2.clips).sort(),
    ["agree", "fold_arms", "greet_01", "run", "victory_celebration", "wave_goodbye_01"]);
  const s = room(t);
  const update = (sec, roster, level = 1) => s.update(world(roster, level), sec);
  const a = agent("a"), b = agent("b");
  update(0, [a]); update(1, [a, b]);
  const actor = s.actors.get("a"), arrival = s.actors.get("b");
  assert.equal(playing(arrival), "greet_01");
  update(3.499, [a, b]); assert.equal(playing(arrival), "greet_01");
  update(3.5, [a, b]); assert.notEqual(playing(arrival), "greet_01");
  s.greet("a"); update(4, [a, b]); assert.equal(playing(actor), "greet_01");
  update(6.5, [a, b]); assert.equal(playing(actor), "sit");
  update(7, [a, b], 2); update(9.499, [a, b], 2); assert.equal(playing(actor), "victory_celebration");
  update(9.5, [a, b], 2); assert.equal(playing(actor), "sit");
  update(10, [{ ...a, attention: true, question: "?" }, b], 2);
  update(11, [a, b], 2); update(12.599, [a, b], 2); assert.equal(playing(actor), "agree");
  update(12.601, [a, b], 2); assert.equal(playing(actor), "sit");
  update(13, [b], 2); const start = actor.nodes.root.position.clone();
  update(14.599, [b], 2); assert.equal(playing(actor), "wave_goodbye_01");
  assert.equal(actor.nodes.root.position.distanceTo(start), 0);
  update(14.61, [b], 2); assert.equal(playing(actor), "walk");
  assert.ok(actor.nodes.root.position.distanceTo(start) > 0);
});

test("一覧の停止推定は立位で腕組み、着席で元の姿。列へ急ぐ脚にも挙手を重ねる", t => {
  const s = room(t), a = agent("a", { attention: true, approvalMin: 4 });
  s.update(world([a]), 1);
  const actor = s.actors.get("a");
  assert.equal(playing(actor), "fold_arms");
  const seated = world([a]); seated.agents[0].zone = "desk";
  s.update(seated, 2); assert.equal(playing(actor), "sit");
  s.anchorFor = a => ({ x: a.zone === "queue" ? 3 : -2, z: 1, y: 0, yaw: 0 });
  s.update(world([{ ...a, ask: { kind: "permission", min: 0 } }]), 3);
  assert.equal(actor.routeOpts.speed, 1.5);
  assert.equal(actor.rigKind, "run:question");
  assert.equal(playing(actor), "run");
});

test("3 人の枠は質問・計画・許可が先。応答・入退場・腕組みの同時発生も同じ枠", t => {
  const s = room(t);
  const people = Array.from({ length: 7 }, (_, i) => agent(String(i)));
  s.update(world(people), 0);
  const asks = ["question", "permission", "plan", "question"].map((kind, i) =>
    ({ ...people[i], attention: true, ask: kind === "plan" ? { tool: "ExitPlanMode" } : { kind } }));
  const events = [...asks, { ...people[4], attention: true, approvalMin: 1 }, agent("new")];
  s.greet("0"); s.update(world(events), 1);
  const active = () => [...s.actors.values()].filter(a =>
    a.rigKind.includes("question") || ["agree", "greet_01", "fold_arms", "wave_goodbye_01", "victory_celebration", "run"].includes(playing(a)));
  const raised = active();
  assert.equal(raised.length, 3);
  assert.ok(raised.every(a => a.rigKind.includes("question")));
  s.update(world([people[0], people[1], people[2], asks[3], ...events.slice(4)]), 1.5);
  assert.equal(active().length, 3);
  assert.ok(s.actors.get("3").rigKind.includes("question"));
});

test("待ちの 120 秒・300 秒境界と 2 秒の窓。手振りが質問の挙手と共存する", t => {
  for (const [s, phase] of [[120,null],[120.5,.5],[122,null],[130,null],[135,0],[137,null],
    [299,null],[300,0],[302,null],[310,0],[312,null],[315,null],[320,0]]) assert.equal(waitWavePhase(s), phase);
  const s = room(t), ask = agent("a", { attention: true, question: "?", age: 360 });
  const w = world([ask]);
  s.update(w, 0); s.greet("a"); const actor = s.actors.get("a");
  let minRaise = Infinity;
  for (let frame = 0; frame <= 12 * 30; frame++) {
    const sec = frame / 30;
    s.update(w, sec);
    assert.equal(playing(actor), sec % 10 < 2 ? "greet_01" : "look_around");
    const clearance = actor.rig.bonePos("R_Hand")[1] - actor.rig.bonePos("Head")[1];
    minRaise = Math.min(minRaise, clearance);
  }
  t.diagnostic(`挙手中の右手と首の最小高低差 ${minRaise.toFixed(3)}`);
  assert.ok(minRaise > 0);
});

// attention_view と同じく、首より上の殻からアンテナを除いて中心を求める。
const v = () => new THREE.Vector3();
const bone = (rig, name) => rig.mesh.skeleton.bones.find(b => b.name === name);
function headCenter(rig) {
  const head = bone(rig, "Head"), points = rig.mesh.geometry.attributes.position;
  const neck = rig.group.worldToLocal(head.getWorldPosition(v())), box = new THREE.Box3();
  for (let i = 0; i < points.count; i++) {
    const p = v().fromBufferAttribute(points, i);
    if (p.y > neck.y && Math.abs(p.z - neck.z) > .12) box.expandByPoint(p);
  }
  return head.worldToLocal(rig.group.localToWorld(box.getCenter(v())));
}

test("全所作の全コマと前後の補間で、両手が頭の半径の 0.8 倍以上離れる", t => {
  const kit = kitFor(t), results = [];
  for (const [kind, seconds, seated] of [
    ["approval",1.6,true], ["approval",1.6,false], ["walk:approval",1.6,false],
    ["enter",2.5,false], ["greet",2.5,true], ["greet",2.5,false],
    ["leave",1.6,false], ["celebrate",2.5,true], ["celebrate",2.5,false], ["walk:celebrate",2.5,false],
    ["stuck",6.4,false], ["run",2,false], ["question:wave",2,true], ["question:wave",2,false],
    ["walk:question:wave",2,false], ["run:question:wave",2,false], ["run:question",2,false],
  ]) {
    const rig = kit.attach(makeSkeleton()), center = headCenter(rig), head = bone(rig,"Head");
    const hands = [bone(rig,"R_Hand"),bone(rig,"L_Hand")];
    const moving = kind === "enter" || kind.startsWith("walk:") || kind.startsWith("run");
    const base = kind.includes("question") ? (moving ? "run:question" : "question") : seated ? "desk:" : moving ? "walk" : "idle";
    rig.apply(base, -1, 0, seated);
    let min = Infinity;
    for (let i = 0; i <= (seconds + .5) * 60; i++) {
      const sec = i / 60, active = sec < seconds, dist = moving ? sec * 1.5 : 0;
      rig.apply(active ? kind : base, sec, dist, seated, active ? 0 : seconds, active ? base : kind,
        .37, dist, active ? -Infinity : 0, { standing: !moving && !seated, speed: moving ? 1.5 : 0, dist });
      const h = head.localToWorld(center.clone());
      for (const wrist of hands) min = Math.min(min, wrist.getWorldPosition(v()).distanceTo(h));
    }
    rig.dispose(); results.push([kind, min]);
  }
  t.diagnostic(results.map(([k,d]) => `${k} ${d.toFixed(3)}`).join(" / "));
  assert.ok(results.every(([,d]) => d >= .357 * .8));
});

test("一発の所作は個体位相にかかわらず先頭から、腕組みは端の全骨が連続", t => {
  const kit = kitFor(t), rig = kit.attach(makeSkeleton());
  const joint = kit.clips.joints.indexOf("L_Forearm");
  for (const kind of ["enter","leave","celebrate","approval"]) {
    const clip = kit.clips.clips[clipFor(kind,false)];
    for (const elapsed of [0, .21, 1.55, 2.49]) {
      rig.apply(kind, 31 + elapsed, 0, false, 31, null, 2.1);
      const expected = sampleClip(clip,15,elapsed,false)[joint].r;
      assert.ok(bone(rig,"L_Forearm").quaternion.toArray().every((x,i) => Math.abs(x-expected[i]) < 1e-6));
    }
  }
  const fold = kit.clips.clips.fold_arms;
  // 量子化された端点そのものを比べる。sampleClip は補間側だけ正規化する。
  for (const tr of fold.tracks) {
    if (tr.r) assert.deepEqual(tr.r.slice(0, 4), tr.r.slice(-4));
    if (tr.t) assert.deepEqual(tr.t.slice(0, 3), tr.t.slice(-3));
  }
  rig.dispose();
});

test("7 つの見本を通して再生し、打鍵へ戻る補間を含めて手と頭の距離を保つ", async t => {
  const { motionPlayer, motionScript } = await import("../ui/iso/motion_lab.js");
  const kit = kitFor(t);
  for (const name of ["resolved", "enter", "leave", "evidence", "stuck", "run", "wait5"]) {
    const nodes = makeSkeleton(), rig = kit.attach(nodes), center = headCenter(rig);
    const play = motionPlayer(motionScript(name), { nodes, rig });
    const head = bone(rig, "Head"), hands = [bone(rig, "R_Hand"), bone(rig, "L_Hand")];
    let min = Infinity;
    for (let i = 0; i <= 360; i++) {
      play(i / 60);
      const h = head.localToWorld(center.clone());
      for (const wrist of hands) min = Math.min(min, wrist.getWorldPosition(v()).distanceTo(h));
    }
    rig.dispose();
    assert.ok(min >= .357 * .8, `${name} 最小距離 ${min}`);
  }
});

test("run の接地足の後退量を 1.5 m/秒・6 m で測る", t => {
  const rig = kitFor(t).attach(makeSkeleton());
  let explained = 0, prev;
  for (let i = 0; i <= 1500; i++) {
    const dist = i * .004;
    rig.apply("run", dist / 1.5, dist, false, -Infinity, null, .37, dist, -Infinity, { dist, speed: 1.5 });
    const left = bone(rig,"L_Foot").getWorldPosition(v()), right = bone(rig,"R_Foot").getWorldPosition(v());
    const planted = left.y <= right.y ? left : right;
    // リグの前はワールド +z（生成体の +x）。motion.test と同じ低い方の足を使う。
    const rel = planted.z - bone(rig,"Hip").getWorldPosition(v()).z;
    if (prev && prev.left === (planted === left) && rel < prev.rel) explained += prev.rel - rel;
    prev = { left: planted === left, rel };
  }
  rig.dispose();
  const slip = 1 - explained * 1.62 / 6;
  t.diagnostic(`run の滑り率 ${slip.toFixed(4)}`);
  assert.ok(Math.abs(slip) <= .25);
});
