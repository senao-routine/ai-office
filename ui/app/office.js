// R122: the office is a 300px window in the app's right column. Both renderers
// consume the same world; their drawing code stays owned by the original view.
// R135: both fill their window (3D: IsoScene frame "fill"; pixel: roomFit's
// non-integer nearest-neighbour scale). The cockpit keeps its integer rule.
import { DESKS, ROOM, roomFit, roomPlace, tintHash, tintIndex } from "/ui/core/pxroom.js";
import { deskViewWorld, assignOverflow, assignSeats, projectKey } from "/ui/core/world.js";
import { overlayBox, roomLabels } from "/ui/core/labels.js";
import { decodeLocalSetting, settingsByKey } from "/ui/core/settings_schema.js";
import { createRoomLighting, frozen, loop, now } from "/ui/platform/clock.js";
import { motionCadence } from "/ui/platform/motion_cadence.js";
import { IsoScene } from "/ui/iso/scene3d.js";
import { init as initRoom } from "/ui/cockpit/room.js";
import { SESSION_COLORS, UI_COLORS } from "/ui/cockpit/palette.js";
import { readSeasonalDecor, roomCalendar } from "/ui/platform/room_calendar.js";
import { projectBadge, projectBadges } from "/ui/core/room_details.js";
import { readRobotColor } from "/ui/platform/robot_color.js";
import { createRobotLegend } from "/ui/hud/robot_legend.js";
import { projectMark } from "/ui/hud/project_mark.js";
import { occupiedIslands } from "./islands.js";

const ROOM_KEY = "aioffice.app.room";
const PIP_KEY = "aioffice.app.pip";
const validMode = (mode) => mode === "pixel" ? "pixel" : "3d";

// R143-S2a: 部屋のボスのロボを押す＝報告パネル（3D の主の部屋だけ・scene.projectBoss() から BOSS_HIT px＝ui/iso/index.js と同じ流儀）。
// ドット絵の部屋にはボスが居ない（projectBoss は null）。onBoss は開けたら true（使えないときは false＝人を選ぶ処理へ落ちる）。
const BOSS_HIT = 52;

export function createOffice({ host, T, onSelect, onHover, isWide, demo = false, onBoss = null, bossReady = null }) {
  const reduced = typeof matchMedia === "function" ? matchMedia("(prefers-reduced-motion: reduce)") : null;
  const still = () => frozen || Boolean(reduced?.matches);
  const lightStage = createRoomLighting();
  let mode = "3d";
  let robotColor = readRobotColor();
  const legend = createRobotLegend(T);
  host.parentNode.querySelector(".app-room-key").append(legend.node);
  let pipOpen = true;
  let labelMode = settingsByKey.labels.default;
  try { labelMode = decodeLocalSetting(settingsByKey.labels, localStorage.getItem(settingsByKey.labels.store.name)); } catch { /* Storage is optional. */ }
  if (!frozen && !demo) {
    try { mode = validMode(localStorage.getItem(ROOM_KEY)); } catch { /* Storage is optional. */ }
    try { pipOpen = localStorage.getItem(PIP_KEY) !== "0"; } catch { /* Storage is optional. */ }
  }
  let world = null;
  let roomWorld = null;
  let isoWorld = null;
  let selected = null;
  let hovered = null, projectFilter = null, catalog = { groups: [], turn: [] };
  let refreshSigns = true;
  let labelPlan = null;
  let hasSelection = false;
  let disposed = false;
  let iso = null;
  let pixel = null, floorOpen = false;
  let tints = new Map();
  let badges = new Map(), projectById = new Map();
  const badgeOf = (id) => projectBadge(projectById.get(id) ?? id, badges);
  let seasonal = readSeasonalDecor();
  const calendar = () => roomCalendar(seasonal, lightStage(still()));
  const lastDraw = { "3d": -1, pixel: -1 };
  let dirty = true;
  let pixelLeft = 0;
  let pixelTop = 0;
  // CSS px per logical room pixel. The canvas itself is drawn at ×1 (one dot per backing pixel) and
  // enlarged with image-rendering: pixelated (a non-integer scale stays crisp).
  let scale = 1;
  const layers = {};

  host.classList.add("app-office-viewport");
  host.style.position = "relative";
  host.style.overflow = "hidden";
  for (const kind of ["3d", "pixel"]) {
    const layer = document.createElement("div");
    layer.className = `app-room-layer app-room-${kind}`;
    layer.dataset.room = kind;
    Object.assign(layer.style, { position: "absolute", inset: "0", overflow: "hidden" });
    layers[kind] = layer;
    host.append(layer);
  }
  layers.pixel.style.background = UI_COLORS.room;
  const labels = document.createElement("div");
  labels.className = "app-room-labels";
  labels.setAttribute("aria-hidden", "true");
  const labelNodes = new Map();
  const signNodes = new Map();
  const pip = document.createElement("div");
  pip.className = "app-room-pip";
  const pipView = document.createElement("div");
  pipView.className = "app-room-pip-view";
  pipView.setAttribute("aria-hidden", "true");
  const button = (className, key, visible = true) => {
    const node = document.createElement("button");
    node.type = "button"; node.className = className;
    node.dataset[visible ? "appText" : "appLabel"] = key;
    if (visible) node.textContent = T(key);
    else node.setAttribute("aria-label", T(key));
    return node;
  };
  const pipSwap = button("app-room-pip-swap", "app_room_pip_swap", false);
  const pipHide = button("app-room-pip-hide", "app_room_pip_hide");
  const pipShow = button("app-room-pip-show", "app_room_pip_show");
  pip.append(pipView, pipSwap, pipHide);
  host.append(labels, pip, pipShow);
  const hasPip = () => pipOpen && host.dataset.roomFallback !== "pixel";
  const visible = (kind) => kind === mode || hasPip();

  const agentFor = (value) => {
    if (!value || !world) return null;
    const session = typeof value === "string" ? value : value.session;
    const id = typeof value === "string" ? value : value.id;
    return world.agents.find((a) => session && a.session === session)
      || world.agents.find((a) => id && a.id === id) || null;
  };
  const selectedAgent = () => agentFor(selected);
  const renderId = (agent) => agent?.session || agent?.id || null;
  const colorOf = (key) => SESSION_COLORS[tints.get(String(key)) ?? tintHash(String(key)) % SESSION_COLORS.length];

  const ensureRenderer = () => {
    if (host.dataset.roomFallback === "pixel") mode = "pixel";
    // Move each renderer between the main view and the inset. A collapsed
    // pixel-only office never allocates a WebGL canvas.
    for (const kind of ["3d", "pixel"]) {
      const parent = kind === mode ? host : pipView;
      if (layers[kind].parentNode !== parent) parent.append(layers[kind]);
      layers[kind].hidden = !visible(kind);
    }
    pip.hidden = !hasPip();
    pipShow.hidden = pipOpen || host.dataset.roomFallback === "pixel";
    if (visible("3d") && !iso && host.dataset.roomFallback !== "pixel") {
      try {
        // R135: people and desks fill the window; the full-screen iso view keeps its framing.
        iso = new IsoScene(layers["3d"], { frame: "fill" });
        const canvas = iso.renderer.domElement;
        canvas.dataset.room = "3d";
        canvas.setAttribute("aria-hidden", "true");
        Object.assign(canvas.style, { display: "block", width: "100%", height: "100%" });
      } catch {
        // A machine without WebGL still has a working office and conversation.
        layers["3d"].replaceChildren();
        layers["3d"].dataset.unavailable = "true";
        host.dataset.roomFallback = "pixel";
        mode = "pixel";
        ensureRenderer();
        return;
      }
    }
    if (visible("pixel") && !pixel) {
      pixel = initRoom({ host: layers.pixel, waitLabels: true, frozen: still, keepPrev: !frozen, colorOf, badgeOf, colorMode: robotColor,
        scale: 1, life: new URLSearchParams(location.search).get("life") !== "0" });
      const canvas = layers.pixel.querySelector("canvas");
      canvas.dataset.room = "pixel";
      Object.assign(canvas.style, { position: "absolute", imageRendering: "pixelated", maxWidth: "none" });
    }
    host.dataset.roomMode = mode;
    host.dataset.roomPip = hasPip() ? "1" : "0";
    pip.dataset.room = mode === "3d" ? "pixel" : "3d";
    pipView.dataset.room = pip.dataset.room;
    if (host.dataset.roomFallback) host.setAttribute("aria-label", T("app_room_unavailable"));
  };

  const dpr = () => (typeof devicePixelRatio === "number" && devicePixelRatio > 0 ? devicePixelRatio : 1);
  const placePixel = () => {
    const view = layers.pixel;
    const width = view.clientWidth, height = view.clientHeight;
    if (!pixel || width <= 0 || height <= 0) return;
    // R135: the main room is placed by roomPlace (people and desks inside the
    // window, only the outer wall clipped); the inset stays a ×1 close-up.
    ({ left: pixelLeft, top: pixelTop } = mode === "pixel" ? roomPlace(width, height, scale)
      : { left: Math.round((width - ROOM.w * scale) / 2), top: Math.round((height - ROOM.h * scale) / 2) });
    const actor = pixel.actors().find((a) => a.session === renderId(selectedAgent()));
    if (mode === "3d" && actor) {
      // The close-up centres the selected person but never shows the dark
      // outside of the room (R135: a person near a wall used to leave half the inset empty).
      const fit = (at, room, view) => (room > view ? Math.min(0, Math.max(view - room, at)) : Math.round((view - room) / 2));
      pixelLeft = fit(Math.round(width / 2 - (actor.x + ROOM.robot.w / 2) * scale), ROOM.w * scale, width);
      pixelTop = fit(Math.round(height / 2 - (actor.y + ROOM.robot.h / 2) * scale), ROOM.h * scale, height);
    } else if (actor) {
      const x = pixelLeft + actor.x * scale, y = pixelTop + actor.y * scale;
      if (x < 0) pixelLeft -= x;
      else if (x + ROOM.robot.w * scale > width) pixelLeft -= x + ROOM.robot.w * scale - width;
      if (y < 0) pixelTop -= y;
      else if (y + ROOM.robot.h * scale > height) pixelTop -= y + ROOM.robot.h * scale - height;
    }
    Object.assign(layers.pixel.querySelector("canvas").style, {
      left: `${pixelLeft}px`, top: `${pixelTop}px`,
      width: `${ROOM.w * scale}px`, height: `${ROOM.h * scale}px`,
    });
  };

  const point = (id) => {
    if (mode === "3d") return iso?.projectAgent(id) || null;
    const p = pixel?.point(id);
    if (!p) return null;
    const r = host.getBoundingClientRect();
    return { left: p.left - r.left, top: p.top - r.top };
  };
  const pixelPoint = (x, y) => ({ left: pixelLeft + x * scale, top: pixelTop + y * scale });
  function syncSigns() {
    const islands = occupiedIslands(roomWorld, mode === "3d" ? iso : null, pixel);
    if (!refreshSigns && islands.size === signNodes.size && [...islands].every(([island, keys]) => {
      const previous = signNodes.get(island)?.keys;
      return previous?.size === keys.size && [...keys].every((key) => previous.has(key));
    })) return;
    for (const { node } of signNodes.values()) node.remove();
    signNodes.clear();
    const boards = mode === "3d" ? iso.projectSignAnchors() : null;
    for (const [island, keys] of islands) {
      let point;
      if (boards) {
        const board = boards.find((b) => b.pod === island);
        if (!board) continue;
        point = () => iso.project(board.x, board.y, board.z);
      } else {
        const desk = DESKS[island];
        point = () => pixelPoint(desk.x + desk.w / 2, desk.y + desk.h);
      }
      const node = document.createElement("div");
      node.className = "app-island-sign";
      for (const group of catalog.groups) {
        if (!keys.has(group.key)) continue;
        const entry = document.createElement("span"), initial = document.createElement("span"), name = document.createElement("span");
        entry.dataset.project = group.key;
        entry.classList.toggle("is-filtered", group.key === projectFilter);
        initial.className = "app-project-initial"; initial.textContent = group.initial;
        name.className = "app-island-name"; name.textContent = group.name;
        entry.append(initial, projectMark(projectBadge(group.key, badges)), name); node.append(entry);
      }
      labels.append(node); signNodes.set(island, { node, point, keys });
    }
    refreshSigns = false;
  }

  function paintLabels() {
    if (!roomWorld || !host.clientWidth || !host.clientHeight) return;
    const W = host.clientWidth, H = host.clientHeight;
    const chosen = renderId(selectedAgent());
    // ISO uses an orthographic camera. A vertical 2.4 m segment is the scene's robot height.
    const large = isWide() && (mode === "pixel" ? ROOM.robot.h * scale
      : iso.project(0, 0, 0).top - iso.project(0, 2.4, 0).top) >= 32;
    if (labelPlan?.world !== roomWorld || labelPlan.chosen !== chosen || labelPlan.hovered !== hovered
      || labelPlan.large !== large || labelPlan.mode !== labelMode) {
      labelPlan = { world: roomWorld, chosen, hovered, large, mode: labelMode,
        items: roomLabels({ agents: roomWorld.agents, selected: chosen, hovered, turn: catalog.turn, large, mode: labelMode }) };
    }
    const placed = [], keep = new Set();
    const target = chosen && point(chosen);
    if (hasPip()) {
      const w = pip.offsetWidth, h = pip.offsetHeight;
      if (target) {
        const under = (left) => target.left >= left && target.left <= left + w && target.top >= H - 8 - h && target.top <= H - 8;
        if (under(pip.classList.contains("is-left") ? 8 : W - 8 - w)) pip.classList.toggle("is-left");
      }
      placed.push({ left: pip.offsetLeft, top: pip.offsetTop, width: w, height: h });
    }
    if (mode === "pixel" && pixel) {
      const origin = host.getBoundingClientRect();
      pixel.syncWaitLabels(hasPip() ? [pip.getBoundingClientRect()] : []);
      for (const b of pixel.waitLabelBoxes()) {
        placed.push({ left: b.left - origin.left, top: b.top - origin.top, width: b.width, height: b.height });
      }
    }
    const viewport = { width: W, height: H };
    function place(node, p, nameLabel) {
      const size = node.getBoundingClientRect();
      const width = Math.ceil(size.width), height = Math.ceil(size.height);
      const pixelName = nameLabel && mode === "pixel";
      const footOnly = pixelName && agentFor(node.dataset.agent)?.zone === "wait";
      const top = pixelName ? p.top + (ROOM.robot.h - 8) * scale + 2 : nameLabel ? p.top - height - 12 : p.top + 2;
      const rect = { width, height, left: p.left - width / 2, top };
      let at = overlayBox(rect, viewport, placed, { cullNames: nameLabel && large && labelMode === "auto", footOnly });
      if (!at && !nameLabel && mode === "3d") at = overlayBox(rect, viewport, []);
      if (!at) return false;
      const transform = `translate(${at.left}px, ${at.top}px)`;
      if (node.style.transform !== transform) node.style.transform = transform;
      placed.push({ ...at, nameLabel });
      return true;
    }
    for (const item of labelPlan.items) {
      const p = point(item.id);
      if (!p || !Number.isFinite(p.left) || !Number.isFinite(p.top)) continue;
      keep.add(item.id);
      let label = labelNodes.get(item.id);
      if (!label) {
        label = document.createElement("span"); label.dataset.agent = item.id;
        for (const part of ["number", "name", "project", "state"]) {
          const span = document.createElement("span"); span.className = "app-label-" + part; label.append(span);
        }
        labelNodes.set(item.id, label); labels.append(label);
      }
      const cls = `app-room-label${item.selected ? " is-selected" : ""}${item.number ? " is-attention" : ""}${item.hovered ? " is-hovered" : ""}`;
      if (label.className !== cls) label.className = cls;
      const parts = [String(item.number || ""), item.name, item.project || "", item.state ? T(item.state) : ""];
      for (let i = 0; i < parts.length; i++) {
        if (label.children[i].textContent !== parts[i]) label.children[i].textContent = parts[i];
      }
      if (label.hidden) label.hidden = false;
      if (!place(label, p, true)) label.hidden = true;
    }
    for (const [id, label] of labelNodes) {
      if (!keep.has(id)) { label.remove(); labelNodes.delete(id); }
    }
    for (const { node, point: anchor } of signNodes.values()) {
      const p = anchor();
      node.style.visibility = p && place(node, p, false) ? "" : "hidden";
    }
  }

  const cadence = motionCadence(host);
  const paint = (t = now(), force = false, dt = 0) => {
    if (disposed || floorOpen || !world || host.offsetParent === null || !host.clientWidth) return;
    let painted = false;
    for (const kind of ["3d", "pixel"]) {
      if (!visible(kind)) continue;
      let clock = frozen ? t : 0;
      if (!still()) {
        if (kind === "3d") {
          const due = cadence.due(mode === "3d" ? "room" : "pip", iso, t, dt);
          if (!due && !dirty && !force) continue;
          clock = t;
        } else {
          const fps = pixel?.fps() || 6;
          clock = Math.floor(t * fps) / fps;
        }
      }
      if (!dirty && clock <= lastDraw[kind] && !force) continue;
      lastDraw[kind] = clock;
      if (kind === "3d") iso?.update(isoWorld, clock);
      else if (pixel) {
        scale = mode === "pixel" ? roomFit(host.clientWidth, host.clientHeight, dpr()) : 1;
        pixel.setSelected(renderId(selectedAgent()));
        pixel.draw(roomWorld, [], clock, calendar());
        placePixel();
        if (mode !== "pixel") pixel.syncWaitLabels();
      }
      if (kind === mode) syncSigns();
      painted = true;
    }
    dirty = false;
    if (painted) {
      paintLabels();
      // 凡例は、主の部屋がドット絵のときだけ出す（3D の部屋のロボはまだ AI の種類の色ではない＝小窓のドット絵のために
      // 凡例を出すと、主の部屋の色の説明に読めてしまう。3D の色は後の段）
      const kinds = mode === "pixel" && pixel ? pixel.actors().filter((a) => !a.leaving).map((a) => a.robotKind) : [];
      legend.update(kinds, robotColor);
    }
  };

  const focus = (agent) => {
    if (!agent) iso?.focusOff();
    else {
      // 3D keeps the whole floor visible in either slot. The selected name
      // and greeting identify the person; the pixel inset supplies the close-up.
      if (visible("3d")) iso?.greet(renderId(agent));
      pixel?.setSelected(renderId(agent)); pixel?.setGreet(renderId(agent));
    }
    dirty = true;
  };

  const resize = () => {
    if (disposed) return;
    if (host.offsetParent !== null && visible("3d")) iso?.resize();
    dirty = true;
    paint(now(), true);
  };
  const setMode = (next) => {
    if (disposed) return;
    onHover(null);
    refreshSigns = true;
    mode = validMode(next);
    ensureRenderer();
    if (mode !== "3d") iso?.focusOff();
    if (!frozen && !demo) {
      try { localStorage.setItem(ROOM_KEY, mode); } catch { /* Storage is optional. */ }
    }
    lastDraw["3d"] = lastDraw.pixel = -1;
    resize();
    host.dispatchEvent(new CustomEvent("app-room-change", { bubbles: true, detail: mode }));
  };

  const setPip = (open) => {
    if (disposed) return;
    pipOpen = open;
    ensureRenderer();
    if (!frozen && !demo) {
      try { localStorage.setItem(PIP_KEY, open ? "1" : "0"); } catch { /* Storage is optional. */ }
    }
    resize();
  };
  pip.addEventListener("click", (event) => event.stopPropagation());
  pipSwap.addEventListener("click", (event) => {
    event.stopPropagation();
    // Selecting a person in the inset and swapping views is one action. The
    // event never falls through to the newly exposed main renderer.
    let agent = null;
    if (event.detail) {
      if (mode === "3d") agent = agentFor(pixel?.pick(event.clientX, event.clientY));
      else {
        const rect = pipView.getBoundingClientRect();
        agent = agentFor(iso?.pickAgent(event.clientX - rect.left, event.clientY - rect.top));
      }
    }
    if (agent) { selected = agent; focus(agent); onSelect?.(agent); }
    setMode(mode === "3d" ? "pixel" : "3d");
  });
  pipHide.addEventListener("click", (event) => { event.stopPropagation(); setPip(false); pipShow.focus(); });
  pipShow.addEventListener("click", (event) => { event.stopPropagation(); setPip(true); pipHide.focus(); });

  const pick = (event, kind, view) => {
    if (kind === "pixel") return agentFor(pixel?.pick(event.clientX, event.clientY));
    const rect = view.getBoundingClientRect();
    return agentFor(iso?.pickAgent(event.clientX - rect.left, event.clientY - rect.top));
  };
  const overBoss = (event) => {
    const p = mode === "3d" ? iso?.projectBoss?.() : null;
    if (!p || !Number.isFinite(p.left) || !Number.isFinite(p.top)) return false;
    const r = host.getBoundingClientRect();
    return Math.hypot(event.clientX - r.left - p.left, event.clientY - r.top - p.top) <= BOSS_HIT;
  };
  const clicked = (event) => {
    if (onBoss && overBoss(event) && onBoss()) return;       // R143-S2a: ボスのロボ＝報告パネル（AI は走らせない）
    const agent = pick(event, mode, host);
    if (!agent) return;
    selected = agent;
    focus(agent);
    paint(now(), true);
    onSelect?.(agent);
  };
  const moved = (event) => {
    if (event.pointerType !== "mouse") return;
    if (event.target === pipHide || event.target === pipShow) { onHover(null); return; }
    const inset = pip.contains(event.target);
    const boss = !inset && Boolean(bossReady?.()) && overBoss(event);
    if (host.style.cursor !== (boss ? "pointer" : "")) host.style.cursor = boss ? "pointer" : "";
    onHover(boss ? null : renderId(pick(event, inset ? pip.dataset.room : mode, inset ? pipView : host)));
  };
  const left = (event) => { if (event.pointerType === "mouse") onHover(null); };
  host.addEventListener("click", clicked);
  host.addEventListener("pointermove", moved);
  host.addEventListener("pointerleave", left);
  const motionChanged = () => { dirty = true; paint(now(), true); };
  reduced?.addEventListener?.("change", motionChanged);
  ensureRenderer();
  const observer = typeof ResizeObserver === "function" ? new ResizeObserver(resize) : null;
  observer?.observe(host);
  const stop = loop((t, dt) => paint(t, false, dt));

  // A stable scene object also serves the shared HUD when the renderer changes.
  const scene = {
    ready: () => !visible("3d") || Boolean(iso?.ready()),
    update: () => paint(now(), true), resize,
    focusOn: (id) => { selected = agentFor(id); focus(selected); paint(now(), true); },
    focusOff: () => { iso?.focusOff(); dirty = true; paint(now(), true); },
    pickAgent: (x, y) => {
      if (mode === "3d") return iso?.pickAgent(x, y) || null;
      const rect = host.getBoundingClientRect();
      return pixel?.pick(rect.left + x, rect.top + y)?.id || null;
    },
    projectAgent: (id) => {
      return point(renderId(agentFor(id)));
    },
    project: (...args) => mode === "3d" ? iso?.project(...args) || null : null,
    projectBoss: () => mode === "3d" ? iso?.projectBoss() || null : null,
    labelAnchorFor: (...args) => mode === "3d" ? iso?.labelAnchorFor(...args) || null : null,
    stats: () => mode === "3d" ? iso?.stats() || {} : { ...pixel?.stats(), robots: pixel?.stats().actors || 0 },
  };

  const api = {
    scene, setMode, mode: () => mode, resize,
    setHovered(id) { hovered = id; paintLabels(); },
    projectBadge: (key) => projectBadge(key, badges),
    projectColor: colorOf,
    setSeasonalDecor(value) { seasonal = value; dirty = true; paint(now(), true); },
    colorMode: () => robotColor,
    setColorMode(value) { robotColor = value; pixel?.setColorMode(value); resize(); },
    openFloorRoom(view) {
      const room = initRoom({ host: view, waitLabels: true, scale: 1, colorOf, badgeOf, colorMode: robotColor, keepPrev: !frozen, frozen: still,
        life: new URLSearchParams(location.search).get("life") !== "0" });
      floorOpen = true;
      return {
        draw(t) {
          room.setColorMode(robotColor);
          room.draw(roomWorld, [], t, calendar());
          return room.actors().filter((a) => !a.leaving);
        },
        syncWaitLabels: room.syncWaitLabels,
        fps: () => still() ? 0 : room.fps(),
        dispose() { floorOpen = false; room.dispose(); resize(); },
      };
    },
    setLabels(value) { labelMode = value; paintLabels(); },
    setProjectFilter(key) {
      if (projectFilter === key) return;
      projectFilter = key;
      for (const { node } of signNodes.values()) {
        for (const entry of node.children) entry.classList.toggle("is-filtered", entry.dataset.project === key);
      }
      paintLabels();
    },
    update(nextWorld, nextSelected = null, nextCatalog = catalog) {
      const previous = selectedAgent();
      catalog = nextCatalog;
      refreshSigns = true;
      world = nextWorld;
      selected = nextSelected;
      // A project can contain several sessions with the same source id. Give
      // each person one internal id without changing the source members that
      // clicks return to the app, and rebuild the room's seat maps accordingly.
      const projectNames = new Map(catalog.groups.map((g) => [g.key, g.name]));
      const agents = (world?.agents || []).map((agent) => {
        const key = projectKey(agent);
        return { ...agent, projectKey: key, projectName: projectNames.get(key) || agent.projectName,
          id: renderId(agent), session: renderId(agent), sessions: [], crew: 1 };
      });
      const seats = assignSeats(agents);
      roomWorld = world ? { ...world, agents, seats, overflow: assignOverflow(agents, seats) } : null;
      isoWorld = deskViewWorld(roomWorld);
      projectById = new Map(agents.map((a) => [a.id, a.projectKey]));
      badges = projectBadges(catalog.groups.map((g) => g.key), frozen ? null : badges);
      tints = tintIndex(agents.map((a) => a.id), SESSION_COLORS.length, frozen ? null : tints);
      dirty = true;
      paint(now(), true); // Fixed-clock pages have no subsequent animation tick.
      const current = selectedAgent();
      if (hasSelection && current?.session !== previous?.session) {
        focus(current);
        paint(now(), true);
      }
      hasSelection = Boolean(current);
    },
    stats: scene.stats,
    /**
     * R129 今日の 1 枚: いまの部屋をドット絵で 1 枚に写す（3D か ドット絵かを問わず同じ絵＝整数倍で拡大してもくっきり）。
     * 一時の部屋を作って同じ世界を 1 回だけ描き、写しを返して捨てる（表示中の部屋と帳簿を触らない）。
     * 名前は入らない: 名札は DOM で、部屋の canvas は文字を描かない（cockpit の fillText の門）。部屋が無ければ null。
     */
    snapshot(k = ROOM.scale) {
      if (!roomWorld) return null;
      const holder = document.createElement("div");
      const shot = initRoom({ host: holder, frozen: () => true, keepPrev: false, colorOf, badgeOf, colorMode: robotColor, scale: k, life: false });
      try {
        shot.draw(roomWorld, [], now(), calendar());
        const src = holder.querySelector("canvas");
        const copy = document.createElement("canvas");
        copy.width = src.width; copy.height = src.height;
        copy.getContext("2d").drawImage(src, 0, 0);
        return copy;
      } finally {
        shot.dispose();
      }
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      stop(); cadence.dispose(); observer?.disconnect();
      reduced?.removeEventListener?.("change", motionChanged);
      host.removeEventListener("click", clicked);
      host.removeEventListener("pointermove", moved);
      host.removeEventListener("pointerleave", left);
      iso?.dispose(); pixel?.dispose();
      layers["3d"].remove(); layers.pixel.remove();
      labels.remove(); pip.remove(); pipShow.remove();
    },
  };
  return api;
}
