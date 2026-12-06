// 512×288（16:9）のオフィス。壁の窓から手前へ、左に4列×3段の机、
// 右上にガラス会議室とラック、右中段にソファと2列×2段のベンチを置く。
// 手前は左から受付・立ち待ち・扉・植物。座標は左上原点の論理ドット。
// 家具の足元と立ち位置を pxwalk が読み、描画は cockpit/room.js が受け持つ。
import { cleanWait, needsAttention, vendorOf, zoneOf as worldZoneOf } from "./world.js";
import { activityKind, roomArchetype } from "./archetype.js";
import { sessionKind, waitMinutes, withKindFields } from "./kind.js";
import { isReadVerb, TOP_READ_TOOLS } from "./pxtop.js";
// errand.js も pxroom を import する（tintHash）＝循環。どちらも相手の値を**関数の中でだけ**読む（読み込み時には触らない）ので
// ESM の循環で壊れない。読み込み時に使う値（定数）をここで errand から取らないこと。
import { evidenceTime } from "./errand.js";

/** 部屋の寸法と、机の並びの決め（design/room.js と同じ数字＝見た目の検討はあちらで回す） */
export const ROOM = Object.freeze({
  w: 512,
  h: 288,
  // 既定の倍率（1440 幅の 3 カラムで ×1）。形状ごとの倍率は roomScale が決める
  scale: 1,
  robot: Object.freeze({ w: 24, h: 32 }),
  desk: Object.freeze({
    cols: 4, rows: 3, w: 60, h: 14,
    // 列の左右に12ドットを空け、段間に歩ける床を残す。
    pitchX: 72, pitchY: 56, gridX: 20, gridY: 64, sitDy: 22,
  }),
});

/** 席数。これを超えたセッションは待機場所の立ち枠へ回す（台帳には全員出る）。 */
export const SEATS = ROOM.desk.cols * ROOM.desk.rows;

/**
 * 人（24×32 のセル）の足の矩形。セルの左上からの相対 [x, y, w, h]＝左右の靴（列 6..17）とすねを含む下 4 行。
 * 家具の足元（FURNITURE[].foot）とこれが重なったら、人が家具にめり込んで見える。
 */
export const ROBOT_FOOT = Object.freeze([6, 28, 12, 4]);

/** 右手前の壁にはめた扉。足元は最上行の中央。 */
export const DOOR = Object.freeze({ x: 428, y: 280, w: 36, h: 8 });

/** ガラスタイルの手前の框で歩いて通れる矩形 [x, y, w, h]。 */
export const GLASS_OPENING = Object.freeze([410, 76, 24, 4]);

/**
 * i 番目の席。`robot` は座る人の左上（上半身 22px だけが天板の上に出る）。
 * @param {number} i 0..SEATS-1
 */
export function deskAt(i) {
  const D = ROOM.desk;
  const col = i % D.cols;
  const row = Math.floor(i / D.cols);
  const x = D.gridX + col * D.pitchX;
  const y = D.gridY + row * D.pitchY;
  return { i, x, y: y + D.sitDy, w: D.w, h: D.h, robot: { x: x + 10, y } };
}

/** 席・ソファ・会議室の座標表（描画側が「空席の椅子」を描くために使う） */
export const DESKS = Object.freeze(
  Array.from({ length: SEATS }, (_, i) => Object.freeze(deskAt(i))));

// ── 家具の配置表（正本）────────────────────────────────────────────────
// 描画（ui/cockpit/room.js）が手で打っていた座標をここへ移した。経路探索と px_lint が
// 「どこに物が在るか」を同じ表から読めるようにするため（手打ちが 2 か所にあると、7/30 の
// 机ずれと同じく片方だけ直って黙ってずれる）。
//
// 1 行 = 1 枚のタイル。**同じ層の中では表の順が塗る順**（後の行が上に重なる）。
//   tile   ui/cockpit/tiles.js の PX_TILES の名前
//   layer  'back' ＝人の後ろ（背景に 1 回だけ焼く）／ 'front' ＝人の手前（腰から下を隠す）
//   paint  null ＝ TILE_PALETTE、'glass' ＝窓・ガラス、'paper' ＝紙を shell[1] に落とす、'floor' ＝床の石
//   foot   床の上で物が占める矩形 [x, y, w, h]（タイルの落ち影の行を除いた体）。null ＝床に足が無い
//          （壁掛け・吊り灯・敷物＝tests の許可リストに理由つきで載せる／天板の上の小物＝`on` を書く）。
//          ガラスの会議室だけは囲いの框（内側は会議室の床）。foot は手前の框の開口より左
//   solid  foot の外にも床を塞ぐ矩形がある家具だけ（ガラスの会議室＝開口より右の框・左右の柱）。
//          経路探索・めり込み・重なりの検査は foot と solid の全部を見る（footRects）
//   seat   机に付いている物の席番号（椅子・机・モニタ・机上の小物）
//   lit    在席のときに差し替えるタイル（モニタ）
//   on     天板の上の小物が載っている家具の id（foot は null・床の障害物は載せ台の foot が受け持つ）
//   glow   この行のタイルの**直前**に塗る光の矩形 [[dx, dy, w, h, alpha, 段], …]。
//          座標は行の (x, y) からの相対（描画側は (f.x + dx, f.y + dy) に塗る＝家具を動かすと光も付いて動く）。
//          段は RAMP.amber の添字（暖色の光だけ）。`lit` を持つ行の glow は**点灯しているときだけ**塗る
//          （消えた画面は光らない）。先に置くと台の不透明なドットで隠れる光もあるので、順番は変えない。
//
// 表に入れない手続きの塗り（描画側に残す）: back の表より前に床の目地・壁・窓の光・通路の縁。
// 在席の机の床の光だまり（DESKS から出す・毎フレーム）。
const F = (id, tile, x, y, layer, paint, foot, extra = {}) => Object.freeze({
  id, tile, x, y, layer, paint, foot: foot ? Object.freeze(foot) : null, ...extra,
  ...(extra.glow ? { glow: Object.freeze(extra.glow.map((g) => Object.freeze([...g]))) } : {}),
  ...(extra.solid ? { solid: Object.freeze(extra.solid.map((r) => Object.freeze([...r]))) } : {}),
});

/**
 * 家具が床で占める矩形の全部（foot ＋ solid）。足元の無い家具は空配列。
 * 経路探索（ui/core/pxwalk.js）と、めり込み・重なりの検査はこれを読む（foot だけを見ると開口の右の框が抜ける）。
 * @returns {ReadonlyArray<ReadonlyArray<number>>} [[x, y, w, h], …]
 */
export function footRects(f) {
  return f && f.foot ? [f.foot, ...(f.solid || [])] : [];
}

/** 光の矩形 1 枚 [dx, dy, w, h, alpha, 段]（段＝RAMP.amber の添字） */
const G = (dx, dy, w, h, alpha, step) => [dx, dy, w, h, alpha, step];

/** 机の上の小物（全席に同じ物を反復しない＝design/README.md の掟）。席番号 → [id, tile, dx, dy] */
const DESK_ITEMS = Object.freeze({
  0: [["deskMug0", "mug", 2, -6]],
  3: [["deskBooks3", "books", 0, -6]],
  5: [["deskPaper5", "paper", 2, -4]],
  7: [["deskMug7", "mug", 2, -6]],
});

const BENCHES = [154, 196].flatMap((y) => [324, 420].map((x) => ({ x, y })));
export const FURNITURE = Object.freeze([
  F("window0", "window", 12, 2, "back", "sky", null),
  F("window1", "window", 80, 2, "back", "sky", null),
  F("window2", "window", 320, 2, "back", "sky", null),
  F("window3", "window", 388, 2, "back", "sky", null),
  F("window4", "window", 454, 2, "back", "sky", null),
  F("wallClock", "wallClock", 280, 4, "back", null, null),
  F("bookshelf", "bookshelf", 144, 2, "back", null, null),
  F("bulletin", "bulletin", 182, 2, "back", "paper", null),
  // 扉は壁の帯の上（壁は表より前の手続きの塗り＝その後に置く）。人が通り抜ける＝足元なし
  F("door", "door", DOOR.x, DOOR.y, "back", null, null),
  F("rug", "rug", 336, 98, "back", null, null),
  F("sofaBack", "sofaBack", 340, 108, "back", null, [340, 108, 80, 16]),
  // 会議室の囲い。手前の框の x 410..433（GLASS_OPENING）が開口＝足元はそこを空けて切り分ける:
  //   foot＝框の開口より左 ／ solid＝框の開口より右・左右の柱（框の上まで）
  F("glassWall", "glassWallDoor", 310, 32, "back", "glass", [310, 76, 100, 4], {
    solid: [[434, 76, 4, 4], [310, 32, 2, 44], [436, 32, 2, 44]],
  }),
  F("plantGlass", "plant", 460, 104, "back", null, [460, 104, 16, 26]),
  F("rackOn", "rackOn", 438, 40, "back", null, [438, 40, 18, 42]),
  F("rackOff", "rackOff", 458, 40, "back", null, [458, 40, 18, 42]),
  F("locker", "locker", 480, 32, "back", null, [480, 32, 26, 44]),
  F("planningBoard", "bulletin", 228, 2, "back", "paper", null),
  F("plantAisle", "plant", 484, 238, "back", null, [484, 238, 16, 26]),
  ...BENCHES.map(({ x, y }, i) => F(`bench${i}`, "bench", x, y + 10, "back", null, [x, y + 10, 76, 18])),
  ...DESKS.map((d) => F(`chair${d.i}`, "chair", d.robot.x + 2, d.y - 18, "back", null,
    [d.robot.x + 2, d.y - 18, 20, 18], { seat: d.i })),

  F("sofaSeat", "sofaSeat", 340, 126, "front", null, [340, 126, 80, 16]),
  F("meetTable", "meetTable", 334, 60, "front", null, [334, 60, 80, 16]),
  F("meetPaper", "paper", 344, 58, "front", null, null, { on: "meetTable" }),
  F("meetMug", "mug", 394, 56, "front", null, null, { on: "meetTable" }),
  F("counter", "counter", 16, 260, "front", null, [16, 260, 112, 20]),
  F("counterBooks", "books", 20, 254, "front", null, null, { on: "counter" }),
  // 卓上灯がカウンターに落とす光（灯の足元の左 1px から 6px）
  F("taskLamp", "taskLamp", 116, 242, "front", null, null, { on: "counter", glow: [G(-2, 18, 12, 2, 0.35, 2)] }),
  ...DESKS.flatMap((d) => [
    F(`desk${d.i}`, "desk", d.x, d.y, "front", null, [d.x, d.y, 60, 26], { seat: d.i }),
    // 点いた画面の光が天板に乗る 1px（机の後・モニタの前＝先に置くと天板に隠れ、後に置くとモニタの脚に乗る）
    F(`monitor${d.i}`, "monitorOff", d.x + 36, d.y - 18, "front", null, null,
      { seat: d.i, lit: "monitorOn", on: `desk${d.i}`, glow: [G(-2, 18, 22, 2, 0.35, 2)] }),
    ...(DESK_ITEMS[d.i] || []).map(([id, tile, dx, dy]) =>
      F(id, tile, d.x + dx, d.y + dy, "front", null, null, { seat: d.i, on: `desk${d.i}` })),
  ]),
]);

/**
 * 手前の什器（layer 'front'）を「段」に分けたもの（C3 の重なり順）。描画は段ごとに焼き（在席の集合が変わったとき
 * だけ焼き直す）、人と段を**奥から順に交互に**描く。
 *   key    段の名前: 机の段 "desk0".."desk2"（seat を持つ行＝机・モニタ・机上の小物）／それ以外は載せ台の id
 *          （"sofaSeat"・"meetTable"・"counter"。`on` を持つ小物は載せ台の段）
 *   depth  段の家具の足元（footRects）の下端（y+h の最大・論理 px）
 *   ids    段に入る家具の id（FURNITURE の順＝段の中の塗る順）
 * 並びは depth の昇順（奥 → 手前）。**人は足元の中心の y（左上 y + 30＝ROBOT_FOOT の中心・pxwalk.footOf）が
 * depth より小さければ段より先（奥）に、そうでなければ段の後（手前）に描く**＝座っている人・卓やカウンターの
 * 向こうに立つ人は腰から下が隠れ、通路を歩く人は什器の手前に出る（pxroom.test.js が全ての枠と通路で確かめる）。
 */
export const FRONT_BANDS = (() => {
  const byId = new Map(FURNITURE.map((f) => [f.id, f]));
  const bandOf = (f) => {
    if (Number.isInteger(f.seat)) return `desk${Math.floor(f.seat / ROOM.desk.cols)}`;
    if (f.on !== undefined) return bandOf(byId.get(f.on));
    return f.id;
  };
  const bands = new Map();
  for (const f of FURNITURE) {
    if (f.layer !== "front") continue;
    const key = bandOf(f);
    if (!bands.has(key)) bands.set(key, { key, depth: -Infinity, ids: [] });
    const b = bands.get(key);
    b.ids.push(f.id);
    for (const [, y, , h] of footRects(f)) b.depth = Math.max(b.depth, y + h);
  }
  return Object.freeze([...bands.values()]
    .sort((p, q) => p.depth - q.depth || (p.key < q.key ? -1 : 1))
    .map((b) => Object.freeze({ key: b.key, depth: b.depth, ids: Object.freeze(b.ids) })));
})();

// ── 人の立ち位置（枠）───────────────────────────────────────────────
// `at` ＝この枠の人が重なってよい家具の id（座る・卓やカウンターの向こうに立つ＝手前の什器が
// 腰から下を隠す）。それ以外の家具の足元とは重ならない（tests が FURNITURE と突き合わせる）。
const slot = (x, y, at = []) => Object.freeze({ x, y, at: Object.freeze(at) });

export const SLOTS = Object.freeze({
  /** 机（席番号＝添字）。座る人の左上。 */
  desk: Object.freeze(DESKS.map((d) => slot(d.robot.x, d.robot.y, [`desk${d.i}`, `chair${d.i}`]))),
  /** 受付の待ち位置（前から順に）。5 人ともカウンターの向こうに並ぶ。 */
  queue: Object.freeze([8, 34, 60, 86, 112].map((x) => slot(x, 234, ["counter"]))),
  wait: Object.freeze(BENCHES.flatMap(({ x, y }) => [0, 26, 52].map((dx) => slot(x + dx, y)))),
  standby: Object.freeze(Array.from({ length: 8 }, (_, i) => slot(172 + 32 * i, 246))),
  /** ソファの座り位置（休憩）。 */
  lounge: Object.freeze([slot(348, 102, ["sofaSeat"]), slot(382, 102, ["sofaSeat"])]),
  /** ガラスの会議室の立ち位置（サブエージェントが動いている人）。卓の内側に収める。 */
  meeting: Object.freeze([
    slot(336, 36, ["meetTable"]), slot(362, 36, ["meetTable"]), slot(388, 36, ["meetTable"]),
  ]),
  /** 外部社員（OpenClaw 等・別の Mac の稼働体）はインフラ区画＝ラックとロッカーの前に立つ。 */
  external: Object.freeze([slot(428, 54), slot(454, 54), slot(480, 54)]),
});

/**
 * 散歩先（R99-P4-L2・ui/core/life.js）＝返事を 1 分以上待っている机の人が、ときどき立ち寄る場所（人の左上・論理 px）。
 * 区分でも枠でもない（roomLayout は使わない＝席の割り当て・人数を変えない）。どの枠・家具の足元・散歩先同士とも重ならず、
 * 全部の机と扉から歩いて届く（ui/core/life.test.js・pxwalk.test.js の枠の組の門が見る）。
 * どれも扉から全部の枠への通り道に掛からない（入退場の人が散歩中の人に重ならない＝life.test.js の門）。
 */
export const LIFE_SPOTS = Object.freeze([
  Object.freeze({ x: 8, y: 4, name: "window" }),
  Object.freeze({ x: 84, y: 4, name: "windowEast" }),
  Object.freeze({ x: 480, y: 250, name: "plant" }),
]);

/** 用事の行き先。受付の右には証拠の紙を納める専用の立ち位置を空ける。 */
export const ERRAND_SPOTS = Object.freeze([
  Object.freeze({ x: 144, y: 4, name: "shelf" }),
  Object.freeze({ x: 184, y: 4, name: "bulletin" }),
  Object.freeze({ x: 232, y: 4, name: "board" }),
  Object.freeze({ x: 140, y: 244, name: "counter" }),
]);

/** 頭上の印の丈（印の高さ 16＋灯との間 2＋印の跳ね 4＋人の跳ね 2・論理 px）。人の上にこれだけの余白が要る。 */
export const MARK_ROOM = 24;

/**
 * R135（本人 2026-11-15「オフィスの様子は余白がすごい。ウィンドウいっぱいに表示してほしい」）: 部屋の「人と机が居る範囲」
 * [x, y, w, h]（論理 px）。人が立つ・座る場所の全部（席・受付・ソファ・会議室・外部の立ち位置・散歩先・用事の行き先）と机の外接矩形に、
 * 頭上の印の丈（MARK_ROOM）を上へ足して部屋に収めたもの。窓を埋める倍率（roomFit）はこの範囲が窓に収まる最大の倍率＝範囲の外
 *（外周の壁・窓枠の帯・扉の框）は窓の端で切ってよい。扉から出入りする途中の人は数えない（通り過ぎるだけ）。
 */
export const ROOM_USED = (() => {
  const R = ROOM.robot;
  const rects = [
    ...Object.values(SLOTS).flat().map((s) => [s.x, s.y - MARK_ROOM, R.w, R.h + MARK_ROOM]),
    ...[...LIFE_SPOTS, ...ERRAND_SPOTS].map((s) => [s.x, s.y - MARK_ROOM, R.w, R.h + MARK_ROOM]),
    ...DESKS.map((d) => [d.x, d.y, d.w, d.h]),
  ];
  const x0 = Math.max(0, Math.min(...rects.map((r) => r[0])));
  const y0 = Math.max(0, Math.min(...rects.map((r) => r[1])));
  const x1 = Math.min(ROOM.w, Math.max(...rects.map((r) => r[0] + r[2])));
  const y1 = Math.min(ROOM.h, Math.max(...rects.map((r) => r[1] + r[3])));
  return Object.freeze([x0, y0, x1 - x0, y1 - y0]);
})();

/**
 * 証拠の紙（R110-S5）を置くカウンターのトレイ（紙のタイルの左上・論理 px）。カウンターの天板に置く。
 * 本と卓上灯の間。最大 3 枚＝この数（古い順に消える・置き方は ui/cockpit/room.js）。
 */
export const EVIDENCE_TRAY = Object.freeze([
  Object.freeze([44, 264]), Object.freeze([60, 264]), Object.freeze([76, 264]),
]);

// ── ゾーン（world の語彙 → 部屋の区分）──────────────────────────────────
const WORLD_ZONES = new Set(["desk", "wait", "queue", "lounge", "meeting", "external"]);
const ROOM_VENDORS = new Set(["claude", "codex", "openclaw", "bot", "other"]);

/**
 * 本来居たい場所の順（先頭が本来の場所・後ろが仮住まい）。どれも埋まっていたら standby
 *（待機ベンチの手前に立つ）。確認待ちは受付の列だけ
 *（呼んでいる人を机に座らせると、呼んでいることが絵から消える）。外部社員はラック前の枠が尽きたら、
 * 確認待ちなら受付の列（attention のまま）、そうでなければ standby（roomLayout の 3〜6）。
 */
const CHAIN = Object.freeze({
  queue: ["queue"],
  desk: ["desk"],
  wait: ["wait"],
  lounge: ["lounge", "wait"],
  meeting: ["meeting", "desk"],
  external: ["external"],
});

/**
 * world の agent（または台帳の行）→ 部屋のどの区分に居たいか。world の zone が正本:
 *   external → external（別 Mac の稼働体＝専用区画から動かさない。❗は頭上の印で出る。
 *              ラック前の枠が尽きた確認待ちは roomLayout が受付の列へ回す）
 *   確認待ち → queue（受付に立つ＝確認待ち）
 *   lounge → lounge ／ meeting（サブエージェント稼働中）→ meeting
 *   それ以外（desk・食い違って attention の無い queue）→ desk
 * 思考中（kind === "think"）は机のまま（会議室へ歩かせない。思考のコマは描画側が出す）。
 * @returns {"queue"|"desk"|"wait"|"lounge"|"meeting"|"external"}
 */
export function roomZoneOf(a) {
  const z = WORLD_ZONES.has(a?.zone) ? a.zone : worldZoneOf(a);
  if (z === "external") return "external";
  if (needsAttention(a)) return "queue";
  if (z === "wait" || z === "lounge" || z === "meeting") return z;
  return "desk";
}

/** 前回の割り当て（Map か、前回の戻り値の assign）から 1 人ぶんを読む。壊れた値は無視する。 */
function readPrev(prev, key) {
  let v = null;
  if (prev instanceof Map) v = prev.get(key);
  else if (prev && typeof prev === "object" && Object.hasOwn(prev, key)) v = prev[key];
  if (!v || typeof v !== "object") return null;
  return {
    zone: typeof v.zone === "string" ? v.zone : "",
    slot: Number.isInteger(v.slot) ? v.slot : -1,
    home: Number.isInteger(v.home) && v.home >= 0 && v.home < SEATS ? v.home : -1,
    // 部屋の外（overflow）の人が持ち越す、あふれた列（queue / standby）と列の中の順位（0＝先頭）
    line: v.line === "queue" || v.line === "standby" ? v.line : "",
    rank: Number.isInteger(v.rank) && v.rank >= 0 ? v.rank : -1,
  };
}

/**
 * 部屋に出す配置を決める。**同じ入力なら必ず同じ配置**（golden の決定論）。
 *
 * **席番号は固定・詰め直さない**（design/README.md）。前回の割り当て `prev` を渡すと、区分の
 * 変わらない人は同じ枠に残る＝誰かが ❗ になる・休憩に入る・age が逆転して台帳の並びが変わる、
 * のどれでも他の人は動かない（歩行を入れたとき全員が歩き出さないための前提）。
 * 机を離れている人（❗・休憩・会議・standby）の机（home）は**予約**: 新しく来た人は予約の無い空席の
 * 最小の番号へ座り、予約の無い空席が尽きたときだけ予約の机を使う。戻った人は前の机が空いていればそこへ
 *（戻る人は新しく来た人より先に机を選ぶ）。`prev` が無い（固定時刻の初回・`?t=`）ときは台帳の順で決まる。
 *
 * 受付は確認待ち専用の列。空いた分だけ後ろの人が進む。各区画からあふれた人は
 * 待機場所の手前に並び、そこも埋まったら行列の順位と予約席を持って部屋の外で待つ。
 *
 * @param {object} world ui/core/world.js の world
 * @param {object[]} board 台帳のグループ（プロジェクトの並び）
 * @param {object|Map|null} prev 前回の戻り値の `assign`（再生と live は別々に持つ）
 * @returns {{actors: Array, occupied: number[], overflow: number, counts: object, assign: object}}
 *   actors: [{key, id, session, projectKey, seat, slot, x, y, zone, want, vendor, attention, state, kind, verb,
 *     stuckTool, age, evidence, tool, evidenceAt, prop, deskWork, assistants, errorNote}]
 *     tool＝最後の工具の名前（無ければ ""）・evidenceAt＝証拠の出来事の時刻（world.generatedAt − evidence.ago・committed /
 *     tested だけ・無ければ null）・prop＝職業（archetype.roomArchetype・頭の小道具と机の小物の鍵・該当なしは "generic"）
 *     key は assign と同じキー（元は session、無ければ id。同じ元が 2 度出たら空いている `#n`）＝部屋の中で一意。
 *     歩行の帳簿（pxwalk.stepWalkers）と印の記録（pxtop.roomMark）はこれで人を追う（actor.id で追わない＝
 *     内訳の行は全員が同じ id を持つ）
 *     zone は "desk" | "wait" | "queue" | "standby" | "lounge" | "meeting" | "external"、want は本来居たい区分
 *     （受付の列に回った外部社員は zone "queue"・want "external"・attention true）
 *     state / kind / verb / stuckTool / age は本人の様子（台帳の行のまま）＝コマ（pxtop.topPose の読書）と
 *     印（pxtop.roomMark の ⚠・💬）の材料
 *   occupied: 人が座っている席の番号（昇順・描画側が「点いている画面」を決める）
 *   overflow: 部屋に描けなかった人数（台帳には居る）
 *   counts: 部屋に描いた人の区分ごとの人数 {desk, wait, queue, standby, lounge, meeting, external}
 *     （各区画の実人数。overflow は含まない）
 *   assign: 次回へ渡す割り当て { [session（無ければ id）]: {zone, slot, home} }。台帳の全員ぶん在る
 *     （overflow の人は {zone: "overflow", slot: -1, home, line, rank}。机の予約 home と、あふれた列
 *     line（"queue" | "standby"）の中の順位 rank（0＝列の先頭）を次回へ持ち越すため）
 */
export function roomLayout(world, board = [], prev = null) {
  const agents = world?.agents || [];
  const projects = board.length
    ? board.map((g) => ({ key: g.key, sessions: g.sessions || [] }))
    : agents.map((a) => ({ key: a.id, sessions: [a] }));

  // 並び＝台帳の順（同点の決め手）。同じ session が 2 度出たら、空いている #n を付けて別人として扱う
  // （同じ枠を 2 人で奪い合うと、片方の割り当てが次回へ残らない）。
  const people = [];
  const usedKeys = new Set();
  for (const project of projects) {
    for (const a of project.sessions) {
      const base = String(a.session || a.id || "");
      let key = base;
      for (let n = 1; usedKeys.has(key); n += 1) key = `${base}#${n}`;
      usedKeys.add(key);
      const pv = readPrev(prev, key);
      people.push({ a, key, projectKey: project.key, want: roomZoneOf(a), call: needsAttention(a), pv,
        home: pv ? pv.home : -1, zone: null, slot: -1, line: "", rank: -1 });
    }
  }

  const pools = {};
  for (const [z, list] of Object.entries(SLOTS)) pools[z] = new Array(list.length).fill(null);
  const LINE = SLOTS.queue.length;
  const isFree = (zone, s) => {
    const p = pools[zone];
    return Boolean(p) && Number.isInteger(s) && s >= 0 && s < p.length && p[s] === null;
  };
  const firstFree = (zone) => {
    const p = pools[zone];
    for (let s = 0; s < p.length; s += 1) if (p[s] === null) return s;
    return -1;
  };
  const take = (p, zone, s) => { pools[zone][s] = p; p.zone = zone; p.slot = s; };
  const release = (p) => { pools[p.zone][p.slot] = null; p.zone = null; p.slot = -1; };
  // 受付の列の並び＝前回の列の中の順位（受付と立ち枠は独立・どちらも 0 が先頭）の順。
  // 部屋の外へあふれていた人は持ち越した順位（部屋の中の列より後ろ＝新しく並んだ人より前）。同じ順位を持つ
  // 壊れた前回は台帳の順（安定ソート）。前回その列に居なかった人は、その後ろへ台帳の順に付く。
  const rankIn = (p, line) => {
    const pv = p.pv;
    if (pv?.zone === "overflow") return pv.line === line ? pv.rank : -1;
    if (line === "queue" && pv?.zone === "standby" && pv.line === "queue") return pv.rank;
    if (line === "standby" && pv?.line === "queue") return -1;
    return pv?.zone === line && pv.slot >= 0 && pv.slot < SLOTS[line].length ? pv.slot : -1;
  };
  const lineOrder = (list, line) => [
    ...list.filter((p) => rankIn(p, line) >= 0).sort((x, y) => rankIn(x, line) - rankIn(y, line)),
    ...list.filter((p) => rankIn(p, line) < 0),
  ];
  const outside = (p, line, rank) => { p.line = line; p.rank = rank; };

  // 1. 居続ける人: 前回の区分が今も居てよい場所で、その枠が空いていれば同じ枠。
  //    受付（確認待ち・standby）は列の並びで決める（4・6）。
  for (const p of people) {
    const pv = p.pv;
    if (!pv || pv.zone === "queue" || pv.zone === "standby") continue;
    if (CHAIN[p.want].includes(pv.zone) && isFree(pv.zone, pv.slot)) take(p, pv.zone, pv.slot);
  }
  // 2. 仮住まい（休憩でベンチに座った人・会議から机に移った人）は、本来の場所が空いたらそこへ移る
  for (const p of people) {
    if (p.zone === null || p.zone === p.want) continue;
    const s = firstFree(p.want);
    if (s >= 0) { release(p); take(p, p.want, s); }
  }
  // 3. 外部社員はラック前の空いた枠へ（台帳の順）。尽きたら確認待ちは受付の列（5）、それ以外は standby（8）
  for (const p of people) {
    if (p.zone !== null || p.want !== "external") continue;
    const s = firstFree("external");
    if (s >= 0) take(p, "external", s);
  }
  // 4. 受付の列（確認待ち）: 前から詰める。前回の列の順を保つ＝抜けた人の後ろだけが前へ詰まる。
  //    受付を超えた人は立ち枠へ回す。受付の順位を持ち越す。
  const callers = lineOrder(people.filter((p) => p.zone === null && p.call), "queue");
  callers.forEach((p, i) => (i < LINE ? take(p, "queue", i) : outside(p, "queue", i)));

  // 5. 残り（区分が変わった人・新しく来た人・standby に居た人）: 本来の場所 → 机 → standby 候補。
  //    机を選ぶ順＝自分の机（home）が空いている人 → standby の列の先頭から → それ以外（新しく来た人・
  //    机を取られていた人）は台帳の順。自分の机へ戻れる人を先に置く＝机を取られた人が、別の人の予約の机を
  //    先に取って追い出す連鎖を起こさない。
  const rest = people.filter((p) => p.zone === null && !p.call);
  const backHome = (p) => p.home >= 0 && isFree("desk", p.home);
  const ordered = [
    ...rest.filter(backHome),
    ...lineOrder(rest.filter((p) => !backHome(p)), "standby"),
  ];
  // 机を離れている人（確認待ち・休憩・会議・standby・overflow）の home は予約
  const reservedFor = (s, self) => people.some((q) => q !== self && q.home === s && q.zone !== "desk");
  const pickDesk = (p) => {
    if (isFree("desk", p.home)) return p.home;
    let spare = -1;
    for (let s = 0; s < pools.desk.length; s += 1) {
      if (pools.desk[s] !== null) continue;
      if (!reservedFor(s, p)) return s;
      if (spare < 0) spare = s;
    }
    return spare;
  };
  const standby = [];
  for (const p of ordered) {
    for (const z of CHAIN[p.want]) {
      const s = z === "desk" ? pickDesk(p) : firstFree(z);
      if (s >= 0) { take(p, z, s); break; }
    }
    if (p.zone === null) standby.push(p);
  }
  // The reception and the standing area have independent lines. Keep callers visible first.
  const standing = [...callers.slice(LINE), ...lineOrder(standby, "standby")];
  standing.forEach((p, i) => {
    if (i < SLOTS.standby.length) take(p, "standby", i);
    else if (!p.call) outside(p, "standby", i);
  });

  const actors = [];
  const occupied = [];
  const counts = { desk: 0, wait: 0, queue: 0, standby: 0, lounge: 0, meeting: 0, external: 0 };
  const assign = Object.create(null);
  let overflow = 0;
  for (const p of people) {
    if (p.zone === null) {
      // 描けない＝台帳とフッターが持つ。机の予約（home）と列の中の順位は次回へ持ち越す
      overflow += 1;
      assign[p.key] = Object.freeze({ zone: "overflow", slot: -1, home: p.home, line: p.line, rank: p.rank });
      continue;
    }
    const a = p.a;
    const at = SLOTS[p.zone][p.slot];
    counts[p.zone] += 1;
    if (p.zone === "desk") occupied.push(p.slot);
    assign[p.key] = Object.freeze({ zone: p.zone, slot: p.slot, home: p.zone === "desk" ? p.slot : p.home,
      ...(p.line ? { line: p.line, rank: p.rank } : {}) });
    const vendor = String(a.vendor || "").toLowerCase();
    actors.push({
      key: p.key,
      id: a.id,
      session: a.session,
      projectKey: p.projectKey,
      roomVendor: a.roomVendor || a.vendor, model: a.model,
      seat: p.zone === "desk" ? p.slot : -1,
      slot: p.slot,
      x: at.x,
      y: at.y,
      zone: p.zone,
      want: p.want,
      // 未知のベンダーを claude に潰さない（描画側が「知らない」を知れるように other のまま運ぶ）
      vendor: ROOM_VENDORS.has(vendor) ? vendor : vendorOf(a),
      // 受付が満席で立ち枠に移った人も、本人が確認待ちの間は呼び続ける。
      attention: p.call,
      wait: p.want === "wait" ? cleanWait(a.wait) : null,
      // コマと印を決めるのは pxtop（topPose・roomMark）。材料（本人の状態）はここが運ぶ。
      // これを落とすと働いている人も待っている人も同じ絵になる（R98 で実測した落とし穴）。
      // verb＝読書のコマ・stuckTool＝⚠・age＝💬 の窓（落とすと読書・⚠・💬 が 1 件も出ないのに赤にならない＝
      // tests/cockpit_cells.test.mjs の固定ワールドの門が数える）
      state: a.state,
      kind: a.kind,
      verb: typeof a.verb === "string" ? a.verb : "",
      stuckTool: typeof a.stuckTool === "string" ? a.stuckTool : "",
      inferredStuck: sessionKind(a) === "stuck",
      age: Number.isFinite(a.age) ? a.age : null,
      waitMin: waitMinutes(a),
      evidence: a.evidence || null,
      // R110-S5: 最後の工具の名前（サーバーの tool・言語に依らない＝用事の行き先・画面の模様・打鍵の速さの材料。中継には
      // 載らない＝スマホは verb から決める）と、証拠の出来事の時刻（generatedAt − ago・committed / tested だけ＝カウンターへ紙を
      // 出しに行くきっかけ・ui/core/errand.js）。職業（頭の小道具・机の小物）は R110-S2
      tool: typeof a.tool === "string" ? a.tool : "",
      evidenceAt: evidenceTime(a.evidence, world?.generatedAt),
      prop: roomArchetype(a),
      deskWork: deskWorkKind(a),
      assistants: assistantCount(a),
      errorNote: hasErrorNote(a),
    });
  }
  occupied.sort((x, y) => x - y);
  return { actors, occupied, overflow, counts, assign: Object.freeze(assign) };
}

// ── 個体色の添字 ─────────────────────────────────────────────────────
/** プロジェクトのキー → 希望の色の添字の元（ui/cockpit/room.js の tintFor と同じハッシュ＝既存の色を変えない）。 */
export function tintHash(key) {
  let h = 0;
  const s = String(key);
  for (let i = 0; i < s.length; i += 1) h = (h * 31 + s.charCodeAt(i)) >>> 0;
  return h;
}

/** 前回の割り当て（Map か plain object）から 1 キーぶんの添字を読む。壊れた値は -1。 */
function readTint(prev, key) {
  let v;
  if (prev instanceof Map) v = prev.get(key);
  else if (prev && typeof prev === "object" && Object.hasOwn(prev, key)) v = prev[key];
  return Number.isInteger(v) ? v : -1;
}

/**
 * 表示中のプロジェクトへ色の添字（0..n-1）を配る。部屋には名前を描かない掟なので、色が重なると
 * 誰がどれか分からない＝**n 件以下なら重ならない**。さらに**一度配った色は、表示している間は変えない**
 *（色が黙って入れ替わると、誰がどれかが入れ替わって見える）:
 *   1. 前回も表示していたキーは前回の添字（`prev`）。壊れた前回が同じ添字を 2 つに配っていたら昇順の先頭だけ
 *   2. 残りのキーはハッシュの剰余を希望し、空いていれば取る（同じ希望は昇順の先頭）
 *   3. それでも残ったキーは昇順に、希望の次から空いている添字へ。空きが無ければ希望のまま（n 件超＝重なるしかない）
 * `prev` が無い（固定時刻・初回）ときは 2・3 だけ＝表示中のキーの集合だけで決まる（決定論・入力の並び順に依らない）。
 * このとき、同じ剰余を持つキーが新しく現れると、昇順で前に来る方が希望の添字を取る＝既存キーの色が変わりうる。
 * それを止めるのが `prev`（描画側は前回の戻り値を渡し続ける）。
 * 衝突が無ければ全員が希望どおり＝ハッシュの剰余（旧 tintFor）と同じ色。
 * @param {Iterable<string>} keys 表示中のプロジェクトのキー（重複は 1 つに数える）
 * @param {number} n 色の数
 * @param {Map<string, number>|Object<string, number>|null} [prev] 前回の戻り値（Map）か、同じ形の plain object
 * @returns {Map<string, number>} キー（文字列）→ 添字
 */
export function tintIndex(keys, n, prev = null) {
  const out = new Map();
  const size = Math.floor(Number(n));
  if (!(size >= 1)) return out;
  const uniq = [...new Set([...(keys || [])].map(String))].sort();
  const used = new Array(size).fill(false);
  const claim = (key, i) => { used[i] = true; out.set(key, i); };
  for (const key of uniq) {
    const i = readTint(prev, key);
    if (i >= 0 && i < size && !used[i]) claim(key, i);
  }
  const want = new Map(uniq.map((key) => [key, tintHash(key) % size]));
  for (const key of uniq) {
    if (out.has(key)) continue;
    const i = want.get(key);
    if (!used[i]) claim(key, i);
  }
  for (const key of uniq) {
    if (out.has(key)) continue;
    const i = want.get(key);
    let got = i;
    for (let d = 1; d < size; d += 1) {
      const j = (i + d) % size;
      if (!used[j]) { used[j] = true; got = j; break; }
    }
    out.set(key, got);
  }
  return out;
}

// ── 倍率と当たり（R99 Phase 4・P4-2a）─────────────────────────────────────
/** 通常の部屋は 512×288 から 1024×576 CSS px。 */
export const ROOM_SCALE_MIN = 1;
export const ROOM_SCALE_MAX = 2;
/** スマホ・狭い 2 カラムで許す最小表示（256×144 CSS px）。 */
export const ROOM_SCALE_FLOOR = 0.5;
/** 矩形の縁からの当たり半径（CSS px）。pickNearest に渡すときに表示倍率で割る。 */
export const PICK_RADIUS_PX = 22;

const positiveNumber = (v) => typeof v === "number" && Number.isFinite(v) && v > 0;

/** 眺めるモードの最大表示（1536×864 CSS px）。 */
export const ROOM_SCALE_WATCH_MAX = 3;

/** 利用できる CSS 幅・高さに収まる倍率を、下限から上限まで 0.5 刻みで選ぶ。 */
export function roomScale(availW, availH, min = ROOM_SCALE_MIN, max = ROOM_SCALE_MAX) {
  const lo = Number.isFinite(min) && Number.isInteger(min * 2) && min >= ROOM_SCALE_FLOOR && min <= ROOM_SCALE_MIN ? min : ROOM_SCALE_MIN;
  const hi = Number.isFinite(max) && Number.isInteger(max * 2) && max >= ROOM_SCALE_MAX && max <= ROOM_SCALE_WATCH_MAX ? max : ROOM_SCALE_MAX;
  if (!positiveNumber(availW) || !positiveNumber(availH)) return lo;
  const k = Math.floor(2 * Math.min(availW / ROOM.w, availH / ROOM.h)) / 2;
  return Math.min(hi, Math.max(lo, k));
}

/** R135: roomFit が整数（端末の画素）へ切り下げてよい幅＝倍率の 4% まで（それより小さくなるなら非整数のまま）。 */
export const ROOM_FIT_SNAP = 0.04;

/**
 * 窓に収まる人と机の範囲・部屋全体が窓を覆う倍率のうち、小さい方を使う。
 * 2 論理ドットに対応する端末画素数へ切り下げても 4% 以内なら、その倍率に揃える。
 */
export function roomFit(availW, availH, dpr = 1) {
  if (!positiveNumber(availW) || !positiveNumber(availH)) return 0.5;
  const [, , uw, uh] = ROOM_USED;
  const fit = Math.min(availW / uw, availH / uh);
  const cover = Math.max(availW / ROOM.w, availH / ROOM.h);
  const s = Math.min(fit, cover);
  const d = 2 * (positiveNumber(dpr) && dpr >= 1 ? dpr : 1);
  const k = Math.floor(s * d + 1e-9);
  return k >= 1 && k / d >= s * (1 - ROOM_FIT_SNAP) ? k / d : s;
}

/**
 * R135: 窓の中の部屋の左上（CSS px・窓の左上が 0）。scale は roomFit の倍率（拡大中はそれより大きい）。
 * 部屋が窓より小さい向きは中央、大きい向きは人と机の範囲（ROOM_USED）の中心を窓の中心へ置き、部屋の外（空き）が窓に入らない
 * ところまで寄せる（窓の端は部屋の外周で埋まる）。panX・panY はそこからのずれ（指のパン）で、同じ範囲に収める。
 * 返す { left, top, panX, panY }（pan は収めた後の値＝呼び手が持ち越す）。
 */
export function roomPlace(availW, availH, scale, panX = 0, panY = 0) {
  const s = positiveNumber(scale) ? scale : 0.5;
  const [ux, uy, uw, uh] = ROOM_USED;
  const axis = (avail, size, used0, usedSize, pan) => {
    const full = size * s;
    if (full <= avail) return { at: Math.round((avail - full) / 2), pan: 0 };
    const base = avail / 2 - (used0 + usedSize / 2) * s;
    const lo = avail - full, hi = 0;
    const at = Math.min(hi, Math.max(lo, base + (Number.isFinite(pan) ? pan : 0)));
    const b = Math.min(hi, Math.max(lo, base));
    const pixel = Math.round(at) || 0;  // -0.5..0 のパンも画面の原点 0 に揃える
    return { at: pixel, pan: pixel - Math.round(b) };
  };
  const x = axis(positiveNumber(availW) ? availW : 1, ROOM.w, ux, uw, panX);
  const y = axis(positiveNumber(availH) ? availH : 1, ROOM.h, uy, uh, panY);
  return { left: x.at, top: y.at, panX: x.pan, panY: y.pan };
}

/**
 * 論理 px の点 (lx, ly) に一番近いロボ。距離は描いた矩形（左上 (x, y)・ROOM.robot の 24×32）の縁から測る
 *（矩形の中は 0＝描いた所を押せば必ずその人・角の外は斜めの距離）。半径 radiusLogical より遠ければ null。
 * 同距離（重なった人の中を押した等）は**足元の y が大きい人**（手前＝後から描いて上に見えている人）→ **key の昇順**
 *（文字コード順）。入力の順には依らない。
 *   actors  反復できる人の並び（roomLayout の actors・描いた人 {key, x, y, leaving?}）。leaving === true
 *           （退場中）と、座標が有限の数でない人は読み飛ばす
 *   radiusLogical  論理 px の半径（PICK_RADIUS_PX / 倍率）。数でない・負は 0（矩形の中だけ当たる）
 * 点が有限の数でない・並びが反復できないときは null。当たった人は**入力の同じ参照**を返す。
 */
export function pickNearest(actors, lx, ly, radiusLogical) {
  if (actors == null || typeof actors[Symbol.iterator] !== "function") return null;
  if (!Number.isFinite(lx) || !Number.isFinite(ly)) return null;
  const r = typeof radiusLogical === "number" && radiusLogical >= 0 ? radiusLogical : 0;
  const r2 = r * r;
  const { w, h } = ROOM.robot;
  const footDy = ROBOT_FOOT[1] + ROBOT_FOOT[3] / 2;   // 足元の中心の y＝左上 y + 30（pxwalk.footOf と同じ）
  let best = null, bestD = Infinity, bestFoot = -Infinity, bestKey = "";
  for (const a of actors) {
    if (!a || typeof a !== "object" || a.leaving === true) continue;
    const { x, y } = a;
    if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
    const dx = Math.max(x - lx, 0, lx - (x + w));
    const dy = Math.max(y - ly, 0, ly - (y + h));
    const d = dx * dx + dy * dy;
    if (!(d <= r2)) continue;
    const foot = y + footDy;
    const key = String(a.key ?? "");
    if (d < bestD || (d === bestD && (foot > bestFoot || (foot === bestFoot && key < bestKey)))) {
      best = a; bestD = d; bestFoot = foot; bestKey = key;
    }
  }
  return best;
}

// ── 机上の作業と助手（R103-6）───────────────────────────────────────────
const DESK_TOOLS = Object.freeze({
  implementation: Object.freeze(["Edit", "Write", "NotebookEdit", "Artifact"]),
  research: TOP_READ_TOOLS,
  planning: Object.freeze(["TodoWrite", "EnterPlanMode", "ExitPlanMode"]),
});
const IMPLEMENTATION_ACTIVITIES = new Set(["code", "test", "build", "ship"]);

/**
 * buildWorld が落とす err・minionsLive を、同じ office の搬送済み行から部屋だけに補う。
 * roster は社員 ID と代表 session の両方を照合する。代表が変わった別の行の値は混ぜない。
 * project モードの roster.minionsLive は合算値なので代表 employee より優先する。
 * state・zone・累計 minions・席・内訳は元の world のまま。raw が無い再生には現在値を足さない。
 */
export function roomWorldFields(world, office) {
  if (!world || !Array.isArray(world.agents)) return world;
  const roster = (Array.isArray(office?.roster) ? office.roster : []).filter((a) => a && typeof a === "object");
  const employees = (Array.isArray(office?.employees) ? office.employees : []).filter((a) => a && typeof a === "object");
  const byId = new Map(roster.map((a) => [a.projectId || a.session || "", a]));
  const bySession = new Map(roster.filter((a) => a.session).map((a) => [a.session, a]));
  const members = new Map(employees.filter((a) => a.session).map((a) => [a.session, a]));
  let changed = false;
  const agents = world.agents.map((a) => {
    if (!a || typeof a !== "object") return a;
    const candidate = byId.get(a.id);
    const project = candidate && (candidate.session || "") === a.session ? candidate : bySession.get(a.session);
    const member = members.get(a.session);
    if (!project && !member) return a;
    changed = true;
    return withKindFields(a, project ? { ...member, ...project } : member);
  });
  return changed ? { ...world, agents } : world;
}

/**
 * 搬送済みの作業語彙だけから机上の小物の種類を決める。新しいサーバー項目・本文の推測は要らない。
 * 優先は現在の確認ツール（ask.tool）→止まっているツール（stuckTool）→kind の think→日英の verb。
 * 書類の執筆・報告・指示待ちなど、3 種を確定できない作業は null（従来の小物を残す）。
 * @returns {"implementation"|"research"|"planning"|null}
 */
export function deskWorkKind(e) {
  if (!e || e.state === "resting") return null;
  for (const tool of [e.ask?.tool, e.stuckTool]) {
    for (const [kind, tools] of Object.entries(DESK_TOOLS)) {
      if (tools.includes(tool)) return kind;
    }
  }
  if (e.kind === "think") return "planning";
  if (isReadVerb(e.verb)) return "research";
  if (/^(?:段取り整理中|planning)$/i.test(String(e.verb || "").trim())) return "planning";
  const kind = activityKind(e);
  if (kind === "research") return "research";
  if (kind === "think") return "planning";
  return IMPLEMENTATION_ACTIVITIES.has(kind) ? "implementation" : null;
}

/** 稼働中のサブエージェントだけを助手にする。累計 minions は使わず、有限数の整数部分を最大 3 体にする。 */
export function assistantCount(e) {
  const count = Number(e?.minionsLive);
  return Number.isFinite(count) && count > 0 ? Math.min(3, Math.floor(count)) : 0;
}

/** 赤い紙は状態の語「エラーで停止」と同じ条件。再開済みや確認待ちに古い err を貼らない。 */
export function hasErrorNote(e) {
  return sessionKind(e) === "error";
}
