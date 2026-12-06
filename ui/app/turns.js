// キーによる番の移動と、回答後の移動予約を扱う。
import { ANSWER_ADVANCE_MS, advanceHold, holdShowsNext, keyFor, nextAfterAnswer, stepTurn } from "/ui/core/turnnav.js";
import { frozen } from "/ui/platform/clock.js";

export const editing = (target) => Boolean(target?.closest?.("input, textarea, select, .xterm") || target?.isContentEditable);
/** 会話の列を覆う面が出ているか（新しい会話のメニュー・今日の 1 枚・モーダル・シート・引き出しの幕）。キーの門とカードの見え始めが同じ 1 本を使う。 */
export const coveredBy = (q) => !q("#app-new-menu").hidden || Boolean(q("#app-today-card")) || !q("#modalwrap").hidden
  || Boolean(q("#app-floor[open]"))
  || !q("#sheet").hidden || !q("#app-backdrop").hidden;

export function createTurnNavigation({ shell, q, DEMO, state, liveTerm, hold, answeredTurn, answerFromCenter, questionKey, permitKey,
  paintActivity, select, paintDrawers, closeDrawers, setRoomWide, closeNew }) {
  let advance = null;
  // R142-S1-A1a: 答えたら 0.7 秒後に次のあなたの番へ（並びは一覧の「あなたの番」・長さと決まりは ui/core/turnnav.js＝トレイと同じ）。
  // 本人が J／K・クリック・検索で動かしていれば奪わない。入力欄にフォーカス・下書き・押している間・覆う面があれば動かさず、
  // カードに「次の番 N 件［見る］」を出すだけ（書き始めた文の続きが別の会話の欄に入らない）。固定時刻とデモでは進めない。
  function scheduleAdvance(session) {
    clearTimeout(advance?.timer);
    advance = null;
    if (frozen || DEMO || state.disposed) return;
    advance = { session, seq: state.selectSeq, before: state.turnShown.slice(), timer: setTimeout(runAdvance, ANSWER_ADVANCE_MS) };
  }
  function runAdvance() {
    const p = advance;
    advance = null;
    if (!p || state.disposed || !state.built) return;
    // R143-S2a: 動かす瞬間にも見る＝ボスの報告パネルが開いていれば動かない（送信中に開いて、開いた後に予約された回も）
    if (document.documentElement.dataset.bossOpen === "1") return;
    const reason = advanceHold({ frozen, moved: p.seq !== state.selectSeq || state.selected !== p.session,
      typing: editing(document.activeElement), draft: Boolean(q("#app-input").value.trim()),
      pressing: hold.pressed(), overlay: covered() || !talkInFront() });
    if (reason && !holdShowsNext(reason)) return;
    const to = nextAfterAnswer(state.turnShown, p.session, { before: p.before, skip: answeredTurn() });
    if (!to) return;
    if (reason) { state.nextHint = p.session; paintActivity(); return; }
    select(to);
  }

  // R142-S1-A1a（art-direction §14.1）: キーは「数字＝答え・J／K＝人・/＝一覧の検索」（表は ui/core/turnnav.js の keyFor）。
  // J／K は一覧の「あなたの番」（listGroups().turn＝番号の順）の前後へ・端は回る。効くのは中央が会話を出していて（部屋を大きく
  // 開いていない・端末でない）、フォーカスが入力欄・端末の外にあり、シート・モーダル・覆う面が無く、変換中でないときだけ。
  // 押しっぱなしは初回だけ受ける。J／K はフォーカスを保つ。Ignore repeats and preserve focus during J/K navigation.
  const covered = () => coveredBy(q);
  const talkInFront = () => !state.roomWide && !(state.terminal && liveTerm());
  const TRAY_KEYS = /^[jJkK1-9]$/;   // 隠しトレイ（#attn）が受けるキー（修飾キーを見ない）
  function openSearch() {
    if (innerWidth < 720 && !shell.classList.contains("sidebar-open")) {
      shell.classList.add("sidebar-open"); shell.classList.remove("details-open"); paintDrawers();
    }
    const box = q("#app-search");
    box.focus({ preventScroll: true });
    box.select();
  }
  const onKey = (event) => {
    // 非表示のトレイへ J／K・数字を渡さない（中央に見えている相手への回答はカードのボタン）。ガードで捨てるときも必ず止める。
    // 止めないのはトレイ自身が受けない入力欄（input・textarea＝xterm の打鍵の口も）の中だけ＝select・端末の枠・contenteditable でも止める
    if (!event.target?.closest?.("input, textarea") && TRAY_KEYS.test(event.key)) event.stopImmediatePropagation();
    // R143 の報告パネルが開いている間は何もしない（答えない・選択も動かさない）。旗を立てるのは R143-S2a・この段は見るだけ。
    // ただしパネルの上に開いた「新しい会話」のメニューは Esc で閉じる（次の Esc でパネル＝ui/app/boss.js）
    if (document.documentElement.dataset.bossOpen === "1") {
      if (event.key === "Escape" && !q("#app-new-menu").hidden) closeNew();
      return;
    }
    if (event.key === "Escape") {
      // 開いている面（新しいセッションのメニュー・今日の 1 枚・モーダル・シート）があればそちらを先に閉じる
      const busy = !q("#app-new-menu").hidden || q("#app-today-card") || !q("#modalwrap").hidden || !q("#sheet").hidden;
      closeDrawers(); closeNew();
      if (state.roomWide && !busy) setRoomWide(false);
      return;
    }
    const hit = keyFor(event.key, { meta: event.metaKey, ctrl: event.ctrlKey, alt: event.altKey });
    const pickerKey = !event.metaKey && !event.ctrlKey && !event.altKey && ["Enter", "Backspace", " "].includes(event.key);
    if ((!hit && !pickerKey) || hit?.reserved || event.repeat || event.isComposing || event.keyCode === 229) return;
    if (editing(event.target) || covered() || !talkInFront()) return;
    if (pickerKey || hit.act === "answer" || hit.act === "write" || hit.act === "refuse") {
      const focus = document.activeElement;
      if (focus !== document.body && (!q("#app-activity-scroll").contains(focus) || editing(focus))) return;
      // 複数問のカード（S1-B）→ 許可のカード（S1-A2・1＝許可・n＝許可しない・w＝入力欄へ）→ 単一選択の質問の数字（S1-A1b）
      if (questionKey(event, hit) || permitKey(hit)
          || (hit?.act === "answer" && answerFromCenter(hit.index, { keyboard: true }))) event.preventDefault();
    } else if (hit.act === "next" || hit.act === "prev") {
      event.preventDefault();
      const to = stepTurn(state.turnShown, state.selected, hit.act === "next" ? 1 : -1);
      if (to) select(to);
    } else if (hit.act === "search") {
      event.preventDefault();
      openSearch();
    }
  };

  function cancelAdvance() {
    clearTimeout(advance?.timer); advance = null;
  }

  return { onKey, scheduleAdvance, cancelAdvance };
}
