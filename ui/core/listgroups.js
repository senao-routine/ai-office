import { attentionQueue, labelParts, projectKey } from "./world.js";

const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;
const byName = (a, b) => compare(a.name, b.name) || compare(a.session, b.session);
const fold = (value) => String(value || "").normalize("NFC").toLowerCase();

/** 件数は検索に合う行の内訳。畳みは表示だけを変え、rows は保持する。 */
export function listGroups(rows, collapsed = new Set(), search = "") {
  const query = fold(search.trim());
  const projects = new Map();
  for (const row of rows) {
    const key = projectKey(row);
    if (!projects.has(key)) projects.set(key, []);
    projects.get(key).push(row);
  }

  const turn = [], groups = [];
  for (const [key, members] of projects) {
    // 同じフォルダの Codex より Claude のプロジェクト名を優先する。
    // 同順位は名前順。取得順や検索で代表の行が替わっても見出しは動かない。
    const names = members.filter((row) => row.projectName);
    names.sort((a, b) => Number(b.vendor === "claude") - Number(a.vendor === "claude")
      || compare(a.projectName, b.projectName));
    const name = names[0]?.projectName || (key.startsWith("cwd:") ? key.slice(4).split("/").pop() || "/" : key.replace(/^id:/, ""));
    const wholeProject = !query || fold(name).includes(query);
    const counts = { waiting: 0, working: 0, idle: 0 }, visible = [];
    for (const row of members) {
      if (!wholeProject && !fold(row.name).includes(query) && !fold(row.projectName).includes(query)) continue;
      if (row.attention) {
        counts.waiting++;
        turn.push(row);
      } else {
        counts[row.state === "working" ? "working" : "idle"]++;
        visible.push(row);
      }
    }
    if (!counts.waiting && !visible.length) continue;
    visible.sort((a, b) => Number(b.state === "working") - Number(a.state === "working") || byName(a, b));
    groups.push({ key, name, initial: labelParts(name).initial, counts, rows: visible,
      open: visible.length > 0 && (Boolean(query) || !collapsed.has(key)),
      turnSession: null });
  }
  const queue = attentionQueue(turn.sort(byName));
  const firstByProject = new Map();
  for (const row of queue) {
    const key = projectKey(row);
    if (!firstByProject.has(key)) firstByProject.set(key, row.session);
  }
  for (const group of groups) if (!group.rows.length) group.turnSession = firstByProject.get(group.key);
  groups.sort((a, b) => compare(a.name, b.name) || compare(a.key, b.key));
  return { turn: queue, groups };
}
