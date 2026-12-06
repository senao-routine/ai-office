import test from "node:test";
import assert from "node:assert/strict";
import { listGroups } from "./listgroups.js";
import { buildWorld } from "./world.js";

const row = (session, extra) => ({ session, name: session, projectName: "works", cwd: "/projects/works", ...extra });
const ask = row("Review", { attention: true, state: "working" });
const work = row("Draft", { state: "working" });
const idle = row("Archive", { state: "waiting" });
const other = row("Read", { cwd: "/projects/books", projectName: "books" });

test("あなたの番は一度だけ並び、所属する枠に待ち件数を残す", () => {
  const { turn, groups } = listGroups([ask, idle, work]);
  assert.deepEqual(turn, [ask]);
  assert.deepEqual(groups[0].rows, [work, idle]);
  assert.deepEqual(groups[0].counts, { waiting: 1, working: 1, idle: 1 });
  assert.equal(groups[0].turnSession, null);
  assert.deepEqual(listGroups([]), { turn: [], groups: [] });
});

test("部屋と一覧で、正規化した cwd・既存キー・cwd がない時のキーがそろう", () => {
  const roster = [
    row("a", { cwd: "/projects/cafe\u0301/" }), row("b", { cwd: "/projects/café" }),
    row("c", { cwd: "", projectId: "parent" }), row("d", { projectKey: "known" }),
    row("e", { cwd: "/elsewhere/works" }),
  ];
  const { groups } = listGroups(roster);
  const room = buildWorld({ roster });
  assert.equal(groups.length, 4);
  for (const group of groups) {
    for (const m of group.rows) {
      const agent = room.agents.find((a) => a.session === m.session);
      assert.equal(group.key, agent.projectKey);
    }
  }
});

test("タブの頭文字は同名の3D名札とそろい、検索でも変わらない", () => {
  const roster = ["20260714 - ai-office", "xpost製品化", "フ\u3099ログ", "𠮷野", "制作本部(works)"].map((name, i) => ({
    name, session: `s${i}`, cwd: `/projects/${i}`,
  }));
  const { agents } = buildWorld({ roster });
  for (const [i, expected] of ["A", "X", "ブ", "𠮷", "W"].entries()) {
    const agent = agents.find((a) => a.session === roster[i].session);
    const [group] = listGroups(agents, new Set(), agent.name).groups;
    assert.equal(group.name, agent.name);
    assert.equal(group.initial, expected);
    assert.equal(group.initial, agent.badge);
  }
});

test("待ち行だけのタブは同じプロジェクトの表示中の先頭行を指す", () => {
  const next = row("Second", { attention: true }), earlier = { ...other, name: "A", attention: true };
  const rows = [next, earlier, ask];
  const collapsed = new Set(["cwd:/projects/works"]);
  const { groups, turn } = listGroups(rows, collapsed);
  const works = groups.find((g) => g.name === "works");
  assert.deepEqual(turn, [earlier, ask, next]);
  assert.equal(works.turnSession, ask.session);
  assert.deepEqual(works.rows, []);
  assert.equal(works.open, false);
  assert.equal(works.counts.waiting, 2);
  assert.equal(groups.find((g) => g.name === "books").turnSession, earlier.session);
  const [filtered] = listGroups([...rows, work], collapsed, "Second").groups;
  assert.equal(filtered.turnSession, next.session);
  assert.equal(filtered.open, false);
});

test("畳みはプロジェクト単位で、検索中だけ一致した枠が開く", () => {
  const rows = [ask, idle, work, other];
  const collapsed = new Set(["cwd:/projects/works"]);
  assert.deepEqual(listGroups(rows, collapsed).groups.map((g) => g.open), [true, false]);
  const { groups, turn } = listGroups(rows, collapsed, "  dRaFt  ");
  assert.equal(groups.length, 1);
  assert.equal(groups[0].open, true);
  assert.deepEqual(groups[0].rows, [work]);
  assert.deepEqual(groups[0].counts, { waiting: 0, working: 1, idle: 0 });
  assert.deepEqual(turn, []);
  assert.deepEqual(listGroups(rows, collapsed, "WORKS").turn, [ask]);
  const waitingOnly = listGroups(rows, collapsed, "review");
  assert.deepEqual(waitingOnly.turn, [ask]);
  assert.deepEqual(waitingOnly.groups[0].rows, []);
  assert.equal(waitingOnly.groups[0].counts.waiting, 1);
  assert.deepEqual(listGroups(rows, collapsed, "missing"), { turn: [], groups: [] });
  assert.equal(listGroups(rows, collapsed).groups[1].open, false);
});

test("入力順が変わっても枠の名前・頭文字・並びと各枠の行順が変わらない", () => {
  const rows = Object.freeze([ask, other, idle, work, row("Other ask", { attention: true }),
    row("a", { name: "Same", state: "working", vendor: "codex", projectName: "Codex" }),
    row("b", { name: "Same", state: "working", vendor: "claude" })]);
  const result = listGroups(rows);
  assert.deepEqual(result.groups.map((g) => g.name), ["books", "works"]);
  assert.deepEqual(result.groups[1].rows.map((r) => r.session), ["Draft", "a", "b", "Archive"]);
  assert.deepEqual(listGroups([...rows].reverse()), result);
});
