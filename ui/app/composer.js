// 相手ごとの下書きと変換中の入力を扱い、書き始めたときの要求へ送る。
import { isBot } from "/ui/core/kind.js";

// R143-S2b: onSent＝送れた後の成功フック（ボスの下書きを入れていたら数だけ＝ui/app/boss_drafts.js・本文は送らない）。送るのはこの submit だけ。
export function bindComposer({ q, T, DEMO, state, member, drafts, delivery, render, reloadBot, scheduleAdvance, paintHeader,
  onSent = () => {} }) {
  let composing = false;
  // draftAsk: 下書きを書き始めた時点の要求の番号（R100-0 と同じ縛り）。途中で要求が替わっても別の要求へ文章を答えない。
  const draftAsk = new Map();
  const resizeInput = () => { const input = q("#app-input"); input.style.height = "auto"; input.style.height = `${Math.min(144, Math.max(28, input.scrollHeight))}px`; };
  q("#app-input").addEventListener("input", () => {
    resizeInput();
    if (!state.selected) return;
    const text = q("#app-input").value;
    drafts.set(state.selected, text);
    if (!text.trim()) draftAsk.delete(state.selected);
    else if (!draftAsk.has(state.selected)) draftAsk.set(state.selected, member()?.ask?.askId || "");
  });
  q("#app-input").addEventListener("compositionstart", () => { composing = true; });
  q("#app-input").addEventListener("compositionend", () => { composing = false; });
  // R143-S2b: 押しっぱなしのリピート（event.repeat）では送らない＝送るのは押した 1 回だけ（ボスの下書きの［入れる］に使った Enter の
  // リピートが、フォーカスの移ったこの欄で送信にならない・改行も入れない）
  q("#app-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing && !composing && event.keyCode !== 229) {
      event.preventDefault();
      if (!event.repeat) q("#app-compose").requestSubmit();
    }
  });
  q("#app-compose").addEventListener("submit", async (event) => {
    event.preventDefault();
    const m = member(), input = q("#app-input"), text = input.value.trim();
    if (!m || !text || state.sending || DEMO || composing) return;
    const sid = m.session, bound = draftAsk.has(sid) ? draftAsk.get(sid) : m.ask?.askId || "";
    if (m.ask && (m.ask.askId || "") !== bound) {
      // 書き始めた後で要求が替わった＝送らずに知らせる。いまの要求を見せた後なので、次の送信はいまの要求へ縛り直す
      // （send も同じ照合を持つ＝二重の門）。
      draftAsk.set(sid, m.ask.askId || ""); delivery.showToast(T("ask_changed"), false); render(); return;
    }
    state.sending = true; input.disabled = true; q("#app-send").disabled = true;
    const answering = Boolean(m.attention);          // 待っていた人への答え（許可・質問への文・❗への指示）
    const delivered = await delivery.send(sid, m.name, text, "", bound);
    state.sending = false;
    if (delivered) {
      onSent(sid, text);
      drafts.delete(sid); draftAsk.delete(sid);
      if (state.selected === sid && input.value.trim() === text) { input.value = ""; resizeInput(); }
      // R128: Bot の記録は人の言葉で 1 行増えるが、Bot の行（状態・未読の印）は変わらないことがある＝送れたらすぐ取り直す
      if (isBot(m) && state.selected === sid) reloadBot(sid);
      // R142-S1-A1a: 答えたら次の番へ（入力欄にフォーカスが戻るので、ふつうは止まって「次の番 N 件［見る］」を出す）
      if (answering) scheduleAdvance(sid);
    }
    paintHeader();
    if (state.selected === sid) input.focus({ preventScroll: true });
  });

  return resizeInput;
}
