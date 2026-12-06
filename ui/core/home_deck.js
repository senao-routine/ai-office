import { cleanWait } from "./world.js";
import { sessionKind } from "./kind.js";

const order = ["working", "turn", "quota", "idle", "rest"];

function stage(entry) {
  const wait = entry.vendor !== "bot" && cleanWait(entry.wait);
  if (wait && (wait.k !== "idle" || entry.state !== "resting")) return wait.k;
  return sessionKind(entry) === "working" ? "working" : entry.state === "waiting" ? "idle" : "rest";
}

/** turnSessions follows the mounted approval slot and the existing turn cards.
 * Project names and membership come from the full (unfiltered) list catalog. */
export function homeDeck(catalog, turnSessions, triageSort) {
  const turns = [...new Set(turnSessions)].map(id => catalog.members.get(id)).filter(Boolean);
  const seen = new Set(turns.map(row => row.session));
  const remaining = [], groups = [];
  if (turns.length) groups.push({ turn: true, rows: turns });
  for (const group of catalog.groups) {
    const rows = [];
    for (const row of group.rows) {
      if (seen.has(row.session)) continue;
      seen.add(row.session);
      rows.push(row);
      remaining.push({ row, stage: stage(row.entry) });
    }
    if (rows.length) groups.push({ name: group.name, rows });
  }
  remaining.sort((a, b) => order.indexOf(a.stage) - order.indexOf(b.stage) || triageSort(a.row.entry, b.row.entry));
  return { remaining, groups };
}
