/** 各描画方式の現在位置と着席状態から、看板を出す島とプロジェクトを決める。 */
// 看板は 1 プロジェクトに 1 枚（いちばん人の多い島・同数なら先に見つかった島）。島ごとに出すと、席の多いプロジェクト（works で 5 島）の
// 同じ看板が部屋に何枚も並んで「名札だらけ」に戻った（本番の実データ 2026-11-19）。第 3 引数は互換のために受けるだけ（いつも 1 枚）。
export function occupiedIslandProjects(occupants, seatsPerIsland, _onePerProject = true) {
  const counts = new Map();   // projectKey → Map(island → 人数)（挿入順＝先に見つかった順）
  for (const { projectKey, zone, seat, atSeat, moving } of occupants) {
    if (zone !== "desk" || moving || !atSeat || !Number.isInteger(seat) || seat < 0) continue;
    const island = Math.floor(seat / seatsPerIsland);
    if (!counts.has(projectKey)) counts.set(projectKey, new Map());
    const byIsland = counts.get(projectKey);
    byIsland.set(island, (byIsland.get(island) || 0) + 1);
  }
  const islands = new Map();
  for (const [projectKey, byIsland] of counts) {
    let best = null, most = 0;
    for (const [island, n] of byIsland) if (n > most) { best = island; most = n; }
    if (!islands.has(best)) islands.set(best, new Set());
    islands.get(best).add(projectKey);
  }
  return islands;
}

/** turn は一覧全体の順。検索やプロジェクトで絞っても同じ番号を使う。 */
export function roomLabels({ agents = [], selected, hovered, turn = [], large = false, mode = "auto" }) {
  const numbers = new Map(turn.map((agent, i) => [agent.session || agent.id, i + 1]));
  const labels = [];
  const seen = new Set();
  for (const agent of agents) {
    const id = agent.session || agent.id;
    if (!id || seen.has(id)) continue;
    seen.add(id);
    const number = numbers.get(id) || 0;
    const isSelected = id === selected, isHovered = id === hovered;
    let priority;
    if (number) priority = 0;
    else if (mode === "off") continue;
    else if (isSelected) priority = 1;
    else if (isHovered) priority = 2;
    else if ((large || mode === "always") && agent.state === "working") priority = 3;
    else if (mode === "always") priority = 4;
    else continue;

    const name = String(agent.name || "");
    const chars = Array.from(name);
    const short = chars.length > 12 ? chars.slice(0, 12).join("") + "…" : name;
    const detail = mode !== "off" && isHovered;
    labels.push({ id, priority, number, selected: isSelected, hovered: isHovered,
      name: mode === "off" ? "" : detail ? name : short,
      project: detail ? agent.projectName : "", state: detail ? (number ? "app_waiting"
        : agent.state === "working" ? "app_working" : "app_resting") : "" });
  }
  labels.sort((a, b) => a.priority - b.priority || a.number - b.number);
  if (mode === "off") return labels;
  if (mode === "always") return labels.slice(0, 12);
  if (large) return labels.slice(0, 6);
  if (labels.length <= 4) return labels;
  // 通常の窓では、待ち行列が長くても今指した人と開いている会話を識別できるようにする。
  const active = labels.filter((item) => item.selected || item.hovered);
  const waiting = labels.filter((item) => !item.selected && !item.hovered).slice(0, 4 - active.length);
  const keep = new Set([...active, ...waiting]);
  return labels.filter((item) => keep.has(item));
}

const overlaps = (a, b) => a.left < b.left + b.width && b.left < a.left + a.width
  && a.top < b.top + b.height && b.top < a.top + a.height;

/** occupied は表示優先順に確定した矩形（小窓を含む）。広い部屋では上位の名札を動かさない。 */
export function overlayBox({ left, top, width, height }, viewport, occupied, { cullNames = false, footOnly = false } = {}) {
  const clamp = (n, max) => Math.round(Math.max(2, Math.min(n, max - 2)));
  const box = (x, y) => ({ left: clamp(x, viewport.width - width), top: clamp(y, viewport.height - height), width, height });
  if (width > viewport.width - 4 || height > viewport.height - 4) return null;
  const origin = box(left, top);
  const blocked = (b) => (footOnly && b.top < Math.round(top)) || occupied.some((other) => overlaps(b, other));
  if (!blocked(origin)) return origin;
  if (cullNames && occupied.some((b) => b.nameLabel && overlaps(origin, b))) return null;
  const options = occupied.flatMap((b) => [box(origin.left, b.top - height - 2), box(origin.left, b.top + b.height + 2),
    box(b.left - width - 2, origin.top), box(b.left + b.width + 2, origin.top)]);
  const distance = (b) => Math.hypot(origin.left - b.left, origin.top - b.top);
  return options.filter((b) => !blocked(b)).sort((a, b) => distance(a) - distance(b))[0] || null;
}
