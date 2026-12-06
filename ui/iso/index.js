// ── スタイル2: 紙色のHUD・3カラム ───────────────────────────────
// R95: 左=ゾーン・タスク ／ 中央=概況＋3Dステージ＋指示履歴 ／ 右=部署ボード。
// コストの子DOM・投函先IDは維持し、詳細は右から開く。
// 全ての数値は world（実データ）から。参考画像にある FUNDS 等の
// 実データが無い数値は出さない（嘘のメトリクス禁止＝プラン確定事項）。
import {
  STARVE_MIN, activityGloss, agoStr, buildWorld, deskViewWorld, labelDensityMax, summarizeWorld,
} from "/ui/core/world.js";
import { frozen, loop, now } from "/ui/platform/clock.js";
import { motionCadence } from "/ui/platform/motion_cadence.js";
import { createArrivals } from "/ui/platform/arrivals.js";
import { installProbe } from "/ui/platform/probe.js";
import { STYLES } from "/ui/platform/style.js";
import { init as initSend } from "/ui/hud/send.js";
import { deliveryChip, paintDeliveryChip } from "/ui/hud/delivery.js";
import { init as initSheet } from "/ui/hud/sheet.js";
import { init as initDialog } from "/ui/hud/dialog.js";
import { init as initAdmin } from "/ui/hud/admin.js";
import { init as initGauges, billingOf, fmtTok } from "/ui/hud/gauges.js";
import { init as initTray } from "/ui/hud/tray.js";
import { init as initModals } from "/ui/hud/modals.js";
import { init as initNullScene } from "/ui/hud/scene_null.js";
import { init as initDigest } from "/ui/hud/digest.js";
import { init as initGrowth } from "/ui/hud/growth.js";
import { init as initCustomize } from "/ui/hud/customize.js";
import { init as initHire } from "/ui/hud/hire.js";
import { init as initFirstRun } from "/ui/hud/firstrun.js";
import { initStream, privateBadge, privateStatus, streamOptions, streamSettings } from "/ui/hud/stream.js";
// R98-W1: 様式非依存の部分は ui/hud へ移した（shell=文言・ピン・ヘルプ／board=2階層と共通クローム／
// session=ポーリング・オフライン・深リンク・デモ）。ここに残るのは 3D と 3 カラムの固有部だけ。
import { applyStaticStrings, el, initHelp, initUsage, paintArrivalBadge } from "/ui/hud/shell.js";
import { ZONES, attnKeyFor, departmentBoard, mutedSessions, renderChrome, renderHistory, zoneLabel } from "/ui/hud/board.js";
import { init as initSession } from "/ui/hud/session.js";
import { IsoScene } from "./scene3d.js";
import { DEFAULT_SPEC } from "/ui/core/layout_specs.js";
import { T, lang, setLang } from "./strings.js";

export const STYLE = STYLES.ISO;

/**
 * 🎬デモモード（?demo=1）: /ui/demo/world.json を1回だけ読み、投函は行わない。
 * R97-C: 公開デモ（静的ホスト）はページ自体に `<meta name="office-demo" content="1">` を焼くので、
 * 素の URL を踏んだ人も必ずデモに入る（?demo=1 を付け忘れてライブ UI が空振りするのを構造的に防ぐ）。
 */
const DEMO = new URLSearchParams(
  typeof location === "undefined" ? "" : location.search).get("demo") === "1"
  || (typeof document !== "undefined"
    && document.querySelector('meta[name="office-demo"]')?.getAttribute("content") === "1");

// R85-2: 購入導線 PRODUCT_SITE は R84 全機能無料化で撤去（LPへの導線は README が担う）。

export async function mount(root) {
  root.replaceChildren();
  const query = new URLSearchParams(location.search);
  if (query.get("lab") === "motion") {
    const { mountMotionLab } = await import("./motion_lab.js");
    return mountMotionLab(root, query.get("scene"), query.get("name") ?? "agree");
  }
  // R67: ?t=固定（回帰スクショ）では全 transition を無効化＝入場フェード込みでも
  // golden ビット一致（監査で実証済みの方式）。通常時だけ動きが付く
  // R98-W1: HUD の CSS は .hud 接頭（ui/hud/hud.css・両様式共用）。ui-iso は 3D 固有の印として残す
  root.className = frozen ? "hud ui-iso no-anim" : "hud ui-iso";

  const shell = document.createElement("div");
  shell.className = "shell";
  shell.innerHTML = `
    <aside class="side glass">
      <button id="rail-toggle" class="rail-toggle" type="button" aria-expanded="false" aria-controls="agents"></button>
      <div class="brand">
        <span class="mark">🤖</span>
        <span class="txt"><b id="greet">AI Office</b><i id="brandoffice">…</i></span>
      </div>
      <nav class="zones" id="zones"></nav>
      <div class="card donutcard">
        <b class="cardtitle" id="title-tasks"></b>
        <div class="donutwrap">
          <svg id="donut" viewBox="0 0 100 100" aria-hidden="true"></svg>
          <div class="donutmid" id="donutmid"></div>
        </div>
        <div class="legend" id="donutlegend"></div>
      </div>
      <div class="spacer"></div>
      <div class="admin">
        <button class="abtn" id="btn-newproj" type="button"></button>
        <button class="abtn" id="btn-hire" type="button" hidden></button>
        <button class="abtn" id="btn-launch" type="button"></button>
        <button class="abtn" id="btn-pair" type="button"></button>
        <button class="abtn" id="btn-run" type="button"></button>
        <button class="abtn" id="btn-res" type="button"></button>
        <button class="abtn" id="btn-settings" type="button"></button>
      </div>
    </aside>
    <main class="main">
      <header class="head">
        <p class="sub" id="sub"></p>
        <div class="usage">
          <button id="usage-summary" type="button" aria-expanded="false" aria-controls="gauges"></button>
          <div class="gauges" id="gauges" hidden>
            <div class="gcard" id="gcredits" hidden>
              <b class="gtitle" id="gtitle-credits"></b>
              <div class="gbody" id="gcreditbody"></div>
            </div>
            <div class="gcard" id="gmoney" hidden>
              <b class="gtitle" id="gtitle-money"></b>
              <div class="gbody" id="gmoneybody"></div>
            </div>
          </div>
        </div>
        <i class="freshness" id="freshness" hidden></i>
        <button id="btn-help" class="abtn" type="button">?</button>
      </header>
      <section class="stage" id="stage">
        <div class="viewport" id="viewport"></div>
        <div class="labels" id="project-labels" aria-hidden="true"></div>
        <div class="labels" id="labels"></div>
        <div class="offbar" id="offbar" hidden></div>
        <div class="tray" id="attn" hidden></div>
        <button id="viewreset" class="abtn" type="button" hidden></button>
        <aside class="sheet" id="sheet" hidden>
          <header class="sheethead">
            <b id="sheetname"></b>
            <span class="sheettools">
              <button class="sheetterm" id="sheetarch" type="button">🎨</button>
              <button class="sheetterm sheetwide" id="sheetwide" type="button">⤢</button>
              <button class="sheetterm" id="sheetterm" type="button">🖥</button>
              <button class="sheetsnd" id="sheetsnd" type="button">🔇</button>
              <button class="sheetclose" id="sheetclose" type="button">✕</button>
            </span>
          </header>
          <p class="sheetact" id="sheetact"></p>
          <div class="sheetbody" id="sheetbody"></div>
          <div class="quickdock" id="quickdock"></div>
          <p class="sheettarget" id="sheettarget" hidden></p>
          <div class="compose" id="compose">
            <input id="composeinput" type="text" autocomplete="off">
          </div>
        </aside>
        <div class="toast" id="toast" hidden></div>
        <div class="modalwrap" id="modalwrap" hidden>
          <div class="modal" id="modal"></div>
          <button class="modalclose" id="modalclose" type="button" aria-label="閉じる">✕</button>
        </div>
      </section>
      <footer class="bottom">
        <div class="card histcard">
          <header class="histhead">
            <b class="cardtitle" id="title-hist"></b>
            <button class="hmore" type="button" aria-expanded="false" hidden></button>
          </header>
          <div class="hist" id="hist"></div>
        </div>
      </footer>
    </main>
    <aside class="rail">
      <div class="card agentscard">
        <b class="cardtitle" id="title-agents"></b>
        <div class="agents" id="agents"></div>
      </div>
    </aside>
  `;
  root.append(shell);
  const stream = streamOptions(location.search);
  shell._stream = stream;
  const broadcast = initStream({ root, shell, options: stream, T });
  applyStaticStrings(shell, T);

  const css = document.createElement("link");
  css.rel = "stylesheet";
  css.href = "/ui/hud/hud.css";
  await new Promise((res) => { css.onload = res; css.onerror = res; document.head.append(css); });

  // ヘッダーの枠ゲージ（ピン）と、その開閉。R98-W1 で ui/hud/shell.js へ
  const { paintPins } = initUsage({ shell, T });

  // R80-B6: WebGLが使えない環境（古いGPU・仮想マシン・リモートデスクトップ・ドライバ拒否）で
  // 以前は `new IsoScene()` の例外が mount() ごと落ち、boot.html が英語の行き止まりを出していた。
  // スマホPWAは同じ状況で「リスト表示へ自動退避」するのに、デスクトップだけ白画面という逆転。
  // ここでは **3Dだけを諦めて、操作面（部署ボード・❗トレイ・詳細シート・下部）は全部生かす**。
  // 分岐を増やさないため、失敗時は同じ形の「何もしないシーン」を差す（null object）。
  let scene3dOk = true;
  let scene;
  const openList = () => {
    root.classList.add("list-mode");
    shell.classList.add("rail-open");
    shell.querySelector("#rail-toggle").setAttribute("aria-expanded", "true");
    shell.querySelector("#agents").tabIndex = -1;
    shell.querySelector("#agents").focus();
  };
  try {
    scene = new IsoScene(shell.querySelector("#viewport"));
    // R90-U5: 配信は **balanced**（contain と cover の中間）。cover だとオフィスの
    // 角（ボス席・右の外部ベイ）がフレーム外へ切れる（実測）。contain だと 16:9 で
    // 上下が余る。配信は「全部見えること」が価値なので中間を採る。
    if (stream.enabled) scene.setViewScale(1, "balanced");
  } catch (err) {
    scene3dOk = false;
    console.warn("[iso] 3D unavailable — falling back to the list view", err);
    scene = initNullScene({ shell, T, openList });
  }
  const onResize = () => scene.resize();
  window.addEventListener("resize", onResize);

  let world = null;
  let built = null;
  let digest = null;
  let freshShown = -1;
  let arrivalTick = -1;
  const arrivals = createArrivals({ isolated: frozen || stream.enabled, demo: DEMO });
  shell._arrivals = arrivals;
  const firstrun = initFirstRun({ shell, T, scene, DEMO, enabled: scene3dOk && !stream.enabled });
  const freshEl = shell.querySelector("#freshness");
  const draw = (t) => {
    if (!built) return;
    const frame = digest?.frame(t);
    const source = frame?.world || built;
    const shown = scene.prepareWorld?.(source) || source;
    scene.update(shown, frame?.t ?? t);
    broadcast.paint(shown);
    if (scene3dOk) paintLabels(shell, scene, shown);
    firstrun.paint(t);
    if (!frozen && Math.floor(t) !== arrivalTick) {
      arrivalTick = Math.floor(t);
      for (const row of shell.querySelectorAll(".arow")) {
        paintArrivalBadge(row.querySelector(".arowhead"), arrivals.label(row.dataset.session), T);
      }
    }
    digest?.afterDraw?.();
    // R67: 「今更新された」の可視化。frozen では非表示＝golden 撮り直し不要
    const s = frozen ? null : session.dataAge(t);
    if (s !== null) {
      if (s !== freshShown) {
        freshShown = s;
        freshEl.textContent = T("updated_ago", s);
        freshEl.hidden = false;
      }
    }
  };
  const apply = (office) => {
    world = office;
    built = deskViewWorld(buildWorld(office));
    built.muted = mutedSessions(office);   // R128 #4: 消音の Bot（音＝customize の sounds・画面の通知＝tray で鳴らさない）
    arrivals.update(office);
    // 言語は office_json の lang が正本（サーバー設定に追随）。変わったら静的文言も貼り直す
    if (built.lang !== lang()) { setLang(built.lang); applyStaticStrings(shell, T); }
    session.markData();
    delivery.update(built);
    customize.update(built);
    hud.board = departmentBoard(office, built, T);
    gauges.start();   // 初回データ到着後に起動
    render(shell, built, hud);
    firstrun.update(built);
    session.applyHashOnce();
    growth.update();
    sheet.refreshGrowth();
    digest?.update();
    // frozen（?t=固定）だと loop は起動時の1回しか回らず、それはデータ到着前なので
    // 何も描かれない。データが来た時点でも必ず描く（実際にこれで空画面を踏んだ）。
    draw(now());
  };

  // HUD は mount ごとのインスタンス。最新の world と再描画を明示的に渡す。
  const getWorld = () => built;
  const repaint = () => { if (built) render(shell, built, hud); };
  const common = { shell, T, getWorld, render: repaint };
  const modals = initModals({ shell });
  const { modal, openModal, closeModal, mEl } = modals;
  const delivery = initSend({ ...common, DEMO, attnKeyFor });
  const growth = initGrowth({ ...common, getGrowth: () => world?.growth,
    showToast: delivery.showToast });
  shell._growth = growth;
  const dialog = initDialog({ T, el, modals });
  const sheet = initSheet({
    ...common, lang, DEMO, attnKeyFor, delivery, dialog,
    focusOn: (id) => scene.focusOn?.(id), focusOff: () => scene.focusOff?.(),
    getTemplates: () => admin.getTemplates(),
    openTemplateEditor: (text) => admin.openTemplateEditor(text),
    paintGrowth: growth.paintSheet,
    // customize は下で作る（クリック時にしか呼ばれないので束縛は間に合う）
    openCustomize: (a) => customize.openAccessories(a),
  });
  const { openCompose, jumpTerminal } = sheet;
  const tray = initTray({ ...common, el, attnKeyFor, delivery, sheet, modals, DEMO });
  const hud = { tray, sheet, board: [] };
  const setRailOpen = (open) => {
    shell.classList.toggle("rail-open", open);
    shell.querySelector("#rail-toggle").setAttribute("aria-expanded", String(open));
  };
  shell.querySelector("#rail-toggle").addEventListener("click", () => setRailOpen(!shell.classList.contains("rail-open")));
  shell.querySelector("#zones").addEventListener("click", (e) => {
    const row = e.target.closest(".zrow");
    if (!row) return;
    shell._zoneFilter = shell._zoneFilter === row.dataset.zone ? null : row.dataset.zone;
    setRailOpen(true);
    repaint();
    shell.querySelector(`.zrow[data-zone="${row.dataset.zone}"]`)?.focus();
  });
  shell.querySelector(".histcard").addEventListener("click", (e) => {
    if (!e.target.closest(".hmore")) return;
    shell.querySelector(".histcard").classList.toggle("expanded");
    repaint();
    shell.querySelector(".hmore")?.focus();
  });
  const openHelp = initHelp({ shell, T, modals,
    // ダイジェスト（留守中のまとめ）／リプレイ／配信が前面のときは開かない
    blocked: () => stream.enabled || shell.classList.contains("replay-active")
      || shell.querySelector("#digest-card")?.hidden === false });
  const onHudKey = (e) => {
    if (e.target.closest?.("input, textarea, select, [contenteditable=true]")) return;
    if (e.key === "?" && !e.metaKey && !e.ctrlKey && !e.altKey) { e.preventDefault(); openHelp(); }
    // ダイジェスト／リプレイが前面のときは Escape を背景の折り畳みで消費しない（前面の閉じる処理へ渡す・別モデルレビュー）。
    const overlayActive = shell.classList.contains("replay-active") || shell.querySelector("#digest-card")?.hidden === false;
    if (e.key === "Escape" && !overlayActive && shell.querySelector("#modalwrap").hidden && shell.querySelector("#sheet").hidden) {
      if (shell.querySelector(".histcard").classList.contains("expanded")) {
        e.stopImmediatePropagation(); shell.querySelector(".histcard").classList.remove("expanded"); repaint();
      } else if (shell.classList.contains("rail-open")) {
        e.stopImmediatePropagation(); setRailOpen(false); shell.querySelector("#rail-toggle").focus();
      }
    }
  };
  window.addEventListener("keydown", onHudKey, true);
  digest = initDigest({ ...common, DEMO, tray, showToast: delivery.showToast,
    enabled: !stream.enabled, canvas: scene3dOk ? scene.renderer.domElement : null,
    beforeOpen: () => { closeModal(); sheet.closeCompose(); }, restore: () => draw(now()) });
  shell._closeOverlays = () => digest?.close?.();
  shell.querySelector("#agents").addEventListener("click", (e) => {
    const row = e.target.closest(".arow");
    if (!row) return;
    const a = (built?.agents || []).find((x) => x.id === row.dataset.project);
    if (a) {
      setRailOpen(false);
      const member = hud.board.flatMap((group) => group.sessions)
        .find((item) => item.id === a.id && item.session === row.dataset.session);
      // 非代表も自身の会話・質問・宛先で開く（内訳の8件表示上限には依存しない）。
      if (member && member.session !== a.session) openCompose({ ...member, crew: 1, sessions: [] });
      else openCompose(a);
    }
  });
  shell.querySelector("#agents").addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target.matches(".arow")) {
      e.preventDefault();
      e.target.click();
    }
  });
  // R91: 名札クリックは会話（＝この人の様子）へ。見た目の変更はシートの🎨に移した
  //（本人指摘「名前をクリックしたらセッションのやり取りの項目が表示されて、
  //   このアバターをカスタマイズ、という感じの方がいい」）。
  shell.querySelector("#labels").addEventListener("click", (e) => {
    if (stream.enabled) return;
    const chip = e.target.closest(".lbl");
    if (!chip) return;
    const a = (built?.agents || []).find((x) => x.id === chip.dataset.project);
    if (a) openCompose(a);
  });
  shell.querySelector("#labels").addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target.matches(".lbl")) {
      e.preventDefault(); e.target.click();
    }
  });
  // 3Dステージのクリック: ボス＝「ボス指令」／ロボット＝そのプロジェクトのシート
  const viewportEl = shell.querySelector("#viewport");
  const viewReset = shell.querySelector("#viewreset");
  const markViewChanged = () => { viewReset.hidden = !scene3dOk || frozen || stream.enabled; };
  const resetView = () => { scene.viewReset?.(); viewReset.hidden = true; };
  viewReset.addEventListener("click", resetView);
  if (stream.enabled) viewportEl.addEventListener("pointerdown", () => scene.stopCinematic?.());
  const stagePoint = (e) => {
    const rect = viewportEl.getBoundingClientRect();
    return { x: e.clientX - rect.left, y: e.clientY - rect.top };
  };
  // R67: click は 250ms 遅延実行し、dblclick で取り消す（従来は dblclick の1打目で
  // シートが必ず開いてしまいターミナルジャンプと競合していた）
  let clickTimer = 0;
  viewportEl.addEventListener("click", (e) => {
    const { x, y } = stagePoint(e);
    clearTimeout(clickTimer);
    clickTimer = setTimeout(() => {
      if (stream.enabled || shell.classList.contains("replay-active")) return;
      const p2 = scene.projectBoss?.();
      if (p2 && Math.hypot(x - p2.left, y - p2.top) <= 52) {
        modal.replaceChildren(mEl("b", "mtitle", T("boss_title")),
          mEl("p", "mnote", T("boss_note")));
        for (const a of built?.agents || []) {
          const row = mEl("button", "mpick", "");
          row.type = "button";
          const dot = mEl("i", `sq-ish st-${a.state}`);
          row.append(dot, mEl("b", "", a.crew > 1 ? `${a.name} ×${a.crew}` : a.name),
            mEl("span", "", activityGloss(a, lang())));
          row.addEventListener("click", () => { closeModal(); openCompose(a); });
          modal.append(row);
        }
        openModal();
        return;
      }
      const id = scene.pickAgent?.(x, y);
      const a = id && (built?.agents || []).find((q) => q.id === id);
      if (a) { scene.greet?.(a.id); openCompose(a); }   // R80.8: 挨拶=スマホと同じ演出
    }, 250);
  });
  // R80.8: PCにもスマホと同じカメラ操作を（デザイン統一のユーザーFB）。
  // ホイール=ズーム（ポインタ位置ピボット）／ドラッグ=パン／空きダブルクリック=全景。
  viewportEl.addEventListener("wheel", (e) => {
    e.preventDefault();
    const { x, y } = stagePoint(e);
    scene.viewZoomBy?.(e.deltaY < 0 ? 1.12 : 1 / 1.12, x, y);
    markViewChanged();
  }, { passive: false });
  let dragFrom = null;
  let dragMoved = 0;
  viewportEl.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    dragFrom = { x: e.clientX, y: e.clientY };
    dragMoved = 0;
  });
  window.addEventListener("mousemove", (e) => {
    if (!dragFrom) return;
    const dx = e.clientX - dragFrom.x;
    const dy = e.clientY - dragFrom.y;
    dragMoved += Math.abs(dx) + Math.abs(dy);
    if (dragMoved > 5) { scene.viewPanBy?.(dx, dy); markViewChanged(); }
    dragFrom = { x: e.clientX, y: e.clientY };
  });
  window.addEventListener("mouseup", () => { dragFrom = null; });
  viewportEl.addEventListener("click", (e) => {
    // ドラッグ後の click はパン操作の残骸＝選択に化けさせない（capture で先取り）
    if (dragMoved > 5) { e.stopImmediatePropagation(); clearTimeout(clickTimer); }
  }, { capture: true });

  // R53: ロボをダブルクリック → そのセッションの実ターミナルを前面へ（見る→実物の輪）
  viewportEl.addEventListener("dblclick", (e) => {
    clearTimeout(clickTimer);                 // R67: シングルクリック側を無効化
    if (stream.enabled) { resetView(); return; }
    const { x, y } = stagePoint(e);
    const id = scene.pickAgent?.(x, y);
    const a = id && (built?.agents || []).find((q) => q.id === id);
    if (a && !a.external) jumpTerminal(a.session, a.name);
    else if (!a) resetView();
  });
  // ホバー: ロボット/ボスの上で cursor:pointer＋対応する足元チップを強調（60msスロットリング）
  let hoverLast = 0;
  viewportEl.addEventListener("mousemove", (e) => {
    const tNow = now() * 1000;
    if (tNow - hoverLast < 60) return;
    hoverLast = tNow;
    const { x, y } = stagePoint(e);
    const boss = scene.projectBoss?.();
    const overBoss = Boolean(boss && Math.hypot(x - boss.left, y - boss.top) <= 52);
    const id = overBoss ? null : scene.pickAgent?.(x, y);
    viewportEl.style.cursor = (overBoss || id) ? "pointer" : "";
    // R67: 直接 .hov を付けても毎フレームの paintLabels に消されて一度も見えていなかった
    // （実測）。描画状態 hoverId に記録し、paintLabels が毎フレーム反映する（wakeと同じ型）
    shell._fx.hoverId = id || null;
  });
  const customize = initCustomize({ shell, T, scene, DEMO, stream, modals,
    refresh: () => session.refresh(), showToast: delivery.showToast });
  const admin = initAdmin({
    demo: DEMO,
    // R97-C: デモはポーリングしない＝言語を切り替えたら、その場で現在の world を貼り直す必要がある。
    // 同梱 world は lang:"en" なので、そのまま貼り直すと apply() の中の setLang(built.lang) で
    // 選んだ言語が即座に戻る（別モデルレビューで再現）。選択中の言語を被せてから貼る。
    reapplyWorld: () => { if (world) apply({ ...world, lang: lang() }); },
    ...common, root, lang, setLang, modals, billingOf, fmtTok,
    showToast: delivery.showToast, applyStaticStrings: () => applyStaticStrings(shell, T),
    renderCustomizationSettings: customize.renderSettings,
    renderStreamSettings: () => streamSettings({ modal, mEl, T, showToast: delivery.showToast, replay: digest }),
  });
  const hire = initHire({ ...common, lang, DEMO: DEMO || stream.enabled, modals, arrivals,
    refresh: () => session.refresh(), showToast: delivery.showToast });
  const hireButton = shell.querySelector("#btn-hire");
  if (hireButton) hireButton.title = hireButton.textContent;
  // 描画側（paintLabels）が読む演出状態。純粋なworldに混ぜない。
  shell._fx = { wakeActive: delivery.wakeActive, stalled: delivery.isStalled, hoverId: null };

  // データの取り方（ポーリング・SSE・オフライン表示・#attn= 深リンク・🎬デモ）は ui/hud/session.js
  const session = initSession({ root, shell, T, DEMO, apply, tray, getWorld: () => world,
    blocked: () => stream.enabled,
    onOffline: () => { repaint(); sheet.refreshGrowth(); } });

  const gauges = initGauges({ ...common, lang, onPins: paintPins, demo: DEMO });

  if (DEMO) await session.loadDemo();

  // 描画ループ。frozen のときは1フレームだけ描いて止まる＝スクショが必ず同じ絵になる。
  const cadence = motionCadence(shell.querySelector("#viewport"));
  const stopLoop = loop((t, dt) => {
    if (frozen || !scene3dOk || cadence.due("room", scene, t, dt)) draw(t);
  });

  const uninstall = installProbe({
    style: STYLE,
    t: () => now(),
    // データ到着＋非同期アセット（都市パノラマ）確定まで ready にしない（golden の決定論）
    isReady: () => world !== null && scene.ready(),
    dumpWorld: () => summarizeWorld(world),
    inject: apply,                          // apply が描画まで済ませる
    stats: () => scene.stats(),             // drawCalls 等の性能ゲート用
    pollMs: () => session.intervalMs(),
    debug: {
      // テストのクリック照準（座標の暗算をしない掟）。契約外＝ui_contract は比較しない
      agentPoint: (id) => scene.projectAgent(id),
      bossPoint: () => scene.projectBoss(),
      // 間取りの実測用（R73）。床座標→画面座標＝候補地が本当に空床かをレンダに投影して確かめる
      worldPoint: (x, y, z) => scene.project(x, y, z),
      rig: (kind) => scene.rigDebug?.(kind),
      boss: () => scene.bossDebug?.(),
    },
  });
  return () => {
    session.dispose(); stopLoop(); cadence.dispose(); uninstall();
    window.removeEventListener("resize", onResize);
    window.removeEventListener("keydown", onHudKey, true);
    broadcast.dispose();
    hire.dispose(); firstrun.dispose(); customize.dispose();
    digest.dispose(); tray.dispose(); sheet.dispose(); delivery.dispose(); gauges.dispose();
    document.title = "AI Office";
    scene.dispose();
  };
}

/**
 * ガラスのフローティングラベル（参考画像2の署名）。3D座標をスクリーンへ投影して貼る。
 * 重なりは「先に下限（❗トレイの下端）を決めてから」上へ逃がして解消する。
 * clamp を解消の後に掛けると押し戻して再び重なる（実際に踏んだ）。
 */
function paintLabels(shell, scene, w) {
  const stream = shell._stream;
  const privacy = stream?.enabled && stream.privacy;
  if (!stream?.enabled) paintProjectSigns(shell, scene, w);
  // R67: 毎フレームの replaceChildren 全再生成をやめキー付き再利用へ。
  // 従来は mousemove が付けた .hov が1フレームで消され3Dホバーが一度も機能していなかった
  // （実測）。幅/高さ測定もテキスト変化時だけに（毎フレームの全chip getBoundingClientRect 削減）
  const host = shell.querySelector("#labels");
  const oldChips = new Map([...host.children].map((n) => [n.dataset.project, n]));
  const perZone = {};
  const placed = [];
  // R86-C: 名札の**下限**。従来はクランプが横方向だけで、重なり回避ループが下へしか逃がさない
  // ため、シートを開くとカメラズーム(focusOn)で足元が下がり、名札が下段カード(.bottom・z:6)の
  // 下に潜る／ステージ外へ切れる（実測: 11枚中7枚・「クリックしたらレイアウトが崩れる」の本体）。
  // R90 配備後の実測（22セッション）: 全員に名前を出すと中央で名札が団子になり、
  // 「誰がどれか」がむしろ読めない。13体以上では**名前を出すのは意味のある相手だけ**
  // （選択中・❗・📨・ホバー）にし、残りはバッジ1文字＋状態リングで足元に置く。
  // 全員表示の上限は画面幅で切り替える（1000px以上は12体、未満は6体）。
  const dense = w.agents.length > labelDensityMax(window.innerWidth);
  const hostTop = host.getBoundingClientRect().top;
  // R95: 下段カードはステージの外の行に戻した＝名札の床はステージ下端（配信は字幕帯のまま）
  const bottomBar = stream?.enabled ? shell.querySelector("#stream-subtitle") : null;
  const limitB = bottomBar
    ? bottomBar.getBoundingClientRect().top - hostTop - 3
    : host.clientHeight - 2;
  for (const a of w.agents) {
    const idx = (perZone[a.zone] = (perZone[a.zone] ?? -1) + 1);
    // R69: cap10撤廃＝11体目以降も名札を出す（差分更新化済みでコストは許容・実測14体で確認）
    const at = scene.labelAnchorFor(a, w, idx);
    if (!Number.isFinite(at.left) || !Number.isFinite(at.top)) continue;
    if (stream?.enabled && (at.left < 0 || at.left > host.clientWidth || at.top < 0 || at.top > limitB)) continue;
    let chip = oldChips.get(a.id);
    if (!chip) {
      chip = document.createElement("div");
      chip.dataset.project = a.id;
      if (!stream?.enabled) { chip.tabIndex = 0; chip.setAttribute("role", "button"); }
      const mono = document.createElement("i");
      mono.className = "mono";      // R80-A17: スマホのピン/チップと同じ「1文字＋状態リング」
      chip.append(mono, document.createElement("b"));
      host.append(chip);
    }
    oldChips.delete(a.id);
    const arrival = frozen || stream?.enabled || shell.classList.contains("replay-active")
      ? null : shell._arrivals?.label(a.session);
    const named = arrival || privacy || stream?.enabled && stream.large || !dense || a.attention || a.pending
      || a.id === shell._traySel || shell._fx?.hoverId === a.id;
    const cls = `lbl st-${a.state} zone-${a.zone}${a.attention ? " attn" : ""}` +
      (named ? " nm" : "") +
      (a.id === shell._traySel ? " sel" : "") +
      (shell._fx?.wakeActive?.(a.session) ? " wake" : "") +   // R53.2 動き出しハイライト
      (shell._fx?.hoverId === a.id ? " hov" : "");            // R67 3Dホバー（描画状態から反映）
    if (chip.className !== cls) chip.className = cls;
    const nameEl = chip.querySelector("b");
    if (privacy) chip.firstElementChild.textContent = privateBadge(a);
    const txt = privacy ? privateStatus(a, T) : (a.attention ? "❗" : a.pending ? "📨" : "") +
      (a.crew > 1 ? `${a.name} ×${a.crew}` : a.name);
    if (nameEl.textContent !== txt) {
      nameEl.textContent = txt;
      const monoEl = chip.firstElementChild;
      // R86-I: 「名前の頭1文字」は同一プロジェクトの並走セッションで全部同じになる
      // （実測: 9体中6体が「制」）。区別がつく末尾から作ったバッジを使う。
      if (monoEl) monoEl.textContent = privacy ? privateBadge(a) : a.badge || "?";
      chip.title = privacy ? `${privateBadge(a)} ${txt}` : a.crew > 1 ? `${a.name} ×${a.crew}` : a.name;
      chip.dataset.w = "";                                    // テキスト変化＝寸法キャッシュ無効化
    }
    if (!frozen) {
      if (paintArrivalBadge(chip, arrival, T)) chip.dataset.w = "";
      const value = stream?.enabled || shell.classList.contains("replay-active") ? null : shell._growth?.label(a);
      let level = chip.querySelector(".label-level");
      if (value && !level) {
        level = el("span", "label-level"); chip.append(level); chip.dataset.w = "";
      }
      if (value) {
        if (level.textContent !== value.level) { level.textContent = value.level; chip.dataset.w = ""; }
      } else if (level) { level.remove(); chip.dataset.w = ""; }
      chip.title = privacy ? `${privateBadge(a)} ${txt}`
        : [a.crew > 1 ? `${a.name} ×${a.crew}` : a.name, value?.text].filter(Boolean).join("\n");
    }
    if (!chip.dataset.w) {
      const r = chip.getBoundingClientRect();
      chip.dataset.w = String(r.width || 60);
      chip.dataset.h = String(r.height || 22);
    }
    const cw = parseFloat(chip.dataset.w) || 60;
    const ch = parseFloat(chip.dataset.h) || 22;
    // R62: 端の席（左壁のソファ等）で名札が画面外へはみ出して名前が切れるのを防ぐ。
    // チップは translateX(-50%) 基準なので、中心を [半幅, 幅-半幅] へ丸める
    const half = cw / 2;
    const maxL = host.clientWidth - half - 2;
    const left = maxL > half + 2
      ? Math.min(Math.max(at.left, half + 2), maxL) : at.left;
    // 足元チップ同士の軽い重なりだけ逃がす（頭上スタックの塔は作らない）。
    // R86-C: **下限を先に決めてから**衝突解決する。解消の後にクランプを掛けると全員が
    // 下限へ押し戻されて重なる（実測: 潜り4枚が重なり10ペアに化けた。この関数の掟どおり）。
    // 下限に当たった後は上へ逃がし、一度上へ逃げたら下へ戻さない（戻すと2値間で振動する）。
    const hardB = limitB > ch + 4 ? limitB - ch : Infinity;
    let top = Math.max(2, Math.min(at.top + 6, hardB));
    let up = false;
    const box = () => ({ l: left - half, r: left + half, t: top, b: top + ch });
    for (let guard = 0; guard < 8; guard++) {
      const me = box();
      const hit = placed.find((q) =>
        me.l < q.r + 4 && me.r > q.l - 4 && me.t < q.b + 3 && me.b > q.t - 3);
      if (!hit) break;
      if (!up && hit.b + 3 <= hardB) top = hit.b + 3;
      else { up = true; top = Math.max(2, hit.t - ch - 3); }
    }
    const leftPx = `${left}px`;
    const topPx = `${top}px`;
    if (chip.style.left !== leftPx) chip.style.left = leftPx;
    if (chip.style.top !== topPx) chip.style.top = topPx;
    placed.push(box());
  }
  for (const leftover of oldChips.values()) leftover.remove();
}

/** Project names stay in HTML; the wooden boards contain no rasterized text. */
function paintProjectSigns(shell, scene, world) {
  const host = shell.querySelector("#project-labels");
  if (!host || typeof scene.project !== "function") return;
  const old = new Map([...host.children].map((n) => [Number(n.dataset.pod), n]));
  const projects = new Map();
  for (const a of world.agents) {
    const seat = world.seats.get(a.id);
    if (seat === undefined) continue;
    const pod = Math.floor(seat / DEFAULT_SPEC.desks.seatsPerPod);
    if (!projects.has(pod)) projects.set(pod, new Map());
    projects.get(pod).set(a.projectKey || a.id, a.projectName || a.name);
  }
  for (const anchor of scene.projectSignAnchors()) {
    const names = projects.get(anchor.pod);
    if (!names) continue;
    const p = scene.project(anchor.x, anchor.y, anchor.z);
    if (!Number.isFinite(p.left) || !Number.isFinite(p.top)) continue;
    let label = old.get(anchor.pod);
    if (!label) {
      label = document.createElement("span"); label.className = "island-label";
      label.dataset.pod = String(anchor.pod); host.append(label);
    }
    old.delete(anchor.pod);
    // R90: 島の看板は「その島に何のプロジェクトが座っているか」を示すもの。
    // 1プロジェクト1セッションだと、その人の名札が同じ文字を出しているので**二重に読める**
    // （デモGIFで実際に「Release Checks」が名札と看板の2箇所に出た）。
    // 島に複数プロジェクトが混ざっているときだけ看板を出す＝看板が意味を持つときだけ描く。
    if (names.size < 2) { label.remove(); continue; }
    const title = [...names.values()].join(" · ");
    if (label.textContent !== title) label.textContent = title;
    label.style.left = `${p.left}px`; label.style.top = `${p.top}px`;
  }
  for (const node of old.values()) node.remove();
}

/** 3 カラム固有の描画（ゾーン概況・右レールの部署→セッション・下段）。共通部は ui/hud/board.js。 */
function render(shell, w, { tray, sheet, board }) {
  const z = w.counts;
  renderChrome(shell, w, T, tray);           // ▶文言・❗トレイ（shell._traySel は paintLabels が読む）・オフィス名

  // ── 左: ゾーン概況 ─────────────────────────────────────────
  const zones = shell.querySelector("#zones");
  zones.replaceChildren();
  for (const key of ZONES) {
    const row = el("button", `zrow z-${key}${shell._zoneFilter === key ? " on" : ""}`);
    row.type = "button"; row.dataset.zone = key;
    row.setAttribute("aria-pressed", String(shell._zoneFilter === key));
    row.append(el("i", "zdot"), el("span", "zlabel", zoneLabel(T, key)),
      el("b", "zcount", String(z[key] ?? 0)));
    zones.append(row);
  }

  // ── 右: 部署→セッション。既存行を再利用し、クリック中のdetachを避ける ──
  const agents = shell.querySelector("#agents");
  const selectedId = sheet.selectedId();
  const oldGroups = new Map([...agents.querySelectorAll(".department")]
    .map((n) => [n._groupKey, n]));
  const oldRows = new Map([...agents.querySelectorAll(".arow")]
    .map((n) => [`${n.dataset.project}/${n.dataset.session}`, n]));
  const setText = (node, text) => {
    if (node.textContent !== text) { node.textContent = text; return true; }
    return false;
  };
  let groupCursor = agents.firstElementChild;
  const visibleBoard = shell._zoneFilter
    ? board.map((group) => ({ ...group, sessions: group.sessions.filter((a) => a.zone === shell._zoneFilter) }))
      .filter((group) => group.sessions.length)
    : board;
  for (const group of visibleBoard) {
    let department = oldGroups.get(group.key);
    if (!department) {
      department = el("section", "department");
      department._groupKey = group.key; // cwdはDOM属性や表示へ搬送しない
      const head = el("div", "department-head");
      head.append(el("span", "vendors"), el("b", "department-name"),
        el("span", "department-state"), el("span", "department-count"));
      department.append(head, el("div", "department-sessions"));
    }
    oldGroups.delete(group.key);
    if (groupCursor === department) groupCursor = groupCursor.nextElementSibling;
    else agents.insertBefore(department, groupCursor);
    const state = group.sessions.some((a) => a.attention) ? "attention"
      : group.sessions.some((a) => a.state === "working") ? "working"
      : group.sessions.every((a) => a.state === "resting") ? "resting" : "waiting";
    department.className = `department st-${state}`;
    setText(department.querySelector(".department-name"), group.name);
    department.querySelector(".department-name").title = group.name;
    setText(department.querySelector(".department-state"), T(`board_${state}`));
    setText(department.querySelector(".department-count"), T("board_count", group.sessions.length));
    const vendors = department.querySelector(".vendors");
    const vendorList = [...new Set(group.sessions.map((a) => a.vendor))];
    if (vendors.dataset.vendors !== vendorList.join(",")) {
      vendors.replaceChildren(...vendorList.map((vendor) => {
        const dot = el("i", `vendor-dot vendor-${vendor}`);
        dot.title = T(`board_vendor_${vendor}`);
        dot.setAttribute("aria-label", dot.title);
        return dot;
      }));
      vendors.dataset.vendors = vendorList.join(",");
    }
    const host = department.querySelector(".department-sessions");
    let cursor = host.firstElementChild;
    for (const a of group.sessions) {
      const key = `${a.id}/${a.session}`;
      let row = oldRows.get(key);
      const isNew = !row;
      if (!row) {
        row = el("div", "arow");
        row.tabIndex = 0;
        row.setAttribute("role", "button");
        const head = el("div", "arowhead");
        head.append(el("i", "adot"), el("b", "aname"), el("span", "acrew"));
        const act = el("div", "aact");
        act.append(el("span", "atext"));
        const prog = el("div", "aprog");
        const track = el("div", "abar");
        track.append(el("i", "afill"));
        prog.append(track, el("span", "apct"));
        row.append(head, act, el("i", "aage"), el("span", "alevel"), prog,
          deliveryChip({ T, agent: a, aliases: true, quietLive: true }));
      }
      oldRows.delete(key);
      if (cursor === row) cursor = cursor.nextElementSibling;
      else host.insertBefore(row, cursor);
      row.dataset.session = a.session;
      row.dataset.project = a.id;
      row.dataset.zone = a.zone;
      if (!frozen) paintArrivalBadge(row.querySelector(".arowhead"), shell._arrivals?.label(a.session), T);
      const cls = `arow st-${a.state} zone-${a.zone}${a.id === selectedId ? " sel" : ""}`;
      if (row.className.replace(" fresh", "") !== cls) row.className = cls;
      let changed = setText(row.querySelector(".aname"), a.name || "?");
      row.title = [a.name, a.detail, T(`board_${a.attention ? "attention" : a.state === "working"
        ? "working" : a.state === "resting" ? "resting" : "waiting"}`)].filter(Boolean).join(" · ");
      if (!frozen) {
        const value = shell._growth?.label(a);
        if (value) row.title += `\n${value.text}`;
      }
      row.querySelector(".acrew").hidden = true; // 件数は親のプロジェクト行へ集約
      paintDeliveryChip(row.querySelector(".dstate"), { T, agent: a, aliases: true, quietLive: true,
        offline: Boolean(shell.closest(".offline")),
        stalled: shell._fx?.stalled?.(a.session) });
      const act = row.querySelector(".aact");
      act.className = "aact" + (a.attention && a.approvalMin >= STARVE_MIN ? " starve" : "");
      // b4-mac: 権限モード（plan・編集は自動・確認なし…）を「いま」の後ろに（default は出さない・スマホの端末の見出しと同じ語）
      const pw = a.permMode && a.permMode !== "default" ? T("perm_mode", a.permMode) : "";
      changed = setText(act.querySelector(".atext"), (a.detail || T("board_no_detail")) + (pw ? ` · ${pw}` : "")) || changed;
      setText(row.querySelector(".aage"), agoStr(a.age, w.lang));
      setText(row.querySelector(".alevel"), T("board_level", a.level ?? "—"));
      const c = a.work?.counts || {};
      const done = Number(c.completed) || 0;
      const total = done + (Number(c.in_progress ?? c.inProgress) || 0) + (Number(c.pending) || 0);
      const prog = row.querySelector(".aprog");
      prog.hidden = !(total > 0);
      if (total > 0) {
        prog.querySelector(".afill").style.width = `${Math.round(done / total * 100)}%`;
        setText(prog.querySelector(".apct"), `${done}/${total}`);
      }
      if (changed && !isNew && !frozen) {
        row.classList.add("fresh");
        setTimeout(() => row.classList.remove("fresh"), 120);
      }
    }
  }
  for (const leftover of oldRows.values()) leftover.remove();
  for (const leftover of oldGroups.values()) leftover.remove();
  // ── 下段: タスクのドーナツ＋指示履歴 ──────────────────────────
  // R86-I: タスクが1件も無いときドーナツは「0のリング」＝永久に空のパネルになる
  // （実測: どのセッションもタスク管理ツールを使っておらず常に 0/0/0 だった）。
  // 空のときは実データで作った「今日のオフィス」に差し替える＝死んだ面積を作らない。
  renderBottomLeft(shell, w);
  // R67: 4件目は全解像度でカード高さから完全にはみ出て不可視だった（実測）＝
  // 見える3件＋「他N件」注記に正直化
  const expanded = shell.querySelector(".histcard").classList.contains("expanded");
  renderHistory(shell, w, T, { limit: expanded ? 12 : 3 });
  const more = shell.querySelector(".hmore");
  more.hidden = (w.history || []).length <= 3;
  more.textContent = T(expanded ? "hist_less" : "hist_more", (w.history || []).length - 3);
  more.setAttribute("aria-expanded", String(expanded));
}

/** 左下カード: タスクがあればドーナツ、無ければ「今日のオフィス」。 */
function renderBottomLeft(shell, w) {
  const t = w.tasks || { pending: 0, inProgress: 0, completed: 0 };
  const total = (t.pending || 0) + (t.inProgress || 0) + (t.completed || 0);
  const donutWrap = shell.querySelector(".donutwrap");
  const legend = shell.querySelector("#donutlegend");
  let digest = shell.querySelector("#todaycard");
  if (total > 0) {
    donutWrap.hidden = false;
    legend.hidden = false;
    if (digest) digest.hidden = true;
    shell.querySelector("#title-tasks").textContent = T("card_tasks");
    renderDonut(shell, t);
    return;
  }
  donutWrap.hidden = true;
  legend.hidden = true;
  shell.querySelector("#title-tasks").textContent = T("card_today");
  if (!digest) {
    digest = el("div", "todaycard");
    digest.id = "todaycard";
    shell.querySelector(".donutcard").append(digest);
  }
  digest.hidden = false;
  const rows = [
    ["", T("today_sent"), String(w.today?.sent ?? 0) + T("unit_items")],
    ["", T("today_answered"), String(w.today?.answered ?? 0) + T("unit_items")],
  ];
  digest.replaceChildren();
  for (const [icon, label, value] of rows) {
    const row = el("div", "trow");
    row.append(el("i", "ticon", icon), el("span", "tlabel", label), el("b", "tval", value));
    digest.append(row);
  }
  const ago = w.today?.lastSentAgo;
  digest.append(el("div", "tnote", ago == null ? T("today_none") : T("today_last", agoStr(ago, w.lang))));
}

/** タスクのドーナツ（SVG・実データのみ・アニメ無し＝golden を揺らさない）。 */
function renderDonut(shell, tasks) {
  const svg = shell.querySelector("#donut");
  const total = tasks.pending + tasks.inProgress + tasks.completed;
  const C = 2 * Math.PI * 40;
  const segs = [
    ["var(--iso-accent)", tasks.completed],
    ["var(--iso-warn)", tasks.inProgress],
    ["var(--iso-rest)", tasks.pending],
  ];
  let acc = 0;
  svg.replaceChildren();
  const ns = "http://www.w3.org/2000/svg";
  for (const [color, value] of segs) {
    // タスク0件のときは「未着手」色の1周＝空のドーナツとして描く
    const frac = total ? value / total : (color === "var(--iso-rest)" ? 1 : 0);
    const c = document.createElementNS(ns, "circle");
    c.setAttribute("cx", "50"); c.setAttribute("cy", "50"); c.setAttribute("r", "40");
    c.setAttribute("fill", "none");
    c.setAttribute("stroke", color);
    c.setAttribute("stroke-width", "13");
    c.setAttribute("stroke-dasharray", `${frac * C} ${C}`);
    c.setAttribute("stroke-dashoffset", String(-acc * C));
    c.setAttribute("transform", "rotate(-90 50 50)");
    svg.append(c);
    acc += frac;
  }
  shell.querySelector("#donutmid").textContent = String(total);
  const legend = shell.querySelector("#donutlegend");
  legend.replaceChildren();
  for (const [label, value, color] of [
    [T("leg_done"), tasks.completed, "var(--iso-accent)"],
    [T("leg_prog"), tasks.inProgress, "var(--iso-warn)"],
    [T("leg_todo"), tasks.pending, "var(--iso-rest)"],
  ]) {
    const row = el("div", "lrow");
    const dot = el("i", "ldot");
    dot.style.background = color;
    row.append(dot, el("span", "", label), el("b", "", String(value)));
    legend.append(row);
  }
}
