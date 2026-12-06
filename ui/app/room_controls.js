// 部屋の表示切り替えと左右の引き出しを扱う。
import { frozen } from "/ui/platform/clock.js";

/** R135: 「大きく」⇄「戻る」のボタンの字と押した印（文言の切替でも塗り直す）。 */
export function paintRoomWide(q, T, state) {
  const b = q("#app-room-expand");
  b.textContent = T(state.roomWide ? "app_room_back" : "app_room_expand");
  b.setAttribute("aria-label", T(state.roomWide ? "app_room_back_label" : "app_room_expand_label"));
  b.setAttribute("aria-pressed", String(state.roomWide));
}

export function bindRoomModes(q, office) {
  const paintRoomMode = () => {
    q("#app-room-3d").setAttribute("aria-pressed", String(office.mode() === "3d"));
    q("#app-room-pixel").setAttribute("aria-pressed", String(office.mode() === "pixel"));
  };
  q("#app-room").addEventListener("app-room-change", paintRoomMode);
  for (const mode of ["3d", "pixel"]) q(`#app-room-${mode}`).addEventListener("click", () => { office.setMode(mode); paintRoomMode(); });
  paintRoomMode();
}

export function bindDrawers({ shell, q, T, DEMO, state, office, syncCardVisibility }) {
  const paintDrawers = () => {
    const narrow = innerWidth < 1000, mobile = innerWidth < 720;
    const right = narrow ? shell.classList.contains("details-open") : !shell.classList.contains("details-closed");
    const left = !mobile || shell.classList.contains("sidebar-open");
    q("#app-details-toggle").setAttribute("aria-expanded", String(right));
    q("#app-menu").setAttribute("aria-expanded", String(left));
    // R135: 大きく開いている間は右の列（部屋）が中央を覆う＝右は操作でき、覆われた会話は操作の外（下書きとスクロールはそのまま残る）
    q("#app-details").inert = !right && !state.roomWide; q("#app-sidebar").inert = !left;
    q(".app-center").inert = state.roomWide;
    q("#app-backdrop").hidden = !(narrow && right && !state.roomWide || mobile && left);
    syncCardVisibility();
    office.resize();
  };
  function closeDrawers() { shell.classList.remove("details-open", "sidebar-open"); paintDrawers(); }
  q("#app-details-toggle").addEventListener("click", () => {
    shell.classList.toggle(innerWidth < 1000 ? "details-open" : "details-closed"); shell.classList.remove("sidebar-open"); paintDrawers();
  });
  q("#app-menu").addEventListener("click", () => { shell.classList.toggle("sidebar-open"); shell.classList.remove("details-open"); paintDrawers(); });
  for (const id of ["app-details-close", "app-sidebar-close", "app-backdrop"]) q(`#${id}`).addEventListener("click", closeDrawers);

  // R135（本人 2026-11-15「ウィンドウを上手に開き直したり、見せ方をもっと上手にしたい」・原則 2「部屋は大きく」）: 部屋を大きく開く
  // 「見渡す」形。部屋が中央と右の列を占め（左の一覧は残す）、横に人の一覧。会話の列はその下に残したまま覆う＝入力欄の下書き・
  // 選んでいる人・会話のスクロール位置を失わない（右の列のスクロールは控えて戻す）。戻る＝［戻る］・Esc・一覧で人を選ぶ・部屋のダブルクリック。
  // 状態は state.roomWide の 1 つ・切り替えはこの関数だけ（R136 の「待っている人がいれば質問が前・いなければ部屋が前」が同じ口で呼べる。
  // 自動で替えるときは save: false＝人が選んだ形の記憶を上書きしない）。どちらの形だったかはブラウザごとに覚える（WIDE_KEY・
  // 壊れた値は既定の通常の形）。固定時刻（?t=）とデモは読み書きしない（golden の決定論・見本の画面）。
  const WIDE_KEY = "aioffice.app.wide";
  const calm = typeof matchMedia === "function" ? matchMedia("(prefers-reduced-motion: reduce)") : null;
  let detailsScroll = 0;
  function setRoomWide(on, { save = true } = {}) {
    const next = Boolean(on);
    if (next === state.roomWide || state.disposed) return state.roomWide;
    const details = q("#app-details");
    if (next) detailsScroll = details.scrollTop;
    state.roomWide = next;
    shell.classList.toggle("room-wide", next);
    paintRoomWide(q, T, state);
    paintDrawers();
    if (!next) details.scrollTop = detailsScroll;
    if (save && !frozen && !DEMO) {
      try { localStorage.setItem(WIDE_KEY, next ? "1" : "0"); } catch { /* 保存できなくても切り替える。 */ }
    }
    // 動きは控えめ: 部屋の札が 0.18 秒で浮かぶだけ（固定時刻・視差効果を減らす設定では動かさない）
    const card = q(".app-office-card");
    if (!frozen && !calm?.matches && typeof card.animate === "function") {
      card.animate([{ opacity: 0.6 }, { opacity: 1 }], { duration: 180, easing: "ease-out" });
    }
    return state.roomWide;
  }
  q("#app-room-expand").addEventListener("click", () => setRoomWide(!state.roomWide));
  // 部屋のダブルクリックでも開く・戻す（小窓とその畳みのボタンの上は除く＝小窓は押すと主と入れ替わる）
  q("#app-room").addEventListener("dblclick", (event) => {
    if (event.target.closest?.(".app-room-pip, .app-room-pip-show")) return;
    setRoomWide(!state.roomWide);
  });

  function restoreRoomWide() {
    // R135: 前に開いていた形（大きく開いた部屋）で開き直す。"1" のときだけ＝壊れた値・無い値は通常の形（固定時刻・デモは読まない）
    if (!frozen && !DEMO) {
      let saved = null;
      try { saved = localStorage.getItem(WIDE_KEY); } catch { /* 読めないときは通常の形で開く。 */ }
      if (saved === "1") setRoomWide(true, { save: false });
    }
  }

  return { paintDrawers, closeDrawers, setRoomWide, restoreRoomWide };
}
