// 明るい3列のアプリ様式。会話・送信・許可の実処理は共有HUDを使う。
import { buildWorld, summarizeWorld } from "/ui/core/world.js";
import { listGroups } from "/ui/core/listgroups.js";
import { attnKind, waitMinutes, waitWord } from "/ui/core/kind.js";
import { questionStem } from "/ui/core/activity.js";
import { sessionLine } from "/ui/core/session_line.js";
import { shortModelName, toolById } from "/ui/core/tools.js";
import { epochNow, frozen, loop, now, setTime } from "/ui/platform/clock.js";
import { createArrivals } from "/ui/platform/arrivals.js";
import { installProbe } from "/ui/platform/probe.js";
import { STYLES } from "/ui/platform/style.js";
import { formatDuration } from "/ui/hud/activity.js";
import { attnKeyFor, attnLine, departmentBoard, mutedSessions } from "/ui/hud/board.js";
import { init as initSend } from "/ui/hud/send.js";
import { init as initSheet } from "/ui/hud/sheet.js";
import { init as initDialog } from "/ui/hud/dialog.js";
import { init as initTray } from "/ui/hud/tray.js";
import { init as initAdmin } from "/ui/hud/admin.js";
import { init as initModals } from "/ui/hud/modals.js";
import { init as initGauges, billingOf, fmtTok } from "/ui/hud/gauges.js";
import { init as initHire } from "/ui/hud/hire.js";
import { init as initSession } from "/ui/hud/session.js";
import { applyStaticStrings, el } from "/ui/hud/shell.js";
import { plainT } from "/ui/hud/plain.js";
import { T as rawT, lang, setLang } from "/ui/hud/strings.js";
import { bindFloor } from "./floor.js";
import { createOffice } from "./office.js";
import { applyAppStrings, template } from "./shell.js";
import { createUsageView } from "./usage.js";
import { createActivityPanel } from "./activity.js";
import { bindComposer } from "./composer.js";
import { createLists } from "./lists.js";
import { bindDrawers, bindRoomModes, paintRoomWide } from "./room_controls.js";
import { bindTodayCard } from "./today_card.js";
import { createTurnNavigation, editing } from "./turns.js";
import { createOpenTerms, termIdOfKey, termKey } from "./open_terms.js";
import { createBoss } from "./boss.js";
import { createPlace } from "./place.js";

export const STYLE = STYLES.APP;
const T = plainT(rawT);

export async function mount(root) {
  const params = new URLSearchParams(location.search);
  const DEMO = params.get("demo") === "1" || document.querySelector('meta[name="office-demo"]')?.content === "1";
  root.replaceChildren();
  root.className = frozen ? "hud ui-app no-anim" : "hud ui-app";
  const shell = el("div", "app-shell");
  shell.innerHTML = template();
  root.append(shell);
  // 配色を確定してからCSSを載せる。保存済みの端末テーマで画面全体を暗くしない。
  document.documentElement.dataset.theme = "light";
  document.documentElement.removeAttribute("data-theme-auto");
  for (const href of ["/ui/hud/hud.css", "/ui/vendor/xterm/xterm.css", "/ui/app/style.css"]) {
    const css = document.createElement("link");
    css.rel = "stylesheet"; css.href = href;
    await new Promise((resolve) => { css.onload = resolve; css.onerror = resolve; document.head.append(css); });
  }
  const q = (selector) => shell.querySelector(selector);
  // 選択や表示中の番は、非同期の送信やタイマーが動く時点でこの状態から読む。
  const state = {
    built: null, all: [], selected: null, catalog: listGroups([]), turnNumbers: new Map(),
    roomWide: false, terminal: false, activityResult: null, sending: false, disposed: false,
    turnShown: [], selectSeq: 0, nextHint: null,
    keyBound: null,   // R144-M3-S1c: 表示の結び { term: 端末の id, sid: 結んだときに選んでいた会話 }（作業ビューはこの端末を出す＝activity.js）
    left: null,       // R144-M3-S2b-1（R2-7）: 一覧から消えた選んでいた会話の最後の姿（待ち・問いは外す・ui/app/place.js の keep）
  };
  let officeData = null, session = null, gauges = null, boss = null;   // boss＝R143-S2a の報告（左の 1 行・報告パネル・ui/app/boss.js）
  let place = null;   // R144-M3-S2b-1: 場所の札（見出しの札と 1 行・ui/app/place.js）
  const drafts = new Map();
  const getWorld = () => state.built && ({ ...state.built, agents: state.all });
  const member = () => state.all.find((a) => a.session === state.selected)
    || (state.left && state.left.session === state.selected ? state.left : null);
  const usage = createUsageView(shell, T, lang);
  const strings = () => { applyStaticStrings(shell, T); applyAppStrings(shell, T); paintRoomWide(q, T, state); usage.paint(); boss?.render(); };
  strings();
  const words = () => Object.fromEntries(["read", "edit", "write", "run", "think", "rest", "ask"].map((key) => [key, T(`app_line_${key}`)]));
  // R123-B: 質問はサーバーが付けた「（選択肢 / …）」の連結を外して言う＝ボタンや会話の中の選択肢と二重にしない。
  // bare: 同じ質問が会話の末尾に見えているときは種類と待ち時間だけ（「質問 · 2分」）。
  const isQuestion = (m) => Boolean(m?.question) && attnKind(m) === "question";
  const asked = (m, bare = false) => isQuestion(m)
    ? T("attn_question", bare ? "" : questionStem(m.question, m.questionOptions), waitWord(waitMinutes(m), lang()))
    : attnLine(T, m, lang());
  const line = (m) => sessionLine(m, lang(), asked(m), words());
  const stateWord = (m) => T(m?.attention ? "app_waiting" : m?.state === "working" ? "app_working" : "app_resting");
  const statusClass = (m) => m.attention ? "is-attention" : m.state === "working" ? "is-working" : "is-idle";
  function toolBadge(m, compact = false, family) {
    const label = compact ? T(`board_vendor_${m.vendor}`) : toolById(m.vendor)?.label || T("board_vendor_other");
    return rawT("app_tool_badge", family ?? label, shortModelName(m.model), compact ? "" : m.effort);
  }

  const display = { shell, q, T, DEMO, state, line, toolBadge, statusClass, stateWord };

  const modals = initModals({ shell });
  const common = { shell, T, getWorld, render: () => render() };
  const delivery = initSend({ ...common, DEMO, attnKeyFor });
  const dialog = initDialog({ T, el, modals });
  const sheet = initSheet({ ...common, lang, DEMO, attnKeyFor, delivery, dialog,
    focusOn() {}, focusOff() {}, getTemplates: () => admin.getTemplates(),
    openTemplateEditor: (text) => admin.openTemplateEditor(text) });
  // 中央のカードの答えは隠しトレイのボタンを押す形（answerFromCenter）。届いたら明るい画面の「次の番へ」を始める（R142-S1-A1a）・
  // 数字キーで通した許可なら「取り違えた」を添える（R142-S1-A2）
  const tray = initTray({ ...common, el, attnKeyFor, delivery, sheet, modals, DEMO,
    onAnswered: (sid, key) => { scheduleAdvance(sid); activity.landed(sid, key); } });
  const admin = initAdmin({ ...common, root, lang, setLang, demo: DEMO, modals, billingOf, fmtTok,
    showToast: delivery.showToast, applyStaticStrings: strings,
    onSettingChange: (key, value) => {
      if (key === "seasonalDecor") office.setSeasonalDecor(value);
      if (key === "robotColor") office.setColorMode(value);
      if (key === "labels") office.setLabels(value);
      if (key === "notify") lists.paintLists();
      if (key === "allowKey") activity.allowKeySaved();   // R142-S1-A2: 許可のカードの札（⚙「数字キーで許可」）を描き直す
      if (key === "bossDrafts") boss?.setDrafts(value);   // R143-S2b: ⚙「ボスの下書きを出す」を保存できた＝切ったらすぐ枠を隠す・入れたら取り直す
    },
    version: () => officeData?.app?.version || null,
    reapplyWorld: () => { if (officeData) apply({ ...officeData, lang: lang() }); } });
  const arrivals = createArrivals({ isolated: frozen, demo: DEMO });
  const hire = initHire({ ...common, lang, DEMO, modals, arrivals, refresh: () => session?.refresh(), showToast: delivery.showToast });
  const office = createOffice({ host: q("#app-room"), T, demo: DEMO, isWide: () => state.roomWide,
    // R143-S2a: 部屋で人を押した（本人の選択）＝報告パネルを閉じてその人の会話へ（一覧・パネルの行と同じ）
    onSelect: (a) => { boss?.close(); select(a.session || a.id); }, onHover: (id) => lists.setHovered(id),
    onBoss: () => Boolean(boss?.robot()), bossReady: () => Boolean(boss?.available()) });
  bindRoomModes(q, office);
  const activity = createActivityPanel({ ...display, member, usage, delivery, sheet, tray, select, render, isQuestion, asked,
    scheduleAdvance: (sid) => scheduleAdvance(sid),
    placePaint: () => place?.paint(), placeEnded: () => Boolean(place?.ended()) });
  const { feed, hold, liveTerm, reloadBot, answeredTurn, paintActivity, paintHeader } = activity;
  place = createPlace({ q, T, state, member, DEMO, onChange: () => paintHeader() });
  const lists = createLists({ ...display, office, choose, admin, showToast: delivery.showToast });

  function render() {
    if (!state.built || state.disposed) return;
    tray.render(getWorld());
    office.update(getWorld(), state.selected, state.catalog);
    lists.paintLists(); paintActivity();
    floor.render(); boss?.render();
  }

  /** R144-M3-S1c: 選んでいる相手を替える 1 本（下書き＝入力欄の書きかけは会話の sessionId ごと・正本 ~/.claude/plans/r142-r144-shared.md
   *  3 節）。今の入力欄を今の相手の下書きとして保存し（会話の鍵 pty:<id> は入力欄を持たない＝保存しない）、新しい相手の下書きを入力欄へ
   *  読む。select（本人・次の番へ・［切り替える］）・開いた端末の一覧（open_terms.js）・相手が一覧から消えたとき（apply）がここを通る。
   *  term＝表示で結ぶ端末の指定（bindKey）。選びの世代・描き直し・フォーカスは呼び手が決める。 */
  function switchSelected(sid, { terminal = false, term = null } = {}) {
    const input = q("#app-input"), prev = state.selected;
    if (state.selected && !termIdOfKey(state.selected)) drafts.set(state.selected, input.value);
    state.selected = sid || null; state.terminal = terminal; state.activityResult = null;
    input.value = state.selected && !termIdOfKey(state.selected) ? drafts.get(state.selected) || "" : "";
    resizeInput();
    bindKey(term);
    // R144-M3-S2b-1: 一覧から消えた会話の写しはその会話を選んでいる間だけ・相手が替わったら前の会話の場所の札をすぐ消して取り直す
    if (state.left && state.left.session !== state.selected) state.left = null;
    if (state.selected !== prev) place.reset();
  }

  // R144-M3-S1c（本人の裁定 2026-11-27「宛先は本人が替える」）: 表示の結び（N7・R2-6）。選んだ会話をアプリの端末が持っていたら、その
  // 端末の id と選んだ会話を控える（state.keyBound）＝作業ビューはこの端末を出し続ける（activity.js の liveTerm＝端末の id で引く）。
  // 端末の会話が /clear・/resume で替わっても、選び・入力欄の値・下書き・フォーカス・回答キーの宛先は替えない（自動の switchSelected を
  // しない）＝見出しの下に 1 行「この端末は新しい会話に移りました［切り替える］」（activity.js の movedTerm）。押したら本人の選びとして
  // 新しい会話へ（switchToMoved）。結んだ端末が生きている間は結びを保つ（会話が替わっても・同じ会話を見せる端末がほかにあっても
  // sid の先頭一致で別の端末へ結び直さない）。prefer＝結ぶ端末の指定（［切り替える］・開いた端末の一覧の選び直し）。
  function bindKey(prefer = null) {
    const sid = state.selected;
    const chosen = prefer ? termUi.get(prefer) : null;
    if (chosen?.alive && sid && chosen.session === sid) { state.keyBound = { term: chosen.id, sid }; return; }
    const kept = state.keyBound && state.keyBound.sid === sid ? termUi.get(state.keyBound.term) : null;
    if (kept?.alive) return;                               // 結んだ端末が生きている＝結びを保つ（表示はこの端末に付いて行く）
    const live = sid && !termIdOfKey(sid) ? termUi.forSession(sid) : null;
    if (live) state.keyBound = { term: live.id, sid };
    else if (!kept) state.keyBound = null;
  }
  /** ［切り替える］: 結んだ端末が移った新しい会話へ、本人の選びとして（select と同じ道＝選びの世代・下書きの保存・フォーカス）。
   *  新しい会話が一覧にまだ無ければ、その端末の鍵 pty:<id>（開いた端末の一覧から選ぶのと同じ道＝一覧に現れたら open_terms.js が選び直す） */
  function switchToMoved() {
    const moved = activity.movedTerm();
    if (!moved) return false;
    if (state.all.some((a) => a.session === moved.session)) return select(moved.session, { term: moved.id });
    openTerms.show(moved);
    return true;
  }

  function select(sid, { term = null } = {}) {
    if (!state.all.some((a) => a.session === sid)) return false;
    // R142-S1-A1a: 選び直した（本人か「次の番へ」）＝予約していた「次へ」は奪わない・「次の番 N 件［見る］」は畳む
    state.selectSeq += 1; state.nextHint = null;
    switchSelected(sid, { term });
    // 相手を替えると前の端末へキー入力が残らないようにフォーカスを外す。
    if (q("#app-terminal").contains(document.activeElement)) document.activeElement.blur();
    closeDrawers(); render(); feed.refresh(member());
    q("#app-activity-scroll").scrollTop = q("#app-activity-scroll").scrollHeight;
    activity.revealQuestion();
    return true;
  }

  /** 一覧・検索から選ぶ（R135: 部屋を大きく開いていたら戻す）。R142-S1-A1a のフォーカスの決まり: 待ちのカードが無ければ入力欄へ、
   *  あればカードが先（入力欄へは移さない・検索の欄からは抜ける＝J／K がそのまま効く）。J／K と「次の番へ」はここを通らない＝フォーカスを動かさない。 */
  function choose(sid) {
    boss?.close();                       // R143-S2a: 人を選んだ＝報告パネルを閉じてその人の会話へ
    if (!select(sid)) return false;
    setRoomWide(false);
    const m = member(), input = q("#app-input");
    if (m && !m.attention && !m.ask && !input.disabled) input.focus({ preventScroll: true });
    else if (q("#app-answer [aria-keyshortcuts]")) q("#app-activity-scroll").focus({ preventScroll: true });
    else if (editing(document.activeElement)) document.activeElement.blur();
    return true;
  }

  function apply(data) {
    if (!data || state.disposed) return;
    const before = member();   // R144-M3-S2b-1（R2-7）: 一覧が替わる前の選んでいた会話（消えたら最後の姿として残すか決める）
    officeData = data; state.built = buildWorld(data);
    state.built.muted = mutedSessions(data);   // R128 #4: 消音の Bot（画面の通知を出さない＝tray）
    if (state.built.lang !== lang()) { setLang(state.built.lang); strings(); }
    const raw = [...(data.employees || []), ...(data.roster || []).flatMap((p) => [p, ...(p.sessions || [])])];
    const roomKeys = new Map(state.built.agents.map((a) => [a.id, a.projectKey]));
    const board = departmentBoard(data, state.built, T);
    for (const group of board) for (const m of group.sessions) {
      const source = raw.filter((r) => r.session === m.session);
      m.lastSaid = source.find((r) => r.lastSaid)?.lastSaid || "";
      m.cwd = source.find((r) => r.cwd)?.cwd || group.key;
      m.branch = source.find((r) => r.branch || r.gitBranch)?.branch || source.find((r) => r.gitBranch)?.gitBranch || "";
      m.projectName = group.name;
      m.projectKey = roomKeys.get(m.id);
    }
    state.all = board.flatMap((group) => group.sessions);
    activity.pruneQuestionDrafts(state.all);
    state.catalog = listGroups(state.all);
    state.turnNumbers = new Map(state.catalog.turn.map((m, i) => [m.session, i + 1]));
    const bySession = new Map(state.all.map((m) => [m.session, m]));
    lists.pruneRows(bySession);
    state.built.agents = state.built.agents.map((a) => ({ ...a, ...(bySession.get(a.session) || {}) }));
    if (!state.all.some((a) => a.session === state.selected) && !openTerms.holds(state.selected) && !place.holds(state.selected)) {
      // R144-M3-S1c: 選んでいた会話が一覧から消えた（自動で選びが替わるのはこの道だけ＝S1c の前から）＝結んだ端末が生きていれば鍵
      // pty:<id>（入力欄を持たない・会話のキーが効かない鍵＝端末の新しい会話が一覧に現れたら open_terms.js が選び直す）。
      // 一覧の先頭へ移るのは結んだ端末が無いときだけ（見直し 1 回目 medium）。R144-M3-S2b-1（R2-7）: 場所の札を取れる会話は最後の姿で
      // 選びを保つ（place.keep＝閉じたと言い送信欄を隠すのは、サーバーが free と答えた後だけ）
      const kept = state.keyBound && state.keyBound.sid === state.selected ? termUi.get(state.keyBound.term) : null;
      if (kept?.alive) switchSelected(termKey(kept.id), { terminal: true });
      else switchSelected(place.keep(before) || state.all.find((a) => a.attention)?.session || state.all[0]?.session || null);
    } else if (state.left && state.all.some((a) => a.session === state.left.session)) state.left = null;   // 一覧に戻った
    delivery.update(getWorld()); session?.markData(); gauges?.start();
    render(); if (member()) feed.refresh(member());
    session?.applyHashOnce();
  }

  const termUi = activity.bindTerminal({ onTerms: () => bindKey() });   // R144-M3-S1c: 端末の一覧が変わったら表示の結びを取り直す（選びは替えない）
  const resizeInput = bindComposer({ q, T, DEMO, state, member, drafts, delivery, render, reloadBot,
    scheduleAdvance: (sid) => scheduleAdvance(sid), paintHeader,
    onSent: (sid, text) => boss?.onSent(sid, text) });   // R143-S2b: 入力欄から送れた＝ボスの下書きなら数だけ
  lists.bindSearch();
  const { paintDrawers, closeDrawers, setRoomWide, restoreRoomWide } = bindDrawers({
    shell, q, T, DEMO, state, office, syncCardVisibility: activity.syncCardVisibility,
  });
  // R143-S2a: ボスの報告（キー b と Esc は R142 の onKey より先に受ける＝下の keydown より前に作る）。あなたの番は listGroups().turn のまま。
  // 開いたら答えた後の自動移動の予約を取り消す（stopAdvance は下の createTurnNavigation の cancelAdvance に入れ替える）
  let stopAdvance = () => {};
  boss = createBoss({ shell, q, T, DEMO, state, lang, params, choose, setRoomWide, closeDrawers, onOpen: () => stopAdvance(),
    turnRows: () => state.catalog.turn.map((m) => ({ session: m.session, name: m.name, line: line(m) })),
    // R143-S2b: 下書きの［入れる］＝名簿の中の会話だけ・その会話を選んで中央の入力欄に置くだけ（送らない・送るのは人の Enter）
    showToast: delivery.showToast,
    inputFor: (sid) => (sid === state.selected ? q("#app-input").value : drafts.get(sid) || "") });
  const { onKey, scheduleAdvance, cancelAdvance } = createTurnNavigation({ shell, q, DEMO, state, liveTerm, hold,
    answeredTurn, answerFromCenter: activity.answerFromCenter, questionKey: activity.questionKey, permitKey: activity.permitKey,
    paintActivity, select, paintDrawers, closeDrawers, setRoomWide, closeNew });
  stopAdvance = cancelAdvance;
  const openTerms = createOpenTerms({ q, T, DEMO, state, termUi, modals, switchSelected, render, select, setRoomWide, closeDrawers,
    closeBoss: () => boss?.close(), showToast: delivery.showToast });   // R144-M3-S2a: 新しく始める（選び口）と開いた端末の一覧
  q("#app-term-moved-go").addEventListener("click", () => { switchToMoved(); });   // R144-M3-S1c: 宛先は本人が替える
  const floor = bindFloor({ ...display, office, choose, params });
  window.addEventListener("keydown", onKey, true);
  window.addEventListener("resize", paintDrawers);
  const newMenu = q("#app-new-menu");
  function closeNew() { newMenu.hidden = true; q("#app-new").setAttribute("aria-expanded", "false"); }
  q("#app-new").addEventListener("click", () => {
    newMenu.hidden = !newMenu.hidden; q("#app-new").setAttribute("aria-expanded", String(!newMenu.hidden));
    if (!newMenu.hidden) newMenu.querySelector("button:not([hidden])")?.focus();
  });
  shell.addEventListener("click", (event) => { if (!event.target.closest(".app-new-wrap") || event.target.closest('[role="menuitem"]')) closeNew(); });
  q("#app-usage-open").addEventListener("click", () => q("#btn-res").click());
  gauges = initGauges({ ...common, lang, demo: DEMO, onStatusBoard: (board) => {
    usage.update(board);
    usage.paintBadge(member()?.vendor);
  } });
  session = initSession({ root, shell, T, DEMO, apply, tray, getWorld, lang, onOffline: () => {} });
  const todayCard = bindTodayCard({ root, shell, q, T, DEMO, state, office, delivery });
  let tick = -1;
  const stopLoop = loop((t) => {
    if (Math.floor(t) === tick || !state.built) return;
    tick = Math.floor(t); paintHeader();
    todayCard.tick();
    place.tick();   // R144-M3-S2b-1: 選んだ会話の場所の札を 5 秒おきに取る（見えている間だけ・固定時刻とデモは取らない）
    for (const n of q("#app-activity").querySelectorAll("[data-since]")) n.textContent = formatDuration(epochNow() - Number(n.dataset.since));
    if (member() && !state.terminal) feed.refresh(member());
  });
  paintDrawers(); paintActivity();
  restoreRoomWide();
  const uninstall = installProbe({ style: STYLE, dumpWorld: () => summarizeWorld(officeData), inject: apply, t: now,
    isReady: () => Boolean(state.built && office.scene.ready()), stats: () => office.scene.stats(), pollMs: () => session.intervalMs(),
    debug: { world: () => state.built, selected: () => state.selected, select, appRoomMode: () => office.mode(),
      keyBound: () => (state.keyBound ? { ...state.keyBound } : null),   // R144-M3-S1c: 表示の結び（作業ビューが出す端末）
      // R144-M3-S2b-1: 場所の札の答えと、一覧から消えた会話の最後の姿（R2-7）・取り直しを次の毎秒へ（試験の待ちを縮める）
      place: () => place.debug(), left: () => state.left?.session || null, placeRefresh: () => place.reset(),
      placeTick: () => place.tick(),   // 毎秒のループに依らず 1 回だけ回す（固定時刻の頁が自分で取らないことを試験が見る）
      roomWide: () => state.roomWide, setRoomWide: (on, options) => setRoomWide(on, options),
      agentPoint: (id) => office.scene.projectAgent(id), boss: () => boss.debug(), bossPoint: () => office.scene.projectBoss(),
      bossReload: () => boss.reload(), bossDraftsReload: () => boss.reloadDrafts(),
      step: (seconds) => { setTime(seconds); if (state.built) office.update(getWorld(), state.selected); paintHeader(); } } });

  if (DEMO) await session.loadDemo();
  return () => {
    floor.dispose();
    todayCard.close();
    cancelAdvance();
    state.disposed = true; activity.dispose();
    session.dispose(); gauges.dispose(); hire.dispose(); delivery.dispose(); tray.dispose(); boss.dispose();
    openTerms.dispose(); termUi.dispose(); office.dispose(); stopLoop(); uninstall();
    window.removeEventListener("keydown", onKey, true); window.removeEventListener("resize", paintDrawers);
  };
}
