// 選んだ相手の会話・回答カード・端末と、その会話の詳細を描く。
import { optionLabel, sameQuestion } from "/ui/core/activity.js";
import { newDraft, pickerQuestions } from "/ui/core/askq.js";
import { isBot, permModeOf, waitMinutes, waitWord } from "/ui/core/kind.js";
import { decodeLocalSetting, encodeLocalSetting, settingsByKey } from "/ui/core/settings_schema.js";
import {
  allowPresses, armedFresh, nextAfterAnswer, offerMisallow, permissionAsk, settled, singleChoiceAsk,
} from "/ui/core/turnnav.js";
import { agoStr } from "/ui/core/world.js";
import { getActivity, postFunnel } from "/ui/platform/api.js";
import { epochNow, frozen, now } from "/ui/platform/clock.js";
import { coveredBy } from "/ui/app/turns.js";
import { createActivityView } from "/ui/hud/activity.js";
import { activityPaintKey, createActivityFeed, samePaint } from "/ui/hud/activity_feed.js";
import { createQuestionPicker } from "/ui/hud/askq.js";
import { attnKeyFor } from "/ui/hud/board.js";
import { createPressHold } from "/ui/hud/press_hold.js";
import { el } from "/ui/hud/shell.js";
import { lang } from "/ui/hud/strings.js";
import { answerActs } from "/ui/hud/tray.js";
import { init as initTerm } from "/ui/cockpit/term.js";
import { keyedTerm } from "/ui/app/open_terms.js";

export function createActivityPanel({ shell, q, T, DEMO, state, member, usage, delivery, sheet, tray, select, render,
  scheduleAdvance, isQuestion, asked, line, toolBadge, statusClass, stateWord,
  placePaint = () => {}, placeEnded = () => false }) {   // R144-M3-S2b-1: 場所の札（ui/app/place.js）を描く・「閉じた」か
  const views = new Map();
  let beforeScroll = null, termUi = null;
  // R144-M3-S1c: 表示の結び（state.keyBound＝index.js の bindKey）。選んでいる会話を結んだ端末が生きていれば、その端末の会話が
  // /clear・/resume で替わっても作業ビューはその端末を出し続ける（端末の id で引く＝sid の先頭一致で別の端末へ移らない）
  const boundTerm = () => {
    const bound = state.keyBound;
    const t = bound && bound.sid === state.selected ? termUi?.get(bound.term) : null;
    return t?.alive ? t : null;
  };
  /** 結んだ端末が、選んでいる会話から新しい会話へ移ったか（本人の裁定 2026-11-27「宛先は本人が替える」＝選びは替えず 1 行と［切り替える］） */
  const movedTerm = () => {
    const t = boundTerm();
    return t?.session && t.session !== state.selected ? t : null;
  };
  // R144-M3-S2a: 会話の鍵 pty:<端末 id>（まだ会話が一覧に無い端末）を選んでいるときは、その端末（ui/app/open_terms.js）
  const liveTerm = () => boundTerm() || termUi?.forSession(state.selected) || keyedTerm(termUi, state.selected);
  const shortTime = (seconds) => seconds >= 60 ? T("app_minutes", Math.floor(seconds / 60)) : T("app_seconds", Math.max(0, Math.floor(seconds)));
  const permissionWord = (m) => T("perm_mode", permModeOf(m)) || T("app_permission_confirm");

  // R128: Bot へ送れた後の取り直し。取得中に送れたら、その取得が終わってからもう 1 回（取得中の load は黙って何もしない）
  let reloadAfter = null;
  const reloadBot = (sid) => {
    const m = member();
    if (!m || m.session !== sid) return;
    if (feed.busy) reloadAfter = sid; else feed.load(m);
  };
  const feed = createActivityFeed({ fetchActivity: getActivity, now, frozen, demo: DEMO,
    onChange: (sid, _page, options) => {
      if (options.settled && reloadAfter === sid) { reloadAfter = null; reloadBot(sid); }
      if (state.disposed || sid !== state.selected || state.terminal) return;
      const scroll = q("#app-activity-scroll");
      const atBottom = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 48;
      paintActivity();
      if (options.before && beforeScroll?.session === sid) {
        scroll.scrollTop = beforeScroll.top + scroll.scrollHeight - beforeScroll.height;
        beforeScroll = null;
      } else if (atBottom) scroll.scrollTop = scroll.scrollHeight;
    } });

  let centerCard = null;
  // R142-S1-A2 の状態（許可のカードの数字キー・下の permitKey）
  let armed = null;          // 2 回押しの 1 回目 { key: カードの内容キー（askId を含む）, at: ms }＝ARM_MS（5 秒）まで 2 回目を待つ
  let landing = null;        // 押した答え（届いたら、数字キーで通した許可にだけ「取り違えた」を添える）
  let forcedOff = false;     // 「取り違えた」で切ったのに端末へ保存できなかった（このページの間はオフ）
  let keyAllows = 0;         // 数字キーで通した許可の数（端末に保存できない間の控え）
  const COUNT_KEY = "aioffice.app.allowKeyCount";
  const questionDrafts = new Map();
  const draftKey = (m) => JSON.stringify([m.session, m.ask.askId]);
  function pruneQuestionDrafts(members) {
    if (!questionDrafts.size) return;
    const live = new Set(members.filter((m) => m.attention && m.ask?.kind === "question"
      && m.ask.tool === "AskUserQuestion" && m.ask.askId).map(draftKey));
    for (const id of questionDrafts.keys()) if (!live.has(id)) questionDrafts.delete(id);
  }
  const conversation = q("#app-activity-scroll");
  // カードの見え始め（since）: このページそのものが見えていて（別のタブ・隠れた窓の間に届いたカードは、戻って見えた時から 0.4 秒を
  // 数え直す）、会話の列に重なって見えている間だけ数える。**許可のカードはさらに、人が中身を読める間だけ**（別モデルの見直し
  // 2026-11-21 の high 2 件）:
  //   ・カードの**全体**（操作の名前・危ない種類の 1 行・ボタン）が会話の列に収まっている（端が 1 px 見えているだけでは数えない）
  //   ・覆う面が無い（メニュー・今日の 1 枚・モーダル・シート・引き出しの幕＝キーの門と同じ 1 本 coveredBy・ボスの報告の旗）。
  //     面の後ろで届いたカードは、面を閉じた時から数え直す（下の見張りが出し入れのたびに呼ぶ）
  //   ・この窓が前にある（`document.hasFocus()`＝別のアプリの窓が重なっていても `document.hidden` は偽のまま。窓の blur で消し、
  //     focus で数え直す）・知らせ（#toast の帯）がカードに重なっていない（重なっている間は数えず、消えた時から数え直す）
  //     ＝見直し 3 回目の high 2 件
  // 質問のカードは今までどおり一部でも見えていればよい（列より背の高い複数問のカードがある）。
  // 札の無いカード（計画の承認など）も記録する＝クリックまでの時間を計器へ送れる（キーが効くかは別の判定）。
  const toastHost = q("#toast");
  /** 知らせの帯（#toast の子）がカードの四角に重なっているか。 */
  const underToast = (card) => !toastHost.hidden && [...toastHost.children].some((note) => {
    const r = note.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.left < card.right && r.right > card.left && r.top < card.bottom && r.bottom > card.top;
  });
  function syncCardVisibility() {
    if (!centerCard?.box) return;
    const card = centerCard.box.getBoundingClientRect(), viewport = conversation.getBoundingClientRect();
    const shown = !document.hidden && !state.roomWide && !conversation.hidden && q("#app-backdrop").hidden;
    const readable = centerCard.permit
      ? !coveredBy(q) && document.documentElement.dataset.bossOpen !== "1" && document.hasFocus() && !underToast(card)
        && card.height > 0 && card.top >= viewport.top - 1 && card.bottom <= viewport.bottom + 1
      : Math.min(card.bottom, viewport.bottom) > Math.max(card.top, viewport.top);
    if (shown && readable) centerCard.since ??= now() * 1000;
    else centerCard.since = null;
  }
  conversation.addEventListener("scroll", syncCardVisibility, { passive: true });
  document.addEventListener("visibilitychange", syncCardVisibility);
  // 覆う面の出し入れを見張る（hidden の付け外し・今日の 1 枚の差し込み・ボスの報告の旗）＝閉じた直後の 1 で通さない
  const covers = new MutationObserver(syncCardVisibility);
  for (const id of ["#app-new-menu", "#modalwrap", "#sheet", "#app-backdrop"]) {
    covers.observe(q(id), { attributes: true, attributeFilter: ["hidden"] });
  }
  covers.observe(shell, { childList: true });
  covers.observe(document.documentElement, { attributes: true, attributeFilter: ["data-boss-open"] });
  covers.observe(toastHost, { childList: true });        // 知らせの出し入れ
  window.addEventListener("blur", syncCardVisibility);   // 別のアプリ・別の窓へ移った／戻った
  window.addEventListener("focus", syncCardVisibility);
  function questionKey(event, hit) {
    const card = centerCard;
    if (!card?.picker || !card.isCurrent() || hold.pressed()) return false;
    if (!hit && event.target !== document.body && event.target !== conversation && !card.picker.root.contains(event.target)) return false;
    syncCardVisibility();
    if (!settled(card.since, now() * 1000)) return false;
    return card.picker.onKey(event, hit);
  }
  // 数字キーの共通の守り（質問の数字・許可の 1／n／w で同じ 1 本）: 待ちが続いている・押していない・カードが見えてから
  // （掲示が替わってから）0.4 秒たった・まだ答えていない。
  function keyReady(card, current) {
    syncCardVisibility();
    return Boolean(current?.attention) && !hold.pressed() && settled(card.since, now() * 1000)
      && delivery.answeredKey(current.session) !== card.key;
  }
  // いま中央に見えているカードの掲示か（内容キー＝セッションと askId）。違えば送らずに知らせて描き直す（キーもクリックも同じ 1 本）。
  function sameAsk(card, current) {
    if (current?.session === card.session && attnKeyFor(current) === card.key) return true;
    delivery.showToast(T("ask_changed"), false); render();
    return false;
  }
  // 中央のカードの答え。答えを出す道はこの 1 本（隠しトレイのボタンを押す＝send.js の allow／send）。permit＝許可のカードのキー
  //（permitKey だけが渡す）・via＝画面の入口の記号（回答ファイルと hook の decide の監査の行へ写る・表示と計数のためで決定に使わない）。
  function answerFromCenter(index, { card = centerCard, keyboard = false, permit = false, via = keyboard ? "app-key" : "app-click" } = {}) {
    const act = card?.actions?.[index];
    if (!act) return false;
    const pressedAt = now() * 1000;      // 押した時刻は入口で控える（下の描き直しと送信の後に読むと、計器の「見てから押すまで」が延びる）
    const current = member();
    // 数字キーで答えてよい組だけ: 許可のカードは permitKey から（0＝許可・1＝許可しない）・質問は形を確認できた単一選択の選択肢の数字
    if (keyboard && (!keyReady(card, current) || (permit
      ? !card.permit || !(index === 0 ? act.allow : index === 1 && act.key === "n")
      : card.permit || act.key !== String(index + 1) || !singleChoiceAsk(current?.ask)))) return false;
    if (!sameAsk(card, current)) return false;
    // 前の答えの返事待ちの間は何も押さない（実際の送信の状態で止める＝隠しトレイを別の会話へ作り直さない・控え〔landing〕を
    // 上書きしない・シートへ落とさない）。キーは黙って受け流し、クリックには「送信中」を知らせる（別モデルの見直し 2026-11-21 medium）
    if (delivery.busy()) { if (!keyboard) delivery.showToast(T("dstate_sending"), false); return keyboard; }
    // 4 択目は隠しトレイの 3 枠目に映して押す。Expose choice four in the third tray slot for this click.
    const firstOption = index === 3 && !act.compose ? 1 : 0;
    const slot = act.compose ? Math.min(index, 3) : index - firstOption;
    if (!tray.show(card.session, firstOption)) { if (!keyboard) sheet.openCompose(current); return false; }
    const button = q(`#attn button[data-idx="${slot}"]`);
    const matches = button && button.textContent === `${slot + 1} ${act.label}` && (!keyboard || button.dataset.key === act.key);
    if (matches && !button.disabled) {
      landing = act.compose ? null : { session: card.session, key: card.key, allow: Boolean(act.allow), via, level: current.ask?.level };
      delivery.withVia(via, () => button.click());
      // 計器（R142-S1-A2・表示と計数だけ・失敗は握る）: カードが見えてから押すまでの ms（2 回押しの分は 1 回目＝armed で数えた）。
      // 数えるのは本物の掲示（許可・質問）への答えだけ＝掲示の無い ❗ の定型の指示（/api/instruct へ行く）は混ぜない
      if (!act.compose && via !== "app-armed" && current.ask && Number.isFinite(card.since)) {
        postFunnel(keyboard ? "key" : "click", pressedAt - card.since);
      }
    } else if (!keyboard) sheet.openCompose(current);
    if (firstOption) render();
    return Boolean(matches);
  }

  // ── R142-S1-A2: 許可のカードの数字キー（本人の裁定 2026-11-20＝全部 1 キー・種類が分からない掲示だけ 1 を 2 回・
  //    ⚙「数字キーで許可」で「危ない種類は 2 回」「オフ」）。回数の決まりは ui/core/turnnav.js の allowPresses（段は掲示の ask.level のまま）。
  function allowKeyMode() {
    if (forcedOff) return "off";
    const setting = settingsByKey.allowKey;
    try { return decodeLocalSetting(setting, localStorage.getItem(setting.store.name)); } catch { return setting.default; }
  }
  /** 許可のカードのキー: 1＝許可（段と ⚙ で 1 回か 2 回）・n＝許可しない・w＝自由に書く（入力欄へ）。2・3…・計画の承認・質問は扱わない（false）。
   *  受けたら true（呼び手が既定の動きを止める）。許可を出すのは answerFromCenter（→ 隠しトレイのボタン → send.js の allow）だけ。 */
  function permitKey(hit) {
    const card = centerCard;
    if (!card?.permit || !hit || !(hit.act === "refuse" || hit.act === "write" || (hit.act === "answer" && hit.index === 0))) return false;
    const current = member();
    const presses = allowPresses(current?.ask?.level, allowKeyMode());
    // 札に出した回数と違う（別の窓で ⚙ を変えた直後など）: その押下では何も送らず、札を今の決まりに描き直す
    //＝「1 を 2 回」と出ているカードの 1 回目で許可が出ない（別モデルの見直し 2026-11-21 medium）
    if (presses !== card.presses) { paintActivity(); return true; }
    if (!presses) return false;                         // ⚙「オフ」: 許可のカードのキーは 1 つも効かない（札も出していない）
    if (!keyReady(card, current) || !sameAsk(card, current)) return true;
    if (hit.act === "write") { q("#app-input").focus({ preventScroll: true }); return true; }
    // 前の答えの返事待ちの間は、2 回押しの 1 回目にも数えない（印を立てない・計器にも送らない＝見直し 3 回目 medium）
    if (delivery.busy()) return true;
    if (hit.act === "refuse") { answerFromCenter(1, { card, keyboard: true, permit: true }); return true; }
    const at = now() * 1000;
    if (presses === 2 && !(armed?.key === card.key && armedFresh(armed.at, at))) {
      armed = { key: card.key, at };                    // 1 回目: 札を「もう一度 1 で許可（5 秒以内）」へ（送らない）
      syncArmed();
      if (Number.isFinite(card.since)) postFunnel("armed", at - card.since);
      return true;
    }
    armed = null;
    answerFromCenter(0, { card, keyboard: true, permit: true, via: presses === 2 ? "app-armed" : "app-key" });
    return true;
  }
  /** 2 回押しの札を、いまの時計と 1 回目の印から描く（押した時・描き直しの後・毎秒のループ＝5 秒たてば元の札へ戻る）。 */
  function syncArmed() {
    const line = centerCard?.keyLine;
    if (!line) return;
    const on = Boolean(armed && armed.key === centerCard.key && armedFresh(armed.at, now() * 1000));
    if (line.classList.contains("is-armed") === on) return;
    line.classList.toggle("is-armed", on);
    line.textContent = T(on ? "app_allow_again" : "app_allow_twice");
  }
  /** 許可のカードの段の 1 行: mac＝危ない種類（朱・理由の札）／unjudged・段が無い・表に無い値＝種類が分からない（理由の札）／remote・review＝無し。 */
  function permitLine(ask) {
    if (ask?.level === "remote" || ask?.level === "review") return null;
    const risk = ask?.level === "mac";
    const line = el("p", risk ? "app-allow-risk" : "app-allow-unknown");
    line.append(el("span", "", T(risk ? "app_allow_risk" : "app_allow_unknown")));
    const tags = (Array.isArray(ask?.tags) ? ask.tags : []).filter((t) => typeof t === "string" && t);
    for (const tag of tags.slice(0, 3)) line.append(el("span", "app-allow-tag", T("apv_reason", tag)));
    if (tags.length > 3) line.append(el("span", "app-allow-tag", `+${tags.length - 3}`));
    return line;
  }
  function countKeyAllow() {
    let n = keyAllows + 1;
    try {
      const saved = Number.parseInt(localStorage.getItem(COUNT_KEY) || "0", 10);
      if (Number.isInteger(saved) && saved >= 0) n = Math.max(n, saved + 1);
      localStorage.setItem(COUNT_KEY, String(Math.min(n, 9999)));
    } catch { /* 保存できない間はこのページの数で数える */ }
    keyAllows = n;
    return n;
  }
  /** 答えが届いた（隠しトレイの onAnswered）。数字キーで通した許可なら「取り違えた」を 3 秒添える（危ない種類・種類が分からない許可と最初の 20 回だけ）。 */
  function landed(sid, key) {
    const shot = landing;
    if (!shot || shot.session !== sid || shot.key !== key) return;
    landing = null;
    if (!shot.allow || (shot.via !== "app-key" && shot.via !== "app-armed")) return;
    if (!offerMisallow(shot.level, countKeyAllow())) return;
    delivery.showToast(T("app_allow_key_done"), true, "", { label: T("app_misallow"), ms: 3000, run: misallow });
  }
  /** 「取り違えた」: 数字キーの許可をその場でオフにし（⚙ と同じ保存）、計器へ 1 件。取り消せない許可を、気づける形にする。 */
  function misallow() {
    const setting = settingsByKey.allowKey;
    try {
      const raw = encodeLocalSetting(setting, "off");
      if (raw === null) localStorage.removeItem(setting.store.name); else localStorage.setItem(setting.store.name, raw);
    } catch { forcedOff = true; }
    if (allowKeyMode() !== "off") forcedOff = true;
    postFunnel("misallow");
    delivery.showToast(T("app_misallow_done"));
    paintActivity();
  }

  /** ⚙「数字キーで許可」を人が選び直して保存できた: 「取り違えた」で保存できずに掛けたこのページだけの強制オフを解いて描き直す。 */
  function allowKeySaved() {
    forcedOff = false;
    paintActivity();
  }

  function multiCard(m, key, box, questions, previous) {
    const id = draftKey(m), shape = JSON.stringify(questions);
    const signature = JSON.stringify([id, key, shape, lang()]);
    if (previous?.picker && previous.signature === signature && questionDrafts.has(id)) {
      previous.box = box;
      return previous;
    }
    if (questionDrafts.get(id)?.shape !== shape) questionDrafts.set(id, { shape, draft: newDraft(questions), busy: false });
    const entry = questionDrafts.get(id);
    const isCurrent = () => {
      const cur = member();
      return centerCard === card && questionDrafts.get(id) === entry && cur?.session === m.session && cur.attention
        && cur.ask?.askId === m.ask.askId && attnKeyFor(cur) === key
        && delivery.answeredKey(m.session) !== key && JSON.stringify(pickerQuestions(cur.ask)) === shape;
    };
    const card = { box, signature, since: null, isCurrent };
    card.picker = createQuestionPicker({ T, questions, entry, agent: m, key, delivery, isCurrent,
      onAnswered: (sid) => { questionDrafts.delete(id); scheduleAdvance(sid); },
      refresh: () => centerCard?.picker?.paint() });
    return card;
  }

  function decorateActivity(host, activity, options) {
    const { page, member: m } = options;
    if (page?.beg && !page.top) {
      const more = el("button", "app-before", T("cp_activity_before"));
      more.type = "button"; more.disabled = feed.busy;
      more.addEventListener("click", () => {
        const scroll = q("#app-activity-scroll");
        beforeScroll = { session: m.session, top: scroll.scrollTop, height: scroll.scrollHeight };
        feed.load(m, { before: true });
      });
      host.prepend(more);
    } else if (page?.loaded && page.top) host.prepend(el("p", "act-note", T(isBot(m) ? "bot_record_start" : "cp_activity_start")));
    if (page?.gap) host.prepend(el("p", "act-note", T("cp_activity_gap")));
    // R142-S1-A1a: 答えた後に止まったときの「次の番 N 件［見る］」はカードの中（カードが先に片付いたら、カードのあった末尾）
    const next = nextTurnNote(m);
    const previous = centerCard;
    centerCard = null;
    if (!m?.attention && !m?.ask) { if (next) host.append(next); return; }
    // R123-B: 同じ質問が会話の末尾（選択肢つき）に見えているなら、カードは種類と待ち時間とボタンだけ。
    // 「同じ」は本文の全部と選択肢の並び（先頭だけだと、状態が会話より先に替わったとき古い質問を見ながら新しい要求に答えてしまう）
    const above = isQuestion(m) && sameQuestion(activity?.blocks?.at(-1), m.question, m.questionOptions);
    const box = el("section", `app-answer act-pending${above ? " is-follow" : ""}`); box.id = "app-answer";
    box.dataset.ask = m.question ? "question" : m.ask?.kind === "permission" ? "permission" : "ask";
    const questions = m.attention && !DEMO && m.ask?.askId ? pickerQuestions(m.ask) : null;
    box.append(el("p", above || questions ? "app-question-kind" : "app-question", asked(m, above || Boolean(questions)) || T("ask_live")));
    if (m.attention && !DEMO) {
      const acts = el("div", "app-answer-actions"), key = attnKeyFor(m);
      const opts = isQuestion(m) && Array.isArray(m.questionOptions) ? m.questionOptions : [];
      let keyLine = null;
      if (delivery.answeredKey(m.session) === key) acts.append(el("span", "act-note", T("dstate_pending")));
      else if (questions) {
        centerCard = multiCard(m, key, box, questions, previous);
        box.append(centerCard.picker.root);
      } else {
        const actions = answerActs(m, T, 4);
        const signature = JSON.stringify([m.session, key, actions.map((a) => [a.key, a.label])]);
        // R142-S1-A2: 許可のカード（計画の承認は除く）。⚙「オフ」なら札を出さない（キーも効かない）・2 回押しの段は札の 1 行を添える
        const permit = permissionAsk(m.ask);
        const presses = permit ? allowPresses(m.ask.level, allowKeyMode()) : 0;
        const card = { session: m.session, key, actions, signature, box, permit, presses, keyLine: null,
          since: previous?.signature === signature ? previous.since : null };
        centerCard = card;
        const risk = permit ? permitLine(m.ask) : null;
        if (risk) box.append(risk);
        actions.forEach((act, index) => {
          // 選択肢のボタンは「(Recommended)」を文から外して札にする（会話の中の選択肢と同じ見せ方）。届く文は元のまま
          const shown = !act.compose && index < opts.length ? optionLabel(opts[index]) : { label: act.label, rec: false };
          const b = el("button", act.allow ? "app-primary" : "", shown.label || act.label);
          if (shown.rec) b.append(el("span", "app-rec", T("app_recommended")));
          b.type = "button"; b.dataset.answer = String(index);
          if (act.key && (m.ask?.kind !== "permission" || presses)) {
            const cap = el("kbd", "app-keycap", act.key.toUpperCase());
            cap.setAttribute("aria-hidden", "true");
            b.setAttribute("aria-keyshortcuts", act.key);
            b.prepend(cap);
          }
          b.addEventListener("click", () => answerFromCenter(index, { card }));
          acts.append(b);
        });
        if (presses === 2) {
          keyLine = card.keyLine = el("p", "app-allow-key", T("app_allow_twice"));
          keyLine.setAttribute("role", "status");
        }
      }
      if (acts.childElementCount) box.append(acts);
      if (keyLine) box.append(keyLine);
    }
    if (next) box.append(next);
    host.append(box);
  }

  // R142-S1-A1a: 答えた後の「次の番へ」の材料。答えた（反映待ちの）人は数えない・飛ばす
  const answeredTurn = () => state.catalog.turn.filter((m) => delivery.answeredKey(m.session) === attnKeyFor(m)).map((m) => m.session);
  const waitingRest = (sid) => { const done = new Set(answeredTurn()); return state.turnShown.filter((s) => s !== sid && !done.has(s)).length; };
  /** ［見る］で次の未回答の番へ進む。Show the next unanswered turn. */
  function nextTurnNote(m) {
    if (!m || state.nextHint !== m.session) return null;
    const rest = waitingRest(m.session);
    if (!rest) return null;
    const note = el("p", "app-next-turn");
    const go = el("button", "app-next-turn-go", T("app_next_turn_go"));
    go.type = "button";
    go.addEventListener("click", () => {
      const to = nextAfterAnswer(state.turnShown, m.session, { skip: answeredTurn() });
      if (to) select(to);
    });
    note.append(el("span", "", T("app_next_turn", rest)), go);
    return note;
  }

  // 押している間は中央を描き直さない（作り直しが来ると押したボタンのクリックが消える＝ui/hud/press_hold.js）
  const hold = createPressHold(q("#app-activity"));
  let painted = null;   // 前回描いた { host, rows, key, first, last }＝同じなら描き直さない（activity_feed.js の activityPaintKey）
  function paintActivity() {
    if (hold.defer(paintActivity)) return;
    const m = member(), host = q("#app-activity");
    if (!m) { painted = null; centerCard = null; host.replaceChildren(el("p", "app-empty", T("app_empty"))); state.activityResult = null; paintHeader(); paintDetails(); return; }
    if (!views.has(m.session)) views.set(m.session, createActivityView({ lang, decorate: decorateActivity }));
    const page = feed.page(m.session);
    // 固定時刻/デモの既存本文は取得せず、ワールドに載った最後の返事だけを表示する。
    const rows = !page.loaded && (frozen || DEMO) && m.lastSaid ? [{ k: "a", t: m.lastSaid }] : page.rows;
    // R128: 出勤の口の Bot は記録（server/source_door_log.py の行・同じ GET /api/session/activity）。record＝考え中を出さない・日時を添える
    const bot = isBot(m), live = m.state === "working" && !m.attention;
    // 同じ人・同じ行・同じ相談の材料なら描き直さない（文の選択と押したボタンを保つ・経過秒は下の毎秒のループが書き換える）
    const key = activityPaintKey(m, [lang(), live, bot, page.loaded, page.top, page.beg, page.gap, feed.busy, DEMO,
      delivery.answeredKey(m.session) || "", attnKeyFor(m), asked(m), asked(m, true),
      state.nextHint === m.session ? waitingRest(m.session) : 0, allowKeyMode(), m.ask?.level ?? ""]);
    if (state.activityResult && samePaint(painted, host, rows, key)) { paintHeader(); paintDetails(); return; }
    // 同じ掲示の変換が終わるまで入力欄を外さない。通常の描き直しでも同じ部品にフォーカスを戻す。
    if (centerCard?.picker?.composing && centerCard.isCurrent()) return;
    const focused = document.activeElement;
    // 一番下を見ている間は、描き直しで増えた分（届いたカード・新しい行）ごと一番下へ付いて行く＝届いた許可のカードが列の下に
    // 隠れたままにならない（許可のカードの数字は全体が見えている間だけ効く・上の syncCardVisibility）。上を読んでいる間は動かさない
    const pinned = conversation.scrollHeight - conversation.scrollTop - conversation.clientHeight < 48;
    state.activityResult = views.get(m.session).render(host, rows, {
      live, now: epochNow(), member: m, page, gap: page.gap,
      state: m.state, ask: m.ask, record: bot,
    });
    if (pinned) {
      conversation.scrollTop = conversation.scrollHeight;
      // 複数問のカード: いまフォーカスのある部品（補足の欄など）を先に見える所へ。無ければ今の問い（書いている欄を画面の外へ押し出さない）
      const picker = centerCard?.picker;
      (picker?.root.contains(focused) ? focused : picker?.target())?.scrollIntoView({ block: "nearest" });
    }
    if (centerCard?.picker?.root.contains(focused)) focused.focus({ preventScroll: true });
    if (!rows.length && !m.attention && (bot ? page.loaded : m.state !== "working")) host.append(el("p", "act-note", T(bot ? "bot_record_empty" : "cp_term_empty")));
    painted = { host, rows, key, first: host.firstElementChild, last: host.lastElementChild };
    paintHeader(); paintDetails();
  }

  function paintHeader() {
    const m = member(), live = liveTerm(), bot = isBot(m);
    // R144-M3-S2b-1（R2-7）: 「閉じた」＝一覧に無い かつ サーバーが free のときだけ（片方では言わない）。その間は状態の札を出さず
    // （閉じた会話に動いている印を出さない・見直し 1 回目）、指示欄と「ターミナルを前へ」を隠す
    const ended = placeEnded();
    q("#app-title").textContent = m ? m.name || "AI Office" : live ? T("app_term_title", T("cp_term_kind", live.kind)) : "AI Office";
    // 名前がプロジェクト名そのもの（/rename も自動タイトルも無い）なら、同じ字を 2 回並べない
    const project = q("#app-project");
    project.textContent = m && m.projectName !== m.name ? m.projectName || "" : "";
    project.hidden = !project.textContent;   // 空の要素で題と札の間の gap が 2 つ分にならない
    const badge = q("#app-tool-badge");
    badge.textContent = m ? toolBadge(m) : "";
    badge.hidden = !m;
    usage.paintBadge(m?.vendor);
    const status = q("#app-state"); status.hidden = !m || ended;
    if (m && !ended) {
      const turn = [...(state.activityResult?.blocks || [])].reverse().find((b) => b.type === "user" && Number.isFinite(b.ts));
      const elapsed = turn && epochNow() >= turn.ts ? shortTime(epochNow() - turn.ts) : "";
      status.className = `app-state ${statusClass(m)}`;
      // R128: Bot の作業の経過は人の言葉からではない（Bot の記録の吹き出しは答え・指示）＝最後に動いた時刻で言う
      const when = m.attention ? waitWord(waitMinutes(m), lang()) : m.state === "working" && !bot ? elapsed : agoStr(m.age, lang());
      status.textContent = [stateWord(m), when].filter(Boolean).join(" · ");
    }
    q("#app-terminal-toggle").hidden = !live || !m;   // 会話がまだ無い端末（鍵 pty:<id>）には戻る会話が無い
    q("#app-term-moved").hidden = !movedTerm();       // R144-M3-S1c: 結んだ端末が新しい会話へ移った 1 行と［切り替える］
    placePaint();                                     // R144-M3-S2b-1: 場所の札と 1 行（取れない・断られた回は出さない）
    if (ended && q("#app-compose").contains(document.activeElement)) document.activeElement.blur();
    q("#app-compose").hidden = (!m && Boolean(live)) || ended;   // 同じく指示欄も出さない（打つのは端末の中）
    q("#app-terminal-toggle").textContent = T(state.terminal ? "app_conversation" : "app_terminal");
    // R128: Bot にはターミナルが無い＝「ターミナルを前へ」を出さない（押すと失敗の文で終わっていた）
    q("#app-jump").hidden = !m || Boolean(m.external) || bot || DEMO || ended;
    q("#app-input").disabled = !m || DEMO || state.sending;
    q("#app-send").disabled = !m || DEMO || state.sending;
    q("#app-input").placeholder = T(bot ? (m.ask ? "app_input_bot_answer_ph" : "app_input_bot_ph") : "app_input_ph");
    q("#app-delivery").textContent = m ? T(bot ? "app_delivery_bot" : m.state === "working" ? "app_delivery_break" : m.listening === false ? "app_delivery_terminal" : "app_delivery_ready") : T("app_empty");
    conversation.hidden = state.terminal && Boolean(live);
    syncCardVisibility();
    syncArmed();
    q("#app-terminal").hidden = !state.terminal || !live;
    if (state.terminal && live) termUi.show(live.id, { host: q("#app-terminal"), focus: false });
    else { state.terminal = false; termUi?.hide(); }
  }

  function paintDetails() {
    const m = member();
    const running = state.activityResult?.blocks.find((b) => b.type === "run");
    q("#app-current").textContent = m ? running?.step?.ds || line(m) : T("app_empty");
    const rows = m ? feed.page(m.session).rows : [];
    const todoRow = [...rows].reverse().find((r) => r.k === "todo" && Array.isArray(r.i));
    const items = todoRow ? todoRow.i.filter(Array.isArray).map(([state, text]) => ({ state, text }))
      : [
        ...(m?.work?.done || []).map((text) => ({ state: "c", text })),
        ...(m?.work?.now || []).map((text) => ({ state: "i", text })),
        ...(m?.work?.next || []).map((text) => ({ state: "p", text })),
      ];
    const counts = !todoRow && m?.work?.counts;
    const done = counts ? Math.max(0, Number(counts.completed) || 0) : items.filter((i) => i.state === "c").length;
    const total = counts ? done + Math.max(0, Number(counts.pending) || 0) + Math.max(0, Number(counts.in_progress) || 0) : items.length;
    q("#app-todo-count").textContent = total ? T("app_todo_progress", done, total) : "";
    q("#app-todo-progress").hidden = !total;
    q("#app-todo-progress i").style.width = `${total ? 100 * done / total : 0}%`;
    q("#app-todos").replaceChildren(...(items.length ? items.map((item) => {
      const row = el("div", `app-todo${item.state === "c" ? " is-done" : item.state === "i" ? " is-current" : ""}`);
      const mark = el("span", "", item.state === "c" ? "✓" : item.state === "i" ? "●" : "○"); mark.setAttribute("aria-hidden", "true");
      row.append(mark, el("span", "", String(item.text))); return row;
    }) : [el("p", "app-muted", T("app_no_todos"))]));
    const files = state.activityResult?.summary?.files || [];
    q("#app-file-count").textContent = T("app_files", files.length);
    const added = files.reduce((sum, f) => sum + (Number(f.add) || 0) + (Number(f.wl) || 0), 0);
    const removed = files.reduce((sum, f) => sum + (Number(f.rem) || 0), 0);
    q("#app-file-delta").textContent = files.length ? `+${added} −${removed}` : T("app_no_changes");
    q("#app-files").hidden = !files.length;
    q("#app-file-list").replaceChildren(...files.map((f) => el("p", "app-filename", f.f)));
    const env = q("#app-environment"); env.replaceChildren();
    const folder = String(m?.cwd || "").replace(/[\\/]+$/, "").split(/[\\/]/).pop();
    for (const [key, text] of [["app_folder", folder], ["app_permissions", m ? permissionWord(m) : ""], ["app_branch", m?.branch || m?.gitBranch]]) {
      env.append(el("dt", "", T(key)), el("dd", "", text || T("app_unknown")));
    }
  }

  /** onTerms: 端末の一覧が変わったとき（描き直す前）に呼ぶ＝R144-M3-S1c の表示の結びの取り直し（ui/app/index.js の bindKey・選びは替えない）。 */
  function bindTerminal({ onTerms = () => {} } = {}) {
    termUi = initTerm({ host: q("#app-terminal"), frozen, disabled: DEMO, fontSize: 14,
      focusedId: () => liveTerm()?.id || null,
      onChange: () => { if (!state.built) return; onTerms(); paintHeader(); },
      onInputError: () => delivery.showToast(T("cp_term_input_err")) });
    q("#app-terminal-toggle").addEventListener("click", () => {
      if (!liveTerm()) return;
      state.terminal = !state.terminal; paintHeader();
      if (state.terminal) termUi.show(liveTerm().id, { host: q("#app-terminal"), focus: true });
      else { if (q("#app-terminal").contains(document.activeElement)) document.activeElement.blur(); paintActivity(); }
    });
    q("#app-jump").addEventListener("click", () => { const m = member(); if (m) sheet.jumpTerminal(m.session, m.name); });
    return termUi;
  }

  function dispose() {
    conversation.removeEventListener("scroll", syncCardVisibility);
    document.removeEventListener("visibilitychange", syncCardVisibility);
    covers.disconnect();
    window.removeEventListener("blur", syncCardVisibility);
    window.removeEventListener("focus", syncCardVisibility);
    feed.dispose(); hold.dispose(); for (const view of views.values()) view.dispose();
  }

  return { feed, hold, liveTerm, movedTerm, reloadBot, answeredTurn, answerFromCenter, questionKey, permitKey, landed, allowKeySaved,
    pruneQuestionDrafts,
    revealQuestion: () => centerCard?.picker?.target().scrollIntoView({ block: "nearest" }),
    syncCardVisibility, paintActivity, paintHeader, bindTerminal, dispose };
}
