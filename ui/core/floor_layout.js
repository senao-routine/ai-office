import { ROOM, SLOTS } from "./pxroom.js";

const clamp = (n, low, high) => Math.max(low, Math.min(n, high));
const overlaps = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

// 席の下を起点に、縦は障害物の上下端、横は空いている区間から最も近い位置を探す。
function nearSeat(seat, w, h, width, height, occupied, reach) {
  const gap = 4;
  if (w <= 0 || h <= 0) return null;
  const x0 = Math.round(seat.x + (seat.w - w) / 2), yCenter = Math.round(seat.y + (seat.h - h) / 2);
  const y0 = seat.y + seat.h + gap;
  const left = Math.max(gap, x0 - reach.x), right = Math.min(width - w - gap, x0 + reach.x);
  const top = Math.max(gap, yCenter - reach.y), bottom = Math.min(height - h - gap, yCenter + reach.y);
  if (right < left || bottom < top) return null;
  const ys = new Set([clamp(y0, top, bottom), top, bottom]);
  for (const box of occupied) {
    ys.add(clamp(box.y - h - gap, top, bottom));
    ys.add(clamp(box.y + box.h + gap, top, bottom));
  }
  let best = null, distance = Infinity;
  for (const y of ys) {
    const dy = (y - y0) ** 2;
    if (dy >= distance) continue;
    const obstacles = occupied.filter((r) => y < r.y + r.h + gap && r.y < y + h + gap);
    const xs = [clamp(x0, left, right), left, right];
    for (const r of obstacles) xs.push(r.x - w - gap, r.x + r.w + gap);
    for (const x of xs) {
      const d = dy + (x - x0) ** 2;
      if (x < left || x > right || d >= distance) continue;
      const box = { x, y, w, h };
      if (obstacles.some((r) => overlaps({ x: x - gap, y: y - gap, w: w + 2 * gap, h: h + 2 * gap }, r))) continue;
      best = box; distance = d;
    }
  }
  return best;
}

function robotBox(p, scale, left, top) {
  return { x: left + (p.x - 2) * scale, y: top + (p.y - 4) * scale,
    w: (ROOM.robot.w + 4) * scale, h: (ROOM.robot.h + 4) * scale };
}

const seatOf = (a) => SLOTS[a.zone]?.[a.slot] || a;

// 席の矩形は予約済み。移動したロボに札がかかったときだけ置き直す。
export function floorCardCoversActor(plan, actors) {
  for (const a of actors) {
    const seat = seatOf(a);
    if (seat.x === a.x && seat.y === a.y) continue;
    const body = robotBox(a, plan.scale, plan.left, plan.top);
    for (const box of plan.pins.values()) if (overlaps(box, body)) return true;
  }
  return false;
}

export function floorLayout(actors, width, height) {
  const scale = Math.max(1, Math.floor(2 * Math.min(width / ROOM.w, height / ROOM.h))) / 2;
  const left = Math.round((width - ROOM.w * scale) / 2), top = Math.round((height - ROOM.h * scale) / 2);
  const rect = (p) => robotBox(p, scale, left, top);
  const seats = actors.map((a) => rect(seatOf(a)));
  const bodies = seats.slice();
  actors.forEach((a, i) => {
    const body = rect(a);
    if (body.x !== seats[i].x || body.y !== seats[i].y) bodies.push(body);
  });

  // 席から机二つ分以内の空きを使う。二行札の横幅は机一つ分から札の間隔を引く。
  const pitch = ROOM.desk.pitchX * scale;
  const reach = { x: 2 * pitch, y: 2 * ROOM.desk.pitchY * scale };
  const mediumWidth = Math.min(224, pitch - 4, width - 8);
  const sizes = {
    wide: { w: 232, h: 108, reach },
    medium: { w: mediumWidth, h: 56, reach },
    compact: { w: Math.min(168, width - 8), h: 32, reach: { x: width, y: height } },
  };
  function arrange(initialTier) {
    const occupied = bodies.slice(), pins = new Map(), docked = [];
    function place(i, tier) {
      const { w, h, reach } = sizes[tier];
      const box = nearSeat(seats[i], w, h, width, height, occupied, reach);
      if (!box) return false;
      pins.set(actors[i].session, { ...box, tier });
      occupied.push(box);
      return true;
    }
    const remaining = [];
    for (let i = 0; i < actors.length; i++) {
      // 二行を読む幅を確保する。中の札を先に配り、余った空きへ一行札を置く。
      if ((initialTier === "wide" || mediumWidth >= 112) && place(i, initialTier)) continue;
      if (initialTier === "wide") return null;
      remaining.push(i);
    }
    for (const i of remaining) {
      if (!place(i, "compact")) docked.push(actors[i].session);
    }
    return { scale, left, top, pins, docked };
  }
  return arrange("wide") ?? arrange("medium");
}
