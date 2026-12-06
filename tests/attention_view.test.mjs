// 葉の Head 骨は首にある。頭の中心・半径は実際の殻の頂点から採り、
// 既定の平行投影で顔と手を測る。カメラなしで本番の配置とリグを動かす。
import assert from "node:assert/strict";
import { test } from "node:test";
import { registerHooks } from "node:module";
import * as THREE from "../ui/vendor/three/three.module.min.js";
import { buildLayout } from "../ui/core/layout.js";
import { LAYOUT_SPECS } from "../ui/core/layout_specs.js";

registerHooks({ resolve(s, ctx, next) {
  return next(s.startsWith("/ui/") ? new URL(`..${s}`, import.meta.url).href : s, ctx);
} });
const { placeActor, ROOM_AZIMUTH, ROOM_ELEVATION } = await import("../ui/iso/actor_motion.js");
const { officeStops } = await import("../ui/iso/office.js");
const { makeSkeleton } = await import("../ui/iso/robot.js");
const { createRigKit } = await import("../ui/iso/rigbot.js");

// カメラは部屋の中心から方位45度・仰角40度。正射影なので全席で方向は同じ。
const camera = new THREE.Vector3().setFromSphericalCoords(1, (90 - ROOM_ELEVATION) * Math.PI / 180, ROOM_AZIMUTH * Math.PI / 180);
const v = () => new THREE.Vector3();
function headDome(rig) {
  const head = rig.mesh.skeleton.bones.find(b => b.name === "Head");
  const geometry = rig.mesh.geometry, points = geometry.attributes.position;
  const box = new THREE.Box3();
  // 位置属性は生成体の rest 軸（前 +x・横 z）。頭頂の細いアンテナを除く。
  const neck = rig.group.worldToLocal(head.getWorldPosition(v()));
  for (let i = 0; i < points.count; i++) {
    const p = v().fromBufferAttribute(points, i);
    if (p.y > neck.y && Math.abs(p.z - neck.z) > .12) box.expandByPoint(p);
  }
  const center = head.worldToLocal(rig.group.localToWorld(box.getCenter(v())));
  return { head, center, radius: box.getSize(v()).z / 2 };
}

for (const zone of ["desk", "queue", "meeting", "lounge"]) {
  test(`挙手が見える（${zone}・全間取りの全席・24コマ）`, t => {
    const material = new THREE.MeshBasicMaterial();
    const kit = createRigKit({ shell: material }, new THREE.Scene());
    const nodes = makeSkeleton(), rig = kit.attach(nodes), actor = { nodes, rig };
    const { head, center, radius } = headDome(rig);
    const wrist = rig.mesh.skeleton.bones.find(b => b.name === "R_Hand");
    let dot = Infinity, distance = Infinity, yawError = 0;
    for (const spec of Object.values(LAYOUT_SPECS)) {
      const layout = buildLayout(spec), boss = officeStops(spec, layout).boss;
      const seats = zone === "meeting" ? Object.values(layout.anchors.meeting.byRoom).flat() : layout.anchors[zone];
      for (const seat of seats) {
        const seated = zone !== "queue" && seat.role !== "stand" && seat.role !== "present";
        for (let i = 0; i < 24; i++) {
          const seconds = i / 3;
          const aim = placeActor(actor, seat, false, seated, seat.y, seat.yaw, seconds, true, boss);
          rig.apply("question", seconds, 0, seated, -Infinity, null, .37, 0, -Infinity, { ...aim, standing: !seated });
          const forward = nodes.visor.getWorldDirection(v());
          const delta = wrist.getWorldPosition(v()).sub(head.localToWorld(center.clone()));
          dot = Math.min(dot, forward.dot(camera));
          distance = Math.min(distance, delta.addScaledVector(camera, -delta.dot(camera)).length());
          const expectedYaw = seated ? seat.yaw : Math.atan2(boss.x - seat.x, boss.z - seat.z);
          yawError = Math.max(yawError, Math.abs(nodes.root.rotation.y - expectedYaw));
        }
      }
    }
    rig.dispose(); kit.dispose(); material.dispose();
    t.diagnostic(`最小内積 ${dot.toFixed(4)}・最小投影距離 ${distance.toFixed(4)}・頭半径 ${radius.toFixed(4)}`);
    assert.ok(dot > 0, "顔がカメラ側を向く");
    assert.ok(distance >= radius, "手が投影上で頭の外に出る");
    assert.equal(yawError, 0, "着席中は席の向き、列ではボス席の向き");
  });
}

test("幅の広い頭でも会議の横向き席から右手が見える", t => {
  const material = new THREE.MeshBasicMaterial({ side: THREE.DoubleSide });
  const kit = createRigKit({ shell: material }, new THREE.Scene());
  const nodes = makeSkeleton(), rig = kit.attach(nodes), actor = { nodes, rig };
  t.after(() => { rig.dispose(); kit.dispose(); material.dispose(); });
  const pos = rig.mesh.geometry.attributes.position;
  const wrist = rig.mesh.skeleton.bones.find(b => b.name === "R_Hand");
  const neckY = rig.bonePos("Head")[1] + .001;
  const ray = new THREE.Raycaster();
  const layout = buildLayout(LAYOUT_SPECS.M), boss = officeStops(LAYOUT_SPECS.M, layout).boss;
  const seats = Object.values(layout.anchors.meeting.byRoom).flat().filter(s => s.yaw === -Math.PI / 2);
  assert.ok(seats.length > 0);
  for (const vendor of ["codex", "openclaw"]) {
    rig.setVendorShape(vendor);
    for (const seat of seats) for (let i = 0; i < 24; i++) {
      const time = i / 3;
      const aim = placeActor(actor, seat, false, true, seat.y, seat.yaw, time, true, boss);
      rig.apply("question", time, 0, true, -Infinity, null, .37, 0, -Infinity, aim);
      rig.mesh.skeleton.update();
      ray.set(wrist.getWorldPosition(v()).addScaledVector(camera, 4), camera.clone().negate());
      const hidden = ray.intersectObject(rig.mesh, false).some(({ distance, face }) =>
        distance < 4 && [face.a, face.b, face.c].every(i => pos.getY(i) > neckY));
      assert.ok(!hidden, `${vendor} 席(${seat.x}, ${seat.z}) ${time}秒で頭が手を隠す`);
    }
  }
});
