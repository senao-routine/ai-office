// R137-S0: 3D のロボの「滑らかさ」と「人らしさ」を数で見る門（計画書 ~/.claude/plans/r137-motion-3d.md の「検査」）。
//
// なぜ: 本人（2026-11-18）「3D のアバター、もうちょっと滑らかに・より人間チックに」。
// 硬く見える原因は計って分かった＝角で向きが 1 コマで変わる・等速で動き出して止まる・歩行中の腰の上下が 0・
// 脚が体高の 1 割で足が滑る・席の打鍵が全員同じ正弦波・遷移が一律 0.45 秒。見た目の好みではなく、ここに数で固定する。
//
// 契約（実装が満たす関数。全部 ui/core か rigbot.js の純関数＝時刻・乱数・DOM に触らない）:
//   ui/core/cadence.js  frameRate({surface, mode, moving, sinceMotion, sinceTouch, sinceDrop}) → fps
//   ui/core/anim.js     routeMotion(path, startedAt, t, {speed, obstacles}) → {x, z, u, yaw, dist, total, speed, turn}
//                       routeDuration(path, {speed, obstacles}) → 秒
//   ui/iso/rigbot.js    walkClipTime(dist, duration) → walk clip の秒（dist に対して単調）
//                       transitionSeconds(fromClip, toClip) / transitionWeight(fromClip, toClip, s) → 0..1
//   ui/core/overlay.js  overlayFor(kind, t, seed, since, motion)  motion = {dist, speed, turn, accel, look}
//                       差分は今の 2 種（q／axis+angle）に加えて { bone, offset:[x,y,z] }（体の軸での平行移動）と
//                       { bone, amplify:k }（clip の回転の rest からの差を k 倍＝slerp(rest, clip, k)）。差分は配列の順に適用する
//   ui/core/life.js     excursionFor(agent, t, ctx) / idleLifeFor(agent, t, ctx)
//                       ctx = { coffee:{x,z}|null, idleSpots, home:[x,z], travelSeconds(from, to) }
// まだ無い関数は「今の実装の写し」で計る＝赤の文に**今の値**が出る（直す前の記録）。写しは段の検収で消す。
//
// 体の軸（tests/rigbot.test.mjs の FK と同じ）: +x=前・+y=上・+z=右。向き yaw は scene3d と同じ atan2(dx, dz)＝増える向きが左回り。
import assert from "node:assert/strict";
import { test } from "node:test";
import { registerHooks } from "node:module";

registerHooks({ resolve(specifier, context, next) {
  if (specifier.startsWith("/ui/")) return next(new URL(`..${specifier}`, import.meta.url).href, context);
  return next(specifier, context);
} });

const anim = await import("../ui/core/anim.js");
const rigbot = await import("../ui/iso/rigbot.js");
const overlay = await import("../ui/core/overlay.js");
const { decodeClips, sampleClip, slerp } = await import("../ui/core/clip.js");
const { buildLayout } = await import("../ui/core/layout.js");
const { DEFAULT_SPEC } = await import("../ui/core/layout_specs.js");
const { routePath, walkGraph } = await import("../ui/core/nav.js");
const optional = async (path) => { try { return await import(path); } catch (e) { if (e.code === "ERR_MODULE_NOT_FOUND") return null; throw e; } };
const cadence = await optional("../ui/core/cadence.js");
const life = await optional("../ui/core/life.js");

const BODY_SCALE = 1.62;   // scene3d の actor.nodes.root.scale（体の単位 → 部屋のメートル）

// ── 今の実装の写し（契約の関数がまだ無いときだけ使う・直す前の値を測るため） ──────────────
const legacyRoute = (path, startedAt, t, o = {}) => {
  const m = anim.pathTravel(path, startedAt, t, o.speed ?? anim.RIG.speed);
  return { ...m, speed: m.u < 1 && m.total > 0 ? (o.speed ?? anim.RIG.speed) : 0, turn: 0 };
};
const routeMotion = anim.routeMotion ?? legacyRoute;
const routeDuration = anim.routeDuration ?? ((path, o = {}) => {
  let total = 0;
  for (let i = 1; i < path.length; i++) total += Math.hypot(path[i][0] - path[i - 1][0], path[i][1] - path[i - 1][1]);
  return total / (o.speed ?? anim.RIG.speed);
});
const clipData = decodeClips((await import("../ui/iso/gen/robot_clips.js")).default);
const WALK = clipData.clips.walk;
const walkClipTime = rigbot.walkClipTime ?? ((dist, duration) => {
  const cycles = dist / rigbot.WALK_STRIDE;
  const capped = Math.min(cycles, dist / (anim.RIG.speed * duration) * rigbot.WALK_RATE_MAX);
  return capped * duration;
});
const transitionSeconds = rigbot.transitionSeconds ?? (() => 0.45);
const transitionWeight = rigbot.transitionWeight ?? ((a, b, s) => anim.smoothstep(0, 0.45, s));
const overlayFor = (kind, t, seed, since = Infinity, motion = null) => overlay.overlayFor(kind, t, seed, since, motion);

test("契約の関数がそろっている（無いものは今の実装の写しで測っている＝この下の門は今の値で赤になる）", () => {
  const missing = [
    !cadence?.frameRate && "ui/core/cadence.js frameRate",
    !anim.routeMotion && "anim.js routeMotion",
    !anim.routeDuration && "anim.js routeDuration",
    !rigbot.walkClipTime && "rigbot.js walkClipTime",
    !rigbot.transitionSeconds && "rigbot.js transitionSeconds",
    !rigbot.transitionWeight && "rigbot.js transitionWeight",
    !life?.excursionFor && "ui/core/life.js excursionFor",
    !life?.idleLifeFor && "ui/core/life.js idleLifeFor",
  ].filter(Boolean);
  assert.deepEqual(missing, [], `まだ無い: ${missing.join(" / ")}`);
});

// ── S1 コマ数 ─────────────────────────────────────────────────────────────
test("S1 コマ数: 動いている間 60・静か 30・小窓 12・控えめは今の値・描けなかったら 10 秒は 30 まで", () => {
  assert.ok(cadence?.frameRate, "ui/core/cadence.js の frameRate が無い（今は Mac 24・小窓 8・スマホ 30 の固定）");
  const f = (o) => cadence.frameRate({ surface: "room", mode: "auto", moving: false, sinceMotion: Infinity,
    sinceTouch: Infinity, sinceDrop: Infinity, ...o });
  assert.equal(f({ moving: true }), 60, "誰かが歩いている間");
  assert.equal(f({ sinceMotion: 0.5 }), 60, "姿勢の遷移・構図の寄せ直しから 0.8 秒以内");
  assert.equal(f({ sinceMotion: 1.2 }), 30, "動きが止まって 0.8 秒を過ぎたら静か");
  assert.equal(f({ sinceTouch: 1.5 }), 60, "指で触ってから 2 秒");
  assert.equal(f({ sinceTouch: 2.5 }), 30);
  assert.equal(f({}), 30, "静か");
  assert.equal(f({ surface: "phone" }), 30);
  assert.equal(f({ surface: "phone", moving: true }), 60);
  assert.equal(f({ surface: "pip", moving: true }), 12, "小窓は動いていても 12");
  assert.equal(f({ surface: "pip" }), 12);
  assert.equal(f({ mode: "calm", moving: true }), 24, "控えめ＝今の Mac の値");
  assert.equal(f({ mode: "calm", surface: "phone", moving: true }), 30, "控えめ＝今のスマホの値");
  assert.equal(f({ mode: "calm", surface: "pip" }), 8, "控えめ＝今の小窓の値");
  assert.equal(f({ moving: true, sinceDrop: 3 }), 30, "コマを落としたら 10 秒は 30 まで");
  assert.equal(f({ moving: true, sinceDrop: 11 }), 60, "10 秒経ったら戻す");
});

// ── S2 経路と向き ────────────────────────────────────────────────────────
const lay = buildLayout(DEFAULT_SPEC);
const graph = walkGraph();
const OBST = graph.obstacles;
const coffeeF = lay.furnishings.find((f) => f.id === "coffee");
const STOPS = {
  entrance: [DEFAULT_SPEC.entrance.x, lay.WALL.front - DEFAULT_SPEC.entrance.fromFront],
  coffee: [coffeeF.x, coffeeF.z + (coffeeF.approach ?? 1.1)],
  queue0: [lay.anchors.queue[0].x, lay.anchors.queue[0].z],
  queue5: [lay.anchors.queue[5].x, lay.anchors.queue[5].z],
};
const SEATS = lay.anchors.desk.map((a) => [a.x, a.z]);
/** 全ての席 ↔ 入口・コーヒー・列（行きと帰り）＋ボスの見回り。 */
const ROUTES = [];
for (const [i, seat] of SEATS.entries()) for (const [name, stop] of Object.entries(STOPS)) {
  ROUTES.push({ name: `席${i}→${name}`, path: routePath(seat, stop, graph) });
  ROUTES.push({ name: `${name}→席${i}`, path: routePath(stop, seat, graph) });
}
const BOSS_ROUTE = lay.bossWalk?.length > 1 ? lay.bossWalk.map((p) => (Array.isArray(p) ? p : [p.x, p.z])) : null;
const opts = (o = {}) => ({ obstacles: OBST, ...o });
const DT = 1 / 120;
const wrap = (a) => Math.atan2(Math.sin(a), Math.cos(a));
/** 経路を 1/120 秒刻みで最後まで歩かせ、向きの速さ・速さの変化・位置の跳び・終点を返す。 */
function walkThrough(path, o) {
  const dur = routeDuration(path, o);
  const rows = [];
  for (let i = 0; i <= (dur + 1) / DT; i++) { const t = i * DT; rows.push({ t, ...routeMotion(path, 0, t, o) }); }
  let yawRate = 0, accel = 0, jump = 0, yawAt = 0, accelAt = 0, prevSpeed = 0;   // 歩き出す前は止まっている
  for (let i = 1; i < rows.length; i++) {
    const a = rows[i - 1], b = rows[i];
    const step = Math.hypot(b.x - a.x, b.z - a.z);
    jump = Math.max(jump, step);
    const moving = step > 1e-7 || a.u < 1;
    if (moving && b.u < 1 && a.u < 1) {
      const r = Math.abs(wrap(b.yaw - a.yaw)) / DT;
      if (r > yawRate) { yawRate = r; yawAt = a.t; }
    }
    const v = step / DT;
    const acc = Math.abs(v - prevSpeed) / DT;
    if (acc > accel) { accel = acc; accelAt = a.t; }
    prevSpeed = v;
  }
  return { rows, dur, yawRate, accel, jump, yawAt, accelAt, last: rows[rows.length - 1] };
}

test("S2 向きの速さ: 全ての経路で 5 rad/秒 以下（角で 1 コマで向きが変わらない）", () => {
  const bad = [];
  for (const r of ROUTES) {
    const w = walkThrough(r.path, opts());
    if (w.yawRate > 5) bad.push(`${r.name} ${w.yawRate === Infinity ? "∞" : w.yawRate.toFixed(1)}（${w.yawAt.toFixed(2)} 秒）`);
  }
  if (BOSS_ROUTE) {
    const w = walkThrough(BOSS_ROUTE, opts({ speed: 0.9 }));
    if (w.yawRate > 5) bad.push(`ボス ${w.yawRate.toFixed(1)}`);
  }
  assert.deepEqual(bad.slice(0, 6), [], `向きが速すぎる経路 ${bad.length}/${ROUTES.length + 1}（先頭 6 件）`);
});

test("S2 速さの変化: 歩き出しも到着も曲がり角も 3.5 m/秒² 以下・止まるときは速さ 0 へ", () => {
  const bad = [];
  for (const r of ROUTES) {
    const w = walkThrough(r.path, opts());
    if (w.accel > 3.5) bad.push(`${r.name} ${w.accel.toFixed(0)}（${w.accelAt.toFixed(2)} 秒）`);
  }
  assert.deepEqual(bad.slice(0, 6), [], `速さが跳ぶ経路 ${bad.length}/${ROUTES.length}（先頭 6 件）`);
});

test("S2 巡航・急ぎ・ボスの速さ（長い直線の途中で測る）", () => {
  const long = ROUTES.map((r) => ({ r, w: walkThrough(r.path, opts()) })).sort((a, b) => b.w.dur - a.w.dur)[0];
  const mid = long.w.rows[Math.floor(long.w.rows.length * 0.5)];
  assert.ok(mid.speed > 0.85 && mid.speed < 1.05, `巡航 ${mid.speed.toFixed(2)} m/秒（0.95 前後へ・今は 1.25 一定）`);
  const run = routeMotion(long.r.path, 0, routeDuration(long.r.path, opts({ speed: 1.5 })) / 2, opts({ speed: 1.5 }));
  assert.ok(Math.abs(run.speed - 1.5) < 0.2, `急ぎ ${run.speed.toFixed(2)}`);
});

test("S2 位置は連続・始点から出て終点にぴったり着く・道のりは折れ線から 5% 以内", () => {
  const bad = [];
  for (const r of ROUTES) {
    const w = walkThrough(r.path, opts());
    const first = w.rows[0], end = r.path[r.path.length - 1], start = r.path[0];
    if (Math.hypot(first.x - start[0], first.z - start[1]) > 1e-6) bad.push(`${r.name} 始点がずれる`);
    if (w.last.u !== 1 || Math.hypot(w.last.x - end[0], w.last.z - end[1]) > 1e-6) bad.push(`${r.name} 終点に着かない`);
    if (w.jump > 1.6 * DT * 1.5) bad.push(`${r.name} 1/120 秒で ${w.jump.toFixed(3)} 跳ぶ`);
    const poly = r.path.slice(1).reduce((s, p, i) => s + Math.hypot(p[0] - r.path[i][0], p[1] - r.path[i][1]), 0);
    if (poly > 0.05 && Math.abs(w.last.total - poly) / poly > 0.05) bad.push(`${r.name} 道のり ${w.last.total.toFixed(2)} / 折れ線 ${poly.toFixed(2)}`);
  }
  assert.deepEqual(bad.slice(0, 6), [], `${bad.length} 件`);
});

/** 経路（点列）が矩形の縁を横切る点。 */
function crossings(points, r) {
  const out = [];
  const edges = [[[r.x1, r.z1], [r.x2, r.z1]], [[r.x2, r.z1], [r.x2, r.z2]], [[r.x2, r.z2], [r.x1, r.z2]], [[r.x1, r.z2], [r.x1, r.z1]]];
  for (let i = 1; i < points.length; i++) {
    const [ax, az] = points[i - 1], [bx, bz] = points[i];
    for (const [[cx, cz], [dx, dz]] of edges) {
      const den = (bx - ax) * (dz - cz) - (bz - az) * (dx - cx);
      if (Math.abs(den) < 1e-12) continue;
      const s = ((cx - ax) * (dz - cz) - (cz - az) * (dx - cx)) / den;
      const u = ((cx - ax) * (bz - az) - (cz - az) * (bx - ax)) / den;
      if (s >= 0 && s <= 1 && u >= 0 && u <= 1) out.push([ax + s * (bx - ax), az + s * (bz - az)]);
    }
  }
  return out;
}

test("S2 丸めた経路が什器を突き抜けない（矩形の縁を横切るのは折れ線が横切る所＝席の出入り・扉だけ）", () => {
  const bad = [];
  for (const r of ROUTES) {
    const w = walkThrough(r.path, opts());
    const pts = w.rows.filter((_, i) => i % 3 === 0).map((row) => [row.x, row.z]);
    for (const rect of OBST) {
      const mine = crossings(pts, rect), poly = crossings(r.path, rect);
      for (const c of mine) {
        if (!poly.some((p) => Math.hypot(p[0] - c[0], p[1] - c[1]) < 0.6)) { bad.push(`${r.name} が ${rect.id} を (${c[0].toFixed(2)}, ${c[1].toFixed(2)}) で横切る`); break; }
      }
    }
  }
  assert.deepEqual(bad.slice(0, 6), [], `${bad.length} 件`);
});

test("S2 同じ時刻 → 同じ位置（2 回呼んでも・時刻を逆にたどっても一致）", () => {
  const path = ROUTES[3].path, dur = routeDuration(path, opts());
  const n = Math.floor(dur / 0.37), fwd = [], back = [];
  for (let i = 0; i <= n; i++) fwd.push(routeMotion(path, 10, 10 + i * 0.37, opts()));
  for (let i = n; i >= 0; i--) back.unshift(routeMotion(path, 10, 10 + i * 0.37, opts()));
  for (let i = 0; i < fwd.length; i++) assert.deepEqual(fwd[i], back[i]);
});

// ── 体の FK（tests/rigbot.test.mjs と同じ解き方に、平行移動の差分を足したもの） ────────────
const body = (await import("../ui/iso/gen/robot_body.js")).default;
const sk = body.skeleton;
const qmul = (a, b) => [a[3]*b[0]+a[0]*b[3]+a[1]*b[2]-a[2]*b[1], a[3]*b[1]-a[0]*b[2]+a[1]*b[3]+a[2]*b[0],
  a[3]*b[2]+a[0]*b[1]-a[1]*b[0]+a[2]*b[3], a[3]*b[3]-a[0]*b[0]-a[1]*b[1]-a[2]*b[2]];
const qconj = (q) => [-q[0], -q[1], -q[2], q[3]];
const qrot = (q, v) => { const [x, y, z, w] = q, [vx, vy, vz] = v;
  const ix = w*vx + y*vz - z*vy, iy = w*vy + z*vx - x*vz, iz = w*vz + x*vy - y*vx, iw = -x*vx - y*vy - z*vz;
  return [ix*w + iw*-x + iy*-z - iz*-y, iy*w + iw*-y + iz*-x - ix*-z, iz*w + iw*-z + ix*-y - iy*-x]; };
const qaxis = (a, ang) => { const n = Math.hypot(...a) || 1, s = Math.sin(ang / 2); return [a[0]/n*s, a[1]/n*s, a[2]/n*s, Math.cos(ang / 2)]; };
const nodeOf = new Map(sk.joints.map((ni, j) => [sk.nodes[ni].name, { ni, j }]));
const depth = (i) => { let d = 0; for (let j = sk.nodes[i].parent; j >= 0; j = sk.nodes[j].parent) d++; return d; };
const ORDER = sk.nodes.map((_, i) => i).sort((a, b) => depth(a) - depth(b));
function fk(local, offsets = new Map()) {
  const W = [];
  for (const i of ORDER) {
    const l = local[i] || sk.nodes[i], p = sk.nodes[i].parent;
    if (p < 0) { W[i] = { p: [...l.t], q: [...l.r] }; continue; }
    let lt = l.t;
    const off = offsets.get(i);
    if (off) { const o = qrot(qconj(W[p].q), off); lt = [lt[0] + o[0], lt[1] + o[1], lt[2] + o[2]]; }
    const v = qrot(W[p].q, lt);
    W[i] = { p: [W[p].p[0]+v[0], W[p].p[1]+v[1], W[p].p[2]+v[2]], q: qmul(W[p].q, l.r) };
  }
  return W;
}
const REST = fk([]);
const bone = (name) => { const b = nodeOf.get(name); assert.ok(b, `骨 ${name} が無い`); return b; };
/** clip を時刻 clipT で取り、所作の差分を足して FK を解く。 */
function solve(clipName, clipT, entries, loop = true) {
  const sample = sampleClip(clipData.clips[clipName], clipData.fps, clipT, loop);
  const local = [];
  for (let j = 0; j < sk.joints.length; j++) {
    const ni = sk.joints[j], r0 = sk.nodes[ni], s = sample[j];
    local[ni] = { r: s?.r ? [...s.r] : [...r0.r], t: s?.t ? [r0.t[0]+s.t[0], r0.t[1]+s.t[1], r0.t[2]+s.t[2]] : [...r0.t] };
  }
  const offsets = new Map();
  for (const e of entries) {
    const { ni, j } = bone(e.bone);
    if (e.offset) { const o = offsets.get(ni) || [0, 0, 0]; offsets.set(ni, [o[0] + e.offset[0], o[1] + e.offset[1], o[2] + e.offset[2]]); }
    else if (e.amplify !== undefined) local[ni].r = slerp(sk.nodes[ni].r, local[ni].r, e.amplify);
    else if (e.q) local[ni].r = slerp(sample[j]?.r || sk.nodes[ni].r, e.q, e.w);
    else local[ni].r = qmul(local[ni].r, qaxis(qrot(qconj(REST[ni].q), e.axis), e.angle));
  }
  const W = fk(local, offsets);
  const at = (name) => W[bone(name).ni];
  const head = at("Head");
  return { W, hip: at("Hip").p, head: head.p, lFoot: at("L_Foot").p, rFoot: at("R_Foot").p, rHand: at("R_Hand").p, lHand: at("L_Hand").p,
    fwd: qrot(head.q, qrot(qconj(REST[bone("Head").ni].q), [1, 0, 0])) };
}
/** 速さ speed で dist まで歩いたときの姿（向きの曲がり turn・加速 accel）。 */
function walkAt(dist, speed, extra = {}) {
  const motion = { dist, speed, turn: 0, accel: 0, ...extra };
  return solve("walk", walkClipTime(dist, WALK.duration), overlayFor("walk", dist / speed, 0.37, Infinity, motion));
}

// ── S3 歩く体 ────────────────────────────────────────────────────────────
/** 1 周期ぶん歩かせて、腰の上下・左右・足の滑り・歩調を測る（体の単位。部屋では ×1.62）。 */
function gait(speed) {
  const step = 0.004, D = 6;
  let explained = 0, prev = null, hipY = [], hipZ = [];
  for (let d = 0; d <= D; d += step) {
    const p = walkAt(d, speed);
    const planted = p.lFoot[1] <= p.rFoot[1] ? "l" : "r";
    const foot = planted === "l" ? p.lFoot : p.rFoot;
    const rel = foot[0] - p.hip[0];
    if (prev && prev.planted === planted && rel < prev.rel) explained += prev.rel - rel;
    prev = { planted, rel };
    if (d >= 2) { hipY.push(p.hip[1]); hipZ.push(p.hip[2]); }
  }
  const range = (a) => Math.max(...a) - Math.min(...a);
  const clipSecPerMeter = (walkClipTime(4, WALK.duration) - walkClipTime(2, WALK.duration)) / 2;
  return {
    slip: 1 - (explained * BODY_SCALE) / D,
    bob: range(hipY), sway: range(hipZ),
    cyclesPerSec: (clipSecPerMeter / WALK.duration) * speed,
  };
}

test("S3 足の滑り率（1 − 足で説明できる進み ÷ 体の進み）が巡航で 0.25 以下", () => {
  const g = gait(0.95);
  assert.ok(g.slip <= 0.25, `滑り率 ${g.slip.toFixed(2)}（腰の上下・歩調・脚の振りで下げる）`);
  assert.ok(g.cyclesPerSec <= 2.5, `歩調 ${g.cyclesPerSec.toFixed(2)} 周期/秒は回りすぎ（1 周期 0.4 秒より速い足は見られない）`);
});

test("S3 歩行中の腰の上下 0.010〜0.035・左右の揺れ 0.004〜0.030（体の単位＝板のまま滑らない）", () => {
  const g = gait(0.95);
  assert.ok(g.bob >= 0.010 && g.bob <= 0.035, `腰の上下 ${g.bob.toFixed(4)}`);
  assert.ok(g.sway >= 0.004 && g.sway <= 0.030, `左右の揺れ ${g.sway.toFixed(4)}`);
});

test("S3 曲がる側へ体を傾け・頭が先に向く（左右対称）・加速で前へ傾く", () => {
  const d = 3.1;
  const straight = walkAt(d, 0.95), left = walkAt(d, 0.95, { turn: 2 }), right = walkAt(d, 0.95, { turn: -2 });
  const lean = (p) => (p.head[2] - p.hip[2]) - (straight.head[2] - straight.hip[2]);   // +z=右
  const headYaw = (p) => Math.atan2(-p.fwd[2], p.fwd[0]) - Math.atan2(-straight.fwd[2], straight.fwd[0]);   // 左が正
  assert.ok(lean(left) < -0.008, `左へ曲がるのに体が左へ傾かない（頭の横ずれ ${lean(left).toFixed(4)}）`);
  assert.ok(lean(right) > 0.008, `右へ曲がるのに体が右へ傾かない（${lean(right).toFixed(4)}）`);
  assert.ok(headYaw(left) > 0.08 && headYaw(left) < 0.6, `左へ曲がる先を頭が先に向かない（${headYaw(left).toFixed(3)} rad）`);
  assert.ok(headYaw(right) < -0.08 && headYaw(right) > -0.6, `右へ曲がる先を頭が先に向かない（${headYaw(right).toFixed(3)} rad）`);
  const accel = walkAt(d, 0.95, { accel: 2 });
  assert.ok((accel.head[0] - accel.hip[0]) - (straight.head[0] - straight.hip[0]) > 0.005, "加速しても前へ傾かない");
});

// ── S4 座る・立つ ────────────────────────────────────────────────────────
test("S4 遷移の長さは組み合わせの表（歩く→座る 0.7・座る→歩く 0.55・ほか 0.45）", () => {
  assert.equal(transitionSeconds("walk", "sit"), 0.7);
  assert.equal(transitionSeconds("sit", "walk"), 0.55);
  for (const [a, b] of [["idle", "walk"], ["walk", "idle"], ["sit", "idle"], ["idle", "sit"], ["walk", "cheer"]]) {
    assert.ok(transitionSeconds(a, b) >= 0.45, `${a}→${b} が 0.45 秒より短い`);
  }
});

test("S4 遷移の重みは 0→1 を単調に・終点で速さ 0・傾きの最大は今の 0.45 秒の smoothstep 以下", () => {
  const OLD_PEAK = 1.5 / 0.45;   // smoothstep(0, .45) の最大の傾き
  for (const [a, b] of [["walk", "sit"], ["sit", "walk"], ["idle", "walk"], ["walk", "idle"], ["sit", "idle"], ["idle", "sit"], ["walk", "cheer"], ["cheer", "walk"]]) {
    const dur = transitionSeconds(a, b), h = 1 / 600;
    assert.equal(transitionWeight(a, b, 0), 0, `${a}→${b} の始まりが 0 でない`);
    assert.equal(transitionWeight(a, b, dur), 1, `${a}→${b} が ${dur} 秒で 1 にならない`);
    let prev = 0, peak = 0;
    for (let s = h; s <= dur + 1e-9; s += h) {
      const w = transitionWeight(a, b, s);
      assert.ok(w >= prev - 1e-12, `${a}→${b} が ${s.toFixed(3)} 秒で戻る`);
      peak = Math.max(peak, (w - prev) / h); prev = w;
    }
    assert.ok(peak <= OLD_PEAK * 1.001, `${a}→${b} の傾き ${peak.toFixed(2)} が今の ${OLD_PEAK.toFixed(2)} を超える`);
    const endSlope = (transitionWeight(a, b, dur) - transitionWeight(a, b, dur - h)) / h;
    assert.ok(endSlope < 0.05, `${a}→${b} が終点で止まらない（傾き ${endSlope.toFixed(3)}）`);
  }
});

// ── S5 生きている層 ──────────────────────────────────────────────────────
const SEEDS = ["a1", "b2", "c3", "d4", "e5", "f6", "g7", "h8"].map((id) => anim.seedOf(id));
/** 作業中の席で、手の速さの包絡（0.5 秒の平均）を 30Hz で返す。 */
function typingEnvelope(seed, T = 60) {
  const hz = 30, speeds = [];
  let prev = null;
  for (let i = 0; i <= T * hz; i++) {
    const t = 100 + i / hz;
    const p = solve("sit", t + seed, overlayFor("desk::work", t, seed));
    if (prev) speeds.push((Math.hypot(...p.rHand.map((v, k) => v - prev.rHand[k])) + Math.hypot(...p.lHand.map((v, k) => v - prev.lHand[k]))) * hz);
    prev = p;
  }
  const win = 15, env = [];
  for (let i = 0; i + win <= speeds.length; i++) env.push(speeds.slice(i, i + win).reduce((s, v) => s + v, 0) / win);
  return env;
}
const pearson = (a, b) => {
  const n = Math.min(a.length, b.length), ma = a.slice(0, n).reduce((s, v) => s + v, 0) / n, mb = b.slice(0, n).reduce((s, v) => s + v, 0) / n;
  let sab = 0, saa = 0, sbb = 0;
  for (let i = 0; i < n; i++) { sab += (a[i] - ma) * (b[i] - mb); saa += (a[i] - ma) ** 2; sbb += (b[i] - mb) ** 2; }
  return saa < 1e-12 || sbb < 1e-12 ? 1 : sab / Math.sqrt(saa * sbb);
};

test("S5 打鍵のリズム: 打つ区間と止まる区間がある・個体どうしの相関が低い（全員同じ正弦波でない）", () => {
  const envs = SEEDS.map((s) => typingEnvelope(s));
  for (const [i, env] of envs.entries()) {
    const hi = Math.max(...env);
    let run = 0, longest = 0, busy = 0;
    for (const v of env) { run = v < hi * 0.25 ? run + 1 : 0; longest = Math.max(longest, run); if (v > hi * 0.5) busy++; }
    assert.ok(longest / 30 >= 0.6, `個体 ${i}: 手が止まる区間が無い（最長 ${(longest / 30).toFixed(2)} 秒）`);
    assert.ok(busy / env.length >= 0.35, `個体 ${i}: ほとんど打っていない（${(busy / env.length * 100).toFixed(0)}%）`);
  }
  const cors = [];
  for (let i = 0; i < envs.length; i++) for (let j = i + 1; j < envs.length; j++) cors.push(pearson(envs[i], envs[j]));
  const mean = cors.reduce((s, v) => s + v, 0) / cors.length;
  assert.ok(mean < 0.6, `個体どうしの相関の平均 ${mean.toFixed(2)}（全員が同じ形で動いている）`);
});

test("S5 呼吸: 指示待ちの席でも胸と頭がゆっくり上下する（周期 3〜6 秒・振れは小さく）", () => {
  const ys = [];
  for (let i = 0; i <= 240; i++) {
    const t = 50 + i / 20, seed = SEEDS[2];
    const withLayer = solve("sit", t + seed, overlayFor("desk:", t, seed)), bare = solve("sit", t + seed, []);
    ys.push(withLayer.head[1] - bare.head[1]);
  }
  const range = Math.max(...ys) - Math.min(...ys);
  assert.ok(range >= 0.002 && range <= 0.02, `呼吸の振れ ${range.toFixed(4)}（0.002〜0.02）`);
  const mean = ys.reduce((s, v) => s + v, 0) / ys.length;
  let ups = 0;
  for (let i = 1; i < ys.length; i++) if (ys[i - 1] < mean && ys[i] >= mean) ups++;
  const period = 12 / Math.max(1, ups);
  assert.ok(period >= 3 && period <= 6, `呼吸の周期 ${period.toFixed(1)} 秒`);
});

test("S5 視線: look の向き（左が正）へ頭が向く・向き過ぎない", () => {
  const seed = SEEDS[4], t = 77;
  const base = solve("sit", t + seed, overlayFor("desk:", t, seed, Infinity, { look: 0 }));
  for (const look of [0.8, -0.8]) {
    const p = solve("sit", t + seed, overlayFor("desk:", t, seed, Infinity, { look }));
    const turn = wrap(Math.atan2(-p.fwd[2], p.fwd[0]) - Math.atan2(-base.fwd[2], base.fwd[0]));
    assert.ok(Math.sign(turn) === Math.sign(look) && Math.abs(turn) >= 0.15 && Math.abs(turn) <= 0.9,
      `look ${look} で頭が ${turn.toFixed(3)} rad`);
  }
});

// ── 立ち寄りは必ず着いて戻る ──────────────────────────────────────────────
test("立ち寄り（コーヒー・暮らしの窓）は着いて 6 秒以上居られる人だけ出かける＝途中で引き返す人 0", () => {
  assert.ok(life?.excursionFor && life?.idleLifeFor, "ui/core/life.js が無い（立ち寄りの判定は scene3d の中＝試せない）");
  const memo = new Map();   // scene3d と同じく所要時間は経路ごとに 1 回だけ引く
  const travelSeconds = (from, to) => {
    const key = `${from}>${to}`;
    if (!memo.has(key)) memo.set(key, routeDuration(routePath(from, to, graph), opts()));
    return memo.get(key);
  };
  const bad = [];
  let going = 0;
  for (const [i, home] of SEATS.entries()) {
    const ctx = { coffee: { x: STOPS.coffee[0], z: STOPS.coffee[1] }, idleSpots: lay.idleSpots, home, travelSeconds };
    for (const [kind, fn, state] of [["コーヒー", life.excursionFor, "working"], ["暮らし", life.idleLifeFor, "waiting"]]) {
      const agent = { id: `seat-${i}`, zone: "desk", state, attention: false };
      let runStart = null, target = null, went = false;
      for (let t = 0; t <= 600; t += 0.25) {
        const r = fn(agent, t, ctx);
        if (r && runStart === null) { runStart = t; target = r; }
        if ((!r || t >= 600) && runStart !== null) {
          const stay = (t - runStart) - travelSeconds(home, [target.x, target.z]);
          if (stay < 6 - 0.25) bad.push(`席${i} ${kind} ${runStart} 秒: 着いて ${stay.toFixed(1)} 秒で戻る`);
          went = true; runStart = null;
        }
      }
      if (went) going++;
    }
  }
  assert.deepEqual(bad.slice(0, 6), [], `${bad.length} 件`);
  assert.ok(going >= SEATS.length, `出かける人が少なすぎる（${going} / ${SEATS.length * 2}）＝止めて門を通していないか`);
});
