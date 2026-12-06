// R143-S2a: ボスの報告（左の 1 行・報告パネル・入口）。契約の正本= docs/boss.md・見た目= docs/art-direction.md §14.8。
// 数はサーバーの GET /api/boss/brief（counts をそのまま）・パネルは GET /api/boss/report（まとめ＋返事の提案＝手元だけ）。
// 入口（左の行・部屋のボスのロボ・#boss・通知から開くリンク #boss=notify・キー b）はどれも openBoss() の 1 本へ届く＝パネルを開くだけ。
// AI を走らせる口は runBoss() だけ（［ボスに読ませる］＝AI を入れた人だけに出る。S2a には AI が無い＝サーバーは ai.enabled を真にしない）。
// 開いている間は document.documentElement.dataset.bossOpen = "1"（R142 の数字・J／K はこの旗の間は何もしない）・会話の列は inert。
// 表示は textContent だけ。未読は端末ごと（localStorage の見た時刻・サーバーの状態は増やさない）。固定時刻・デモ・API が引けないときは出さない。
// R143-S2b: 「あなたの番」の下の別枠＝ボスの下書き（AI なし・ui/app/boss_drafts.js）。まとめが使えるときだけ取り直す。下書きは名簿の中の
// 会話の入力欄に置くだけで、ボスの画面は何も送らない（送るのは人の Enter・数えるのは入力欄の送信の成功フックが呼ぶ onSent だけ）。
// 12/01（本人の選び「押したら開く通知に替える」）: このブラウザの通知を許した頁は brief を ?notify=1 で取り（見えていない間も）、
// サーバーが渡した知らせ（朝・鳴らし直し）を引き取れたら（POST /api/boss/notice）通知に出す＝押すと openBoss("notify")。
// 許すのはパネルの［通知を許可する］だけ（人の操作の中で requestPermission）。引き取れない知らせは出さない（サーバーが Mac の通知へ戻す）。
import { BOSS_VIA, agoSeconds, bossHash, bossPanel, bossRow, bossUnread, briefReady, panelLinks } from "/ui/core/boss.js";
import { createBossDrafts } from "./boss_drafts.js";
import { waitWord } from "/ui/core/kind.js";
import { keyFor } from "/ui/core/turnnav.js";
import { api } from "/ui/platform/api.js";
import { frozen } from "/ui/platform/clock.js";
import { createPressHold } from "/ui/hud/press_hold.js";
import { el } from "/ui/hud/shell.js";
import { coveredBy, editing } from "./turns.js";

const SEEN_KEY = "aioffice.app.bossSeen";   // この端末で最後に報告を開いたときの、まとめの時刻（epoch 秒）
const POLL_MS = 30000;                      // まとめの取り直し（サーバーは 30 秒持つ）
const WARM_MS = 2000;                       // まだ作っている（warming）間の取り直し
const WARM_TRIES = 15;
const FAIL_MS = 60000;                      // 引けない（古い daemon・通信の失敗）＝行は出さず、間を空けてもう一度
const ERR_KINDS = ["limit", "api", "ctx"];   // 止まった理由（サーバーの office_boss.ERR_KINDS と同じ語）
const NOTICE_ID = /^\d{4}-\d{2}-\d{2}-(?:am|ring)$/;   // 知らせの id（サーバーの office_boss.NOTICE_ID と同じ形）

export function createBoss({ shell, q, T, DEMO, state, lang, params, choose, setRoomWide, closeDrawers, turnRows, onOpen = null,
  inputFor = () => "", showToast = () => {} }) {
  const row = q("#app-boss-row"), panel = q("#app-boss-panel");
  const label = row.querySelector(".app-boss-label"), counts = row.querySelector(".app-boss-counts");
  const dot = row.querySelector(".app-boss-dot");
  const live = !frozen && !DEMO;
  // 固定時刻（?t=）は golden とスモークの決まった手順＝既定では出さない。?boss=1（行だけ）・?boss=open（行とパネル）・?boss=drafts（行と
  // 下書きの枠＝R143-S2b）はその頁だけの見本（固定の世界の golden app_boss／app_boss_drafts・ロボの押下の検査）＝取り寄せは 1 回・
  // 数える口へ送らない・端末に書かない
  const sample = frozen && !DEMO ? ({ 1: "row", open: "open", drafts: "drafts" })[params.get("boss")] || null : null;
  const drafts = createBossDrafts({ q, T, live, state, choose, inputFor, showToast });
  const hold = createPressHold(panel);
  let brief = null, report = null, open = false, seenAt = readSeen(), warm = 0, timer = 0, reportTimer = 0, reportSeq = 0;
  let disposed = false, opens = 0, runs = 0, lastVia = null, pendingVia = null, returnFocus = null, paintKey = "";
  const expanded = new Set();
  const notices = new Set();                  // この頁で引き取りを試した知らせの id（同じ知らせを 2 回試さない）
  let notified = 0;
  // このブラウザの通知を使えるか（live の頁だけ・許した後だけ）。"default"＝まだ聞いていない・"denied"＝止まっている
  const permission = () => (live && typeof Notification === "function" ? Notification.permission : null);
  const notifyOn = () => permission() === "granted";

  function readSeen() {
    if (!live) return null;
    try {
      const v = Number(localStorage.getItem(SEEN_KEY));
      return Number.isFinite(v) && v > 0 ? v : null;
    } catch { return null; }
  }
  function writeSeen(v) {
    if (!live || !Number.isFinite(v)) return;
    try {
      const saved = Number(localStorage.getItem(SEEN_KEY));
      if (Number.isFinite(saved) && saved >= v) return;                     // 後ろへ戻さない（別のタブがもっと新しい時刻を書いた）
      localStorage.setItem(SEEN_KEY, String(v));
    } catch { /* 保存できなくても、この頁の間は見た扱い */ }
  }
  function onStorage(event) {                                               // 別のタブで報告を開いた＝見た時刻を読み直す
    if (event.key !== SEEN_KEY) return;
    const v = readSeen();
    if (v !== null && (seenAt === null || v > seenAt)) { seenAt = v; paint(); }
  }
  if (live) window.addEventListener("storage", onStorage);
  const ready = () => (live || Boolean(sample)) && Boolean(bossRow(brief));
  const talk = () => [q(".app-header"), q("#app-activity-scroll"), q("#app-terminal"), q("#app-compose")];
  const clockOf = (epoch) => {   // 時刻の表示は live だけ（固定時刻の見本は機械の時間帯に依らない絵にする）
    if (!live || !Number.isFinite(epoch)) return "";
    const d = new Date(epoch * 1000);
    return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  };
  const ago = (sec) => (sec === null ? "" : waitWord(sec / 60, lang()));

  // ── まとめの取り寄せ ─────────────────────────────────────────────────────────────
  async function loadBrief() {
    if (disposed) return;
    let next = POLL_MS;
    try {
      const data = await api(notifyOn() ? "/api/boss/brief?notify=1" : "/api/boss/brief");
      if (briefReady(data)) { brief = data; warm = 0; showNotice(data.notice); }
      else {
        brief = null;
        if (data?.why === "warming" && warm < WARM_TRIES) { warm += 1; next = WARM_MS; }
      }
    } catch { brief = null; next = FAIL_MS; }
    if (disposed) return;
    paint();
    // R143-S2b: 下書きの枠もまとめと同じ周で取り直す（見えていない間の live の取り直しでは取らない・見本は 1 回きりなので必ず取る）
    if ((live && !document.hidden) || sample === "drafts") drafts.sync(ready());
    if (ready() && pendingVia) { const via = pendingVia; pendingVia = null; openBoss(via); }
    if (ready() && sample === "open" && !opens) openBoss(null);
    if (live) { clearTimeout(timer); timer = setTimeout(tick, next); }      // 次の予約はいつも 1 本（許可の直後の取り直しと重ねない）
  }
  function tick() {
    if (disposed) return;
    // 見えていない間は取り直さない（通知を許した頁だけは、知らせを受けるために取り直す＝サーバーは作った値を即返す）
    if (document.hidden && !notifyOn()) { timer = setTimeout(tick, POLL_MS); return; }
    loadBrief();
  }
  async function loadReport() {
    clearTimeout(reportTimer);
    const ticket = ++reportSeq;
    let data = null;
    try { data = await api("/api/boss/report"); } catch { data = null; }
    if (disposed || !open || ticket !== reportSeq) return;                 // 閉じた・開き直した後に届いた古い答えは捨てる
    if (briefReady(data)) {                                                 // report はまとめの写しを含む＝行も同じ数に（提案は report だけ）
      const { proposals: _proposals, ...summary } = data;
      report = data; brief = summary;
    }
    else report = null;                                                     // 取り直しの失敗＝前の提案を捨てて最新のまとめを出す
    paint(); paintPanel();
    refreshReport();
  }
  function refreshReport() {                     // 開いている間は 30 秒ごとに取り直す（見えていない間は待つだけ＝見えた後の回で取り直す）
    clearTimeout(reportTimer);
    if (!open || !live) return;
    reportTimer = setTimeout(() => { if (open) { if (document.hidden) refreshReport(); else loadReport(); } }, POLL_MS);
  }
  // サーバーが渡した知らせを引き取れたら通知に出す（押すと報告を開く）。引き取れない・出せない回は何もしない
  async function showNotice(note) {
    if (!notifyOn() || !note || typeof note.id !== "string" || !NOTICE_ID.test(note.id) || notices.has(note.id)) return;
    notices.add(note.id);
    let got = null;
    try { got = await api("/api/boss/notice", { method: "POST", body: { id: note.id } }); } catch { got = null; }
    if (disposed || got?.show !== true || !notifyOn()) return;
    try {
      const shown = new Notification(String(note.title ?? ""), { body: String(note.body ?? ""), tag: `aioffice-boss-${note.id}`,
        silent: note.quiet === true });
      notified += 1;
      shown.onclick = () => {
        try { window.focus(); } catch { /* 前へ出せなくても開く */ }
        shown.close();
        if (open) postOpen("notify");                                         // 開いたままのパネルへ戻った回も通知から見た回に数える
        if (!openBoss("notify")) pendingVia = "notify";                       // まとめが届いたら開く
      };
    } catch { /* 出せない（ブラウザが断った）＝何もしない */ }
  }
  function askNotify() {                         // パネルの［通知を許可する］だけが呼ぶ（人の操作の中）
    if (permission() !== "default") return;
    Promise.resolve(Notification.requestPermission()).catch(() => null).then(() => {
      if (disposed) return;
      paintKey = ""; paintPanel();
      if (notifyOn()) loadBrief();
    });
  }

  function postOpen(via) {
    api("/api/boss/event", { method: "POST", body: { ev: "open", via } }).catch(() => null);   // 数だけ（失敗しても開く）
  }

  // ── 左の 1 行 ─────────────────────────────────────────────────────────────────────
  function paint() {
    const r = ready() ? bossRow(brief) : null;
    row.hidden = !r;
    if (!r) { if (open) closeBoss(); return; }
    label.textContent = T("boss_row");
    const text = r.quiet ? T("boss_quiet") : T("boss_row_counts", r.stopped ?? "—", r.finished ?? "—");
    if (counts.textContent !== text) counts.textContent = text;
    const unread = !open && bossUnread(brief, seenAt);
    dot.hidden = !unread;
    row.setAttribute("aria-expanded", String(open));
    row.setAttribute("aria-label", T("boss_row_label", text, unread));
    row.title = unread ? T("boss_unread") : "";
  }

  // ── 入口（どれもここへ）・AI の口 ───────────────────────────────────────────────────
  // 報告パネルを開くだけ（AI は走らせない＝runBoss を呼ばない）。via＝数える入口（row・robot・hash・key・notify）。見本の頁は null
  function openBoss(via) {
    if (disposed || !ready()) return false;
    if (open) {                                                              // 開いたまま［大きく］の後にロボを押した＝中央の列を戻して前へ
      if (state.roomWide) setRoomWide(false, { save: false });
      closeDrawers();
      panel.querySelector(".app-boss-back")?.focus({ preventScroll: true });
      return true;
    }
    if (state.roomWide) setRoomWide(false, { save: false });
    closeDrawers();
    onOpen?.();                                                              // 答えた後の自動移動の予約を取り消す（読んでいる裏で人を替えない）
    returnFocus = document.activeElement;
    open = true; opens += 1; lastVia = via; paintKey = ""; report = null;   // 前の回の提案は捨てる（この回の答えまでは最新のまとめ）
    shell.classList.add("boss-open");
    panel.hidden = false;
    document.documentElement.dataset.bossOpen = "1";
    for (const node of talk()) if (node) node.inert = true;
    if (Number.isFinite(brief?.at)) { seenAt = Math.max(seenAt ?? 0, brief.at); writeSeen(seenAt); }
    if (live && BOSS_VIA.includes(via)) postOpen(via);
    paint(); paintPanel();
    panel.querySelector(".app-boss-back")?.focus({ preventScroll: true });
    if (live || sample === "open") loadReport();
    return true;
  }
  function closeBoss() {
    if (!open) return false;
    open = false; paintKey = ""; reportSeq += 1;                            // 取り寄せ中の答えは、閉じた後に届いても使わない
    clearTimeout(reportTimer);
    panel.hidden = true;
    panel.replaceChildren();
    shell.classList.remove("boss-open");
    delete document.documentElement.dataset.bossOpen;
    for (const node of talk()) if (node) node.inert = false;
    paint();
    const back = returnFocus && returnFocus.isConnected && returnFocus !== document.body && !returnFocus.closest?.("[inert], [hidden]")
      ? returnFocus : null;
    returnFocus = null;
    (back || (!row.hidden ? row : null))?.focus({ preventScroll: true });
    return true;
  }
  // AI を走らせる唯一の口（［ボスに読ませる］だけが呼ぶ）。S2a には AI が無い＝サーバーへは何も送らない（S3c がここに POST /api/boss/run を入れる）
  function runBoss() {
    if (!open || !bossPanel(report || brief, [])?.ai.run) return false;
    runs += 1;
    const note = panel.querySelector(".app-boss-ai-note");
    if (note) note.textContent = T("boss_ai_none");
    return false;
  }

  row.addEventListener("click", () => { if (open) closeBoss(); else openBoss("row"); });
  function applyHash() {
    if (!live) return;
    const via = bossHash(location.hash);
    if (!via) return;
    history.replaceState(history.state, "", location.pathname + location.search);   // 同じリンクをもう一度押しても開く
    if (!openBoss(via)) pendingVia = via;                                          // まとめが届いたら開く
  }
  window.addEventListener("hashchange", applyHash);
  // キー b＝開閉・開いている間の Esc＝閉じる。入力欄・端末・変換中・押しっぱなし・覆う面（モーダル・シートなど）では効かない
  function onKey(event) {
    if (!open && !ready()) return;
    if (open && event.key === "Escape") {
      if (coveredBy(q) || editing(event.target)) return;                          // 開いている面（モーダル・シート）が先
      event.preventDefault(); event.stopImmediatePropagation();
      closeBoss();
      return;
    }
    const hit = keyFor(event.key, { meta: event.metaKey, ctrl: event.ctrlKey, alt: event.altKey });
    if (hit?.act !== "boss" || event.repeat || event.isComposing || event.keyCode === 229) return;
    if (editing(event.target) || editing(document.activeElement) || coveredBy(q)) return;
    event.preventDefault(); event.stopImmediatePropagation();
    if (open) closeBoss(); else openBoss("key");
  }
  window.addEventListener("keydown", onKey, true);

  // ── 報告パネル（中央の列を覆う・会話の列は下に残して inert）────────────────────────────
  function item(cls, name, meta, session) {
    const node = el(session ? "button" : "div", `app-boss-item ${cls}`);
    if (session) {
      node.type = "button";
      node.dataset.bossKey = `${cls}:${session}`;
      node.addEventListener("click", () => choose(session));
    }
    node.append(el("span", "app-boss-name", name || "—"), el("span", "app-boss-meta", meta));
    return node;
  }
  function section(key, title, n, rows) {
    const box = el("section", "app-boss-section");
    box.dataset.bossSection = key;
    const h = el("h3", "", title);
    h.append(el("span", "app-boss-n", n === null ? "—" : String(n)));
    box.append(h, ...rows);
    return box;
  }
  function proposals(list) {
    if (!list.length) return null;
    const box = el("div", "app-boss-props");
    box.append(el("p", "app-boss-props-tag", T("boss_props")));
    for (const p of list) {
      const line = el("p", "app-boss-prop", p.text);
      if (p.rec) line.append(el("span", "app-boss-rec", T("boss_rec")));
      box.append(line);
    }
    return box;
  }
  function paintPanel() {
    if (!open) return;
    if (hold.defer(paintPanel)) return;                                             // 押している間は描き直さない
    const view = bossPanel(report || brief, turnRows());
    if (!view) return;
    const links = panelLinks(view, state.all.map((m) => m.session));              // 行ごとに押した先（名簿の会話）
    const key = JSON.stringify([lang(), view, [...expanded], Boolean(report), links]);
    if (key === paintKey) return;                                                  // 同じ中身なら作り直さない（押せる先が変われば作り直す）
    paintKey = key;
    const focused = document.activeElement?.dataset?.bossKey || null;
    const oldBody = panel.querySelector(".app-boss-body");
    const scroll = oldBody ? oldBody.scrollTop : 0;
    const head = el("header", "app-boss-head");
    const title = el("h2", "", T("boss_panel"));
    title.id = "app-boss-title";
    const back = el("button", "app-boss-back", T("boss_back"));
    back.type = "button"; back.dataset.bossKey = "back";
    back.setAttribute("aria-label", T("boss_back_label"));
    back.addEventListener("click", () => closeBoss());
    head.append(title, el("span", "app-boss-at", view.at && clockOf(view.at) ? T("boss_at", clockOf(view.at)) : ""), back);
    const inner = el("div", "app-boss-inner");
    if (view.ai.run) {                                                              // AI を入れた人だけ（S2a のサーバーは出さない）
      const run = el("button", "app-boss-run", T("boss_run"));
      run.type = "button"; run.dataset.bossKey = "run";
      run.addEventListener("click", () => runBoss());
      inner.append(run, el("p", "app-boss-ai-note", ""));
    }
    if (view.prose.length) {
      const prose = el("div", "app-boss-prose");
      for (const sentence of view.prose) prose.append(el("p", "", sentence));
      inner.append(prose);
    }
    // あなたの番（並びは listGroups().turn のまま）
    const turn = view.turn.rows.map((m) => item("is-turn", m.name, m.line || "", m.session));
    if (!view.turn.count) turn.push(el("p", "app-boss-none", T("boss_none_turn")));
    if (view.turn.more) turn.push(el("p", "app-boss-more", T("boss_more", view.turn.more)));
    inner.append(section("turn", T("boss_turn"), view.turn.count, turn));
    // 止まった
    const stop = view.stopped.rows.map((s, i) => item("is-stopped", s.name,
      [ERR_KINDS.includes(s.k) ? T(`boss_err_${s.k}`) : "",
        Number.isFinite(s.agoSec) ? T("boss_stop_ago", ago(s.agoSec)) : ""].filter(Boolean).join(" · "),
      links.stopped[i]));
    if (view.stopped.count === 0) stop.push(el("p", "app-boss-none", T("boss_none_stopped")));   // 読めない（null）は「—」だけ
    if (view.stopped.more) stop.push(el("p", "app-boss-more", T("boss_more", view.stopped.more)));
    inner.append(section("stopped", T("boss_stopped"), view.stopped.count, stop));
    // 終わった（失敗 → 証拠なし → 証拠あり・各行の下に返事の提案＝拾えない返事は行ごと出さない）
    const fin = [];
    if (!view.finished.ok) fin.push(el("p", "app-boss-none", view.prose[0] || ""));
    else if (!view.finished.count) fin.push(el("p", "app-boss-none", T("boss_none_finished")));
    for (const cls of view.finished.classes) {
      const group = el("div", "app-boss-class");
      group.dataset.bossClass = cls.key;
      group.append(el("h4", "", `${T(`boss_cls_${cls.key}`)} ${cls.count}`));
      const rows = expanded.has(cls.key) ? cls.all : cls.rows;
      for (const [n, f] of rows.entries()) {
        const session = links.finished[cls.key][n];                                // cls.rows は cls.all の先頭＝同じ番号
        const meta = [T("boss_fin_ago", ago(agoSeconds(view.at, f.finishedAt))),
          cls.key === "noProof" && f.evidence ? T("boss_ev_earlier") : "", f.inRoster ? "" : T("boss_window_out")];
        const node = item("is-finished", f.name, meta.filter(Boolean).join(" · "), session);
        node.dataset.bossHead = f.sidHead || "";
        group.append(node);
        const props = proposals(f.proposals);
        if (props) group.append(props);
      }
      const more = Math.max(0, cls.count - rows.length);
      if (more && !expanded.has(cls.key) && cls.all.length > rows.length) {
        const unfold = el("button", "app-boss-more", T("boss_more_open", more));
        unfold.type = "button"; unfold.dataset.bossKey = `more:${cls.key}`;
        unfold.addEventListener("click", () => { expanded.add(cls.key); paintPanel(); });
        group.append(unfold);
      } else if (more) group.append(el("p", "app-boss-more", T("boss_more", more)));
      fin.push(group);
    }
    inner.append(section("finished", T("boss_finished"), view.finished.count, fin));
    // 枠と朝の報告の時刻（理由の 1 行）
    const quota = [];
    for (const [key, word] of [["claude", "boss_quota_claude"], ["codex", "boss_quota_codex"]]) {
      const qv = view.quota[key];
      if (!qv || !Number.isFinite(qv.pct)) continue;
      const parts = [T(word, qv.pct)];
      if (qv.resetsAt && clockOf(qv.resetsAt)) parts.push(T("boss_quota_reset", clockOf(qv.resetsAt)));
      if (qv.stale) parts.push(T("boss_quota_stale"));
      quota.push(el("p", "app-boss-quota-row", parts.join(" · ")));
    }
    if (!quota.length) quota.push(el("p", "app-boss-none", T("boss_quota_none")));
    inner.append(section("quota", T("boss_quota"), null, quota));
    if (view.schedule) inner.append(el("p", "app-boss-schedule", T("boss_schedule", view.schedule.am, view.schedule.amWhy || "")));
    const perm = permission();                                                      // 12/01: 通知を押して開く（live の頁だけ）
    if (perm === "default") {
      const allow = el("button", "app-boss-notify-allow", T("boss_notify_allow"));
      allow.type = "button";
      allow.addEventListener("click", askNotify);
      inner.append(el("p", "app-boss-schedule", T("boss_notify_ask")), allow);
    } else if (perm === "granted" || perm === "denied") {
      inner.append(el("p", "app-boss-schedule", T(perm === "granted" ? "boss_notify_on" : "boss_notify_denied")));
    }
    const body = el("div", "app-boss-body");
    body.append(inner);
    panel.replaceChildren(head, body);
    body.scrollTop = scroll;
    if (focused) panel.querySelector(`[data-boss-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
  }

  applyHash();                                                                     // 開いた時の #boss はまとめが届いたら開く
  if (live || sample) loadBrief();
  return {
    openBoss, closeBoss, runBoss,
    /** 部屋のボスのロボを押した（3D の主の部屋だけ・ui/app/office.js）＝開けたら true（使えないときは false＝人を選ぶ処理へ） */
    robot: () => openBoss("robot"),
    /** ロボを押せるか（使えるまとめがあるか）＝ポインタの形を変えるだけ */
    available: ready,
    /** 一覧・部屋・パネルの行で人を選んだ（本人の選択）＝パネルを閉じてその人の会話へ */
    close: () => closeBoss(),
    isOpen: () => open,
    /** 開いている間の報告をいま取り直す（30 秒の取り直しと同じ道・スモークが失敗の回を確かめる） */
    reload: () => { if (open) loadReport(); },
    render: () => { paint(); paintPanel(); drafts.render(); },
    applyHash,
    /** R143-S2b: 送信の成功フック（ui/app/composer.js の入力欄の submit が届いた後だけが呼ぶ）＝下書きを入れていたら数だけ */
    onSent: (sid, text) => drafts.onSent(sid, text),
    /** R143-S2b: 下書きをいま取り直す（30 秒の取り直しと同じ道・スモークが押している間の失効を確かめる） */
    reloadDrafts: () => { if (live || sample === "drafts") drafts.sync(ready()); },
    /** R143-S2b: ⚙「ボスの下書きを出す」を保存できた後＝切ったらすぐ枠を隠す（次の取り寄せを待たない・取り寄せ中の答えも捨てる）・
     *  入れたら取り直す（live の頁だけ＝固定時刻の見本とデモは ⚙ からは書かない） */
    setDrafts: (on) => { if (live) drafts.sync(on === true && ready()); },
    debug: () => ({ open, opens, runs, lastVia, seenAt, ready: ready(), at: brief?.at ?? null, sample, notified,
      proposals: report?.proposals ? Object.keys(report.proposals).length : 0, drafts: drafts.debug() }),
    dispose() {
      disposed = true;
      clearTimeout(timer); clearTimeout(reportTimer);
      drafts.dispose();
      hold.dispose();
      window.removeEventListener("hashchange", applyHash);
      window.removeEventListener("keydown", onKey, true);
      window.removeEventListener("storage", onStorage);
      if (open) closeBoss();
    },
  };
}
