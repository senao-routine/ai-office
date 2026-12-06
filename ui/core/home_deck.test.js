import test from "node:test";
import assert from "node:assert/strict";
import { homeDeck } from "./home_deck.js";
import { listGroups } from "./listgroups.js";

function catalogOf(entries) {
  const rows = entries.map(entry => ({...entry, entry, name: entry.session,
    projectKey: "name:" + entry.dept, projectName: entry.dept}));
  return {...listGroups(rows, new Set(["name:B"])), members: new Map(rows.map(row => [row.session, row]))};
}

const compare = (a, b) => a.session.localeCompare(b.session);
const sessionIds = rows => rows.map(row => row.session);

test("ホームは決裁・質問の表示順、作業中、順番、枠、指示待ち、休憩", () => {
  const employees = [
    ["rest", "resting"], ["quota", "working", "quota"], ["idle", "waiting"], ["job-b", "working"],
    ["queue", "waiting", "turn"], ["job-a", "working"], ["question", "waiting"], ["approval", "waiting"],
  ].map(([session, state, k]) => ({session, state, dept: session === "job-a" ? "A" : "B",
    wait: k && {k}, attention: ["approval", "question"].includes(session)}));
  const catalog = catalogOf(employees);
  const {remaining, groups} = homeDeck(catalog, ["approval", "question", "approval"], compare);
  assert.deepEqual(remaining.map(r => r.row.session), ["job-a", "job-b", "queue", "quota", "idle", "rest"]);
  assert.deepEqual(remaining.map(r => r.stage), ["working", "working", "turn", "quota", "idle", "rest"]);
  assert.deepEqual(sessionIds(groups[0].rows), ["approval", "question"]);
  assert.deepEqual(groups.slice(1).map(g => g.name), ["A", "B"]);
  const index = groups.flatMap(g => sessionIds(g.rows)).sort();
  assert.deepEqual(index, sessionIds(employees).sort());
});

test("誰もいないときと、あなたの番が空のとき", () => {
  const run = employees => homeDeck(catalogOf(employees), [], compare);
  assert.deepEqual(run([]), {remaining: [], groups: []});
  const old = run([{session:"first", dept:"A", state:"waiting"}, {session:"last", dept:"A", state:"resting"}]);
  assert.deepEqual(old.remaining.map(r => r.stage), ["idle", "rest"]);
  assert.deepEqual(old.groups.map(g => g.name), ["A"]);
});
