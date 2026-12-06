// 左の一覧と部屋の人の一覧に、同じセッションの並びと選択を反映する。
import { syncProjectMark } from "/ui/hud/project_mark.js";
import { listGroups } from "/ui/core/listgroups.js";
import { waitMinutes } from "/ui/core/kind.js";
import { agoStr } from "/ui/core/world.js";
import { frozen } from "/ui/platform/clock.js";
import { el } from "/ui/hud/shell.js";
import { lang } from "/ui/hud/strings.js";

export function createLists({ shell, q, T, DEMO, state, office, choose, admin, showToast, line, toolBadge, statusClass, stateWord }) {
  let hovered = null;
  // 待たせている行は「最後に動いた時刻」ではなく待ち始めた時刻で言う（同じ行の「質問 · 1分」と食い違わない）
  const rowAgo = (m) => agoStr(m.attention ? waitMinutes(m) * 60 : Math.max(0, Number(m.age) || 0), lang());
  // 行は session ごとに 1 つの節を使い回す＝再取得のたびに作り直すとフォーカスと押しかけのクリックが失われる。
  const sidebarRows = new Map(), peopleRows = new Map(), groupCache = new Map();
  const collapsed = new Set(), collapsedKey = "aioffice.app.collapsed";
  if (!frozen && !DEMO) {
    try {
      const saved = JSON.parse(localStorage.getItem(collapsedKey));
      if (Array.isArray(saved)) for (const key of saved) if (typeof key === "string") collapsed.add(key);
    } catch { /* 端末に保存できないときも開閉できる。 */ }
  }
  let projectFilter = null, turnOpen = true, folderId = 0;
  function setHovered(id) {
    if (hovered === id) return;
    for (const cache of [sidebarRows, peopleRows]) {
      cache.get(hovered)?.classList.remove("is-hovered");
      cache.get(id)?.classList.add("is-hovered");
    }
    hovered = id;
    office.setHovered(id);
  }
  function fillRow(b, m, people) {
    const cls = `app-session-row ${statusClass(m)}${state.selected === m.session ? " is-selected" : ""}${hovered === m.session ? " is-hovered" : ""}`;
    if (b.className !== cls) b.className = cls;
    b.setAttribute("aria-current", state.selected === m.session ? "true" : "false");
    const { dot, time, name, vendor, said } = b._parts;
    const number = people ? "" : String(state.turnNumbers.get(m.session) || "");
    if (dot.textContent !== number) dot.textContent = number;
    dot.setAttribute("aria-label", [number, stateWord(m)].filter(Boolean).join(" "));
    if (name.textContent !== m.name) name.textContent = m.name;
    if (!people) vendor.textContent = toolBadge(m, true);
    const text = line(m);
    if (said.textContent !== text) said.textContent = text;
    const ago = rowAgo(m);
    if (time.textContent !== ago) time.textContent = ago;
  }
  function syncChildren(host, nodes) {
    if (host.children.length === nodes.length && nodes.every((n, i) => host.children[i] === n)) return;
    const keep = new Set(nodes);
    for (const child of Array.from(host.children)) if (!keep.has(child)) child.remove();
    let next = host.firstElementChild;
    for (const node of nodes) {
      if (node === next) next = next.nextElementSibling;
      else host.insertBefore(node, next);
    }
  }
  function syncRows(host, list, people = false) {
    const cache = people ? peopleRows : sidebarRows;
    const nodes = list.map((m) => {
      let b = cache.get(m.session);
      if (!b) {
        b = el("button", ""); b.type = "button"; b.dataset.appSession = m.session;
        const copy = el("span", "app-row-copy"), dot = el("span", "app-row-dot"), time = el("span", "app-row-time");
        const name = el("span", "app-row-name"), vendor = el("span", "app-row-vendor"), said = el("span", "app-row-line");
        if (people) copy.append(name, said);
        else {
          const heading = el("span", "app-row-heading");
          heading.append(name, vendor); copy.append(heading, said);
        }
        b.append(dot, copy, time);
        b._parts = { dot, time, name, vendor, said };
        b.addEventListener("pointerenter", (event) => { if (event.pointerType === "mouse") setHovered(b.dataset.appSession); });
        b.addEventListener("pointerleave", (event) => { if (event.pointerType === "mouse" && hovered === b.dataset.appSession) setHovered(null); });
        // R135: 一覧で人を選ぶ＝その人の会話へ（部屋を大きく開いていたら戻す）。部屋のロボを押すのは見渡したまま選ぶだけ
        b.addEventListener("click", () => choose(b.dataset.appSession));
        cache.set(m.session, b);
      }
      fillRow(b, m, people);
      return b;
    });
    syncChildren(host, nodes);
  }

  function filterButton(key) {
    const button = el("button", "");
    button.type = "button";
    button.addEventListener("click", () => { projectFilter = key; paintLists(); });
    return button;
  }
  function legendButton(key) {
    const button = el("button", "app-island-button");
    button.type = "button";
    button.dataset.project = key;
    const initial = el("span", "app-project-initial"), name = el("span", "app-island-name"), count = el("span", "app-island-count");
    initial.setAttribute("aria-hidden", "true");
    button.append(initial, name, count);
    button.addEventListener("click", () => { projectFilter = projectFilter === key ? null : key; paintLists(); });
    return { button, initial, name, count };
  }
  const allFilter = filterButton(null);
  function createFolder(key) {
    const section = el("section", "app-project-group app-folder"), head = el("h2", "");
    const tab = el("button", "app-folder-tab"), info = el("span", "app-folder-info");
    const label = el("span", "app-folder-label"), initial = el("span", "app-project-initial");
    const name = el("span", "app-folder-name"), counts = el("span", "app-folder-counts");
    const chevron = el("span", "app-folder-chevron"), body = el("div", "");
    tab.type = "button";
    body.id = `app-folder-${++folderId}`;
    initial.setAttribute("aria-hidden", "true");
    chevron.setAttribute("aria-hidden", "true");
    label.append(initial, name); info.append(label, counts); tab.append(info, chevron);
    head.append(tab); section.append(head, body);
    tab.addEventListener("click", () => {
      if (tab.hasAttribute("data-turn-session")) {
        if (q("#app-attention-list").hidden) {
          turnOpen = true;
          paintLists();
        }
        const row = sidebarRows.get(tab.dataset.turnSession);
        row.focus({ preventScroll: true });
        row.scrollIntoView({ block: "nearest", inline: "nearest" });
        return;
      }
      if (q("#app-search").value.trim()) return;
      if (collapsed.has(key)) collapsed.delete(key); else collapsed.add(key);
      if (!frozen && !DEMO) {
        try { localStorage.setItem(collapsedKey, JSON.stringify([...collapsed])); } catch { /* 保存は任意。 */ }
      }
      paintLists();
    });
    return { section, tab, initial, name, counts, body, filter: filterButton(key), legend: legendButton(key) };
  }

  const turnTab = q("#app-turn-tab");
  // 待ちが出たとき、このブラウザで一度だけ案内する。Offer notifications once per browser when a turn is waiting.
  const seenKey = "aioffice.app.notifyHintSeen";
  const hint = el("p", "app-notify-hint"), hintText = el("span"), enable = el("button");
  enable.type = "button";
  hint.hidden = true;
  hint.append(hintText, enable);
  q("#app-attention-list").before(hint);
  let seen = false;
  enable.addEventListener("click", async () => {
    hint.hidden = true;
    try {
      if (!await admin.setNotifications(true)) showToast(T("app_notify_denied"), false);
    } catch (err) { showToast(err.message, false); }
  });
  function paintNotifyHint(waiting) {
    if (DEMO || frozen || typeof Notification === "undefined") return;
    if (!waiting || admin.notificationsOn()) { hint.hidden = true; return; }
    if (hint.hidden) {
      if (seen) return;
      try {
        if (localStorage.getItem(seenKey) === "1") { seen = true; return; }
        localStorage.setItem(seenKey, "1");
      } catch { /* 保存できない間はこの画面で一度だけ出す。Show once per mount if storage is unavailable. */ }
      seen = true;
      hint.hidden = false;
    }
    hintText.textContent = T("app_notify_hint");
    enable.textContent = T("app_notify_on");
    enable.setAttribute("aria-label", T("set_notify") + " " + enable.textContent);
  }
  turnTab.addEventListener("click", () => {
    if (turnTab.getAttribute("aria-disabled") === "true") return;
    turnOpen = !turnOpen;
    paintLists();
  });
  function paintLists() {
    const focused = document.activeElement;
    const search = q("#app-search").value.trim();
    const keys = new Set(state.catalog.groups.map((g) => g.key));
    if (!keys.has(projectFilter)) projectFilter = null;
    for (const key of groupCache.keys()) if (!keys.has(key)) groupCache.delete(key);
    const filters = q("#app-project-filters"), buttons = [allFilter];
    filters.hidden = keys.size < 6 && projectFilter === null;
    allFilter.textContent = T("app_all_projects");
    allFilter.setAttribute("aria-pressed", String(projectFilter === null));
    const legend = q("#app-room-legend"), chips = [];
    for (const { key, name, initial, counts } of state.catalog.groups) {
      if (!groupCache.has(key)) groupCache.set(key, createFolder(key));
      const chip = groupCache.get(key).legend;
      syncProjectMark(chip.initial, office.projectBadge(key));
      chip.initial.textContent = initial; chip.name.textContent = name;
      chip.count.textContent = T("app_island_count", counts.waiting + counts.working + counts.idle);
      chip.button.title = name; chip.button.setAttribute("aria-pressed", String(key === projectFilter));
      chips.push(chip.button);
      if (filters.hidden) continue;
      const button = groupCache.get(key).filter;
      button.textContent = name; button.title = name;
      button.setAttribute("aria-pressed", String(key === projectFilter));
      buttons.push(button);
    }
    syncChildren(filters, filters.hidden ? [] : buttons);
    syncChildren(legend, chips);
    legend.hidden = !chips.length;
    office.setProjectFilter(projectFilter);

    const { turn, groups } = search || collapsed.size ? listGroups(state.all, collapsed, search) : state.catalog;
    const waiting = projectFilter === null ? turn : turn.filter((m) => m.projectKey === projectFilter);
    state.turnShown = waiting.map((m) => m.session);   // R142-S1-A1a: J／K と「次の番へ」は一覧に出している番の行だけ（並べ直さない）
    const turnSection = q(".app-your-turn"), turnList = q("#app-attention-list");
    turnSection.hidden = !waiting.length && Boolean(search || projectFilter);
    turnSection.classList.toggle("is-empty", !waiting.length);
    q("#app-your-count").textContent = String(waiting.length);
    turnList.hidden = !waiting.length || (!search && !turnOpen);
    turnTab.setAttribute("aria-expanded", String(!turnList.hidden));
    turnTab.setAttribute("aria-disabled", String(Boolean(search) || !waiting.length));
    turnTab.title = search ? T("app_search_expanded") : "";
    syncRows(turnList, waiting);
    paintNotifyHint(waiting.length && !turnList.hidden && !q("#app-sidebar").inert);

    const projects = q("#app-projects"), sections = [];
    for (const group of groups) {
      if (projectFilter !== null && group.key !== projectFilter) continue;
      const g = groupCache.get(group.key);
      g.name.textContent = group.name;
      syncProjectMark(g.initial, office.projectBadge(group.key));
      g.initial.textContent = group.initial;
      g.counts.textContent = Object.entries(group.counts).filter(([, n]) => n)
        .map(([state, n]) => T(`app_count_${state}`, n)).join(" · ");
      const turnOnly = group.turnSession !== null;
      g.section.classList.toggle("is-turn-link", turnOnly);
      if (turnOnly) {
        g.tab.dataset.turnSession = group.turnSession;
        g.tab.title = T("app_focus_turn", group.name);
        g.tab.setAttribute("aria-controls", turnList.id);
        g.tab.removeAttribute("aria-expanded");
        g.tab.removeAttribute("aria-disabled");
      } else {
        delete g.tab.dataset.turnSession;
        g.tab.title = search ? `${group.name} · ${T("app_search_expanded")}` : group.name;
        g.tab.setAttribute("aria-controls", g.body.id);
        g.tab.setAttribute("aria-expanded", String(group.open));
        g.tab.setAttribute("aria-disabled", String(Boolean(search)));
      }
      g.body.hidden = !group.open;
      syncRows(g.body, group.rows);
      sections.push(g.section);
    }
    if (!sections.length) {
      const empty = projects.querySelector(":scope > .app-empty") || el("p", "app-empty");
      empty.textContent = T(search ? "app_no_matches" : "app_no_sessions");
      sections.push(empty);
    }
    syncChildren(projects, sections);
    const rank = (a) => a.attention ? 0 : a.state === "working" ? 1 : 2;
    const people = [...state.all].sort((a, b) => rank(a) - rank(b));
    syncRows(q("#app-people"), people, true);
    // 行が「あなたの番」と枠をまたいだ場合も、同じボタンにフォーカスを戻す。
    if (focused !== document.activeElement && focused?.isConnected && focused.getClientRects().length) focused.focus({ preventScroll: true });
  }

  function pruneRows(bySession) {
    if (hovered && !bySession.has(hovered)) setHovered(null);
    for (const cache of [sidebarRows, peopleRows]) {
      for (const sid of cache.keys()) if (!bySession.has(sid)) cache.delete(sid);
    }
  }

  function bindSearch() {
    q("#app-search").addEventListener("input", paintLists);
    // R142-S1-A1a: 検索して Enter＝一致した先頭の行（あなたの番 → プロジェクトの枠の順・見えている行）を選ぶ。検索は空に戻す（一覧を元の形へ）
    q("#app-search").addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.repeat || event.isComposing || event.keyCode === 229) return;
      const row = [...shell.querySelectorAll("#app-attention-list .app-session-row, #app-projects .app-session-row")]
        .find((b) => b.getClientRects().length);
      if (!row) return;
      event.preventDefault();
      q("#app-search").value = "";
      if (!choose(row.dataset.appSession)) paintLists();
    });
  }

  return { paintLists, setHovered, pruneRows, bindSearch };
}
