// R99-P4-6（本人裁定 A・2026-09-26）: スマホ PWA の部屋を 3D からドット絵の俯瞰へ置き換える。
// Mac のコックピットと**同じ** ui/cockpit/room.js を動かす（絵を二重に持たない＝片方だけ古くなる事故を構造的に防ぐ）。
// 3D（three.js・ui/iso）は PWA の束から外した＝開くときに取りに行く量が約 1.1MB → 約 0.1MB。
//
// app.js は classic script（worker.js に焼き込んだ 1 本）なので、ESM であるこのモジュールとは
// `window.__scene3d` で橋渡しする。形は R77 の boot3d.js と同じ（名前は歴史的経緯で 3d のまま＝app.js と
// スモークの呼び口を変えない）: apply / pick / project / anchor / agents / resize / focus / greet / stats /
// gestureMoved / view.{zoomBy, panBy, reset, state}・合図は scene3d-ready / scene3d-failed。
// 部屋の形に合わせて app.js が読む値: plateW（名札の幅）・pinCalls（受付の 2 人目以降の ❗ はピン）・rescuePx。
//
// 部屋の掟（room.js・design/README.md・.claude/rules/ui-cockpit.md が正本）をここでも守る:
//   - R135（本人 2026-11-15「オフィスの様子は余白がすごい。ウィンドウいっぱいに」）: 倍率は窓を埋める roomFit（ui/core/pxroom.js・
//     人と机の範囲が窓に収まる最大＝非整数）。canvas は ×1（512×288＝1 ドット 1 画素）で描いて CSS で拡大する（image-rendering: pixelated＝にじまない・
//     端末の画素で整数倍に近ければ揃える）。以前の整数倍だけ（roomScale・×1〜×4）は、開いた Duo の窓で ×1 の小さな部屋に落ちていた。
//     ピンチは窓を埋める倍率 → その上の 0.5 刻み（上限 ×2）を 1 段ずつ。全景より引かない（引いても余白が増えるだけ）。
//   - 名前も数字も canvas には描かない。名札は app.js の paintPlates（DOM）が anchor の位置に置く。
// R102-10: 部品は**相対パス**で import する。app.js はこれを版つきの道（/u/<BUILD>/pwa/bootpx.js）で読み、相対の import は全部その下で
// 解決される＝版が変わると全部品の URL が変わる。本人の iPhone は 8 月の 1 年キャッシュ（immutable）の頃の /ui/core/world.js・
// /ui/platform/clock.js を今も手元から使い（cache:"reload" で取り直しても置き換わらなかった＝実機のログ）、新しい部品と結合できなかった。
// 絶対の /ui/... に戻すと、その古い写しに当たる。
import { readSeasonalDecor, roomCalendar } from "../platform/room_calendar.js";
import { createRoomLighting, frozen as clockFrozen, loop } from "../platform/clock.js";
import { buildWorld } from "../core/world.js";
import { occupiedIslandProjects } from "../core/labels.js";
import { roomOffice } from "./projects.js";
import { DESKS, ROOM, ROOM_SCALE_MAX, ROOM_SCALE_MIN, ROOM_USED, roomFit, roomPlace, roomWorldFields, tintHash, tintIndex } from "../core/pxroom.js";
import { init as initRoom } from "../cockpit/room.js";
import { SESSION_COLORS, UI_COLORS } from "../cockpit/palette.js";
import { createActivityView } from "../hud/activity.js";

// 作業ビューは部屋の成否と独立に渡す。classic の app.js が先に開いていても描き直せる。
window.__activity = { createActivityView };
document.dispatchEvent(new CustomEvent("activity-ready"));

// R122: mode changes reuse the ESM cache, but each mount owns and releases its canvas.
let mounted = null;
export function mount() {
if (mounted) mounted.dispose();
const removers = [];
const listen = (target, type, fn, options) => {
  if (!target?.addEventListener) return;
  target.addEventListener(type, fn, options);
  removers.push(() => target.removeEventListener(type, fn, options));
};
let stopLoop = () => {}, observer = null;
const host = document.getElementById("scene3d");
const wrap = document.getElementById("scene3dwrap");
const W = ROOM.w;
const H = ROOM.h;
const ROBOT_W = ROOM.robot.w;
const ROBOT_H = ROOM.robot.h;
const reducedMq = typeof matchMedia === "function" ? matchMedia("(prefers-reduced-motion: reduce)") : null;
// ロボの動き（設定シートの 3 択・端末ごとの好み＝localStorage `aioffice.motion`）: auto＝OS の「視差効果を減らす」に従う（既定）／
// on＝動かす（OS の設定が ON でも動かす）／off＝止める（電池の退路）。R99-P4-L1: iPhone で「視差効果を減らす」が ON だと
// 部屋が丸ごと止まり（打鍵も歩行も ✓ も出ない）、それを外す口がスマホに無かった
const motionPref = () => {
  try {
    const v = localStorage.getItem("aioffice.motion");
    return v === "on" || v === "off" ? v : "auto";
  } catch (_) { return "auto"; }
};
let pref = motionPref();
const still = () => clockFrozen || pref === "off" || (pref === "auto" && Boolean(reducedMq && reducedMq.matches));
const roomLighting = createRoomLighting();
let seasonalLive = null;   // 設定の画面がこの頁で選んだ値（保存できない端末でも効かせる）。無ければ保存した値
const seasonalNow = () => (seasonalLive === null ? readSeasonalDecor() : seasonalLive);
let seasonal = seasonalNow();

// 個体色: 表示中のキーの衝突を tintIndex で解く（コックピットと同じ規則・前回の割り当てを持ち越して色を変えない）
let tints = new Map();
const colorOf = (key) => {
  const i = tints.get(String(key));
  return SESSION_COLORS[Number.isInteger(i) ? i : tintHash(String(key)) % SESSION_COLORS.length];
};

// 2D の canvas が作れない端末（ほぼ無い）でも「空の div が残るだけで退避もしない」にしない（R79 の教訓）。
let room = null;
if (host) {
  try {
    room = initRoom({
      host, waitLabels: true,
      // 固定時刻（?t=）と「視差効果を減らす」の端末では歩かせず ✓ も出さない（コックピットと同じ扱い）
      frozen: still,
      keepPrev: !clockFrozen,
      colorOf,
      scale: ROOM_SCALE_MIN,
      // 暮らし（散歩・ui/core/life.js）。?life=0 で切る（スモークの口）
      life: new URLSearchParams(location.search).get("life") !== "0",
    });
  } catch (err) {
    document.dispatchEvent(new CustomEvent("scene3d-failed", {
      detail: { renderer: "pixel", reason: String((err && err.message) || err) },
    }));
  }
}

if (host && room) {
  const canvas = host.querySelector("canvas");
  if (wrap) wrap.style.background = UI_COLORS.room;   // ドット絵の周囲を石床の色に合わせる
  host.style.position = "relative";
  canvas.style.position = "absolute";
  canvas.style.imageRendering = "pixelated";
  // R135: canvas は ×1 で描き、CSS で窓を埋める倍率へ拡大する（非整数でも近傍補間＝にじまない。×1 から拡大するのが
  // 1 論理 px あたりの端末の画素の数が一番揃う＝高い倍率で描いてから拡大すると 1 論理 px の中で丸めが重なって不揃いが増える）
  room.setScale(1);   // R148: ×0.5 で描くとドットを 1 つおきに捨てる＝描き込みが見えない。裏は必ず 1 ドット 1 画素以上

  let world = null;        // app.js に渡す world（session は本物）
  let roomBoard = [];
  let roomWorld = null;    // 部屋に渡す world（人のキーを社員 ID に固定）
  let dirty = true;
  let S = ROOM_SCALE_MIN;  // 今の倍率（CSS px / 論理 px・非整数あり）
  let fit = ROOM_SCALE_MIN;// 窓を埋める倍率（roomFit・リセットで戻る先）
  let needFit = true;      // 部屋が隠れていて（寸法 0）全景の倍率を決められていない
  let panX = 0;
  let panY = 0;
  let left = 0;            // canvas の左上（host 基準の CSS px）
  let top = 0;
  let fitsAll = true;      // 人と机の範囲（ROOM_USED）が帯に収まっているか（スモークが読む）

  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  /** 描かれている要素の矩形（position: fixed でも取れる・非表示や寸法 0 は null）。 */
  const shownRect = (n) => {
    if (!n || !n.getClientRects().length) return null;
    const r = n.getBoundingClientRect();
    return r.height > 0 && r.width > 0 ? r : null;
  };
  const hasSize = () => host.clientWidth > 0 && host.clientHeight > 0;

  /**
   * 部屋が見える帯（host 基準の上端と下端）。R102-1（本人裁定 2026-09-30「あなた待ちは部屋に重ねず上下に分ける」）:
   * 部屋の窓（#officewin の中の #scene3dwrap）には何も重ならない＝ロスター帯・あなた待ち・状態の行は窓の外の兄弟の箱。
   * 帯は窓そのもの（ヘッダー・タブは念のため引く＝窓の外なので 0 に落ちる）。
   */
  const band = () => {
    const hr = host.getBoundingClientRect();
    let y0 = 0;
    let y1 = hr.height;
    // R134: 広い画面（開いた Duo・iPad）では見出しは左の列＝部屋と横に重ならない面は引かない（引くと右の列の部屋が ×2 に届かず ×1 に落ちた）。
    // R135: 広い画面の部屋の窓に重なる面は無い（右の列・重ねたオフィス・大きく開いた形はどれも見出しより前）＝引くのはスマホの形だけ
    //（2 列で全幅に開いたとき、下に隠れた左の列の見出しを引いて部屋が 31px ずれていた）
    if (document.body.classList.contains("wide")) return { hr, y0, y1 };
    const across = (r) => r.right > hr.left + 0.5 && r.left < hr.right - 0.5;
    const header = shownRect(document.querySelector(".topbar"));
    if (header && across(header)) y0 = Math.max(y0, header.bottom - hr.top);
    const tabs = shownRect(document.getElementById("tabbar"));
    if (tabs && across(tabs)) y1 = Math.min(y1, tabs.top - hr.top);
    y0 = clamp(y0, 0, hr.height);
    y1 = clamp(y1, y0, hr.height);
    return { hr, y0, y1 };
  };

  const dpr = () => (typeof devicePixelRatio === "number" && devicePixelRatio > 0 ? devicePixelRatio : 1);

  /**
   * 倍率 S で canvas を置く（R135・ui/core/pxroom.js の roomPlace）。部屋が窓より小さい向きは中央、大きい向きは人と机の範囲を
   * 窓の中に置いて部屋の外（空き）を窓に入れない。パン（指でずらした分）も同じ範囲に収める。窓を埋める倍率では、居る人は
   * どこに居ても（ソファ・会議室・受付・ラックの前・散歩先・用事の行き先）窓に入る＝R99-P4-L4 の「❗ の間は受付を見せる」
   * 置き方は要らなくなった（受付も範囲の中）。
   */
  const place = () => {
    const { hr, y0, y1 } = band();
    const p = roomPlace(hr.width, y1 - y0, S, panX, panY);
    left = p.left;
    top = Math.round(y0 + p.top);
    panX = p.panX;
    panY = p.panY;
    fitsAll = ROOM_USED[2] * S <= hr.width + 1 && ROOM_USED[3] * S <= y1 - y0 + 1;
    canvas.style.left = `${left}px`;
    canvas.style.top = `${top}px`;
    canvas.style.width = `${W * S}px`;
    canvas.style.height = `${H * S}px`;
    api.plateW = Math.min(128, Math.round(ROOM.desk.pitchX * S - 4));   // 名札は机の横の間隔（論理 72）に収める＝隣の机の人に掛からない
    const plates = document.getElementById("plates");
    if (plates) plates.classList.toggle("tiny", S < 1);
    syncLabels();
    api.rescuePx = 2 * ROBOT_H * S;           // 選択中の人の近くの空振り＝2 度目のタップとみなす範囲
  };

  // 窓を埋める倍率（R135・roomFit＝人と机の範囲が窓に収まる最大・非整数）。あなた待ちのカードが出て窓が縮めば倍率も下がる
  //（ResizeObserver → resize）。指で拡大している間は奪わない。
  const fitScale = () => {
    const { hr, y0, y1 } = band();
    return roomFit(hr.width, y1 - y0, dpr());
  };

  // ピンチの段: 窓を埋める倍率 → その上の 0.5 刻み（×ROOM_SCALE_MAX まで）。最初の段から 15% に満たない段は飛ばす
  //（指を開いてもほとんど大きくならない段を作らない）。全景（fit）より引かない。
  const levels = () => {
    const out = [fit];
    for (let k = Math.floor(2 * fit) / 2 + 0.5; k <= ROOM_SCALE_MAX; k += 0.5) if (k >= fit * 1.15) out.push(k);
    return out;
  };
  const setScale = (k, px, py) => {
    const next = Math.max(fit, k);
    if (Math.abs(next - S) < 1e-9) return false;
    // 指の下の点（論理 px）を動かさない: 替えた後の左上をその点から逆算してパンに戻す
    const lx = (px - left) / S;
    const ly = (py - top) / S;
    S = next;
    panX = 0; panY = 0;
    place();
    panX += (px - lx * S) - left;
    panY += (py - ly * S) - top;
    place();
    dirty = true;
    return true;
  };
  /** 1 段上げる（dir > 0）・下げる（dir < 0）。段の端なら何もしない。 */
  const stepScale = (dir, px, py) => {
    const ls = levels();
    const next = dir > 0 ? ls.find((v) => v > S + 1e-9) : ls.slice().reverse().find((v) => v < S - 1e-9);
    return next === undefined ? false : setScale(next, px, py);
  };

  /** 全景へ（形から倍率を決め直す）。部屋が隠れている（寸法 0）ときは決めずに印だけ立て、見えたときに決める。 */
  const resetView = () => {
    panX = 0; panY = 0;
    if (!hasSize()) { needFit = true; return; }
    needFit = false;
    fit = fitScale();
    S = fit;
    place();
    dirty = true;
  };

  const actorOf = (id) => {
    if (!id) return null;
    const list = room.actors();
    for (let i = list.length - 1; i >= 0; i -= 1) {
      const a = list[i];
      if (!a.leaving && a.id === id) return a;
    }
    return null;
  };
  /** app.js の選択（SEL＝社員）→ 部屋の人のキー（社員 ID）。❗カード・一覧・ティッカーから開いた人にも角かっこを合わせる */
  const selectedId = () => {
    const session = window.roomSelection();
    if (!session) return null;
    const a = (world?.agents || []).find((x) => x.session === session);
    return a ? a.id : null;
  };

  let greetTimer = 0;
  const api = {
    ready: true,
    mode: "pixel",
    waitLabelBoxes: room.waitLabelBoxes,
    dispose() {
      if (!api.ready) return;
      api.ready = false;
      if (mounted === api) mounted = null;
      stopLoop(); observer?.disconnect();
      clearTimeout(greetTimer); removers.splice(0).forEach((remove) => remove());
      room.dispose(); api.ready = false;
      if (window.__scene3d === api) window.__scene3d = null;
    },
    // 部屋の論理寸法（app.js の fitAttnDock が「等倍の部屋が入る窓の丈」を決めるのに使う＝カードの丈では倍率を決めない）
    roomW: W,
    roomH: H,
    plateW: 128,
    pinCalls: true,
    rescuePx: 180,
    /** /status で来た office_json を反映（app.js から毎ポーリング呼ばれる）。 */
    apply(office) {
      try {
        seasonal = seasonalNow();
        world = buildWorld(roomOffice(office || {}));
        // 部屋の人のキーは社員 ID に固定する（avatarMode=project では代表の session が入れ替わる＝キーが session だと
        // ロボが扉から出入りし直し、名札と角かっこが飛ぶ）。session モードでは ID と session が 1 対 1 なので同じ絵。
        const withRoomFields = roomWorldFields(world, office || {});
        roomWorld = { ...withRoomFields, agents: (withRoomFields.agents || []).map((a) => ({ ...a, session: a.id })) };
        const projects = new Map();
        for (const a of roomWorld.agents) {
          if (!projects.has(a.projectKey)) projects.set(a.projectKey, { key: a.projectKey, sessions: [] });
          projects.get(a.projectKey).sessions.push(a);
        }
        roomBoard = [...projects.values()];
        tints = tintIndex(roomWorld.agents.map((a) => a.id), SESSION_COLORS.length, clockFrozen ? null : tints);
        place();                                 // 帯の形が変わっていれば置き直す（パンは持ち越す）
        dirty = true;
        if (clockFrozen) draw(0);                // 固定時刻はループが 1 回しか回らない＝データが来たら描く
      } catch (_) { /* 壊れた office で画面を落とさない＝前の絵のまま */ }
      return world;
    },
    /** タップ座標（host 基準 px）→ 社員 ID。当たりは room.js の最寄り方式（描いた矩形の縁から 22px）。 */
    pick(x, y) {
      try {
        const hr = host.getBoundingClientRect();
        const a = room.pick(hr.left + x, hr.top + y);
        return a && !a.leaving ? a.id : null;
      } catch (_) { return null; }
    },
    /** ロボの胸のあたり（host 基準 px）。app.js の「選択中のロボの近くの空振り＝2 度目」の判定に使う。 */
    project(id) {
      const a = actorOf(id);
      if (!a) return null;
      return { left: left + (a.x + ROBOT_W / 2) * S, top: top + (a.y + 8) * S };
    },
    /** 名札アンカー（足元・host 基準 px）。3D と同じく名札はロボの下に置く＝頭上の札で部屋を隠さない。 */
    anchor(id) {
      const a = actorOf(id);
      if (!a) return null;
      return { left: left + (a.x + ROBOT_W / 2) * S, top: top + (a.y + ROBOT_H) * S + 1 };
    },
    agents() {
      return world ? world.agents || [] : [];
    },
    islandSigns() {
      const actors = new Map(room.actors().map((actor) => [actor.id, actor]));
      const occupants = (world?.agents || []).map(({ id, projectKey, zone }) => {
        const actor = actors.get(id), seat = actor?.seat, chair = DESKS[seat]?.robot;
        return { projectKey, zone, seat,
          atSeat: actor?.zone === "desk" && chair && actor.x === chair.x && actor.y === chair.y,
          moving: actor?.walking || actor?.entering || actor?.leaving || actor?.kind === "settle" };
      });
      return [...occupiedIslandProjects(occupants, 1, true)].map(([island, keys]) => {
        const desk = DESKS[island];
        return { island, keys, left: left + (desk.x + desk.w / 2) * S, top: top + (desk.y + desk.h) * S };
      });
    },
    resize() {
      try {
        if (!hasSize()) { needFit = true; return; }
        const zoomed = !needFit && Math.abs(S - fit) > 1e-9;   // 指で拡大している間は倍率を奪わない（全景より引いた状態は無い）
        needFit = false;
        fit = fitScale();
        if (!zoomed) { S = fit; panX = 0; panY = 0; } else S = Math.max(S, fit);
        place();
        dirty = true;
      } catch (_) { /* 回転直後などは黙って次のフレームへ */ }
    },
    /** 一覧チップ・タップから「その人」を示す: 角かっこは SEL に合わせて描く。その人が帯の外なら見える所までパンする。 */
    focus(id) {
      try {
        dirty = true;
        const a = id && actorOf(id);
        if (!a) return;
        const { hr, y0, y1 } = band();
        const x0 = left + a.x * S;
        const yTop = top + a.y * S;
        const out = x0 < 0 || x0 + ROBOT_W * S > hr.width || yTop < y0 || yTop + ROBOT_H * S > y1;
        if (!out) return;
        panX += hr.width / 2 - (x0 + (ROBOT_W / 2) * S);
        panY += (y0 + y1) / 2 - (yTop + (ROBOT_H / 2) * S);
        place();
      } catch (_) { /* 非対応でも操作は続行 */ }
    },
    /** タップの手応え: その人が 0.9 秒手を振る（万歳と待機・1px 跳ねる）。止めている間は足元の線を 0.9 秒（動かない手応え）。 */
    greet(id) {
      try {
        if (!id) return;
        dirty = true;
        if (room.setGreet(id)) return;
        room.setHover({ session: id });
        clearTimeout(greetTimer);
        greetTimer = setTimeout(() => { room.setHover(null); dirty = true; }, 900);
      } catch (_) { /* 非対応でも操作は続行 */ }
    },
    stats() {
      try {
        const s = room.stats();
        const hr = host.getBoundingClientRect();
        // scale は canvas に描く倍率（×1）・cssScale は画面の上の倍率（窓を埋める roomFit・拡大中はその上の段）・
        // usedPx は人と机の範囲（ROOM_USED）の画面の上の寸法（窓の幅か高さいっぱいか＝スモークの R135 の門）
        return { ...s, robots: s.actors, fit, cssScale: S, usedPx: [ROOM_USED[2] * S, ROOM_USED[3] * S], panX, panY, still: still(), pref, seasonal, fitsAll,
          pane: { w: Math.round(hr.width), h: Math.round(hr.height) } };
      } catch (_) { return null; }
    },
  };

  function syncLabels() {
    const { hr, y0, y1 } = band();
    room.syncWaitLabels([
      { left: hr.left, right: hr.right, top: hr.top, bottom: hr.top + y0 },
      { left: hr.left, right: hr.right, top: hr.top + y1, bottom: hr.bottom },
    ]);
    if (typeof window.__paintPlates === "function") window.__paintPlates();
  }
  const draw = (t) => {
    room.setSelected(selectedId());
    room.draw(roomWorld, roomBoard, t, roomCalendar(seasonal, roomLighting(still())));
    syncLabels();
  };

  // 描くのは部屋の刻み（歩いている人が居れば 12fps・居なければ 6fps＝pxwalk.roomFps）とデータの到着だけ。
  // オフィスタブが隠れている・全画面のシートに覆われている間は描かない（電池と、裏で回して E2E が落ちた R77 の教訓）。
  // R134: 広い画面（開いた Duo・iPad＝body.wide）の会話は列に並ぶ＝部屋を覆わない（覆うのはスマホの全画面の会話だけ）。
  const covered = () => ["sheetwrap", "setwrap", "logwrap", "runwrap", "lnwrap", "reswrap", "termwrap"].some((id) => {
    const n = document.getElementById(id);
    if (id === "termwrap" && document.body.classList.contains("wide")) return false;
    return n && n.classList.contains("open");
  });
  const visible = () => host.offsetParent !== null && host.clientWidth > 0 && !covered();
  // 描く時刻は刻みの格子に揃える（Mac の index.js の gridT と同じ・生の t だと歩行のコマが稀に 1 つ飛ぶ）。止めている間は 0
  let lastDraw = -1;
  let selShown = null;
  stopLoop = loop((t) => {
    if (!roomWorld || !visible()) return;
    if (needFit) api.resize();
    const sel = selectedId();
    if (sel !== selShown) { selShown = sel; dirty = true; }
    const fps = room.fps() || 6;
    const tq = still() ? 0 : Math.max(Math.floor(t * fps) / fps, lastDraw);
    if (!dirty && tq <= lastDraw) return;
    lastDraw = tq;
    dirty = false;
    draw(tq);
  });
  // 設定シートの「ロボの動き」が変わった・OS の設定が変わった → すぐ描き直す（止め絵 ↔ 動き）。値はイベントに載る
  //（localStorage に書けない端末でもその場で効く）。lastDraw は戻さない＝描く時刻を巻き戻さない（動き→止め絵は tq=0 と dirty で
  // 描かれ、止め絵→動きは max(格子, 0) で描かれる）
  listen(document, "aioffice-motion", (e) => {
    const v = e && e.detail;
    pref = v === "on" || v === "off" || v === "auto" ? v : motionPref();
    dirty = true;
  });
  listen(reducedMq, "change", () => { dirty = true; });
  // 設定の「季節と時刻の小物」が変わった → 次のコマから従う。値はイベントに載る（保存できない端末は、その頁を開いている間だけ効く）
  listen(document, "aioffice-seasonal", (e) => { seasonalLive = typeof e?.detail === "boolean" ? e.detail : null; seasonal = seasonalNow(); dirty = true; });

  // タッチ操作（R80.6 の型を保つ）: 1 本指ドラッグ＝パン・ピンチ＝倍率を 1 段ずつ・空きのダブルタップ＝全景。
  // 8px 未満の揺れはタップ扱い＝選択を殺さない。gestureMoved() は app.js の click が読む（ドラッグ後の誤爆防止）。
  // ダブルタップは「動かさずに離したタップ」どうしが 320ms 以内・30px 以内のときだけ（素早い 2 回のスワイプを全景に化けさせない）。
  const gs = { lastX: 0, lastY: 0, dist0: 0, midX: 0, midY: 0, moved: 0, tapAt: 0, tapX: 0, tapY: 0, downX: 0, downY: 0 };
  const rebase = (touches) => {
    if (touches.length === 1) {
      gs.lastX = touches[0].clientX; gs.lastY = touches[0].clientY;
    } else if (touches.length >= 2) {
      const [a, b] = touches;
      gs.dist0 = Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);
      gs.midX = (a.clientX + b.clientX) / 2; gs.midY = (a.clientY + b.clientY) / 2;
    }
  };
  listen(host, "touchstart", (ev) => {
    if (ev.touches.length === 1) {
      const t0 = ev.touches[0];
      gs.moved = 0;
      gs.downX = t0.clientX; gs.downY = t0.clientY;
      rebase(ev.touches);
      if (Date.now() - gs.tapAt < 320 && Math.hypot(t0.clientX - gs.tapX, t0.clientY - gs.tapY) < 30) {
        // ロボの上の連続タップは「2 度目＝詳細シート」。直近 4 秒に選択があるときも全景に化けさせない（R80.9・R81-5）
        const hr = host.getBoundingClientRect();
        const hit = api.pick(t0.clientX - hr.left, t0.clientY - hr.top);
        const recentSel = window.SEL && (Date.now() - (window.SEL_AT || 0) < 4000);
        if (!hit && !recentSel) { resetView(); gs.moved = 99; }
        gs.tapAt = 0;
      }
    } else if (ev.touches.length === 2) {
      rebase(ev.touches);
      gs.moved = 99;
    }
  }, { passive: true });
  listen(host, "touchmove", (ev) => {
    if (ev.touches.length === 1) {
      const t0 = ev.touches[0];
      const dx = t0.clientX - gs.lastX;
      const dy = t0.clientY - gs.lastY;
      gs.moved += Math.abs(dx) + Math.abs(dy);
      if (gs.moved > 8) { panX += dx; panY += dy; place(); dirty = true; ev.preventDefault(); }
      gs.lastX = t0.clientX; gs.lastY = t0.clientY;
    } else if (ev.touches.length === 2) {
      const hr = host.getBoundingClientRect();
      const [a, b] = ev.touches;
      const d = Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);
      const mx = (a.clientX + b.clientX) / 2;
      const my = (a.clientY + b.clientY) / 2;
      panX += mx - gs.midX; panY += my - gs.midY; place();
      // 指の間が 1.35 倍に開いたら 1 段上げ、0.74 倍に閉じたら 1 段下げる。段が変わったとき・倍率の端に当たったときは
      // 基準を取り直す（端で取り直さないと、逆向きに動かしても段が変わらない）
      if (gs.dist0 > 0 && d > 0) {
        const r = d / gs.dist0;
        if (r >= 1.35) { stepScale(1, mx - hr.left, my - hr.top); gs.dist0 = d; }
        else if (r <= 0.74) { stepScale(-1, mx - hr.left, my - hr.top); gs.dist0 = d; }
      }
      gs.midX = mx; gs.midY = my;
      gs.lastX = a.clientX; gs.lastY = a.clientY;   // 片方を離したとき、残った指の最初の動きで跳ばない
      gs.moved = 99;
      dirty = true;
      ev.preventDefault();
    }
  }, { passive: false });
  const touchEnd = (ev) => {
    if (ev.touches.length === 0) {
      // 動かさずに離した 1 本指＝タップ。次のタップがダブルタップかどうかの基準
      if (gs.moved <= 8) { gs.tapAt = Date.now(); gs.tapX = gs.downX; gs.tapY = gs.downY; } else gs.tapAt = 0;
    } else {
      rebase(ev.touches);   // 2 本→1 本・3 本→2 本: 残った指で基準を取り直す
    }
  };
  listen(host, "touchend", touchEnd, { passive: true });
  listen(host, "touchcancel", touchEnd, { passive: true });
  api.gestureMoved = () => gs.moved > 8;
  api.view = {
    /** f > 1 で 1 段上げ・f < 1 で 1 段下げ（段＝窓を埋める倍率とその上の 0.5 刻み）。x, y は host 基準の支点。 */
    zoomBy: (f, x, y) => {
      try {
        const hr = host.getBoundingClientRect();
        const px = Number.isFinite(x) ? x : hr.width / 2;
        const py = Number.isFinite(y) ? y : hr.height / 2;
        if (f > 1) stepScale(1, px, py);
        else if (f < 1) stepScale(-1, px, py);
      } catch (_) { /* 非対応でも続行 */ }
    },
    panBy: (dx, dy) => { try { panX += dx; panY += dy; place(); dirty = true; } catch (_) { /* 続行 */ } },
    reset: () => { try { resetView(); } catch (_) { /* 続行 */ } },
    /** scale は全景からの拡大率（S / fit＝全景で 1・1 段上げて 1.3 など）。roomScale は画面の上の倍率（CSS px / 論理 px・非整数あり）。 */
    state: () => ({ scale: S / fit, roomScale: S, fit, panX, panY }),
  };

  resetView();
  // 窓の寸法の変化で倍率から決め直す（あなた待ちのカードの出入り・ロスター帯・オフライン帯・回転・隠れていた部屋が見えた）。
  // 窓の丈はカードの丈で決まり、カードの丈は部屋の倍率に依らない＝行ったり来たりしない。
  if (typeof ResizeObserver === "function") {
    observer = new ResizeObserver(() => {
      api.resize();
      dirty = true;
    });
    observer.observe(host);
  }
  listen(window, "resize", api.resize);
  listen(window, "orientationchange", api.resize);
  window.__scene3d = api;
  mounted = api;
  // app.js が先に走っている場合に備えて、直近の office で一度塗る
  if (window.LAST_OFFICE) api.apply(window.LAST_OFFICE);
  document.dispatchEvent(new CustomEvent("scene3d-ready", { detail: { renderer: "pixel" } }));
  return api;
}

throw new Error("The pixel office could not start");
}
