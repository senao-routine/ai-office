// 見本の正本は行き先とイベント時刻だけ。体の位置・歩幅・骨・所作は部屋と共用する。
import * as THREE from "/ui/vendor/three/three.module.min.js";
import { APPROVAL_SECONDS, CELEBRATE_SECONDS, ENTER_SECONDS, LEAVE_SECONDS,
  routeDuration, routeMotion, seedOf, waitWavePhase, WALK_SPEED } from "/ui/core/anim.js";
import { isRaisedPose } from "/ui/core/overlay.js";
import { exprFor, blinkFace } from "/ui/core/expr.js";
import { frozen, loop, now, resetRand } from "/ui/platform/clock.js";
import { motionCadence } from "/ui/platform/motion_cadence.js";
import { installProbe } from "/ui/platform/probe.js";
import { gaitMotion, placeActor, ROOM_AZIMUTH, ROOM_ELEVATION } from "./actor_motion.js";
import { at, chair, desk, flat } from "./kit.js";
import { buildStaticBatches } from "./merge.js";
import { makeSkeleton, RobotBatch } from "./robot.js";
import { createRigKit, hasPreviewClip, STAND_LEAN_SECONDS } from "./rigbot.js";
import { makeMaterials } from "./scene3d.js";

const SEAT = [0, 0], QUEUE = [1.7, -1.3];
const WALK = { speed: WALK_SPEED }, RUN = { speed: 1.5 };
const SEED = seedOf("motion-lab");

// 各区間は直前の経路を到着後も保持する。止まった時の足の位相から座れる。
export function motionScript(name, clip = "agree") {
  const approach = [[-1.4, -1.2], [-1.4, 0], SEAT];
  const arrive = routeDuration(approach, WALK);
  const depart = [SEAT, [1.8, 0]];
  const rush = [[-2, -1.3], QUEUE];
  const work = "desk::work";
  let path = [SEAT], start = 0, base = 0, opts = WALK;
  const events = [];
  function pose(at, kind) {
    events.push({ at, kind, path, start, base, opts });
  }
  if (name === "walk" || name === "sit") {
    path = approach;
    start = name === "sit" ? -arrive : 0;
    pose(-Infinity, "walk");
    pose(start + arrive, "desk:");
    if (name === "sit") {
      base = routeMotion(path, start, 0, opts).dist;
      path = depart;
      start = 2 + STAND_LEAN_SECONDS;
      pose(2, "walk");
      pose(start + routeDuration(path, opts), "idle");
    }
  } else if (name === "desk") {
    pose(-Infinity, work);
    pose(30, "desk:");
  } else if (name === "attention") {
    pose(-Infinity, "desk:");
    pose(.6, "question");
    pose(3, "approval");
    pose(3 + APPROVAL_SECONDS, "desk:");
  } else if (name === "resolved") {
    pose(-Infinity, "question");
    pose(.5, "approval");
    pose(.5 + APPROVAL_SECONDS, "desk:");
  } else if (name === "enter") {
    path = approach;
    pose(0, "enter");
    pose(ENTER_SECONDS, "walk");
    pose(arrive, "desk:");
  } else if (name === "leave") {
    path = [[1.65, 0], [4.7, -1.1]];
    start = LEAVE_SECONDS;
    pose(0, "leave");
    pose(start, "exit");
    pose(start + routeDuration(path, opts), "idle");
  } else if (name === "evidence") {
    pose(-Infinity, work);
    pose(.5, "celebrate");
    pose(.5 + CELEBRATE_SECONDS, work);
  } else if (name === "stuck") {
    path = [QUEUE];
    pose(-Infinity, "idle");
    pose(.5, "stuck");
  } else if (name === "wait5") {
    path = [QUEUE];
    pose(-Infinity, "question");
    // 開始時点で 309 秒待ち。次の手振りは見本の 1 秒から。
    events[0].waitSeconds = 309;
  } else if (name === "clip") {
    if (!hasPreviewClip(clip)) throw new RangeError(`未知の clip: ${clip}`);
    return [{ at: 0, kind: "clip", clip, path: [[1.65, 0]], start: 0, base: 0, opts: WALK }];
  } else if (name === "run") {
    path = rush;
    opts = RUN;
    pose(-Infinity, "run");
    pose(routeDuration(path, opts), "queue:");
  } else {
    throw new Error("scene は walk / sit / desk / attention / run / clip / resolved / enter / leave / evidence / stuck / wait5 から選んでください");
  }
  return events;
}

// イベント境界の両側を一度ずつサンプルする。直接 ?t= に飛んでも、再生して
// 到達した時と同じ向き・同じ遷移元がリグに残る。中間フレームの数には依存しない。
export function motionPlayer(events, actor) {
  let index = -1, last = -Infinity;
  function sample(e, prev, t) {
    const m = routeMotion(e.path, e.start, t, e.opts);
    if (e.kind === "clip") {
      placeActor(actor, m, false, false, 0, 0, t, true);
      actor.rig.previewClip(e.clip, t - e.at);
      return e;
    }
    const walking = ["walk", "run", "enter", "exit"].includes(e.kind);
    const seated = !walking && !e.waitSeconds && !["idle", "queue:", "leave", "stuck"].includes(e.kind);
    const dist = e.base + m.dist;
    const gait = walking ? gaitMotion(m, dist, e.path, e.start, t, e.opts) : null;
    const aim = placeActor(actor, m, walking, seated, 0, seated ? 0 : m.yaw, t,
      false, isRaisedPose(e.kind) ? { x: -1, z: -5 } : null);
    actor.rig.apply(e.kind, t, dist, seated, e.at, prev?.kind ?? null, SEED, dist, prev?.at ?? -Infinity,
      { ...gait, ...aim, standing: !walking && !seated });
    return e;
  }
  return (t) => {
    if (t < last) {
      index = -1;
      delete actor.placement;
      delete actor.trYaw;
      delete actor.trY;
    }
    const wait = events[0].waitSeconds;
    if (wait !== undefined) {
      const base = events[0], waving = waitWavePhase(t + wait) !== null;
      const cycle = t - (t + wait) % 10;
      const wave = { ...base, kind: "question:wave", at: cycle };
      const raised = { ...base, at: cycle + (waving ? -8 : 2) };
      const [current, prev] = waving ? [wave, raised] : [raised, wave];
      if (last < current.at || t < last) sample(prev, null, current.at);
      last = t;
      return sample(current, prev, t);
    }
    last = t;
    index = Math.max(0, index);
    while (index + 1 < events.length && events[index + 1].at <= t) {
      const at = events[index + 1].at;
      sample(events[index], events[index - 1], at);
      index++;
      sample(events[index], events[index - 1], at);
    }
    return sample(events[index], events[index - 1], t);
  };
}

export function mountMotionLab(root, name = "walk", clip = "agree") {
  name ||= "walk";
  const events = motionScript(name, clip);
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.toneMapping = THREE.NeutralToneMapping;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFShadowMap;
  const canvas = renderer.domElement;
  canvas.style.cssText = "display:block;width:100%;height:100%";
  canvas.setAttribute("aria-label", "ロボットの動きの見本 " + name);
  root.append(canvas);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0xeae7e1);
  scene.add(new THREE.HemisphereLight(0xfffaf2, 0xd8d7dd, 1.6));
  const key = new THREE.DirectionalLight(0xfff8e9, 2);
  key.position.set(3, 6, 2);
  key.castShadow = true;
  key.shadow.mapSize.set(1024, 1024);
  key.shadow.normalBias = .012;
  scene.add(key);
  resetRand();
  const materials = makeMaterials("mobile");
  const floor = flat(32, 32);
  materials.floor.map.repeat.set(20, 20);
  const pieces = [{ geometry: floor, material: "floor", matrix: at(0, -.006, 0) },
    ...desk({ x: 0, z: .88, w: 1.35, d: .78, table: true }), ...chair({ x: 0, z: 0 }),
    { geometry: new THREE.BoxGeometry(.52, .025, .19), material: "kbd", matrix: at(0, .79, .62) }];
  if (name === "run") {
    // 列の足元の目印。急ぎ足の終点と、その先に続く列を示す。
    for (let i = 0; i < 3; i++) pieces.push({ geometry: flat(.055, .67), material: "steel",
      matrix: at(QUEUE[0] + .32 + i * .8, .002, QUEUE[1]) });
  }
  const furniture = buildStaticBatches(pieces, materials);
  for (const p of pieces) p.geometry.dispose();
  scene.add(...furniture);
  const kit = createRigKit(materials, scene);
  const robots = new RobotBatch(scene, materials, 1, { visorRig: kit.facePlate });
  const nodes = makeSkeleton();
  nodes.root.scale.setScalar(1.62);
  const rig = kit.attach(nodes);
  rig.setVendorShape("claude");
  const play = motionPlayer(events, { nodes, rig });
  const camera = new THREE.OrthographicCamera(-1, 1, 1.9, -1.9, .1, 60);
  const target = new THREE.Vector3();
  const accent = new THREE.Color();
  // ライブでは模型を組み終えたコマを 0 秒にする。?t= は指定された秒をそのまま使う。
  const origin = frozen ? 0 : now();
  let event, drawnAt;
  const cadence = motionCadence(canvas);
  const stage = { motionState: () => ({
    moving: ["walk", "run", "clip", "enter", "exit"].includes(event.kind),
    sinceMotion: drawnAt - event.at,
  }) };
  const draw = (t) => {
    drawnAt = t;
    event = play(t);
    const { kind } = event;
    const attention = isRaisedPose(kind), working = kind === "desk::work";
    const face = kind === "approval" ? "happy" : exprFor({ attention, state: working ? "working" : "waiting" }, t, SEED);
    robots.begin();
    robots.push(nodes, accent.setHex(attention ? 0xc0483a : working ? 0x7a9469 : 0xc28a3a),
      null, null, "claude", blinkFace(face, t, SEED), null, kit.headParts);
    robots.end();
    const p = nodes.root.position;
    target.set(p.x, 1.06, p.z);
    camera.position.set(p.x + 5.3, target.y + 2, p.z + 2.8);
    if (name === "attention") camera.position.setFromSphericalCoords(6, (90 - ROOM_ELEVATION) * Math.PI / 180,
      ROOM_AZIMUTH * Math.PI / 180).add(target);
    camera.lookAt(target);
    robots.faces.render(renderer, () => robots.facesRig.render(renderer, () => renderer.render(scene, camera)));
  };
  const resize = () => {
    const w = Math.max(1, root.clientWidth), h = Math.max(1, root.clientHeight);
    camera.right = camera.top * w / h;
    camera.left = -camera.right;
    camera.updateProjectionMatrix();
    renderer.setSize(w, h, false);
    draw(now() - origin);
  };
  resize();
  window.addEventListener("resize", resize);
  const stop = frozen ? () => {} : loop((t, dt) => {
    if (cadence.due("room", stage, t, dt)) draw(t - origin);
  });
  const uninstall = installProbe({ style: "iso", t: () => drawnAt, dumpWorld: () => ({ scene: name, clip: event.clip }),
    stats: () => ({ drawCalls: renderer.info.render.calls }) });
  return () => {
    stop();
    cadence.dispose();
    uninstall();
    window.removeEventListener("resize", resize);
    rig.dispose();
    kit.dispose();
    robots.dispose();
    robots.materials.visorRig.dispose();
    for (const mesh of furniture) mesh.geometry.dispose();
    const textures = new Set();
    for (const material of new Set(Object.values(materials))) {
      for (const value of Object.values(material)) if (value?.isTexture) textures.add(value);
      material.dispose();
    }
    for (const texture of textures) texture.dispose();
    key.shadow.dispose();
    renderer.dispose();
    renderer.forceContextLoss();
    canvas.remove();
  };
}
