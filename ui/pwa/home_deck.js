import { homeDeck } from "../core/home_deck.js";
import { WAIT_WORDS } from "../hud/wait_words.js";

export function mountHomeDeck(ui) {
  const byId = id => document.getElementById(id);
  const belt = byId("attnwrap"), turns = byId("attncards"), slot = byId("apvslot_wait");
  const index = byId("homeindex"), rest = byId("homecards"), position = byId("homeposition");
  const notice = byId("homehint"), zero = byId("inboxzero");
  let selected = "", nodes = [], icons = new Map(), face = null, paintKey = "";
  let focusedRoom = null, focusedActor = null, resume = true;
  let leadTurn = "";
  let cachedCards = new Map();
  const sessionOf = n => n.dataset.turnSession || n.dataset.session;
  const leftOf = n => n.getBoundingClientRect().left;
  const motion = () => ui.still() ? "auto" : "smooth";

  function picture(row) {
    const canvas = face && face(ui.vendor(row.entry), row.session);
    return canvas || ui.initial(row.entry);
  }

  function status(row, stage) {
    const words = WAIT_WORDS[ui.lang() === "en" ? "en" : "ja"];
    switch (stage) {
      case "turn": return row.wait?.n ? words.wait_number(row.wait.n) : words.wait_turn;
      case "quota": return words.wait_quota;
      case "idle": return words.wait_idle;
      case "working": return ui.t("作業中", "Working");
      case "rest": return ui.t("休憩", "Resting");
      default: return ui.kindWord(row.entry);
    }
  }

  function card(row, stage) {
    const n = ui.el("article", "homecard");
    n.dataset.session = row.session;
    const open = ui.el("button", "homeopen", ui.name(row.entry));
    open.type = "button";
    function visit(action) {
      selected = row.session;
      resume = true;
      action(selected);
    }
    open.onclick = () => visit(ui.open);
    const head = ui.el("div", "homehead");
    head.append(picture(row), open);
    const label = ui.el("span", "homestate", status(row, stage));
    label.dataset.stage = stage;
    const write = ui.el("button", "homewrite", ui.t("指示を書く…", "Write…"));
    write.type = "button";
    write.onclick = () => visit(ui.write);
    n.append(head, label, ui.el("p", "homeline", ui.line(row.entry)), write);
    n.onclick = event => { if (!event.target.closest("button")) visit(ui.open); };
    return n;
  }

  function draw(catalog, turnIds) {
    const { remaining, groups } = homeDeck(catalog, turnIds, ui.compare);
    const stages = new Map(remaining.map(({row, stage}) => [row.session, stage]));
    const key = JSON.stringify([ui.lang(), !!face, remaining.map(({row}) => row.session),
      groups.map(g => [g.name, g.rows.map(r => [r.session, ui.name(r.entry), ui.vendor(r.entry),
        ui.badge(r.entry), status(r, stages.get(r.session)), ui.line(r.entry)])])]);
    if (key === paintKey) return;
    paintKey = key;
    const nextCards = new Map();
    const cards = remaining.map(({row, stage}) => {
      const id = row.session, previous = cachedCards.get(id);
      const key = JSON.stringify([ui.lang(), !!face, ui.vendor(row.entry), ui.badge(row.entry),
        ui.name(row.entry), stage, status(row, stage), ui.line(row.entry)]);
      const node = previous?.key === key ? previous.node : card(row, stage);
      nextCards.set(id, {key, node});
      return node;
    });
    cachedCards = nextCards;
    if (!catalog.members.size) cards.push(ui.empty());
    // Keep the scrolled card and its controls attached when another session changes.
    for (const n of Array.from(rest.children)) if (!cards.includes(n)) n.remove();
    cards.forEach((n, i) => {
      if (rest.children[i] !== n) rest.insertBefore(n, rest.children[i] || null);
    });
    const previousFocus = document.activeElement?.closest("#homeindex button")?.dataset.session;
    icons = new Map();
    index.replaceChildren(...groups.map(g => {
      const group = ui.el("div", "homegroup");
      const name = g.turn ? ui.t("あなたの番", "Your turn") : g.name;
      group.setAttribute("role", "group");
      group.setAttribute("aria-label", name);
      const faces = ui.el("div", "homefaces");
      for (const row of g.rows) {
        const b = ui.el("button", "homeicon"), stage = g.turn ? "attention" : stages.get(row.session);
        b.type = "button";
        b.dataset.session = row.session;
        b.dataset.stage = stage;
        b.setAttribute("aria-label", ui.name(row.entry) + " · " + status(row, stage));
        b.onclick = () => row.session === selected ? ui.open(row.session) : go(row.session);
        const pic = ui.el("span", "homeface");
        pic.append(picture(row));
        // 顔の下に会話の名前（2 行まで・全文は aria-label とカードに在る）
        b.append(pic, ui.el("span", "homename", ui.name(row.entry)));
        icons.set(row.session, b);
        faces.append(b);
      }
      if (g.turn) group.classList.add("attention");
      // プロジェクト名は顔の上（顔の下は 1 人ずつの名前が使う）
      group.append(ui.el("span", "homegroupname", name), faces);
      return group;
    }));
    icons.get(previousFocus)?.focus({preventScroll: true});
  }

  function select(node, reveal = false) {
    const id = node ? sessionOf(node) : "";
    const changed = id !== selected;
    selected = id;
    const i = nodes.findIndex(n => sessionOf(n) === id);
    if (i >= 0 || !node) position.textContent = node ? (i + 1) + " / " + nodes.length : "";
    for (const [id, b] of icons) b.setAttribute("aria-pressed", String(id === selected));
    const icon = icons.get(selected);
    if (icon && (changed || reveal)) {
      const delta = leftOf(icon) - leftOf(index);
      const overflow = delta + icon.offsetWidth - index.clientWidth;
      if (delta < 0 || overflow > 0) index.scrollBy({left: delta < 0 ? delta : overflow, behavior: motion()});
    }
    const room = window.__scene3d, actor = ui.actor(selected);
    if (room && (room !== focusedRoom || actor?.id !== focusedActor)) {
      focusedRoom = room;
      focusedActor = actor?.id;
      room.focus(focusedActor || null);
    }
    ui.plates();
  }

  function align(node, behavior) {
    const delta = leftOf(node) - leftOf(belt);
    if (Math.abs(delta) > 0.5) belt.scrollTo({left: belt.scrollLeft + delta, behavior});
  }

  function go(id) {
    const target = nodes.find(n => sessionOf(n) === id);
    if (!target) return;
    align(target, motion());
    if (Math.abs(leftOf(target) - leftOf(belt)) < 1) select(target);
  }

  // Turn cards can be replaced while the approval surface moves into the conversation.
  function liveCard(id) {
    return Array.from(belt.querySelectorAll("[data-turn-session], .homecard"))
      .find(n => sessionOf(n) === id && n.offsetWidth);
  }

  function cardRect(id) {
    const r = liveCard(id)?.getBoundingClientRect(), b = belt.getBoundingClientRect();
    return r && r.right > b.left && r.left < b.right && r.bottom > 0 && r.top < innerHeight ? r : null;
  }

  function remember(id) {
    const node = liveCard(id);
    if (node) {
      align(node, "instant");
      select(node, true);
    } else selected = id;
    resume = true;
  }

  function sessions() {
    const catalog = ui.catalog();
    if (!catalog) return [];
    const ids = catalog.turn.map(row => row.session);
    // The mounted approval slot precedes the other turns on the belt.
    if (ids.includes(leadTurn)) ids.unshift(leadTurn);
    const { remaining } = homeDeck(catalog, ids, ui.compare);
    return [...new Set(ids)].map(id => catalog.members.get(id).entry).concat(remaining.map(r => r.row.entry));
  }

  function refresh() {
    if (!ui.home()) {
      resume = true;
      focusedRoom = null;
      notice.replaceChildren();
      if (zero.parentNode !== byId("dock")) byId("dock").prepend(zero);
      return;
    }
    // The approval card can temporarily belong to the sheet or conversation.
    if (ui.covered() || !belt.clientWidth) {
      resume = true;
      focusedRoom = null;
      return;
    }
    const catalog = ui.catalog();
    if (!catalog) return;
    const turnNodes = Array.from(turns.querySelectorAll(":scope > [data-turn-session]"));
    if (slot.dataset.turnSession && !slot.hidden && slot.querySelector("#apvwrap.open")) turnNodes.unshift(slot);
    const hint = turns.querySelector(".pushhint");
    if (hint) notice.replaceChildren(hint);
    else if (!turnNodes.length) notice.replaceChildren();
    const ids = turnNodes.map(sessionOf);
    leadTurn = turnNodes[0] === slot ? ids[0] : "";
    const previousIcons = icons;
    draw(catalog, ids);
    // The existing zero message belongs to the first person's scrollable card.
    if (!ids.length && rest.firstElementChild) {
      if (zero.parentNode !== rest.firstElementChild) rest.firstElementChild.prepend(zero);
    } else if (zero.parentNode !== byId("dock")) byId("dock").prepend(zero);
    const old = nodes;
    nodes = turnNodes.concat(Array.from(rest.querySelectorAll(":scope > [data-session]")));
    const target = nodes.find(n => sessionOf(n) === selected) || nodes[0];
    const previousIndex = old.findIndex(n => sessionOf(n) === selected);
    if (target && (resume || target !== old[previousIndex] || nodes.indexOf(target) !== previousIndex)) align(target, "auto");
    select(target, resume || icons !== previousIcons);
    resume = false;
  }

  let scheduled = false;
  function schedule() {
    if (scheduled) return;
    scheduled = true;
    queueMicrotask(() => { scheduled = false; refresh(); });
  }
  const observer = new MutationObserver(schedule);
  observer.observe(turns, {childList: true});
  observer.observe(slot, {childList: true, attributes: true, attributeFilter: ["data-turn-session", "hidden"]});
  observer.observe(byId("sheetwrap"), {attributes: true, attributeFilter: ["class"]});
  observer.observe(byId("termwrap"), {attributes: true, attributeFilter: ["class"]});
  new ResizeObserver(() => {
    if (ui.home() && !ui.covered()) {
      const node = nodes.find(n => sessionOf(n) === selected);
      if (node) align(node, "auto");
      schedule();
    }
  }).observe(belt);
  belt.addEventListener("scroll", () => {
    if (!ui.home() || ui.covered() || !nodes.length || !belt.clientWidth) return;
    const start = leftOf(belt);
    const nearest = nodes.reduce((a,b) => Math.abs(leftOf(a)-start) <= Math.abs(leftOf(b)-start) ? a : b);
    if (sessionOf(nearest) !== selected) select(nearest);
  }, {passive: true});
  // Load faces independently of the room and the ordinary card controls.
  import("./robot_face.js").then(m => { face = m.drawFace; schedule(); }).catch(() => {});
  schedule();
  return { go, schedule, cardRect, remember, sessions, selected: () => selected };
}
