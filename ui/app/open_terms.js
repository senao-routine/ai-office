// R144-M3-S2a 開いた端末（左の列「アプリの端末」）: まだ会話（一覧の行）に結び付いていない端末＝新しく始めた直後の claude・codex・
// シェルを並べ、押すと中央に出す・見出しの［端末を終える］で終える。選び口（ui/app/model_picker.js）もここから開く＝
// ui/app/index.js への差し込みはこの入口 1 つ（createOpenTerms）と、選び直しの門（holds）だけ。
// 会話の鍵（正本 ~/.claude/plans/r142-r144-shared.md 3 節）: アプリの端末は pty:<端末 id>。選んでいる相手がこの鍵のとき、中央は端末を出す
// （会話はまだ一覧に無い）。会話が一覧に現れたら、その会話へ選び直す（端末は前に出したまま・フォーカスは動かさない）。
// 出力は xterm の画面の外へ持ち出さない（端末の本体は ui/cockpit/term.js・ここは並べて選ぶだけ）。
// 選び口から起きた端末を中央に出す（選択とフォーカスを移す）のは、送った時から人が別の操作をしていないときだけ: 一覧（/api/term/list）が
// 届くまで選び口を開いたまま待っていた（その間は覆う面＝ほかを操作できない）・選びの世代（state.selectSeq）が送った時と同じ・ほかの面
// （#modalwrap）が開いていない。どれかが外れたら一覧に足すだけ（打鍵が新しい端末へ行かない）と知らせ 1 行。起こせた後に一覧の取り直し
// だけが失敗したら「開きました・一覧を読み直せませんでした」（起こし直させない・取り直しは見回りが続ける）。
import { createModelPicker, targetLabel } from "./model_picker.js";
import { termClose } from "/ui/platform/api.js";
import { frozen } from "/ui/platform/clock.js";

const KEY = "pty:";
export const termKey = (id) => KEY + id;
export const termIdOfKey = (key) => (typeof key === "string" && key.startsWith(KEY) ? key.slice(KEY.length) : null);
/** 選んでいる鍵の端末（会話の鍵でなければ null・一覧から消えた端末も null）。 */
export function keyedTerm(termUi, key) {
  const id = termIdOfKey(key);
  return id ? termUi?.get(id) || null : null;
}

// R144-M3-S1c: 選ぶ相手を替えるのは index.js の switchSelected の 1 本（下書きは会話の sessionId ごと＝鍵 pty:<id> は入力欄を持たない）。
export function createOpenTerms({ q, T, DEMO, state, termUi, modals, switchSelected, render, select, setRoomWide, closeDrawers,
  closeBoss = null, showToast }) {
  const enabled = !DEMO && !frozen && !termUi.disabled;
  const names = new Map();                         // projectId → 名前（選び口の候補から・パスは来ない）
  const section = q("#app-open-terms"), list = q("#app-open-term-list"), end = q("#app-term-end"), startItem = q("#app-new-start");
  const picker = createModelPicker({ T, modals, onOpened: opened, generation: () => state.selectSeq,
    onFailed: (text) => { if (!state.disposed) showToast(text, false); },
    onTargets: (items) => { for (const t of items) names.set(t.projectId, targetLabel(T, t)); } });
  startItem.hidden = !enabled;
  startItem.addEventListener("click", () => { if (enabled) picker.open(); });

  const known = () => new Set(state.all.map((m) => m.session));
  const clock = (sec) => {                         // 起こした時刻（時:分・端末の一覧の見分け）
    const d = new Date(Number(sec) * 1000);
    return Number.isFinite(d.getTime()) ? `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}` : "";
  };
  const label = (t) => [T("app_open_term_row", T("cp_term_kind", t.kind),
    names.get(t.projectId) || (t.kind === "shell" ? "" : T("app_open_term_new"))), clock(t.startedAt)].filter(Boolean).join(" · ");

  function paint() {
    if (state.disposed) return;
    const sessions = known();
    // 新しく始めた会話が一覧に現れた＝その会話へ選び直す（端末は前に出したまま・同じ会話を見せる端末がほかにあってもこの端末に結ぶ
    // ＝R144-M3-S1c の表示の結び）。鍵 pty:<id> は入力欄も会話のキーも持たない＝選び直しで宛先を替える前の宛先が無い
    const current = keyedTerm(termUi, state.selected);
    if (current?.session && sessions.has(current.session)) {
      state.selectSeq += 1;
      switchSelected(current.session, { terminal: true, term: current.id });
      render();
    }
    const items = enabled ? termUi.all().filter((t) => t.alive && !(t.session && sessions.has(t.session))) : [];
    const rows = new Map([...list.children].map((b) => [b.dataset.termId, b]));
    const seen = new Map();                        // 同じ字の行は (2)・(3) を添えて見分ける
    const next = items.map((t) => {
      const row = rows.get(t.id) || Object.assign(document.createElement("button"), { type: "button", className: "app-open-term" });
      row.dataset.termId = t.id;
      const base = label(t), n = (seen.get(base) || 0) + 1;
      seen.set(base, n);
      const text = n > 1 ? `${base} (${n})` : base;
      if (row.textContent !== text) row.textContent = text;
      row.setAttribute("aria-current", String(state.selected === termKey(t.id)));
      return row;
    });
    if (next.length !== list.children.length || next.some((row, i) => list.children[i] !== row)) list.replaceChildren(...next);
    section.hidden = !next.length;
    end.hidden = !(enabled && state.terminal && keyedTerm(termUi, state.selected)?.alive);
  }

  /** 端末を中央に出す（選んでいる相手を会話の鍵 pty:<id> へ）。前の相手の下書きは残す。左の一覧から選んだ端末も、選び口から
   *  起きて前に出す端末も、ここを通る＝R143-S2a のボスの報告パネルを先に閉じる（パネルの下で inert のまま出さない）。 */
  function show(term, { focus = true } = {}) {
    if (!term || state.disposed) return;
    closeBoss?.();
    state.selectSeq += 1; state.nextHint = null;
    switchSelected(termKey(term.id), { terminal: true });
    setRoomWide(false); closeDrawers(); render();
    termUi.show(term.id, { host: q("#app-terminal"), focus });
    paint();
  }

  /** 選び口から起きた端末: 一覧（/api/term/list）に載るまで取り直す（その間、選び口は開いたまま＝人はほかを操作できない）。
   * 載ったら選び口を閉じ（close）、人が待っていた（form がまだ開いている）なら同じ手順の中で中央に出す＝閉じてから出すまでに
   * 人の入力が入らない。待つ間に閉じていた（Esc など）なら一覧に足すだけ（選択とフォーカスを奪わない）。seq＝送った時の選びの世代。 */
  async function opened(term, { form = null, seq = null, close = () => {} } = {}) {
    for (let i = 0; i < 4 && !termUi.get(term.id) && !state.disposed; i += 1) {
      await termUi.refresh();
      if (!termUi.get(term.id)) await new Promise((resolve) => setTimeout(resolve, 250));
    }
    const attended = Boolean(form?.isConnected);
    close();
    if (state.disposed) return;
    const info = termUi.get(term.id);
    // 起こせた（id がある）のに一覧に載らない＝取り直しの失敗だけ。「起こせなかった」とは言わず、新しく起こし直させない
    // （選び口は閉じた）。取り直しは端末の一覧の見回り（3 秒ごと）が続ける＝載れば左の一覧に出る
    if (!info) { showToast(T("app_pick_list_failed"), false); paint(); return; }
    if (attended && seq === state.selectSeq && q("#modalwrap").hidden) { show(info); return; }
    paint();
    // 一覧は生きている端末だけ＝もう終わっていた端末を「開きました」と言わない
    showToast(info.alive ? T("app_pick_started_aside") : T("cp_term_err", "spawn_failed"), Boolean(info.alive));
  }

  /** 終えた端末を見ていた＝あなたの番の先頭か一覧の先頭へ（誰も居なければ空の中央）。 */
  function leave() {
    const next = state.all.find((m) => m.attention)?.session || state.all[0]?.session;
    if (next && select(next)) return;
    switchSelected(null);
    render();
  }

  list.addEventListener("click", (event) => {
    const row = event.target.closest("button[data-term-id]");
    if (row) show(termUi.get(row.dataset.termId));
  });
  end.addEventListener("click", () => {
    const term = keyedTerm(termUi, state.selected);
    if (!term?.alive) return;
    const { modal, openModal, closeModal, mEl } = modals;
    const panel = mEl("div", "app-pick app-term-end-confirm");
    const acts = mEl("div", "app-pick-acts");
    const cancel = mEl("button", "abtn", T("keys_cancel"));
    const ok = mEl("button", "mgo", T("app_term_end_ok"));
    cancel.type = ok.type = "button";
    cancel.id = "app-term-end-cancel"; ok.id = "app-term-end-ok";
    acts.append(cancel, ok);
    panel.append(mEl("b", "mtitle", T("app_term_end")), mEl("p", "mnote", T("app_term_end_question")), acts);
    cancel.addEventListener("click", closeModal);
    ok.addEventListener("click", async () => {
      ok.disabled = cancel.disabled = true;
      let closed = false;
      try { closed = Boolean((await termClose(term.id))?.ok); } catch (error) { closed = error?.status === 404; }
      await termUi.refresh();
      if (panel.isConnected) closeModal();
      if (!closed) { showToast(T("app_term_end_failed"), false); return; }
      if (state.selected === termKey(term.id)) leave();
      paint();
    });
    modal.replaceChildren(panel); openModal(); cancel.focus();
  });

  const timer = enabled ? setInterval(paint, 1000) : 0;   // 端末の一覧（3 秒ごとの取り直し）と会話の一覧の変化に追いつく
  return {
    paint,
    /** 端末を中央に出す（本人の選び・R144-M3-S1c の［切り替える］で新しい会話がまだ一覧に無いときも同じ道） */
    show,
    /** apply の選び直しの門: 会話の鍵 pty:<id> の端末が一覧にある間は、その選択を保つ。 */
    holds: (key) => Boolean(keyedTerm(termUi, key)),
    dispose: () => clearInterval(timer),
  };
}
