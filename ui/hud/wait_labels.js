// The PWA bundles these room words without the desktop HUD dictionary.
import { WAIT_WORDS } from "./wait_words.js";

const overlaps = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;

export function createWaitLabels(host, canvas, logicalWidth) {
  const nodes = new Map();
  let placed = [];
  const clear = () => {
    for (const node of nodes.values()) node.remove();
    nodes.clear();
    placed = [];
  };
  return {
    clear,
    boxes: () => placed,
    update(actors, lang, occupied = []) {
      const waiting = actors.filter((a) => !a.leaving && !a.walking && (a.wait?.k === "turn" || a.wait?.k === "quota"));
      if (!waiting.length) { clear(); return; }
      const words = WAIT_WORDS[lang === "en" ? "en" : "ja"];
      const bounds = host.getBoundingClientRect(), room = canvas.getBoundingClientRect();
      const scale = room.width / logicalWidth;
      const originX = bounds.left + host.clientLeft - host.scrollLeft;
      const originY = bounds.top + host.clientTop - host.scrollTop;
      const left = Math.max(room.left, bounds.left + host.clientLeft);
      const right = Math.min(room.right, bounds.left + host.clientLeft + host.clientWidth);
      const top = Math.max(room.top, bounds.top + host.clientTop);
      const bottom = Math.min(room.bottom, bounds.top + host.clientTop + host.clientHeight);
      placed = [];
      const keep = new Set();
      waiting.sort((a, b) => Number(a.wait.k === "quota") - Number(b.wait.k === "quota")
        || (a.wait.n ?? 100) - (b.wait.n ?? 100));
      for (const actor of waiting) {
        const { k, n } = actor.wait;
        let node = nodes.get(actor.key);
        if (!node) {
          node = document.createElement("span");
          node.className = "room-wait-label";
          host.append(node);
          nodes.set(actor.key, node);
        }
        keep.add(actor.key);
        node.title = words[`wait_${k}`];
        const label = k === "turn" && n ? words.wait_number(n) : node.title;
        if (node.textContent !== label) node.textContent = label;
        const x = room.left + (actor.x + 12) * scale;
        const y = room.top + ((actor.markTop ?? actor.y) - 2) * scale;
        const { width, height } = node.getBoundingClientRect();
        const dx = Math.min(Math.floor(right - width - originX),
          Math.max(Math.ceil(left - originX), Math.round(x - width / 2 - originX)));
        const dy = Math.floor(y - height - originY);
        const box = { left: originX + dx, top: originY + dy, right: originX + dx + width,
          bottom: originY + dy + height, width, height };
        const show = width > 0 && height > 0 && x >= left && x < right && box.left >= left
          && box.right <= right && box.top >= top && box.bottom <= bottom
          && !placed.some((b) => overlaps(box, b)) && !occupied.some((b) => overlaps(box, b));
        node.style.visibility = show ? "visible" : "hidden";
        if (show) {
          node.style.left = dx + "px";
          node.style.top = dy + "px";
          placed.push(box);
        }
      }
      for (const [key, node] of nodes) {
        if (!keep.has(key)) { node.remove(); nodes.delete(key); }
      }
    },
  };
}
