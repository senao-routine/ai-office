// Record the production renderer's canvas operations for the Pillow preview.
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { buildWorld } from "../ui/core/world.js";
import { roomWorldFields, tintHash, tintIndex } from "../ui/core/pxroom.js";
import { SESSION_COLORS } from "../ui/cockpit/palette.js";

const root = new URL("../", import.meta.url);
registerHooks({ resolve(specifier, context, next) {
  return next(specifier.startsWith("/ui/") ? new URL(specifier.slice(1), root).href : specifier, context);
} });
const { init } = await import("../ui/cockpit/room.js");
const { departmentBoard } = await import("../ui/hud/board.js");
const fixture = process.argv[2] === "empty" ? {} : JSON.parse(readFileSync(process.argv[2]));
const world = buildWorld(fixture);
const board = departmentBoard(fixture, world, (key) => key);
const surfaces = [], commands = [];
globalThis.document = { createElement(tag) {
  if (tag !== "canvas") throw new Error(tag);
  const id = surfaces.length;
  const ctx = {
    globalAlpha: 1,
    fillRect(x, y, w, h) { commands.push([id, "fill", x, y, w, h, this.fillStyle, this.globalAlpha]); },
    clearRect(x, y, w, h) { commands.push([id, "clear", x, y, w, h]); },
    drawImage(src, x, y) { commands.push([id, "image", src.id, x, y]); },
  };
  const canvas = { id, setAttribute() {}, getContext: () => ctx };
  surfaces.push(canvas);
  return canvas;
} };
let main;
const colors = tintIndex(board.map((g) => g.key), SESSION_COLORS.length);
const room = init({ host: { append(c) { main = c; } }, frozen: () => true, keepPrev: false,
  scale: 1, colorOf: (key) => SESSION_COLORS[colors.get(key) ?? tintHash(key) % SESSION_COLORS.length] });
const counts = room.draw(roomWorldFields(world, fixture), board, 0, { month: 12 });
const { drawCalls, missingCells, missingTiles } = room.stats();
if (missingCells || missingTiles) throw new Error("missing room artwork");
process.stdout.write(JSON.stringify({ main: main.id, sizes: surfaces.map((c) => [c.width, c.height]),
  commands, drawCalls, counts }));
