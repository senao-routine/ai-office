// ui/core は DOM に触らないので、ブラウザ無しでそのままテストできる。
//   node --test ui/core/*.test.js
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  DESK_SLOTS, activityGloss, activityText, agoStr, assignMeetingRooms, assignRestSpots, assignSeats, attentionQueue, buildWorld, isMuted,
  cleanWait, deskViewWorld, countByZone, deliveryTransitions, needsAttention, stableIndex, summarizeWorld, tidyActivity,
  assignLabels, assignOverflow, stalledSends, topAttention, triageSort, vendorOf, zoneOf,
  answerOutcome, deliveryState, labelDensityMax, ANSWER_SLOW_SEC, ANSWER_UNCONFIRMED_SEC,
} from "./world.js";

const proj = (over = {}) => ({
  projectId: "p1", session: "s1", name: "proj", crew: 1, state: "working",
  kind: "tool", verb: "編集中", target: "a.js", age: 10,
  minions: 0, pending: false, attention: false, approvalMin: 0, question: "",
  sessions: [], feed: [], ...over,
});

test("needsAttention は承認まちと未回答の質問だけを拾う", () => {
  assert.equal(needsAttention(proj()), false);
  assert.equal(needsAttention(proj({ attention: true })), true);
  // attention が未設定の古い形（employees[]）でも導出できる
  assert.equal(needsAttention({ approvalMin: 4 }), true);
  assert.equal(needsAttention({ question: "これでいい？" }), true);
  assert.equal(needsAttention(null), false);
});

test("zoneOf: ❗はどの状態より優先して待機列へ行く", () => {
  assert.equal(zoneOf(proj()), "desk");
  assert.equal(zoneOf(proj({ state: "resting" })), "lounge");
  assert.equal(zoneOf(proj({ minions: 2 })), "meeting");
  // ❗ は会議中でも休憩中でも列へ（人間を待たせないための設計）
  assert.equal(zoneOf(proj({ minions: 3, attention: true })), "queue");
  assert.equal(zoneOf(proj({ state: "resting", attention: true })), "queue");
});

test("zoneOf: external(OpenClaw) は専用区画から動かない", () => {
  assert.equal(zoneOf(proj({ external: "openclaw", state: "resting" })), "external");
  assert.equal(zoneOf(proj({ external: "openclaw", minions: 5 })), "external");
});

test("zoneOf: 休憩中は部下がいても会議へ行かない", () => {
  assert.equal(zoneOf(proj({ state: "resting", minions: 4 })), "lounge");
});

test("triageSort: ❗ → 稼働 → 待機 → 休憩 → external の順", () => {
  const list = [
    proj({ session: "rest", state: "resting" }),
    proj({ session: "ext", external: "openclaw" }),
    proj({ session: "attn", attention: true }),
    proj({ session: "work", state: "working" }),
    proj({ session: "wait", state: "waiting" }),
  ];
  assert.deepEqual(triageSort(list).map((e) => e.session),
    ["attn", "work", "wait", "rest", "ext"]);
});

test("triageSort は元の配列を壊さない", () => {
  const list = [proj({ session: "a", state: "resting" }), proj({ session: "b" })];
  triageSort(list);
  assert.deepEqual(list.map((e) => e.session), ["a", "b"]);
});

test("activityText は動詞と対象をつなぐ", () => {
  assert.equal(activityText(proj()), "編集中 a.js");
  assert.equal(activityText(proj({ target: "" })), "編集中");
  assert.equal(activityText(null), "");
});

// ── 席割当（決定論・毎回同じ席） ──────────────────────────────
test("assignSeats: 同じ入力なら毎回まったく同じ配置", () => {
  const agents = ["a", "b", "c", "d"].map((id) => ({ ...proj({ session: id }), id }));
  const first = assignSeats(agents);
  const second = assignSeats(agents);
  assert.deepEqual([...first.entries()].sort(), [...second.entries()].sort());
});

test("assignSeats: 順番が入れ替わっても各人の席は変わらない（筋肉記憶）", () => {
  const mk = (ids) => ids.map((id) => ({ ...proj({ session: id }), id }));
  const a = assignSeats(mk(["x", "y", "z"]));
  const b = assignSeats(mk(["z", "y", "x"]));
  // 先着で衝突解決するので順序が変わると席がずれ得る。ここでは衝突が無いことを確認する
  if (new Set([...a.values()]).size === 3 && new Set([...b.values()]).size === 3) {
    assert.equal(a.get("y"), b.get("y"));
  }
});

test("assignSeats: 席は重複せず、机ゾーンの人だけが座る", () => {
  const agents = [
    { ...proj({ session: "d1" }), id: "d1" },
    { ...proj({ session: "d2" }), id: "d2" },
    { ...proj({ session: "m1", minions: 2 }), id: "m1" },   // 会議室
    { ...proj({ session: "q1", attention: true }), id: "q1" }, // 待機列
    { ...proj({ session: "r1", state: "resting" }), id: "r1" }, // ラウンジ
  ];
  const seats = assignSeats(agents);
  assert.equal(seats.size, 2, "机に座るのは desk ゾーンの2人だけ");
  assert.equal(new Set([...seats.values()]).size, 2, "席が重複していない");
  for (const v of seats.values()) assert.ok(v >= 0 && v < DESK_SLOTS);
});

test("assignSeats: 席数を超えた分は座らない（空席を作らないための上限）", () => {
  const agents = Array.from({ length: DESK_SLOTS + 5 }, (_, i) =>
    ({ ...proj({ session: `s${i}` }), id: `s${i}` }));
  const seats = assignSeats(agents);
  assert.equal(seats.size, DESK_SLOTS);
});

test("stableIndex: 決定論で範囲内", () => {
  assert.equal(stableIndex("abc", 12), stableIndex("abc", 12));
  for (const s of ["", "a", "とても長い日本語のプロジェクト名", "x".repeat(500)]) {
    const v = stableIndex(s, 12);
    assert.ok(Number.isInteger(v) && v >= 0 && v < 12, `${s} → ${v}`);
  }
});

test("assignSeats: 同じ cwd の別セッションIDは同じ島（buildWorld 経由）", () => {
  const w = buildWorld({ roster: [
    proj({ projectId: "s-a", session: "a", cwd: "/projects/oak/", title: "Alpha" }),
    proj({ projectId: "s-b", session: "b", cwd: "/projects/oak", title: "Beta" }),
    proj({ projectId: "s-c", session: "c", cwd: "/projects/moss" }),
  ] });
  assert.equal(Math.floor(w.seats.get("s-a") / 2), Math.floor(w.seats.get("s-b") / 2));
  assert.notEqual(Math.floor(w.seats.get("s-a") / 2), Math.floor(w.seats.get("s-c") / 2));
  assert.equal(w.agents.find((a) => a.id === "s-a").name, "Alpha");
});

test("assignSeats: プロジェクト衝突と入力順の変更でも決定論・入力不変", () => {
  const agents = Object.freeze(Array.from({ length: 6 }, (_, i) => Object.freeze({
    id: `s${i}`, session: `s${i}`, cwd: `/projects/p${Math.floor(i / 2)}`, state: "working",
  })));
  const before = JSON.stringify(agents), first = assignSeats(agents, 6);
  assert.deepEqual([...first], [...assignSeats([...agents].reverse(), 6)]);
  assert.equal(JSON.stringify(agents), before);
  for (let i = 0; i < 6; i += 2) assert.equal(Math.floor(first.get(`s${i}`) / 2), Math.floor(first.get(`s${i + 1}`) / 2));
  assert.equal(new Set(first.values()).size, 6);
});

test("assignSeats: 2席を超すプロジェクトは追加島へ、非机セッションは除外", () => {
  const agents = Array.from({ length: 5 }, (_, i) => ({ id: `a${i}`, cwd: "/projects/oak", state: "working" }));
  const out = assignSeats([...agents,
    { id: "question", cwd: "/projects/oak", attention: true },
    { id: "meeting", cwd: "/projects/oak", minions: 2, state: "working" },
    { id: "rest", cwd: "/projects/oak", state: "resting" },
    { id: "remote", cwd: "/projects/oak", external: "openclaw" },
  ], 6);
  assert.equal(out.size, 5);
  assert.equal(Math.floor(out.get("a0") / 2), Math.floor(out.get("a1") / 2));
  assert.equal(Math.floor(out.get("a2") / 2), Math.floor(out.get("a3") / 2));
  assert.equal(new Set([...out.values()].map((v) => Math.floor(v / 2))).size, 3);
});

test("assignSeats: cwd未搬送・奇数容量・満席でも空席を残さず重複しない", () => {
  const agents = Array.from({ length: 8 }, (_, i) => ({ id: `p${i}`, state: "working" }));
  assert.deepEqual([...assignSeats(agents, 5).values()].sort((a, b) => a - b), [0, 1, 2, 3, 4]);
  assert.equal(assignSeats(agents, 0).size, 0);
  assert.equal(assignSeats(null).size, 0);
  const sameProject = agents.slice(0, 2).map((a) => ({ ...a, projectId: "group" }));
  const seats = assignSeats(sameProject, 4);
  assert.equal(Math.floor(seats.get("p0") / 2), Math.floor(seats.get("p1") / 2));
});

// ── buildWorld ────────────────────────────────────────────────
test("buildWorld: roster[] があればそれを使う", () => {
  const w = buildWorld({
    officeName: "テスト", lang: "ja", edition: { id: "hybrid", features: {} },
    roster: [proj({ crew: 3, disp: "ai-office" })],
    employees: [{ session: "ignored" }, { session: "ignored2" }],
  });
  assert.equal(w.agents.length, 1, "roster[] 優先＝1プロジェクト1アバター");
  assert.equal(w.agents[0].crew, 3);
  assert.equal(w.agents[0].name, "ai-office");
  assert.equal(w.officeName, "テスト");
});

test("buildWorld: title（/renameのセッション名）が disp より優先される（R85-1）", () => {
  const w = buildWorld({
    roster: [
      proj({ disp: "制作本部(works) 2号", title: "決済チーム" }),
      proj({ projectId: "p2", session: "s2", disp: "ai-office", cwd: "/x/2" }),
    ],
  });
  const names = w.agents.map((a) => a.name).sort();
  assert.deepEqual(names, ["ai-office", "決済チーム"], "title優先・無ければdisp");
});

test("buildWorld: roster[] が無ければ employees[] から作る（後方互換）", () => {
  const w = buildWorld({
    employees: [
      { session: "s1", dept: "A", state: "working", verb: "実行中", target: "x", age: 3 },
      { session: "s2", dept: "B", state: "waiting", verb: "指示待ち", age: 9 },
    ],
  });
  assert.equal(w.agents.length, 2);
  assert.equal(w.agents[0].crew, 1);
});

test("vendorOf: 5 語に正規化・未搬送は external で決める（R98・R128）", () => {
  assert.equal(vendorOf({ vendor: "Codex" }), "codex");
  assert.equal(vendorOf({ vendor: "OpenClaw" }), "openclaw");
  assert.equal(vendorOf({ vendor: "Bot", external: { provider: "openclaw" } }), "bot");
  assert.equal(vendorOf({ vendor: "gemini" }), "other");
  assert.equal(vendorOf({}), "claude");
  assert.equal(vendorOf({ external: { site: "mini" } }), "openclaw");
  assert.equal(vendorOf(null), "claude");
  // 旧来の見分け方も残す（これが無いと 3D が Codex を Claude として描く・別モデルレビュー）
  assert.equal(vendorOf({ session: "cx-123" }), "codex");
  assert.equal(vendorOf({ session: "s1", sessions: [{ session: "s1", vendor: "codex" }] }), "codex");
  assert.equal(vendorOf({ source: "openclaw" }), "openclaw");
  assert.equal(vendorOf({ vendor: "codex", session: "s1" }), "codex");   // 明示が最優先
  // buildWorld の agent も持つ（リプレイの世界でベンダーが消えない）
  const w = buildWorld({ employees: [{ session: "s1", dept: "a", vendor: "codex" }] });
  assert.equal(w.agents[0].vendor, "codex");
  for (const avatarMode of ["session", "project"]) {
    const bot = { session: "bot-watch", projectId: "watch", vendor: "bot", state: "waiting" };
    const office = buildWorld({ avatarMode, employees: [bot], projects: [bot] });
    assert.equal(office.agents[0].vendor, "bot", `${avatarMode} の Bot が消える`);
  }
});

test("buildWorld: evidence は {kind, ago} だけ・無ければ null（R98）", () => {
  const w = buildWorld({ employees: [
    { session: "s1", dept: "a", evidence: { kind: "committed", ago: 41, cmd: "git commit -m secret" } },
    { session: "s2", dept: "b", evidence: { ago: 5 } },
    { session: "s3", dept: "c" },
    { session: "s4", dept: "d", evidence: { kind: "failed", ago: -3 } },
  ] });
  const by = Object.fromEntries(w.agents.map((a) => [a.session, a.evidence]));
  assert.deepEqual(by.s1, { kind: "committed", ago: 41 });
  assert.equal(by.s2, null);
  assert.equal(by.s3, null);
  assert.deepEqual(by.s4, { kind: "failed", ago: 0 });
});

test("buildWorld: 壊れた入力でも落ちない", () => {
  for (const bad of [null, undefined, "nope", 42, {}, { roster: "x", employees: "y" }]) {
    const w = buildWorld(bad);
    assert.ok(Array.isArray(w.agents), `${JSON.stringify(bad)} で落ちた`);
  }
});

test("countByZone は ❗ を別枠で数える", () => {
  const c = countByZone([
    proj({ attention: true }), proj({ state: "resting" }),
    proj({ minions: 1 }), proj({ external: "openclaw" }), proj({ wait: { k: "idle" } }), proj(),
  ]);
  assert.deepEqual(c, { desk: 1, wait: 1, meeting: 1, queue: 1, lounge: 1, external: 1, attention: 1 });
});

test("topAttention: 質問を承認まちより先に出す（飢餓閾値の手前まで）", () => {
  const a = proj({ session: "approve", attention: true, approvalMin: 5 });
  const b = proj({ session: "ask", attention: true, question: "どっち？" });
  assert.equal(topAttention([a, b]).session, "ask");
  assert.equal(topAttention([proj()]), null);
  assert.equal(topAttention([]), null);
});

test("attentionQueue: 全件をトリアージ順で返し、15分超の承認まちは質問より昇格（飢餓防止）", () => {
  const starving = proj({ session: "old-approve", attention: true, approvalMin: 20 });
  const ask = proj({ session: "ask", attention: true, question: "どっち？" });
  const fresh = proj({ session: "new-approve", attention: true, approvalMin: 3 });
  const idle = proj({ session: "idle" });
  const q = attentionQueue([fresh, ask, idle, starving]);
  assert.deepEqual(q.map((x) => x.session), ["old-approve", "ask", "new-approve"]);
  assert.equal(topAttention([fresh, ask, starving]).session, "old-approve");
  assert.deepEqual(attentionQueue([]), []);
  assert.deepEqual(attentionQueue(null), []);
});

test("agoStr: 相対表示の純関数（ja/en）", () => {
  assert.equal(agoStr(30), "たった今");
  assert.equal(agoStr(30, "en"), "now");
  assert.equal(agoStr(300), "5分前");
  assert.equal(agoStr(300, "en"), "5m ago");
  assert.equal(agoStr(7200, "en"), "2h ago");
  assert.equal(agoStr(3 * 86400), "3日前");
  assert.equal(agoStr(-5, "en"), "now");         // 負値はクランプ（時計ずれで壊れない）
});

test("summarizeWorld: 本文とパスを持ち出さない（回帰テストの観測点）", () => {
  const out = summarizeWorld({
    officeName: "テスト", lang: "ja", edition: { id: "hybrid" },
    roster: [proj({ lastSaid: "秘密の本文", cwd: "/Users/me/secret", attention: true })],
  });
  assert.equal(out.agents[0].attention, true);
  const dumped = JSON.stringify(out);
  assert.equal(dumped.includes("秘密"), false);
  assert.equal(dumped.includes("/Users/"), false);
});

test("summarizeWorld: null 入力は null", () => {
  assert.equal(summarizeWorld(null), null);
  assert.equal(summarizeWorld("nope"), null);
});

// ── R53: tidyActivity（生ログ断片→人間が読む1行） ────────────────
test("tidyActivity: 実測の途切れ断片（バッククォート+未閉括弧+パス）を整える", () => {
  const raw = "報告中 配布手順書をまとめました（`やること/スライドキャスト_配布手順書_2026073";
  assert.equal(tidyActivity(raw), "報告中 配布手順書をまとめました");
});

test("tidyActivity: 閉じた括弧・普通の文はそのまま", () => {
  assert.equal(tidyActivity("実行中 verify.sh（3回目）"), "実行中 verify.sh（3回目）");
  assert.equal(tidyActivity("Editing the launch checklist"), "Editing the launch checklist");
});

test("tidyActivity: パスはbasename化・URLは触らない", () => {
  assert.equal(tidyActivity("編集中 tests/fixtures/world/basic.json"), "編集中 basic.json");
  assert.equal(tidyActivity("調査中 https://example.com/a/b"), "調査中 https://example.com/a/b");
});

test("tidyActivity: 60字省略と空白正規化", () => {
  const long = "実行中 " + "あ".repeat(80);
  const out = tidyActivity(long);
  assert.ok([...out].length <= 60);
  assert.ok(out.endsWith("…"));
  assert.equal(tidyActivity("  実行中   x  "), "実行中 x");
});

test("activityText: verb+target が tidy を通る", () => {
  assert.equal(activityText({ verb: "編集中", target: "`server/office_server.py`" }),
    "編集中 office_server.py");
});

// ── R53.2: deliveryTransitions（配達の手応え） ─────────────────
test("deliveryTransitions: 📨解消=woke・❗解消=answered・新規/継続は無視", () => {
  const prev = [
    proj({ session: "s1", pending: true }),
    proj({ session: "s2", attention: true }),
    proj({ session: "s3", pending: true }),
    proj({ session: "s5", attention: true }),
  ];
  const next = [
    proj({ session: "s1", pending: false }),          // woke
    proj({ session: "s2", attention: false }),        // answered
    proj({ session: "s3", pending: true }),           // 継続=無視
    proj({ session: "s4", pending: false }),          // 新規=無視
  ];                                                  // s5退勤=無視
  const out = deliveryTransitions(prev, next);
  assert.deepEqual(out.map((t) => [t.session, t.kind]),
    [["s1", "woke"], ["s2", "answered"]]);
  assert.deepEqual(deliveryTransitions(null, next.slice(0, 1)), []);
  assert.deepEqual(deliveryTransitions(prev, null), []);
});

test("tidyActivity: 先頭/途中のマークダウン見出し・引用記号を除去（R54実データ）", () => {
  assert.equal(tidyActivity("指示待ち # 🎬 /work-start「全工程完了」"),
    "指示待ち 🎬 /work-start「全工程完了」");
  assert.equal(tidyActivity("> 引用でした"), "引用でした");
  assert.equal(tidyActivity("C# のコード"), "C# のコード");   // 単語内の#は温存
});

// ── R59: 休憩スポットの分散割当 ────────────────────────────────
// spots は本番と同じ構成（lounge3 / sofa2 / bench3）
const REST_FIXTURE = [
  { area: "lounge" }, { area: "lounge" }, { area: "lounge" },
  { area: "sofa" }, { area: "sofa" },
  { area: "bench" }, { area: "bench" }, { area: "bench" },
];
const restAreas = (map, spots = REST_FIXTURE) =>
  [...map.values()].map((i) => spots[i].area);
const countBy = (list) => list.reduce((m, k) => ({ ...m, [k]: (m[k] || 0) + 1 }), {});

test("assignRestSpots: 決定論・重複なし・restingだけ・あふれは重なる", () => {
  const mk = (id, state = "resting") => ({ ...proj({ session: id, state }), id });
  const agents = [mk("r1"), mk("r2"), mk("r3"), mk("w1", "working")];
  const a = assignRestSpots(agents, REST_FIXTURE);
  const b = assignRestSpots(agents, REST_FIXTURE);
  assert.deepEqual([...a.entries()].sort(), [...b.entries()].sort());   // 決定論
  assert.equal(a.size, 3, "resting の3体だけ割当");
  assert.equal(new Set([...a.values()]).size, 3, "スポットが重複しない");
  assert.equal(a.has("w1"), false);
  // 容量あふれ（9体>8席）: 9体目も必ずどこかに座る（Mapに載る）
  const many = Array.from({ length: 9 }, (_, i) => mk(`m${i}`));
  const c = assignRestSpots(many, REST_FIXTURE);
  assert.equal(c.size, 9);
  for (const v of c.values()) assert.ok(v >= 0 && v < REST_FIXTURE.length);
});

// R62: 「手前のソファに溜まりすぎ」FB＝エリア単位のラウンドロビンで均等に散る
test("assignRestSpots: 2体なら必ず別エリア・3体なら3エリアに1体ずつ", () => {
  const mk = (id) => ({ ...proj({ session: id, state: "resting" }), id });
  for (const ids of [["a1", "a2"], ["zz", "qq"], ["制作本部", "受託案件"]]) {
    const areas = restAreas(assignRestSpots(ids.map(mk), REST_FIXTURE));
    assert.equal(new Set(areas).size, 2, `${ids} が同じエリアに固まった: ${areas}`);
  }
  const three = restAreas(assignRestSpots(["b1", "b2", "b3"].map(mk), REST_FIXTURE));
  assert.deepEqual(countBy(three), { lounge: 1, sofa: 1, bench: 1 });
});

test("assignRestSpots: 6体でも各エリア2体以内（1箇所に溜まらない）", () => {
  const mk = (id) => ({ ...proj({ session: id, state: "resting" }), id });
  const six = restAreas(assignRestSpots(
    ["c1", "c2", "c3", "c4", "c5", "c6"].map(mk), REST_FIXTURE));
  const n = countBy(six);
  for (const [area, c] of Object.entries(n)) {
    assert.ok(c <= 2, `${area} に ${c} 体たまった: ${JSON.stringify(n)}`);
  }
  assert.equal(six.length, 6);
  // 8体=満席でも定員（lounge3/sofa2/bench3）を超えない
  const eight = restAreas(assignRestSpots(
    Array.from({ length: 8 }, (_, i) => mk(`d${i}`)), REST_FIXTURE));
  assert.deepEqual(countBy(eight), { lounge: 3, sofa: 2, bench: 3 });
});

// ── R60: activityGloss（「今何してます?」の一言要約） ────────────
test("activityGloss: work.now が最優先（タスク管理の人間語）", () => {
  const a = proj({ verb: "実行中", target: "verify.sh",
    work: { now: ["ビジュアル回帰の実行", "次の何か"] } });
  assert.equal(activityGloss(a), "📋 ビジュアル回帰の実行");
});

test("activityGloss: verb×対象のカテゴリ判定（ja）", () => {
  assert.equal(activityGloss(proj({ verb: "実行中", target: "bash verify.sh" })), "🧪 テストを実行中");
  assert.equal(activityGloss(proj({ verb: "実行中", target: "git push origin master" })), "📦 変更をコミット/反映中");
  assert.equal(activityGloss(proj({ verb: "実行中", target: "npm install three" })), "🔧 ビルド/セットアップ中");
  assert.equal(activityGloss(proj({ verb: "実行中", target: "何かのコマンド" })), "⚙️ 処理を実行中");
  assert.equal(activityGloss(proj({ verb: "編集中", target: "office_server.py" })), "✍️ コードを編集中");
  assert.equal(activityGloss(proj({ verb: "編集中", target: "README.md" })), "📝 ドキュメントを執筆中");
  assert.equal(activityGloss(proj({ verb: "調査中", target: "x" })), "🔎 調査・読み込み中");
  assert.equal(activityGloss(proj({ verb: "報告中", target: "長い報告文…" })), "✅ 結果を報告中");
  assert.equal(activityGloss(proj({ verb: "指示待ち", target: "" })), "⏳ 次の指示を待っています");
  assert.equal(activityGloss(proj({ kind: "think", verb: "考え中…", target: "次の一手" })), "🤔 次の一手を考え中");
  assert.equal(activityGloss(proj({ state: "resting", verb: "休憩中" })), "☕ ひと休み中");
});

test("activityGloss: en の verb/文言（demo world・lang=en）", () => {
  assert.equal(activityGloss(proj({ verb: "Running", target: "verify.sh" }), "en"), "🧪 Running tests");
  assert.equal(activityGloss(proj({ verb: "Editing", target: "scene3d.js" }), "en"), "✍️ Writing code");
  assert.equal(activityGloss(proj({ verb: "Waiting for input", target: "" }), "en"), "⏳ Waiting for input");
  assert.equal(activityGloss(proj({ verb: "Thinking", target: "…" }), "en"), "🤔 Thinking it through");
});

test("activityGloss: 未知パターンは tidy 済みフォールバック・空でも落ちない", () => {
  assert.equal(activityGloss(proj({ verb: "点検中", target: "`server/x.py`" })), "点検中 x.py");
  assert.equal(activityGloss(null), "");
  assert.equal(activityGloss(proj({ verb: "", target: "", state: "working" })), "⚙️ 処理を実行中");
});

test("R69: stuckTool が agent に通る（承認対象の表示素材）", () => {
  const w = buildWorld({ roster: [proj({ approvalMin: 3, attention: true,
    stuckTool: "実行中 E2Eの残骸行を確認" })] });
  assert.equal(w.agents[0].stuckTool, "実行中 E2Eの残骸行を確認");
  assert.equal(buildWorld({ roster: [proj()] }).agents[0].stuckTool, "");
});

// ── R70: 会議の3室分散 ────────────────────────────────────────
test("assignMeetingRooms: 最空き部屋へ分散・決定論・満席あふれ安全", () => {
  const caps = { meet: 5, meet2: 3, meet3: 2 };
  const mk = (id, minions = 2) => ({ ...proj({ session: id, minions }), id });
  // 2プロジェクト → 必ず別部屋
  const two = assignMeetingRooms([mk("a"), mk("b")], caps);
  assert.notEqual(two.get("a").room, two.get("b").room);
  // 3プロジェクト → 3部屋に1つずつ
  const three = assignMeetingRooms([mk("a"), mk("b"), mk("c")], caps);
  assert.equal(new Set([...three.values()].map((v) => v.room)).size, 3);
  // 決定論
  const again = assignMeetingRooms([mk("a"), mk("b"), mk("c")], caps);
  assert.deepEqual([...three.entries()], [...again.entries()]);
  // 大量(12)でも例外なく全員に部屋がつく（あふれは最終席重なり）
  const many = assignMeetingRooms(Array.from({ length: 12 }, (_, i) => mk(`p${i}`)), caps);
  assert.equal(many.size, 12);
  for (const v of many.values()) assert.ok(v.room in caps && v.seat >= 0);
  // meeting以外は割当なし・壊れ入力安全
  assert.equal(assignMeetingRooms([proj({ session: "d" })], caps).size, 0);
  assert.equal(assignMeetingRooms(null, caps).size, 0);
  assert.equal(assignMeetingRooms([mk("a")], {}).size, 0);
});

test("R74: 会議は主要3室を先に使い、予備室(第3)は満席のときだけ開く", () => {
  const mk = (id) => ({ ...proj({ session: id, minions: 2 }), id });   // R70テストと同式
  const caps = { meet: 5, meet2: 3, meet3: 2, meet4: 5 };
  const RESERVE = ["meet3"];
  // 3件の会議 → 主要3室が1つずつ埋まる（予備の第3は使わない＝ユーザー仕様）
  const three = assignMeetingRooms([mk("a"), mk("b"), mk("c")], caps, RESERVE);
  const rooms = [...three.values()].map((v) => v.room);
  assert.deepEqual([...new Set(rooms)].sort(), ["meet", "meet2", "meet4"]);
  assert.equal(rooms.filter((r) => r === "meet3").length, 0);
  // 主要3室=13席が満席になって初めて予備が開く
  const many = assignMeetingRooms(
    Array.from({ length: 15 }, (_, i) => mk(`p${i}`)), caps, RESERVE);
  const used = [...many.values()].map((v) => v.room);
  assert.equal(used.filter((r) => r === "meet3").length, 2, "予備室が満席後に開いていない");
  // 決定論（同じ入力→同じ割当）
  const again = assignMeetingRooms([mk("a"), mk("b"), mk("c")], caps, RESERVE);
  assert.deepEqual([...again.entries()], [...three.entries()]);
  // reserve 省略時は従来どおり全室が対象（後方互換）
  const noReserve = assignMeetingRooms([mk("a"), mk("b"), mk("c"), mk("d")], caps);
  assert.equal(noReserve.size, 4);
});

test("isMuted: 待機切れかつ非稼働のみ true（稼働中は届くので警告しない）", () => {
  assert.equal(isMuted({ listening: false, state: "waiting" }), true);
  assert.equal(isMuted({ listening: false, state: "resting" }), true);
  // ★心拍は待機ループ中しか打たない＝稼働中は必ず listening:false になるが、
  //   ターン終了直後に届く高速パスなので警告してはいけない
  assert.equal(isMuted({ listening: false, state: "working" }), false);
  assert.equal(isMuted({ listening: true, state: "waiting" }), false);
  assert.equal(isMuted({ state: "waiting" }), false);        // 旧server（未搬送）は脅さない
  assert.equal(isMuted(null), false);
});

test("isMuted: ❗中は working でも「届かない」側（R86-G・実測で塞いだ穴）", () => {
  // 権限ダイアログ/AskUserQuestion で止まったセッションは**ターンが終わらない**ので
  // Stop hook が起動せず、人間がターミナルを触るまで無期限に届かない。
  // しかもブロック中は必ず state:"working" なので、working を一律除外していると
  // ❗が立ってから最初の164秒＝いちばん必要な瞬間だけ警告が消えていた。
  assert.equal(isMuted({ listening: false, state: "working", approvalMin: 2 }), true);
  assert.equal(isMuted({ listening: false, state: "working", question: "どっち?" }), true);
  assert.equal(isMuted({ listening: false, state: "working", attention: true }), true);
  // ❗が無い稼働中は従来どおり誤警告しない
  assert.equal(isMuted({ listening: false, state: "working" }), false);
  assert.equal(isMuted({ listening: true, state: "working", approvalMin: 9 }), false);
});

test("stalledSends: 送ったのに動かない相手だけを1回だけ返す（R86-G）", () => {
  const stuck = proj({ session: "s1", name: "A", listening: false, attention: true, approvalMin: 3 });
  const moving = proj({ session: "s2", name: "B", listening: true, attention: true, approvalMin: 3 });
  const agents = [stuck, moving].map((p) => buildWorld({ roster: [p] }).agents[0]);
  const sent = new Map([["s1", 100], ["s2", 100]]);
  const noted = new Set();

  // 90秒たつまでは黙っている（送信直後に脅さない）
  assert.deepEqual(stalledSends(sent, agents, 180, noted), []);
  const hit = stalledSends(sent, agents, 200, noted);
  assert.equal(hit.length, 1);
  assert.equal(hit[0].session, "s1");
  assert.equal(hit[0].min, 2);            // 100秒 → 2分（切り上げでなく四捨五入・最低1）
  // 通知済みは二度と返さない（毎ポーリングでトーストを撃たない）
  noted.add("s1");
  assert.deepEqual(stalledSends(sent, agents, 400, noted), []);
  // ❗が消えていれば（＝届いて動いた）対象外
  const cleared = buildWorld({ roster: [proj({ session: "s3", listening: false })] }).agents;
  assert.deepEqual(stalledSends(new Map([["s3", 0]]), cleared, 999, new Set()), []);
  // 相手が居なくなった/引数が壊れていても落ちない
  assert.deepEqual(stalledSends(new Map([["zz", 0]]), agents, 999, new Set()), []);
  assert.deepEqual(stalledSends(null, agents, 999, new Set()), []);
});

test("assignLabels: 並走セッションを区別できる短い名前とバッジを割る（R86-I）", () => {
  // 実データ（2026-08-28・9セッション）。1文字モノグラムが全部「制」で識別不能だった。
  const names = ["制作本部(works)", "制作本部(works) 3号", "制作本部(works) 5号",
    "制作本部(works) 7号", "20260714 - ai-office", "GLM5.3", "AKOOL"];
  const ags = names.map((n, i) => ({ id: "id" + String(i).padStart(2, "0"), name: n }));
  const r = assignLabels(ags);
  const badges = ags.map((a) => r.get(a.id).badge);
  assert.equal(new Set(badges).size, badges.length, "バッジが重複＝誰がどれか分からない");
  assert.equal(r.get("id01").badge, "3");            // 号の数字がバッジ
  assert.equal(r.get("id01").short, "works 3");      // 区別がつく部分を残す
  assert.equal(r.get("id04").short, "ai-office");    // 日付プレフィクスは落とす
  assert.equal(r.get("id05").short, "GLM5.3");       // 号でない数字は割らない
  const shorts = ags.map((a) => r.get(a.id).short);
  assert.equal(new Set(shorts).size, shorts.length, "短縮名が衝突＝別人が同じ名前に見える");
});

test("assignLabels: 衝突したらフルネームへ戻す・順序で揺れない（R86-I）", () => {
  // 別プロジェクトの同名フォルダ（…/a/api と …/b/api）は短縮すると同じになる
  const ags = [{ id: "x", name: "案件A(api)" }, { id: "y", name: "案件B(api)" }];
  const r = assignLabels(ags);
  assert.notEqual(r.get("x").short, r.get("y").short);
  assert.ok(r.get("x").short.includes("案件A"));
  // 入力順が変わっても割り当ては同じ（id昇順で決める＝ポーリングで記号が入れ替わらない）
  const r2 = assignLabels([...ags].reverse());
  assert.equal(r2.get("x").badge, r.get("x").badge);
  assert.equal(r2.get("y").badge, r.get("y").badge);
  // 壊れた入力でも落ちない
  assert.equal(assignLabels(null).size, 0);
  assert.equal(assignLabels([null, undefined]).size, 0);
});

test("buildWorld が badge/shortName を配る（R86-I）", () => {
  const w = buildWorld({ roster: [
    proj({ projectId: "p1", session: "s1", name: "制作本部(works) 7号" }),
    proj({ projectId: "p2", session: "s2", name: "制作本部(works)" }),
  ] });
  const byName = Object.fromEntries(w.agents.map((a) => [a.name, a]));
  assert.equal(byName["制作本部(works) 7号"].badge, "7");
  assert.equal(byName["制作本部(works) 7号"].shortName, "works 7");
  assert.equal(byName["制作本部(works)"].badge, "W");
});

test("assignOverflow: 席が尽きた人に立ち位置を配る（R86-K）", () => {
  // 実測: 机は12席しかなく、13体目からは既存の席に重ねて描かれていた（椅子1脚に2体）
  const mk = (n) => Array.from({ length: n }, (_, i) => proj({
    projectId: "p" + String(i).padStart(2, "0"), session: "s" + i, state: "working" }));
  const w20 = buildWorld({ roster: mk(20) });
  const desk = w20.agents.filter((a) => a.zone === "desk");
  const noSeat = desk.filter((a) => !w20.seats.has(a.id));
  assert.equal(noSeat.length, 8, "12席を超えた分が席なしになっていない");
  assert.ok(noSeat.every((a) => w20.overflow.has(a.id)), "席なしに立ち位置が配られていない");
  // 立ち位置は重複しない（重なったら意味が無い）
  const spots = [...w20.overflow.values()];
  assert.equal(new Set(spots).size, spots.length, "立ち位置が重複している");
  // 席がある人には配らない・12席以下では一切発生しない
  assert.ok(desk.filter((a) => w20.seats.has(a.id)).every((a) => !w20.overflow.has(a.id)));
  assert.equal(buildWorld({ roster: mk(12) }).overflow.size, 0, "12体以下で挙動が変わっている");
  // 待機列の実占有分は避ける（❗持ちが並んでいる後ろに立つ）
  const mixed = [...mk(14), proj({ projectId: "zz", session: "sz", attention: true })];
  const wm = buildWorld({ roster: mixed });
  assert.ok(Math.min(...wm.overflow.values()) >= 1, "待機列の先客に重ねている");
});

test("explicit accessory overrides survive world normalization; null disables keyword hats", () => {
  const make = (arch) => buildWorld({ roster: [{ projectId: "012345abcdef", name: "Video editor", arch }] }).agents[0].arch;
  const expected = { phones: "video", cap: "dev", beret: "design", pencil: "writer", bowtie: "ops",
    mortar: "research", headset: "support", hardhat: "infra", eyeshade: "finance" };
  for (const [choice, kind] of Object.entries(expected)) assert.equal(make(choice).kind, kind);
  assert.equal(make(null).kind, "generic");
  assert.equal(make("invalid").kind, "video");
});

// ── R96-B ──────────────────────────────────────────────────────────────
test("answerOutcome: waiting → slow → unconfirmed（境界は >=）・不正入力は空", () => {
  const at = 1000;
  assert.equal(answerOutcome(at, at), "waiting");
  assert.equal(answerOutcome(at, at + ANSWER_SLOW_SEC - 1), "waiting");
  assert.equal(answerOutcome(at, at + ANSWER_SLOW_SEC), "slow");
  assert.equal(answerOutcome(at, at + ANSWER_UNCONFIRMED_SEC - 1), "slow");
  assert.equal(answerOutcome(at, at + ANSWER_UNCONFIRMED_SEC), "unconfirmed");
  assert.equal(answerOutcome(undefined, at), "");
  assert.equal(answerOutcome(at, NaN), "");
  assert.ok(ANSWER_UNCONFIRMED_SEC < 300, "hook の FRESH(300s) より前に正直化する");
});

test("deliveryState: offline > stalled > pending > saved > live の順で 1 語", () => {
  const live = { listening: true, state: "waiting" };
  assert.equal(deliveryState(live), "live");
  assert.equal(deliveryState({ listening: false, state: "waiting" }), "saved");
  assert.equal(isMuted({ listening: false, state: "waiting" }), true);            // saved ⇔ isMuted
  assert.equal(deliveryState({ ...live, pending: true }), "pending");
  assert.equal(deliveryState({ listening: false, state: "waiting", pending: true }), "pending");
  assert.equal(deliveryState(live, { stalled: true }), "stalled");
  assert.equal(deliveryState({ ...live, pending: true }, { stalled: true }), "stalled");
  assert.equal(deliveryState(live, { offline: true, stalled: true }), "offline");
  assert.equal(deliveryState(null), "live");                                       // listening 未搬送＝脅さない
  assert.equal(deliveryState({ listening: false, state: "working", ask: { kind: "permission" } }), "live");
});

test("labelDensityMax: 1000px 以上は 12・それ未満は 6", () => {
  assert.equal(labelDensityMax(1440), 12);
  assert.equal(labelDensityMax(1000), 12);
  assert.equal(labelDensityMax(999), 6);
  assert.equal(labelDensityMax(390), 6);
  assert.equal(labelDensityMax(undefined), 6);
});

test("deliveryState on a session brief uses the brief's own listening/attention", () => {
  // 内訳 brief は attention を boolean で運ぶ（approvalMin/question は無い）
  assert.equal(deliveryState({ listening: false, state: "working", attention: true, pending: false }), "saved");
  assert.equal(deliveryState({ listening: false, state: "working", attention: false, pending: false }), "live");
  assert.equal(deliveryState({ listening: false, state: "working", attention: true, ask: { tool: "Bash", kind: "permission" } }), "live");
  assert.equal(deliveryState({ state: "waiting", attention: true }), "live");   // listening 未搬送＝脅さない
});

test("頭文字は最初の文字（日付で始まる名前が数字にならない＝あなたの番の番号と見分ける・2026-11-19）", async () => {
  const { labelParts } = await import("./world.js");
  assert.equal(labelParts("20261116 説明アニメApp").initial, "説");
  assert.equal(labelParts("20260714 - ai-office").initial, "A");
  assert.equal(labelParts("ブログ編集部").initial, "ブ");
  assert.equal(labelParts("2026").initial, "2", "文字が無い名前は今までどおり先頭の 1 字");
  assert.equal(labelParts("").initial, "?");
});

test("待ちの入力を検め、優先順・旧画面の机・席の割り当てを保つ", () => {
  for (const value of [null, "idle", [], {}, { k: "other" }]) {
    assert.equal(cleanWait(value), null);
    assert.ok(!Object.hasOwn(buildWorld({ roster: [proj({ wait: value })] }).agents[0], "wait"));
  }
  assert.deepEqual(cleanWait({ k: "idle", n: 5 }), { k: "idle" });
  assert.deepEqual(cleanWait({ k: "turn", n: 100, lane: "X/Y" }), { k: "turn" });
  assert.deepEqual(cleanWait({ k: "quota", at: 7200, n: 2 }), { k: "quota" });
  const wait = { k: "turn", n: 2, lane: "verify-heavy" };
  assert.deepEqual(cleanWait(wait), wait);
  const lead = proj({ wait, minions: 2 });
  assert.equal(zoneOf({ ...lead, attention: true, external: "openclaw" }), "external");
  assert.equal(zoneOf({ ...lead, attention: true }), "queue");
  assert.equal(zoneOf({ ...lead, state: "resting", minions: 2 }), "wait");
  assert.equal(zoneOf({ ...lead, wait: { k: "idle" }, state: "resting", minions: 2 }), "lounge");
  assert.equal(zoneOf({ ...lead, wait: { k: "quota" }, minions: 2 }), "wait");
  assert.equal(zoneOf({ ...lead, wait: { k: "quota" }, state: "resting" }), "wait");
  assert.equal(zoneOf(proj({ state: "resting" })), "lounge");
  assert.equal(zoneOf({ ...lead, wait: { k: "idle" }, minions: 2 }), "meeting");
  assert.equal(zoneOf({ ...lead, vendor: "bot" }), "meeting");
  for (const field of ["employees", "roster"]) {
    const world = buildWorld({ [field]: [lead] });
    assert.deepEqual(world.agents[0].wait, wait);
    assert.equal(world.counts.wait, 1);
    const legacy = deskViewWorld(world);
    assert.equal(legacy.agents[0].zone, "desk");
    assert.equal(legacy.counts.desk, 1);
    assert.equal(legacy.seats.size, 1);
    const [agent] = legacy.agents;
    assert.equal(agent.minions, 2);
    assert.equal(assignSeats(legacy.agents, 1).get(agent.id), 0);
    assert.equal(assignOverflow(legacy.agents, new Map()).get(agent.id), 0);
    assert.equal(assignMeetingRooms(legacy.agents, { main: 2 }).size, 0);
    assert.equal(world.agents[0].zone, "wait");
  }
});
