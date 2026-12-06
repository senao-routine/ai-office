// R96-D3 項目 4: 生成体ロボの「姿勢オーバーレイ層」。
//
// なぜ: scene3d が作り分ける 20 種類以上の poseKind は 6 本の clip に写像され、うち 16 種が sit と idle に集まる。
// その結果、❗の挙手・承認の頷き・打鍵・コンソール操作・会議チビの所作が、置き換わる前と同じ clip になって消えた。
// clip を増やさずに、clip の上へ**少しだけ足す**層をここに置く（純関数・t と seed だけの関数＝決定論は保たれる）。
//
// 掟: ui/core なので three も DOM も時刻も乱数も触らない。返すのは数値だけで、骨に触るのは ui/iso/rigbot.js。
// 差分は配列順に適用する:
//   { bone, q:[x,y,z,w], w }        … clip の回転から q へ w だけ寄せる（借り姿勢・肘が裏返らない）
//   { bone, axis:[x,y,z], angle }   … 体の rest 軸まわりの加算回転（+x=前・+y=上・+z=右）
//   { bone, offset:[x,y,z] }         … 体の軸での平行移動
//   { bone, amplify:k }              … rest からの回転を k 倍
import { TAU, WALK_SPEED, chibiPhase, seedOf } from "./anim.js";
const clamp01 = (x) => Math.min(1, Math.max(0, x));
const smoothstep = (a, b, x) => { const t = clamp01((x - a) / (b - a)); return t * t * (3 - 2 * t); };

/**
 * 借り姿勢: 生成済み clip から実測で抜いた**骨のローカル回転**（tools ではなく実データが出どころ）。
 * 手で角度を決めると肘が裏返る（この rig は T ポーズ・腕は ±z 方向）ので、アニメーターが作った姿勢を借りる。
 */
// cheer の 8/15 秒の腕をもとに、右肩を体の前後軸まわりに 49° 外へ開き、肘を前へ 49° 向ける。
export const RAISE_R = Object.freeze({
  R_Upperarm: [0.41474, 0.09807, -0.20197, 0.88179],
  R_Forearm: [0.1782, 0.7682, -0.1601, 0.5937],
  R_Hand: [-0.0303, -0.0027, 0.1093, 0.9935],
});
// sit の手が一番前に出るフレーム（39/15 秒）の両腕＝「天板に手を置く」姿勢の出どころ。
export const DESK_ARMS = Object.freeze({
  R_Upperarm: [0.3456, 0.0846, 0.6292, 0.691],
  R_Forearm: [0.795, 0.0204, -0.4943, 0.3511],
  R_Hand: [-0.0303, -0.0027, 0.1093, 0.9935],
  L_Upperarm: [0.1566, 0.0341, -0.5295, 0.833],
  L_Forearm: [0.6988, 0.2015, -0.1476, 0.6703],
  L_Hand: [0.0846, 0.001, -0.0114, 0.9964],
});
/** この層が触りうる骨（rigbot が rest の逆回転をここから 1 回だけ作る）。 */
export const OVERLAY_BONES = Object.freeze([
  "NeckTwist01", "R_Upperarm", "R_Forearm", "R_Hand", "L_Upperarm", "L_Forearm", "L_Hand",
  "Spine01", "Spine02", "NeckTwist02", "Head", "R_Clavicle", "L_Clavicle", "Hip", "Waist", "L_Thigh", "R_Thigh", "L_Calf", "R_Calf",
]);

const PITCH_AXIS = [0, 0, 1];   // 体の左右軸。負で顔が下を向く（実測: -0.25rad で前方ベクトルの y が -0.257）
const TYPE_AXIS = [1, 0, 0];    // 前腕をこの軸で振ると手が上下する（実測: 0.08rad で手が 2.2cm 動く）

/** 挙手（借り姿勢＋ゆっくりした揺れ）。procedural の questionPose と同じ 1.8rad/s。 */
function raiseHand(t, seed, k = 1) {
  const w = k * (0.985 + 0.015 * Math.sin(t * 1.8 + seed));
  if (w <= 0.001) return [];
  return [
    { bone: "R_Upperarm", q: RAISE_R.R_Upperarm, w },
    { bone: "R_Forearm", q: RAISE_R.R_Forearm, w },
    { bone: "R_Hand", q: RAISE_R.R_Hand, w },
  ];
}
/** 打鍵の小刻み（左右逆位相）。手の振れ幅は片手 1.5cm 前後。 */
function typing(t, seed, amp = 0.11, hz = 3.1) {
  // 個体ごとの 4.0〜4.6 秒格子。各セル内の休止長だけをハッシュし、
  // 途中の時刻へ直接飛んでも先頭から数える必要がない。
  const cycle = 4 + .6 * seedOf(seed) / TAU;
  const clock = t + cycle * seedOf(`phase/${seed}`) / TAU;
  const cell = Math.floor(clock / cycle), phase = clock - cell * cycle;
  const key = Math.imul(cell ^ Math.floor(seed * 1e7), 0x45d9f3b);
  const hash = Math.imul(key ^ (key >>> 16), 0x45d9f3b);
  const pause = .6 + 1.9 * ((hash ^ (hash >>> 16)) >>> 0) / 2 ** 32;
  const end = cycle - pause;
  const env = smoothstep(0, .12, phase) * (1 - smoothstep(end - .12, end, phase));
  const a = Math.sin(t * hz * TAU + seed) * amp * env;
  return [
    { bone: "R_Forearm", axis: TYPE_AXIS, angle: a },
    { bone: "L_Forearm", axis: TYPE_AXIS, angle: -a },
  ];
}
/** 天板に手を置く（借り姿勢・両腕）。 */
function handsOnTop(w) {
  return Object.entries(DESK_ARMS).map(([bone, q]) => ({ bone, q, w }));
}
const nod = (angle) => (Math.abs(angle) < 1e-4 ? [] : [{ bone: "NeckTwist01", axis: PITCH_AXIS, angle: -angle }]);

// 生成 clip の足の高さには、左→右の接地が 2 組ある。クリップと所作が同じ距離で一周する。
export const WALK_LOOP_METERS = .78;
const UP_AXIS = [0, 1, 0];
function gait({ dist = 0, speed = 0, turn = 0, accel = 0, steer = turn }) {
  const phase = TAU * 2 * dist / WALK_LOOP_METERS;
  const weight = Math.min(1.3, speed / WALK_SPEED);
  const side = Math.cos(phase);
  const swing = Math.sin(phase);
  const amplify = 1 + .30 * weight;
  const bend = Math.tanh(steer / 2.5);
  return [
    { bone: "L_Thigh", amplify }, { bone: "R_Thigh", amplify },
    { bone: "L_Calf", amplify }, { bone: "R_Calf", amplify },
    { bone: "Hip", offset: [0, .010 * Math.cos(2 * phase) * weight, -.002 * side * weight] },
    { bone: "Hip", axis: UP_AXIS, angle: .045 * swing * weight },
    { bone: "Waist", axis: TYPE_AXIS, angle: -.085 * bend * weight },
    { bone: "Waist", axis: PITCH_AXIS, angle: -.065 * Math.tanh(accel / 2) },
    { bone: "NeckTwist01", axis: UP_AXIS, angle: .30 * bend },
    { bone: "L_Upperarm", axis: PITCH_AXIS, angle: .10 * swing * weight },
    { bone: "R_Upperarm", axis: PITCH_AXIS, angle: -.10 * swing * weight },
  ];
}

/**
 * poseKind に足す差分を返す（無ければ空配列）。
 * @param {string} poseKind scene3d が組む文字列（"question" / "walk:approval" / "desk:" / "external:" / "chibi" …）
 * @param {number} t   秒（ui/platform/clock.js の時刻）
 * @param {number} seed 個体
 * @param {number} since そのイベントが始まってからの秒数（承認の頷きのような一発芸で使う）
 */
function gestureFor(poseKind, t, seed, since, motion) {
  const k = poseKind || "";
  // run には接地と腰の揺れが焼かれている。walk 用の脚の増幅は重ねない。
  const walking = k.startsWith("walk") || k === "enter" || k === "exit";
  const step = walking && motion ? gait(motion) : [];
  if (isRaisedPose(k)) return [...step, ...raiseHand(t, seed, k.endsWith(":wave") ? .93 : 1)];
  // 元の人型用の挨拶は大きい頭の内側に手が来る。リグの上腕を外へ向ける。
  if (k === "greet" || k === "enter") return [...step, { bone: "R_Upperarm", axis: UP_AXIS, angle: -1 }];
  if (k.endsWith("celebrate")) return [...step, { bone: "R_Upperarm", axis: UP_AXIS, angle: -.35 },
    { bone: "L_Upperarm", axis: UP_AXIS, angle: .12 }];
  if (k === "approval" || k === "walk:approval") {
    // procedural の approvalPose と同じ包絡（0.9 秒・2Hz）。首を振るのは NeckTwist01＝頭まで伝わる
    const s = Number.isFinite(since) ? since : 0;
    const env = smoothstep(0, 0.9 * 0.22, s) * (1 - smoothstep(0.9 * 0.68, 0.9, s));
    return [...step, ...nod(env * (0.10 + 0.14 * Math.sin(s * Math.PI * 4)))];
  }
  if (k === "chibi") {
    // 会議チビ: ゆっくり頷き、23 秒周期で挙手（ピョコン跳ねは root の y＝scene3d 側）
    const out = nod(0.06 + 0.08 * Math.sin(t * 1.7 + seed));
    const cyc = chibiPhase(t, seed);
    if (motion?.gesture !== false && cyc >= 11 && cyc < 13.2) {
      const kk = smoothstep(11, 11.4, cyc) * smoothstep(13.2, 12.8, cyc);
      out.push(...raiseHand(t, seed, kk));
    }
    return out;
  }
  if (k.startsWith("external")) {
    // カウンターの陰で頭しか見えないのを直した R75 の狙い（手が動いて見える）を取り戻す
    return [...handsOnTop(0.8), ...typing(t, seed, 0.04, 1.6)];
  }
  // 打鍵は**実際に作業している席**だけ（scene3d が ":work" を付ける）。指示待ちの席は机の姿勢のまま動かさない。
  // マグを持っている間（"desk::mug"）も右手が塞がっている＝打鍵にしない。
  if (k.startsWith("desk") && k.endsWith(":screen")) return handsOnTop(1);
  if (k.startsWith("desk") && k.endsWith(":work")) {
    return [...handsOnTop(1), ...typing(t, seed, .12, motion?.editing ? 4.5 : 3.1)];
  }
  if (k === "think") return [{ bone: "Waist", axis: PITCH_AXIS, angle: .12 }];
  return step;
}

export function isRaisedPose(kind) {
  return kind?.split(":").includes("question") ?? false;
}

/** 呼吸と重心は姿勢に重ねる。腰のひねりは脚の親の Hip ではなく Waist から。 */
export function overlayFor(kind, t, seed = 0, since = Infinity, motion = null) {
  const out = gestureFor(kind, t, seed, since, motion);
  const look = motion?.look || 0;
  if (isRaisedPose(kind)) {
    const twist = motion?.presentation ?? Math.max(-1.7, Math.min(1.7, look));
    const extraWidth = (motion?.headWidth ?? 1) - 1;
    const shoulderOut = .035 + .10 * extraWidth, shoulderForward = .10 * extraWidth;
    const chestYaw = .70 * twist, c = Math.cos(chestYaw), s = Math.sin(chestYaw);
    // 座り clip が深く前屈するコマでも手を机から離す。脚と骨盤には触れない。
    out.push({ bone: "Waist", q: [-.14642, -.853713, -.342672, .363747], w: 1 },
      { bone: "Spine01", q: [0, 0, 0, 1], w: 1 },
      { bone: "Spine02", q: [0, 0, 0, 1], w: 1 },
      { bone: "NeckTwist01", q: [0, 0, 0, 1], w: 1 },
      { bone: "NeckTwist02", q: [0, 0, 0, 1], w: 1 },
      { bone: "R_Clavicle", offset: [shoulderForward * c + shoulderOut * s, .045, shoulderOut * c - shoulderForward * s] },
      { bone: "Waist", axis: UP_AXIS, angle: .32 * twist },
      { bone: "Spine02", axis: UP_AXIS, angle: .38 * twist },
      { bone: "NeckTwist01", axis: UP_AXIS, angle: .30 * twist },
      { bone: "NeckTwist01", axis: TYPE_AXIS, angle: -.35 - .30 * extraWidth },
      { bone: "NeckTwist01", axis: PITCH_AXIS, angle: motion?.standing ? .30 : .20 },
      { bone: "Head", q: [0, 0, 0, 1], w: 1, aim: motion?.view === undefined ? null : {
        look, view: motion.view, elevation: motion.elevation, yaw: twist, chest: .70 * twist,
      } });
  } else if (look) {
    out.push({ bone: "NeckTwist01", axis: UP_AXIS, angle: Math.max(-.7, Math.min(.7, look)) });
  }
  if (!(motion?.resting ?? /^(relax|lounge|chat)/.test(kind))) {
    const breath = Math.sin(TAU * .25 * t + seed);
    out.push({ bone: "Spine01", offset: [0, .004 * breath, 0] },
      { bone: "R_Clavicle", axis: TYPE_AXIS, angle: -.012 * breath },
      { bone: "L_Clavicle", axis: TYPE_AXIS, angle: .012 * breath });
    if (motion?.standing) {
      const shift = Math.sin(t * 1.13 + seed);
      // 腰を横に載せ替え、両脚の付け根では打ち消す。立ち足は床に残る。
      const lateral = .008 * shift;
      out.push({ bone: "Hip", offset: [0, 0, lateral] },
        { bone: "L_Thigh", offset: [0, 0, -lateral] }, { bone: "R_Thigh", offset: [0, 0, -lateral] },
        { bone: "Waist", axis: TYPE_AXIS, angle: .025 * shift });
    }
  }
  return out;
}

/** チビのピョコン跳ね（root の y に足す・生成体ごと跳ねる）。procedural の chibiPose と同じ 23 秒周期。 */
export function chibiBounce(t, seed = 0) {
  const cyc = chibiPhase(t, seed);
  return cyc < 0.9 ? Math.sin((cyc / 0.9) * Math.PI) * 0.15 : 0;
}
