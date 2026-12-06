import { routeMotion, smoothstep } from "/ui/core/anim.js";
import { SEAT_TURN_SECONDS, STAND_LEAN_SECONDS, transitionSeconds, transitionWeight } from "./rigbot.js";

// 頭と上体は足元より少し先の曲がりを読む。時刻で前後をサンプルすれば
// 円弧の入口で傾きが跳ばず、同じ時刻なら描画間隔によらず同じ姿になる。
export function gaitMotion(m, walked, path, startedAt, t, opts) {
  const before = routeMotion(path, startedAt, t - .06, opts);
  const after = routeMotion(path, startedAt, t + .18, opts);
  const angle = after.yaw - before.yaw;
  return { dist: walked, speed: m.speed, accel: m.accel, turn: m.turn,
    steer: Math.atan2(Math.sin(angle), Math.cos(angle)) / .24 };
}
// 初登場から歩いている社員にも、到着して席へ向き直るときの始点を残す。
export function walkYaw(actor, yaw) {
  const track = actor.trYaw ??= { at: -Infinity };
  track.from = track.to = yaw;
  return yaw;
}

const shortestTurn = (delta) => Math.atan2(Math.sin(delta), Math.cos(delta));
const easeTrack = (s, dur) => smoothstep(0, dur, s);
const seatTurn = (s) => smoothstep(0, SEAT_TURN_SECONDS, s);
const seatLower = (s) => transitionWeight("walk", "sit", s);

// すれ違いは絶対時刻の 0.1 秒格子で経路を読む。描画コマを落としても
// 3m 以内で最接近した時刻が変わらず、過去 0.8 秒の区間だけで判定できる。
export function glanceSources(actors, t) {
  const sources = [];
  for (const actor of actors) {
    const raised = actor.raised;
    if (raised && t >= raised.at && t - raised.at < .8) sources.push({ actor, raised });
    if (actor.path.length < 2 || actor.startedAt > t) continue;
    const at = Math.floor((t - .8) * 10) / 10;
    const point = s => routeMotion(actor.path, actor.startedAt, s, actor.routeOpts);
    const start = point(at);
    if (start.u === 1) continue;
    const trail = [{ ...start, at }];
    for (let i = 1; trail.at(-1).at < t; i++) {
      const s = Math.min(t, at + i / 10);
      trail.push({ ...point(s), at: s });
    }
    sources.push({ actor, trail });
  }
  return sources;
}

export function nearbyLook(observer, sources, t) {
  const p = observer.nodes.root.position;
  let latest = t - .8, look = 0;
  function notice(x, z, at) {
    const dx = x - p.x, dz = z - p.z, distance = Math.hypot(dx, dz);
    if (at <= latest || distance > 3 || distance < .01) return;
    latest = at;
    const dt = t - at;
    const weight = smoothstep(0, .13, dt) * (1 - smoothstep(.60, .8, dt));
    look = Math.max(-.7, Math.min(.7, shortestTurn(Math.atan2(dx, dz) - observer.nodes.root.rotation.y))) * weight;
  }
  for (const { actor, raised, trail } of sources) {
    if (actor === observer) continue;
    if (raised) { notice(raised.x, raised.z, raised.at); continue; }
    for (let i = 1; i < trail.length; i++) {
      const a = trail[i - 1], b = trail[i], dx = b.x - a.x, dz = b.z - a.z;
      const d2 = dx * dx + dz * dz;
      if (d2 < 1e-10) continue;
      const u = ((p.x - a.x) * dx + (p.z - a.z) * dz) / d2;
      if (u >= 0 && u < 1) notice(a.x + dx * u, a.z + dz * u, a.at + (b.at - a.at) * u);
    }
  }
  return look;
}

function sampleTrack(tr, t, angular) {
  const delta = tr.to - tr.from;
  const k = (tr.ease ?? easeTrack)(t - tr.at, tr.dur ?? .45);
  return tr.from + (angular ? shortestTurn(delta) : delta) * k;
}

export function trackValue(actor, key, target, t, dur = .45, angular = false, snap = false, ease = easeTrack) {
  if (snap) return target;
  let tr = actor[key];
  if (!tr) tr = actor[key] = { from: target, to: target, at: -Infinity };
  if (tr.to !== target) {
    tr = actor[key] = { from: sampleTrack(tr, t, angular), to: target, at: t, dur, ease };
  }
  return sampleTrack(tr, t, angular);
}

export const ROOM_AZIMUTH = 45, ROOM_ELEVATION = 40;
const rad = Math.PI / 180;
// ボス席は実際は部屋の奥。カメラから顔が読める範囲で一番ボスに近い方位を選ぶ。
// 座ったまま背後を振り返る時は、首だけに全角度を負わせない。
function attentionLook(bossYaw, facing) {
  const view = ROOM_AZIMUTH * rad;
  const limit = 1.7;
  const fromSeat = shortestTurn(view - facing);
  const towardBoss = Math.max(-22 * rad, Math.min(55 * rad, shortestTurn(bossYaw - view)));
  return Math.max(-limit, Math.min(limit, fromSeat + towardBoss));
}

// 足元と体の向きは見本でも実際の部屋でも同じ座標系で動かす。椅子の座標は固定。
export function placeActor(actor, m, walking, seated, height, yaw, t, snap = false, boss = null) {
  const bossYaw = boss ? Math.atan2(boss.x - m.x, boss.z - m.z) : null;
  if (boss && !seated && !walking) yaw = bossYaw;
  const clip = walking ? "walk" : seated ? "sit" : "idle";
  const root = actor.nodes.root;
  let move = actor.placement;
  if (move?.clip !== clip) {
    const from = move?.clip;
    const at = from && !snap ? t : -Infinity;
    move = actor.placement = { from, clip, at, yaw: root.rotation.y, dur: transitionSeconds(from, clip) };
    if (Number.isFinite(at)) {
      // 区間途中でも直前の表示値（座面での沈み込みを含む）からつなぐ。
      const sitting = from === "walk" && seated;
      actor.trY = { from: root.position.y, to: height, at, dur: move.dur, ease: sitting ? seatLower : easeTrack };
      actor.trYaw = { from: move.yaw, to: yaw, at, dur: move.dur, ease: sitting ? seatTurn : easeTrack };
    }
  }
  const s = t - move.at;
  let y = trackValue(actor, "trY", height, t, move.dur, false, snap);
  if (!snap && move.from === "walk" && seated && s < move.dur) {
    // 向き直った後に沈み、終点の手前で 2.2cm だけ座面を越えて戻る。
    y -= .022 * smoothstep(SEAT_TURN_SECONDS, .56, s) * (1 - smoothstep(.56, move.dur, s));
  }
  let facing;
  if (walking) {
    facing = m.yaw;
    if (!snap && move.from === "sit" && s < move.dur) {
      facing = move.yaw + shortestTurn(m.yaw - move.yaw) * smoothstep(STAND_LEAN_SECONDS, move.dur, s);
    }
    walkYaw(actor, facing);
  } else {
    facing = trackValue(actor, "trYaw", yaw, t, move.dur, true, snap);
  }
  root.position.set(m.x, y, m.z);
  root.rotation.y = facing;
  if (!boss) return { look: 0 };
  return { look: shortestTurn(bossYaw - facing), presentation: attentionLook(bossYaw, facing),
    view: shortestTurn(ROOM_AZIMUTH * rad - facing), elevation: ROOM_ELEVATION * rad };
}
