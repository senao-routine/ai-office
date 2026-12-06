import { PX_CELLS, PX_CELL_W } from "../cockpit/cells.js";
import { PALETTE, SESSION_COLORS, dimTint } from "../cockpit/palette.js";
import { tintHash } from "../core/pxroom.js";

const HEAD_ROWS = 17;

export function drawFace(vendor, session) {
  const rows = (PX_CELLS[vendor] || PX_CELLS.claude).idle0;
  const canvas = document.createElement("canvas");
  canvas.width = PX_CELL_W;
  canvas.height = HEAD_ROWS;
  canvas.setAttribute("aria-hidden", "true");
  let ctx;
  try { ctx = canvas.getContext("2d"); } catch { return null; }
  if (!ctx) return null;
  const tint = SESSION_COLORS[tintHash(session) % SESSION_COLORS.length];
  const colors = { ...PALETTE, a: tint, c: dimTint(tint) };
  rows.slice(0, HEAD_ROWS).forEach((row, y) => {
    for (let x = 0; x < row.length; x++) {
      const color = colors[row[x]];
      if (!color) continue;
      ctx.fillStyle = color;
      ctx.fillRect(x, y, 1, 1);
    }
  });
  return canvas;
}
