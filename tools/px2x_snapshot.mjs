// Prints the current measurements to stdout. The checked-in fixture pins the 16:9 room and its routes.
import { readFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { registerHooks } from "node:module";
import { pathToFileURL } from "node:url";
import * as room from "../ui/core/pxroom.js";
import * as walk from "../ui/core/pxwalk.js";
import * as top from "../ui/core/pxtop.js";
import { lifeTargets } from "../ui/core/life.js";
import { errandTargets } from "../ui/core/errand.js";
import { buildWorld } from "../ui/core/world.js";
import { STRIP } from "../ui/core/stripLayout.js";
import { PLATE_GAP, PLATE_NUDGE, PLATE_TRIES } from "../ui/core/plates.js";
import { PX_CELL_W, PX_CELL_H } from "../ui/cockpit/cells.js";

const root = new URL("../", import.meta.url);
registerHooks({ resolve(specifier, ctx, next) {
  return next(specifier.startsWith("/ui/") ? new URL(specifier.slice(1), root).href : specifier, ctx);
} });
const { departmentBoard } = await import("../ui/hud/board.js");
const select = (obj, names) => Object.fromEntries(names.split(" ").map((name) => [name, obj[name]]));
const worlds = ["basic", "cockpit", "cockpit_xl22", "cockpit_peak", "xl22", "boss"];
const windows = [[1440,900], [1920,1080], [1280,800], [1024,768], [390,439], [890,626], [626,890],
  [270,273], [359,338], [425,300]];
const point = ({ x, y }) => ({ x, y });
const alias = (key) => createHash("sha256").update(key).digest("hex").slice(0, 16);

export function snapshot() {
  const constants = {
    ...select(room, "ROOM ROBOT_FOOT DOOR GLASS_OPENING DESKS FURNITURE FRONT_BANDS SLOTS LIFE_SPOTS ERRAND_SPOTS MARK_ROOM ROOM_USED EVIDENCE_TRAY ROOM_SCALE_MIN ROOM_SCALE_MAX ROOM_SCALE_FLOOR ROOM_SCALE_WATCH_MAX"),
    ...select(walk, "FOOT_CENTER WALK_SPEED WALK_STRIDE DOOR_XY WALLS LANES OBSTACLES"),
    ...select(top, "TOP_ARCH_SIZE TOP_DESK_SIZE TOP_MARK_SIZE MARK_POP"), PX_CELL_W, PX_CELL_H, graph: walk.roomGraph(),
  };
  const unchanged = { STRIP, PLATE_GAP, PLATE_NUDGE, PLATE_TRIES, ...select(room, "SEATS PICK_RADIUS_PX ROOM_FIT_SNAP"),
    ...select(top, "TOP_CELLS TOP_MARK_TILES TOP_ARCH_TILES TOP_DESK_TILES") };
  const layouts = {};
  const motion = {};
  for (const name of worlds) {
    const fx = JSON.parse(readFileSync(new URL("tests/fixtures/world/" + name + ".json", root)));
    const world = buildWorld(fx);
    const board = departmentBoard(fx, world, (key) => key);
    const { actors, assign, counts, overflow, occupied } = room.roomLayout(room.roomWorldFields(world, fx), board);
    layouts[name] = { actors: actors.map(({ key, zone, slot, want, x, y }) => ({ key: alias(key), zone, slot, want, x, y })),
      assign: Object.fromEntries(Object.entries(assign).map(([key, value]) => [alias(key), value])), counts, overflow, occupied };
    motion[name] = actors.map((actor) => {
      const path = walk.planPath(walk.DOOR_XY, actor);
      return [0, 1/24, 0.25, 1, 3.25, 20].map((t) => walk.posAt(path, 0, t));
    });
  }
  const worker = { key: "sample", ...point(room.SLOTS.desk[0]), zone: "desk", state: "working", kind: "tool", tool: "Edit" };
  let prev;
  motion.errands = [30,31,32,33].map((t) => {
    const actor = { ...worker, tool: t === 30 ? "Edit" : "Read" };
    const result = errandTargets([actor], t, { live: true, prev, spots: room.ERRAND_SPOTS });
    prev = result.book;
    return { away: result.away, ...point(result.actors[0]) };
  });
  motion.life = [0,40,80,120,160,200,240,280].map((t) => {
    const result = lifeTargets([{ ...worker, state: "waiting", kind: "said", age: 180 }], t, { live: true });
    return { away: result.away, ...point(result.actors[0]) };
  });
  const rectangles = windows.flatMap(([w,h]) => [1,2,3].flatMap((dpr) =>
    [room.roomScale(w,h), room.roomScale(w,h,room.ROOM_SCALE_FLOOR,room.ROOM_SCALE_WATCH_MAX), room.roomFit(w,h,dpr)]
      .flatMap((s) => [[0,0], [42,-19]].map(([x,y]) => ({ ...room.roomPlace(w,h,s,x,y), w: room.ROOM.w*s, h: room.ROOM.h*s })))));
  return { constants, unchanged, layouts, motion, rectangles };
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  process.stdout.write(JSON.stringify(snapshot()) + "\n");
}
