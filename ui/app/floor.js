import { sessionKind, waitSeconds } from "/ui/core/kind.js";
import { floorCardCoversActor, floorLayout } from "/ui/core/floor_layout.js";
import { ROOM } from "/ui/core/pxroom.js";
import { loop, now } from "/ui/platform/clock.js";
import { createRobotLegend, robotName, robotSwatch } from "/ui/hud/robot_legend.js";
import { el } from "/ui/hud/shell.js";

function floorState(m) {
  const kind = sessionKind(m);
  if (kind === "error" || kind === "stuck" || (m.stuckTool && kind === "idle")) return "stopped";
  if (m.attention) return "waiting";
  if (m.state === "working") return "working";
  const work = m.work, counts = work?.counts;
  const finished = counts ? counts.completed > 0 && !counts.pending && !counts.in_progress
    : work?.done?.length && !work.now?.length && !work.next?.length;
  return finished || m.state === "done" ? "done" : "resting";
}

function makeCard(sid, pick) {
  const node = el("button", "floor-seat"), name = el("strong", "floor-name");
  const status = el("span", "floor-state"), model = el("span", "floor-model");
  const task = el("span", "floor-task"), project = el("span", "floor-project"), age = el("span", "floor-age");
  node.type = "button"; node.dataset.floorSession = sid;
  const head = el("span", "floor-seat-head"), foot = el("span", "floor-seat-foot");
  head.append(name, status); foot.append(project, age);
  const taskRow = el("span", "floor-task-row");
  taskRow.append(task);
  node.append(head, model, taskRow, foot);
  node.addEventListener("click", () => pick(sid));
  return { node, name, status, model, task, taskRow, project, age };
}

export function bindFloor({ shell, q, params, office, state, T, choose, line, toolBadge, stateWord }) {
  const opener = el("button", "app-room-expand");
  opener.id = "app-floor-open"; opener.type = "button"; opener.dataset.appText = "floor_title";
  opener.textContent = T("floor_title"); opener.setAttribute("aria-haspopup", "dialog");
  q("#app-room-expand").after(opener);
  const dialog = el("dialog", "app-floor"), surface = el("section", "floor-surface");
  dialog.id = "app-floor"; dialog.setAttribute("aria-labelledby", "floor-heading");
  const header = el("header", "floor-bar"), title = el("h2"), counts = el("span", "floor-counts");
  title.id = "floor-heading";
  const full = el("button", "app-room-expand"), back = el("button", "app-room-expand");
  full.type = back.type = "button"; back.autofocus = true;
  const stage = el("div", "floor-stage"), scene = el("div", "floor-scene");
  const pins = el("div", "floor-pins"), shelf = el("div", "floor-shelf");
  const legend = createRobotLegend(T);
  header.append(title, counts, full, back); stage.append(scene, pins, shelf);
  surface.append(header, stage, legend.node); dialog.append(surface);

  const cards = new Map();
  let room, stop, resize, actors = [], bySession = new Map(), layoutKey = "", nextDraw = 0, ageTick = -1;
  let lastWorld, plan, autoOpen = params.get("view") === "floor", updatedAt = 0;
  function layout() {
    const width = stage.clientWidth, height = stage.clientHeight;
    if (!width || !height) return;
    const key = JSON.stringify([width, height, actors.map((a) => [a.session, a.zone, a.slot, a.walking, a.errand])]);
    if (key === layoutKey && !floorCardCoversActor(plan, actors)) return;
    layoutKey = key;
    plan = floorLayout(actors, width, height);
    const reserve = plan.docked.length ? Math.min(128, Math.ceil(height / 3)) : 0;
    if (reserve) plan = floorLayout(actors, width, height - reserve);
    const canvas = scene.firstElementChild;
    Object.assign(canvas.style, { width: ROOM.w * plan.scale + "px", height: ROOM.h * plan.scale + "px",
      left: plan.left + "px", top: plan.top + "px" });
    shelf.hidden = !plan.docked.length;
    shelf.style.height = reserve + "px";
    const focused = document.activeElement;
    for (const [sid, card] of cards) {
      const box = plan.pins.get(sid), parent = box ? pins : shelf;
      if (card.node.parentNode !== parent) parent.append(card.node);
      card.node.dataset.tier = box?.tier || "compact";
      if (box) Object.assign(card.node.style, { width: box.w + "px", height: box.h + "px",
        transform: `translate(${Math.round(box.x)}px, ${Math.round(box.y)}px)` });
      else card.node.removeAttribute("style");
    }
    if (dialog.contains(focused) && document.activeElement !== focused) focused.focus({ preventScroll: true });
  }

  function syncWaitLabels() {
    const occupied = Array.from(pins.children, (node) => node.getBoundingClientRect());
    if (!shelf.hidden) occupied.push(shelf.getBoundingClientRect());
    room.syncWaitLabels(occupied);
  }

  function paintAges(t) {
    for (const card of cards.values()) {
      const seconds = Math.floor(card.seconds + Math.max(0, t - updatedAt));
      card.age.textContent = T("floor_elapsed", seconds < 60 ? T("app_seconds", seconds) : T("app_minutes", Math.floor(seconds / 60)));
      card.node.title = [card.name, card.status, card.model, card.task, card.project, card.age].map((n) => n.textContent).join(" · ");
      card.node.setAttribute("aria-label", card.node.title);
    }
  }

  function syncCards() {
    const present = new Set();
    for (const actor of actors) {
      const sid = actor.session, m = bySession.get(sid);
      if (!m) continue;
      present.add(sid);
      let card = cards.get(sid);
      if (!card) { card = makeCard(sid, (id) => { close(); choose(id); }); cards.set(sid, card); }
      const status = floorState(m), family = robotName(actor.robotKind, T);
      card.name.textContent = m.name;
      card.node.dataset.state = status;
      card.status.textContent = ["done", "stopped"].includes(status) ? T("floor_" + status) : stateWord(m);
      card.model.replaceChildren(robotSwatch(actor.robotKind), toolBadge(m, true, family));
      card.taskRow.replaceChildren(robotSwatch(actor.robotKind), card.task);
      card.task.textContent = line(m);
      card.project.textContent = m.projectName;
      card.seconds = m.attention ? waitSeconds(m) : Math.max(0, Number(m.age) || 0);
    }
    for (const [sid, card] of cards) {
      if (present.has(sid)) continue;
      if (card.node === document.activeElement) back.focus();
      card.node.remove(); cards.delete(sid);
    }
    legend.update(actors.map((a) => a.robotKind), office.colorMode());
  }

  function frame(t, refresh = false) {
    if (!room || !dialog.open) return;
    if (refresh || t >= nextDraw) {
      actors = room.draw(t).sort((a, b) => Number(b.attention) - Number(a.attention)
        || (a.session < b.session ? -1 : a.session > b.session ? 1 : 0));
      const fps = room.fps();
      nextDraw = fps ? t + 1 / fps : Infinity;
      if (refresh) syncCards();
      layout();
      syncWaitLabels();
    }
    if (refresh || Math.floor(t) !== ageTick) { ageTick = Math.floor(t); paintAges(t); }
  }

  function render() {
    const t = now();
    if (lastWorld !== state.built) { updatedAt = t; lastWorld = state.built; }
    if (autoOpen) { autoOpen = false; open(); return; }
    if (!dialog.open) return;
    bySession = new Map(state.all.map((m) => [m.session, m]));
    const working = state.catalog.groups.reduce((n, g) => n + g.counts.working, 0);
    counts.textContent = T("floor_counts", working, state.catalog.turn.length, state.all.filter((m) => floorState(m) === "stopped").length);
    title.textContent = T("floor_title"); back.textContent = T("app_room_back");
    full.hidden = !(document.fullscreenEnabled && surface.requestFullscreen);
    full.textContent = T(document.fullscreenElement === surface ? "floor_exit_fullscreen" : "floor_fullscreen");
    frame(t, true);
  }

  function setURL(on) {
    const url = new URL(location.href);
    if (on) url.searchParams.set("view", "floor"); else url.searchParams.delete("view");
    history.replaceState(history.state, "", url);
  }
  function open() {
    if (dialog.open) return;
    autoOpen = false;
    shell.append(dialog); dialog.showModal();
    room = office.openFloorRoom(scene);
    setURL(true); layoutKey = ""; render();
    resize = new ResizeObserver(() => { layout(); syncWaitLabels(); }); resize.observe(stage);
    stop = loop((t) => frame(t));
    back.focus({ preventScroll: true });
  }
  function close() {
    if (!dialog.open) return;
    if (document.fullscreenElement === surface) document.exitFullscreen().catch(() => {});
    stop?.(); resize?.disconnect(); room.dispose(); room = null;
    dialog.close(); dialog.remove(); setURL(false);
    const target = opener.getClientRects().length && !opener.closest("[inert]") ? opener : q("#app-details-toggle");
    target.focus({ preventScroll: true });
  }
  function onKey(event) {
    if (!dialog.open) return;
    if (event.key === "Escape") { event.preventDefault(); event.stopImmediatePropagation(); close(); }
    if (event.key !== "Tab") return;
    const buttons = [...dialog.querySelectorAll("button")].filter((b) => !b.hidden);
    const edge = event.shiftKey ? buttons[0] : buttons.at(-1);
    if (document.activeElement !== edge) return;
    event.preventDefault();
    (event.shiftKey ? buttons.at(-1) : buttons[0]).focus();
  }
  opener.addEventListener("click", open); back.addEventListener("click", close);
  dialog.addEventListener("cancel", (event) => { event.preventDefault(); close(); });
  full.addEventListener("click", () => {
    const change = document.fullscreenElement === surface ? document.exitFullscreen() : surface.requestFullscreen();
    change.catch(() => { full.hidden = true; });
  });
  surface.addEventListener("fullscreenchange", render);
  window.addEventListener("keydown", onKey, true);
  return { render, dispose() { close(); window.removeEventListener("keydown", onKey, true); } };
}
