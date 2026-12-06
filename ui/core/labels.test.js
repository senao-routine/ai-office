import test from "node:test";
import assert from "node:assert/strict";
import { occupiedIslandProjects, overlayBox, roomLabels } from "./labels.js";
import { listGroups } from "./listgroups.js";
import { decodeLocalSetting, encodeLocalSetting, settingsByKey, settingsForSurface } from "./settings_schema.js";

const people = Array.from({ length: 16 }, (_, i) => ({
  id: "project", session: `s${i}`, projectName: "Studio", name: `Desk ${i}`, state: i < 8 ? "working" : "resting",
}));
const ids = (labels) => labels.map((item) => item.id);

test("休憩・列・会議・移動中の人だけのプロジェクトは島の看板を出さない", () => {
  const occupants = ["lounge", "queue", "meeting", "external"].map((zone) =>
    ({ projectKey: zone, zone, seat: 0, atSeat: true }));
  occupants.push(
    { projectKey: "walking", zone: "desk", seat: 1, atSeat: true, moving: true },
    { projectKey: "away", zone: "desk", seat: 2, atSeat: false },
    { projectKey: "overflow", zone: "desk", seat: -1, atSeat: true });
  assert.equal(occupiedIslandProjects(occupants, 2).size, 0);
});

test("同じ島に一人でも着席していれば看板を出し、最後の一人が離席すると消す", () => {
  const desk = { projectKey: "Studio", zone: "desk", seat: 0, atSeat: true };
  const walking = { ...desk, seat: 2, moving: true };
  const meeting = { ...desk, seat: 3, zone: "meeting" };
  const occupants = [walking, meeting, desk, { ...desk, seat: 1 }];
  assert.deepEqual(occupiedIslandProjects(occupants, 2), new Map([[0, new Set(["Studio"])]]));
  assert.deepEqual(occupiedIslandProjects(occupants, 1, true), new Map([[0, new Set(["Studio"])]]));
  assert.equal(occupiedIslandProjects([walking, meeting], 2).size, 0);
});

test("自動では仕事中でも通常の窓に常時名札を出さない", () => {
  assert.deepEqual(roomLabels({ agents: people }), []);
  const [item] = roomLabels({ agents: people, hovered: "s4" });
  assert.deepEqual([item.id, item.name, item.project, item.state], ["s4", "Desk 4", "Studio", "app_working"]);
});

test("一覧と同じトリアージ番号。複数の理由がある人には一枚だけ出す", () => {
  const agents = [
    { ...people[0], name: "A", attention: true, approvalMin: 2 },
    { ...people[1], name: "B", attention: true, question: "Ready?" },
    { ...people[2], name: "C", attention: true, approvalMin: 20 },
  ];
  const { turn, groups } = listGroups(agents);
  const labels = roomLabels({ agents, turn, selected: "s2", hovered: "s2" });
  assert.deepEqual(ids(labels), ["s2", "s1", "s0"]);
  assert.equal(groups[0].turnSession, "s2");
  assert.deepEqual(labels.map((item) => item.number), [1, 2, 3]);
  assert.ok(labels[0].selected && labels[0].hovered);
  assert.equal(labels[0].state, "app_waiting");
});

test("自動の大きな部屋は 6 枚。待ち、選択、ホバー、作業の順を守る", () => {
  const options = { agents: people, turn: [people[11], people[9]], selected: "s13", hovered: "s12" };
  const large = roomLabels({ ...options, large: true });
  assert.deepEqual(ids(large), ["s11", "s9", "s13", "s12", "s0", "s1"]);
  assert.deepEqual(large.map((item) => item.priority), [0, 0, 1, 2, 3, 3]);
  assert.deepEqual(ids(roomLabels(options)), ids(large).slice(0, 4));
  const crowded = { ...options, turn: people.slice(0, 7) };
  assert.deepEqual(ids(roomLabels(crowded)), ["s0", "s1", "s13", "s12"]);
  assert.deepEqual(ids(roomLabels({ ...crowded, large: true })), ["s0", "s1", "s2", "s3", "s4", "s5"]);
});

test("短い名札は Unicode 12 文字まで。指した人は名前・プロジェクト・状態を保つ", () => {
  const agent = { ...people[1], name: "𠮷".repeat(14) };
  const options = { agents: [agent], selected: agent.session };
  assert.equal(roomLabels(options)[0].name, "𠮷".repeat(12) + "…");
  const [detail] = roomLabels({ ...options, hovered: agent.session });
  assert.equal(detail.name, agent.name);
  assert.equal(detail.project, agent.projectName);
  assert.equal(detail.state, "app_working");
});

test("拡大中は重なる下位の名札を間引き、小窓との衝突は最寄りの空きへずらす", () => {
  const viewport = { width: 300, height: 300 };
  const first = { left: 12, top: 20, width: 60, height: 20 };
  const next = { ...first, left: 36 };
  assert.deepEqual(overlayBox(first, viewport, []), first);
  assert.equal(overlayBox(next, viewport, [{ ...first, nameLabel: true }], { cullNames: true }), null);
  const moved = overlayBox(next, viewport, [first], { cullNames: true });
  assert.ok(moved.top >= first.top + first.height || moved.top + moved.height <= first.top);
  assert.deepEqual(overlayBox(next, viewport, [{ ...first, nameLabel: true }]), moved);
});

test("いつもは休憩中を含め最大 12、出さないは待ち番号だけ", () => {
  const opts = { agents: people, turn: [people[15]], hovered: "s13", selected: "s14" };
  const always = roomLabels({ ...opts, mode: "always" });
  assert.equal(always.length, 12);
  assert.deepEqual(ids(always).slice(0, 3), ["s15", "s14", "s13"]);
  const off = roomLabels({ ...opts, mode: "off", hovered: "s15", large: true });
  assert.deepEqual(off.map(({ id, number, name, project, state }) => [id, number, name, project, state]),
    [["s15", 1, "", "", ""]]);
  assert.deepEqual(roomLabels({ ...opts, turn: [], mode: "off" }), []);
  const setting = settingsByKey.labels;
  assert.equal(setting.store.name, "aioffice.app.labels");
  assert.equal(decodeLocalSetting(setting, "invalid"), "auto");
  for (const mode of ["auto", "always", "off"]) assert.equal(decodeLocalSetting(setting, encodeLocalSetting(setting, mode)), mode);
  assert.deepEqual(["app", "iso", "cockpit"].filter((s) => settingsForSurface(s).includes(setting)), ["app"]);
});

test("看板は 1 プロジェクトに 1 枚・いちばん人の多い島・同数なら先に見つかった島（本番の実データで works の看板が 5 枚並んだ・2026-11-19）", () => {
  const at = (projectKey, seat) => ({ projectKey, zone: "desk", seat, atSeat: true, moving: false });
  // works が島 0（1 人）・島 1（2 人）・島 2（1 人）に座り、ai-office は島 0 に 1 人
  const islands = occupiedIslandProjects([at("works", 0), at("ai", 1), at("works", 2), at("works", 3), at("works", 4)], 2);
  const where = (key) => [...islands].filter(([, keys]) => keys.has(key)).map(([i]) => i);
  assert.deepEqual(where("works"), [1], "いちばん人の多い島（島 1）に 1 枚だけ");
  assert.deepEqual(where("ai"), [0]);
  // 同数なら先に見つかった島
  const tie = occupiedIslandProjects([at("p", 4), at("p", 0)], 2);
  assert.deepEqual([...tie].filter(([, k]) => k.has("p")).map(([i]) => i), [2]);
  // 歩いている・席に着いていない・机でない人は数えない
  const none = occupiedIslandProjects([{ ...at("q", 0), moving: true }, { ...at("q", 2), atSeat: false }, { ...at("q", 4), zone: "rest" }], 2);
  assert.equal(none.size, 0);
});
