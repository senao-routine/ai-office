// R143-S2b: ボスの下書き（AI なし）の枠・［入れる］［コピー］［見送る］・数える配線。契約の正本= docs/boss.md 11 節・見た目= docs/art-direction.md §14.8。
// 本人の裁定（2026-11-26「入れるを絞る」）: ［入れる］は名簿の中の会話だけ＝その会話を選び（choose）、中央の入力欄（#app-input）に文を置いて
// フォーカスするだけ（ここからは何も送らない・送るのは人の Enter）。名簿の外の会話の下書きは［コピー］と［見送る］だけ（送信シートは使わない）。
// 枠のキーは持たない＝ボタンはふつうの button（Tab で移り、Enter／Space で押す）。下書きは GET /api/boss/drafts（返事の推しの行を固定の型に
// 入れた文＝AI なし）・「あなたの番」の見出しの下の別枠（attentionQueue にも #app-your-count にも混ぜない）。数えるのは入力欄の送信の成功
// フック（ui/app/composer.js）が呼ぶ onSent だけ（下書きを入れた会話から送れたときだけ・数だけ＝本文は送らない）。表示は textContent だけ。
import { BOSS_DRAFT_EVENTS, draftMoved, draftRows, draftsReady, draftsStillHidden, sentNumbers } from "/ui/core/boss.js";
import { api } from "/ui/platform/api.js";
import { epochNow } from "/ui/platform/clock.js";
import { createPressHold } from "/ui/hud/press_hold.js";
import { el } from "/ui/hud/shell.js";

const ARM_MS = 3000;   // 書きかけの入力を置き換える確認（2 回押しの 2 回目を待つ長さ）

export function createBossDrafts({ q, T, live, state, choose, inputFor, showToast }) {
  const frame = q("#app-boss-drafts"), listEl = q("#app-boss-draft-list"), countEl = q("#app-boss-drafts-count");
  const hold = createPressHold(frame);
  // この頁で見送った・送った id → 保存の返事が来たときの取り寄せの番号（null＝返事待ち）。返事の後に始めた取り寄せが来たら外す
  // ＝サーバーの状態に戻す（draftsStillHidden）。保存待ちを解くのは、隠し始めた操作（見送る・送った）自身の返事だけ
  let hidden = new Map();
  const moved = new Set();           // この返事のあとに会話が動いたのを見た id（サーバーが出さなくなるまで出さない・入れない）
  const draftOf = new Map();         // 会話の id → { id, openedAt, text0 }＝入れた下書きの控え（欄を空にしたら外す・文は送らない）
  let data = null, rows = [], ticket = 0, paintKey = "", disposed = false;
  let armed = { id: "", text: "", timer: 0 };
  // 名簿の人（最初の名簿が届くまでは誰も居ない扱い＝［入れる］を出さない・効かせない）
  const memberOf = (sid) => (state.built ? state.all.find((a) => a.session === sid) || null : null);
  const generatedAt = () => state.built?.generatedAt;

  // ── 取り寄せと描画 ─────────────────────────────────────────────────────────────────────────
  async function load() {
    const mine = ++ticket;
    let got = null;
    try { got = await api("/api/boss/drafts"); } catch { got = null; }
    if (disposed || mine !== ticket) return;
    data = draftsReady(got) ? got : null;
    if (data) {
      hidden = draftsStillHidden(hidden, mine);                    // 保存の返事の後に始めた取り寄せ＝サーバーの状態に任せる
      const listed = new Set(data.drafts.map((d) => d?.id));
      for (const id of moved) if (!listed.has(id)) moved.delete(id);   // サーバーが出さなくなった＝もう覚えておかない
    }
    paint();
  }
  /** まとめが使えるときだけ取り直す（使えない＝枠を消す・取り寄せ中の答えも捨てる）。 */
  function sync(ok) {
    if (disposed) return;
    if (ok) { load(); return; }
    ticket += 1; data = null; paint();
  }
  /** 状態（出す行・動いたのを見た id）を今のデータと名簿で決める。押している間も即時＝離したクリックは今の行から引く（消えた・動いた
   *  下書きを古い DOM から入れない）。名簿で見た動き（作業中・あなたの番・掲示・返事より後の動き）はその id を覚える。 */
  function update() {
    for (const d of draftRows(data)) if (!moved.has(d.id) && draftMoved(d, memberOf(d.session), generatedAt())) moved.add(d.id);
    rows = draftRows(data, new Set([...hidden.keys(), ...moved]));
  }
  function paint() {
    if (disposed) return;
    update();
    if (hold.defer(draw)) return;                                  // 押している間は DOM の差し替えだけを離した後に
    draw();
  }
  function draw() {
    if (disposed) return;
    const view = rows.map((d) => {
      const inside = Boolean(memberOf(d.session));                 // ［入れる］は名簿の中の会話だけ
      return { ...d, insert: inside, out: state.built ? !inside : !d.inRoster };
    });
    frame.hidden = !view.length;
    countEl.textContent = String(view.length);
    const key = JSON.stringify([T("boss_draft_insert"), view]);    // 言語・中身・名簿の中か が替わったときだけ作り直す
    if (key === paintKey) return;
    paintKey = key;
    const active = document.activeElement;
    const oldRow = frame.contains(active) ? active.closest("[data-draft-id]") : null;
    const focusAct = oldRow ? active.dataset.draftAct || null : null;
    const focusAt = oldRow ? [...listEl.children].indexOf(oldRow) : -1;
    // 置き換えの確認は、その下書きが消えた・文が変わった・入れられなくなったときだけ外す（名簿の描き直しやほかの行の出入りでは外さない）
    if (!view.some((r) => r.id === armed.id && r.text === armed.text && r.insert)) disarm();
    listEl.replaceChildren(...view.map(row));
    markArmed();
    if (oldRow) {                                                  // 押した・Tab で選んでいたボタンへ戻す（行が消えたら同じ位置の行へ）
      const at = view.findIndex((r) => r.id === oldRow.dataset.draftId);
      const node = listEl.children[at >= 0 ? at : Math.min(focusAt, view.length - 1)];
      (node?.querySelector(`[data-draft-act="${focusAct}"]`) || node?.querySelector("button"))?.focus({ preventScroll: true });
    }
  }
  function row(d) {
    const item = el("div", "app-boss-draft");
    item.dataset.draftId = d.id;
    item.setAttribute("role", "listitem");
    item.setAttribute("aria-label", T("boss_draft_label", d.name, d.text));
    const head = el("div", "app-boss-draft-head");
    head.append(el("span", "app-boss-draft-name", d.name || "—"));
    const note = [d.out ? T("boss_window_out") : "",
      d.state === "copied" ? T("boss_draft_copied") : d.state === "opened" ? T("boss_draft_opened") : ""].filter(Boolean).join(" · ");
    if (note) head.append(el("span", "app-boss-draft-note", note));
    const acts = el("div", "app-boss-draft-acts");
    const buttons = [["copy", "boss_draft_copy"], ["skip", "boss_draft_skip"]];
    if (d.insert) buttons.unshift(["insert", "boss_draft_insert"]); // 名簿の外の会話には［入れる］を出さない
    for (const [act, word] of buttons) {
      const button = el("button", `app-boss-draft-${act}`, T(word));
      button.type = "button";
      button.dataset.draftAct = act;
      button.addEventListener("click", () => run(act, d.id));
      acts.append(button);
    }
    item.append(head, el("p", "app-boss-draft-text", d.text), acts);
    return item;
  }

  // ── 押す（どれも入力欄に置く・写す・見送るだけ）───────────────────────────────────────────
  function run(act, id) {
    const d = rows.find((r) => r.id === id);                       // 今の状態で引く（押している間に消えた・動いた下書きは無い）
    if (!d) {
      const gone = act === "insert" && moved.has(id) ? draftRows(data).find((r) => r.id === id) : null;
      if (gone) {                                                  // この返事のあとに動いた＝入れない（会話へは移る）
        const m = memberOf(gone.session);
        if (m) choose(m.session);
        showToast(T("boss_draft_stale"), false);
      }
      return false;
    }
    if (act === "insert") return insert(d);
    if (act === "copy") { copy(d); return true; }
    return dismiss(d);
  }
  /** 数える口へ事象と id と数だけを送る → 保存できたか（失敗しても操作は止めない）。 */
  async function post(ev, id, numbers = {}) {
    if (!live) return true;                                        // 固定時刻の見本は数える口へ送らない（保存した扱い）
    try { return (await api("/api/boss/event", { method: "POST", body: { ev, id, ...numbers } }))?.ok === true; } catch { return false; }
  }
  function disarm() {
    clearTimeout(armed.timer);
    armed = { id: "", text: "", timer: 0 };
    for (const b of listEl.querySelectorAll(".app-boss-draft-insert.is-armed")) {
      b.classList.remove("is-armed");
      b.textContent = T("boss_draft_insert");
    }
  }
  function markArmed() {                                           // 作り直した行にも「置き換える」の札を付け直す
    const button = armed.id ? listEl.querySelector(`[data-draft-id="${armed.id}"] .app-boss-draft-insert`) : null;
    if (button) { button.classList.add("is-armed"); button.textContent = T("boss_draft_replace_btn"); }
  }
  /** 書きかけの入力があるときの確認 1 回（2 回押し: 1 回目は札を「置き換える」にして知らせるだけ・3 秒の間の 2 回目で置き換える）。 */
  function armReplace(d) {
    if (armed.id === d.id) { disarm(); return true; }
    disarm();
    armed = { id: d.id, text: d.text, timer: setTimeout(disarm, ARM_MS) };
    markArmed();
    showToast(T("boss_draft_replace"), false);
    return false;
  }
  /** ［入れる］: 名簿の中の会話を選び、中央の入力欄に文を置いてフォーカスするだけ。送らない。 */
  function insert(d) {
    const m = memberOf(d.session);
    if (!m) return false;                                          // 名簿の外・最初の名簿の前は入れない（ボタンも出さない）
    if (moved.has(d.id) || draftMoved(d, m, generatedAt())) {     // この返事のあとに動いた＝入れない（会話へは移る）
      moved.add(d.id);
      disarm();
      choose(m.session);
      showToast(T("boss_draft_stale"), false);
      paint();
      return false;
    }
    const before = inputFor(m.session);
    if (before.trim() && before.trim() !== d.text.trim() && !armReplace(d)) return false;
    disarm();
    choose(m.session);
    const input = q("#app-input");
    if (state.selected !== m.session || input.disabled) { showToast(T("boss_draft_cannot"), false); return false; }
    input.value = d.text;
    input.dispatchEvent(new Event("input"));                       // 下書きの控え（composer.js）と欄の丈を合わせる
    input.focus({ preventScroll: true });
    input.setSelectionRange(input.value.length, input.value.length);
    draftOf.set(m.session, { id: d.id, openedAt: epochNow(), text0: d.text });
    showToast(T("boss_draft_inserted"));
    post(BOSS_DRAFT_EVENTS.open, d.id);
    return true;
  }
  /** ［コピー］: 文をクリップボードへ入れるだけ（送らない＝人が端末に貼る）。 */
  async function copy(d) {
    const back = document.activeElement;
    let ok = false;
    try { await navigator.clipboard.writeText(d.text); ok = true; } catch { ok = copyByCommand(d.text); }
    if (back?.isConnected && back !== document.activeElement) back.focus({ preventScroll: true });
    if (disposed) return;
    if (!ok) { showToast(T("boss_draft_copy_fail"), false); return; }
    showToast(T("boss_draft_copy_done"));
    post(BOSS_DRAFT_EVENTS.copy, d.id);
  }
  function copyByCommand(text) {                                  // クリップボードの口が使えない窓の代わり（選んだ文を写す）
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed"; area.style.opacity = "0"; area.style.pointerEvents = "none";
    document.body.append(area);
    area.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch { ok = false; }
    area.remove();
    return ok;
  }
  /** ［見送る］: この下書きを出さない（サーバーが id で覚える・同じ文は 24 時間出さない）。覚えてもらえなければ行を戻して知らせる
   *  （もう一度押せる）。保存待ちを解くのは、この見送りの返事だけ（［コピー］などほかの事象の返事では解かない）。 */
  function dismiss(d) {
    hidden.set(d.id, null);
    paint();
    post(BOSS_DRAFT_EVENTS.dismiss, d.id).then((ok) => {
      if (disposed) return;
      if (ok) {
        if (hidden.get(d.id) === null) hidden.set(d.id, ticket);
        return;
      }
      hidden.delete(d.id);                                         // 覚えてもらえなかった＝この頁でも隠さない（別のタブ・読み直しと同じ）
      paint();
      showToast(T("boss_draft_skip_fail"), false);
    });
    return true;
  }

  /**
   * 送信の成功フック（ui/app/composer.js の入力欄の submit が送れた後だけが呼ぶ）。その会話に下書きを入れていたときだけ、
   * 数（id・直したか・字数の比・入れてから送るまでの秒）を数える口へ送る。本文は送らない。
   */
  function onSent(sid, text) {
    const bound = draftOf.get(sid);
    if (!bound) return false;
    draftOf.delete(sid);
    hidden.set(bound.id, null);
    post(BOSS_DRAFT_EVENTS.sent, bound.id, sentNumbers(bound, text, epochNow())).then(() => {
      if (!disposed && hidden.get(bound.id) === null) hidden.set(bound.id, ticket);   // この送ったの返事だけが保存待ちを解く
    });
    paint();
    return true;
  }
  // 入力欄を空にしたら控えを外す（composer.js の draftAsk と同じ流儀）
  const onInput = () => {
    const sid = state.selected;
    if (sid && draftOf.has(sid) && !q("#app-input").value.trim()) draftOf.delete(sid);
  };
  q("#app-input").addEventListener("input", onInput);

  return {
    sync, onSent,
    render: () => paint(),
    debug: () => ({ count: rows.length, ids: rows.map((r) => r.id), moved: [...moved], hidden: [...hidden.keys()],
      insertable: rows.filter((r) => memberOf(r.session)).map((r) => r.id),
      bound: [...draftOf.entries()].map(([sid, b]) => ({ sid, id: b.id })) }),
    dispose() {
      disposed = true;
      ticket += 1;
      disarm();
      hold.dispose();
      q("#app-input").removeEventListener("input", onInput);
    },
  };
}
