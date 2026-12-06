// R143-S2a: ボスの報告の純関数（ui/core/boss.js）と、入口の作りの門（ui/app/boss.js の字面）・「終わった」の語の門（ui/hud/strings.js）。
// R143-S2b: 下書き（AI なし）の純関数と、下書きから投函へ人の操作なしに届く道が無いことの門（G5＝ui/app/boss_drafts.js・数える口の置き場）。
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  BOSS_CLASSES, BOSS_DRAFT_EVENTS, BOSS_DRAFT_MAX, BOSS_DRAFT_MOVED_SLACK, BOSS_DRAFT_RATIO_MAX, BOSS_DRAFT_SECS_MAX, BOSS_LIST,
  BOSS_PROPOSAL_CHARS, BOSS_PROPOSALS, BOSS_VIA, agoSeconds, bossHash, bossLatest, bossPanel, bossRow, bossUnread, briefReady, cutName,
  draftMoved, draftRows, draftsReady, draftsStillHidden, panelLinks, proposalsFor, sentNumbers, sessionForHead,
} from "./boss.js";

const AT = 1_800_000_000;
const fin = (head, ago, extra = {}) => ({ name: `終わった人 ${head}`, sidHead: head, finishedAt: AT - ago, inRoster: false,
  evidence: null, evidenceInTurn: false, ...extra });
const brief = (over = {}) => ({
  v: 1, ok: true, at: AT, lang: "ja",
  counts: { waiting: 2, stopped: 1, working: 3, finished: 4, failed: 1, noProof: 2, noProofEarlier: 1, proof: 1, newFinished: null },
  waiting: [], stopped: [{ name: "止まった人", k: "limit", agoSec: 600, sidHead: "stop0001", projectId: "" }],
  finished: { ok: true, why: "", failed: [fin("f0000001", 300)], noProof: [fin("n0000001", 900), fin("n0000002", 1800)],
    proof: [fin("p0000001", 60)], more: 0 },
  quota: { claude: { pct: 61, resetsAt: null, stale: false }, codex: null },
  schedule: { am: "05:45", amFrom: "auto", amWhy: "最初の発話の中央値 06:10 の 25 分前（14 日）", days: 14, median: "06:10", pm: "19:30" },
  ai: { enabled: false, available: false, reason: "off", running: false, last: null },
  prose: ["文の 1。", "文の 2。"], ...over });

test("boss: 使えるまとめ（ok・counts）だけ", () => {
  assert.equal(briefReady(brief()), true);
  for (const bad of [null, undefined, {}, { ok: false, why: "warming" }, { v: 1, ok: false, disabled: true, why: "env-off" },
    { ok: true }, { ok: "true", counts: {} }]) assert.equal(briefReady(bad), false, JSON.stringify(bad));
  assert.equal(bossRow({ ok: false, why: "warming" }), null);
});

test("boss: 左の 1 行はサーバーの数そのまま・0 は 0・終わったが読めなければ null（—）・両方 0 は静か", () => {
  assert.deepEqual(bossRow(brief()), { stopped: 1, finished: 4, quiet: false });
  const zero = brief({ counts: { ...brief().counts, stopped: 0, finished: 0 } });
  assert.deepEqual(bossRow(zero), { stopped: 0, finished: 0, quiet: true });
  const unread = brief({ finished: { ok: false, why: "no-hook", failed: [], noProof: [], proof: [], more: 0 },
    counts: { ...brief().counts, stopped: 0, finished: null } });
  assert.deepEqual(bossRow(unread), { stopped: 0, finished: null, quiet: false }, "読めない「終わった」を 0 と言わない");
  assert.deepEqual(bossRow(brief({ counts: { ...brief().counts, stopped: -1, finished: 2.5 } })),
    { stopped: null, finished: null, quiet: false });
});

test("boss: 未読は端末の見た時刻より新しい「終わった／止まった」があるときだけ", () => {
  const b = brief();
  assert.equal(bossLatest(b), AT - 60);                        // 証拠ありの 60 秒前がいちばん新しい
  assert.equal(bossUnread(b, null), true, "まだ見ていない端末は未読");
  assert.equal(bossUnread(b, AT - 60), false);
  assert.equal(bossUnread(b, AT - 61), true);
  const stoppedOnly = brief({ finished: { ok: true, failed: [], noProof: [], proof: [] },
    stopped: [{ name: "x", k: "api", agoSec: 30, sidHead: "s1234567" }] });
  assert.equal(bossLatest(stoppedOnly), AT - 30, "止まった人は まとめの時刻 − agoSec");
  const empty = brief({ finished: { ok: true, failed: [], noProof: [], proof: [] }, stopped: [] });
  assert.equal(bossUnread(empty, null), false, "何も無ければ未読にしない");
  assert.equal(bossUnread({ ok: false }, null), false);
});

test("boss: 名前は 14 字で切る・会話の id の頭はちょうど 1 人のときだけ引く", () => {
  assert.equal(cutName("短い名前"), "短い名前");
  assert.equal(cutName("一二三四五六七八九十一二三四五"), "一二三四五六七八九十一二三…");
  assert.equal(Array.from(cutName("😀".repeat(20))).length, 14, "サロゲートの途中で切らない");
  assert.equal(cutName(null), "");
  const all = ["aaaaaaaa-1", "bbbbbbbb-1", "bbbbbbbb-2"];
  assert.equal(sessionForHead("aaaaaaaa", all), "aaaaaaaa-1");
  assert.equal(sessionForHead("bbbbbbbb", all), null, "頭が重なる人は引かない");
  assert.equal(sessionForHead("cccccccc", all), null);
  assert.equal(sessionForHead("aaa", all), null);
});

test("boss: 返事の提案は 3 行・40 字・文字列だけ・推しは真偽", () => {
  const report = { proposals: { h1: [{ text: "一", rec: true }, { text: "二", rec: 1 }, { text: "  " }, { text: 3 },
    { text: "三" }, { text: "四" }], h2: [{ text: "字".repeat(60) }], h3: "not a list" } };
  assert.deepEqual(proposalsFor(report, "h1"), [{ text: "一", rec: true }, { text: "二", rec: false }, { text: "三", rec: false }]);
  assert.equal(proposalsFor(report, "h2")[0].text.length, BOSS_PROPOSAL_CHARS);
  assert.deepEqual(proposalsFor(report, "h3"), []);
  assert.deepEqual(proposalsFor(report, "none"), []);
  assert.deepEqual(proposalsFor({}, "h1"), []);
  assert.equal(BOSS_PROPOSALS, 3);
});

test("boss: パネルは 失敗 → 証拠なし → 証拠あり・各 3 行と「ほか N」・あなたの番は渡した並びのまま", () => {
  const turn = [{ session: "t1", name: "番 1" }, { session: "t2", name: "番 2" }, { session: "t3", name: "番 3" },
    { session: "t4", name: "番 4" }];
  const report = brief({ counts: { ...brief().counts, noProof: 5 },
    finished: { ...brief().finished, noProof: [1, 2, 3, 4, 5].map((n) => fin(`n000000${n}`, n * 100)) },
    proposals: { n0000001: [{ text: "提案の行", rec: true }] } });
  const view = bossPanel(report, turn);
  assert.deepEqual(view.finished.classes.map((c) => c.key), BOSS_CLASSES);
  const noProof = view.finished.classes[1];
  assert.deepEqual([noProof.count, noProof.rows.length, noProof.all.length, noProof.more], [5, BOSS_LIST, 5, 2]);
  assert.deepEqual(noProof.rows[0].proposals, [{ text: "提案の行", rec: true }]);
  assert.deepEqual(noProof.rows[1].proposals, [], "拾えない返事には行を出さない");
  assert.deepEqual(view.turn.rows.map((m) => m.session), ["t1", "t2", "t3"], "ボスは並べ直さない");
  assert.deepEqual([view.turn.count, view.turn.more], [4, 1]);
  assert.deepEqual([view.stopped.count, view.stopped.rows.length, view.stopped.more], [1, 1, 0]);
  assert.deepEqual(view.prose, ["文の 1。", "文の 2。"]);
  assert.equal(view.schedule.am, "05:45");
  assert.equal(view.ai.run, false, "S2a のサーバーは AI を出さない＝［ボスに読ませる］は出ない");
  assert.equal(bossPanel(brief({ ai: { enabled: true, available: true } }), []).ai.run, true);
  assert.equal(bossPanel(brief({ ai: { enabled: true, available: false } }), []).ai.run, false);
  const unread = bossPanel(brief({ finished: { ok: false, why: "no-hook", failed: [], noProof: [], proof: [] },
    counts: { ...brief().counts, finished: null } }), []);
  assert.deepEqual([unread.finished.ok, unread.finished.count, unread.finished.classes.length], [false, null, 0]);
  assert.equal(bossPanel({ ok: false }, turn), null);
});

test("boss: 行ごとに押した先（名簿の会話）は名簿で引く＝名簿が届いた・消えたで変わる・終わった人は名簿に居るときだけ", () => {
  const view = bossPanel(brief({ stopped: [{ name: "止まった人", k: "api", agoSec: 60, sidHead: "s0000001" }],
    finished: { ...brief().finished, proof: [fin("p0000001", 60, { inRoster: true })], noProof: [fin("n0000001", 900)] } }), []);
  assert.deepEqual(panelLinks(view, []), { stopped: [null], finished: { failed: [null], noProof: [null], proof: [null] } });
  const roster = ["s0000001-aaaa", "p0000001-bbbb", "n0000001-cccc"];
  assert.deepEqual(panelLinks(view, roster),
    { stopped: ["s0000001-aaaa"], finished: { failed: [null], noProof: [null], proof: ["p0000001-bbbb"] } },
    "名簿の外（inRoster でない）終わった人は押せない");
  assert.deepEqual(panelLinks(null, roster), { stopped: [], finished: {} });
});

test("boss: 名簿が読めない（stopped: null）は不明のまま＝0 人と言わない・明示の 0 だけが 0", () => {
  const unknown = bossPanel(brief({ counts: { ...brief().counts, stopped: null }, stopped: [] }), []);
  assert.deepEqual([unknown.stopped.count, unknown.stopped.rows.length, unknown.stopped.more], [null, 0, 0]);
  const zero = bossPanel(brief({ counts: { ...brief().counts, stopped: 0 }, stopped: [] }), []);
  assert.deepEqual([zero.stopped.count, zero.stopped.more], [0, 0]);
});

test("boss: #boss の深いリンク（#boss＝hash・#boss=notify＝通知から）・経過の秒", () => {
  assert.equal(bossHash("#boss"), "hash");
  assert.equal(bossHash("#boss=notify"), "notify");
  for (const other of ["", "#", "#attn=x", "#boss=", "#boss=row", "#bossy", "#BOSS", null]) assert.equal(bossHash(other), null);
  assert.deepEqual(BOSS_VIA, ["row", "robot", "hash", "key", "notify"]);
  assert.equal(agoSeconds(AT, AT - 90), 90);
  assert.equal(agoSeconds(AT, AT + 5), 0);
  assert.equal(agoSeconds(null, AT), null);
});

// ── R143-S2b: 下書き（AI なし）の純関数 ───────────────────────────────────────────────────────────────
const draft = (n, over = {}) => ({ id: `d_${String(n).padStart(16, "0")}`, session: `sess-draft-000${n}`, sidHead: "sess-dra",
  name: `下書きの人 ${n}`, text: `推しの案で進めてください（案 ${n}）`, finishedAt: AT - n, inRoster: n % 2 === 0, listening: false,
  state: "new", ...over });

test("boss の下書き: 形の合う行だけ・5 本まで・見送った id は出さない・名前は 14 字・文は切らない", () => {
  const data = { v: 1, ok: true, at: AT, drafts: [draft(1), draft(2, { state: "copied" }), draft(3, { state: "opened" }),
    draft(4, { state: "sent" }), draft(5), draft(6), draft(7)] };
  const rows = draftRows(data);
  assert.equal(rows.length, BOSS_DRAFT_MAX);
  assert.deepEqual(rows.map((r) => r.state), ["new", "copied", "opened", "new", "new"], "送った・見送ったはサーバーが出さない＝画面は new に倒す");
  assert.deepEqual(Object.keys(rows[0]).sort(), ["finishedAt", "id", "inRoster", "listening", "name", "session", "state", "text"]);
  assert.equal(rows[0].finishedAt, AT - 1);
  assert.equal(draftRows({ ok: true, drafts: [draft(1, { finishedAt: "昨日" })] })[0].finishedAt, null, "読めない時刻は null");
  assert.deepEqual(draftRows(data, new Set([draft(1).id, draft(2).id])).map((r) => r.id).slice(0, 2), [draft(3).id, draft(4).id]);
  const long = "字".repeat(300);
  assert.equal(draftRows({ ok: true, drafts: [draft(1, { name: "一二三四五六七八九十一二三四五", text: long })] })[0].text, long);
  assert.equal(draftRows({ ok: true, drafts: [draft(1, { name: "一二三四五六七八九十一二三四五" })] })[0].name, "一二三四五六七八九十一二三…");
  for (const bad of [{ id: "d_xyz" }, { id: "s_0000000000000001" }, { session: "../etc" }, { session: "短い" }, { text: "" },
    { text: "  " }, { text: 3 }, { text: "字".repeat(401) }, { id: null }]) {
    assert.deepEqual(draftRows({ ok: true, drafts: [draft(1, bad)] }), [], JSON.stringify(bad));
  }
  for (const notReady of [null, {}, { ok: false, why: "warming" }, { ok: true }, { ok: true, drafts: "x" }]) {
    assert.equal(draftsReady(notReady), false);
    assert.deepEqual(draftRows(notReady), []);
  }
  assert.deepEqual(BOSS_DRAFT_EVENTS, { open: "draft-open", copy: "draft-copy", dismiss: "draft-dismiss", sent: "draft-sent" });
});

test("boss の下書き: サーバーの表と同じ語・同じ上限（office_boss.EVENTS・DRAFT_MAX・DRAFT_RATIO_MAX・DRAFT_SECS_MAX）", () => {
  const server = readFileSync(new URL("../../server/office_boss.py", import.meta.url), "utf8");
  for (const ev of Object.values(BOSS_DRAFT_EVENTS)) assert.ok(server.includes(`"${ev}": {"id": _draft_id_ok`), ev);
  assert.match(server, new RegExp(`^DRAFT_MAX = ${BOSS_DRAFT_MAX} `, "m"));
  assert.match(server, new RegExp(`^DRAFT_RATIO_MAX = ${BOSS_DRAFT_RATIO_MAX}\\.0 `, "m"));
  assert.match(server, /^DRAFT_SECS_MAX = 7 \* 86400 /m);
  assert.equal(BOSS_DRAFT_SECS_MAX, 7 * 86400);
});

test("boss の下書き: 返事のあとに会話が動いたか（作業中・あなたの番・掲示・名簿の最後の動きが返事より後）", () => {
  const d = { finishedAt: AT - 600 };
  const resting = { state: "resting", attention: false, ask: null, age: 700 };        // 最後の動き＝返事より前
  assert.equal(draftMoved(d, resting, AT), false);
  for (const [label, over] of [["作業中", { state: "working" }], ["あなたの番", { attention: true }], ["掲示", { ask: { tool: "Bash" } }]]) {
    assert.equal(draftMoved(d, { ...resting, ...over }, AT), true, label);
  }
  // 見ていない間に動いて止まった短いターン＝名簿の最後の動き（generatedAt − age）が返事の終わりより BOSS_DRAFT_MOVED_SLACK 秒を超えて後
  assert.equal(draftMoved(d, { ...resting, age: 600 - BOSS_DRAFT_MOVED_SLACK }, AT), false, "境目（ちょうど猶予）は動いていない");
  assert.equal(draftMoved(d, { ...resting, age: 600 - BOSS_DRAFT_MOVED_SLACK - 1 }, AT), true, "猶予を超えて後の動き");
  assert.equal(draftMoved(d, { ...resting, age: 5 }, AT), true);
  // 名簿に居ない・時刻が読めない＝時刻では決めない（サーバーの次の取り寄せに任せる）
  assert.equal(draftMoved(d, null, AT), false);
  assert.equal(draftMoved({ finishedAt: null }, { ...resting, age: 5 }, AT), false);
  assert.equal(draftMoved(d, { ...resting, age: "5" }, AT), false);
  assert.equal(draftMoved(d, { ...resting, age: 5 }, 0), false);
  assert.equal(draftMoved({ finishedAt: null }, { ...resting, state: "working" }, AT), true, "作業中は時刻が無くても動いた");
});

test("boss の下書き: この頁で隠した下書きは、保存の返事の後に始めた取り寄せでサーバーの状態へ戻す", () => {
  const hidden = new Map([["d_a", null], ["d_b", 3], ["d_c", 5]]);
  assert.deepEqual([...draftsStillHidden(hidden, 4)], [["d_a", null], ["d_c", 5]], "返事待ちと、返事より前に始めた取り寄せでは隠したまま");
  assert.deepEqual([...draftsStillHidden(hidden, 6)], [["d_a", null]], "返事の後に始めた取り寄せ＝外す（24 時間後にまた出た下書きを隠し続けない）");
  assert.deepEqual([...draftsStillHidden(new Map(), 9)], []);
  assert.equal(hidden.size, 3, "元の Map は変えない");
});

test("boss の下書き: 送れたときの数（直したか・字数の比・秒）・本文は返さない", () => {
  const bound = { text0: "推しの案で進めてください（案 1）", openedAt: 1000 };
  assert.deepEqual(sentNumbers(bound, " 推しの案で進めてください（案 1） ", 1042.4), { edited: false, ratio: 1, secs: 42 });
  const edited = sentNumbers(bound, "推しの案で進めてください（案 1）。テストも足して", 1000);
  assert.equal(edited.edited, true);
  assert.equal(edited.ratio, Math.round((Array.from("推しの案で進めてください（案 1）。テストも足して").length / Array.from(bound.text0).length) * 100) / 100);
  assert.deepEqual(Object.keys(edited).sort(), ["edited", "ratio", "secs"]);
  assert.equal(sentNumbers(bound, "字".repeat(1000), 1000).ratio, BOSS_DRAFT_RATIO_MAX);
  assert.equal(sentNumbers(bound, "x", 999).secs, 0, "時計が戻っても負にしない");
  assert.equal(sentNumbers(bound, "x", 1000 + 30 * 86400).secs, BOSS_DRAFT_SECS_MAX);
  assert.deepEqual(sentNumbers({ text0: "", openedAt: null }, "x", 5), { edited: true, ratio: 0, secs: 0 });
});

// ── 入口の作りの門（ui/app/boss.js の字面・注釈は除いて数える）────────────────────────────────────────────
const code = (path) => readFileSync(new URL(path, import.meta.url), "utf8")
  .replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:"'\\])\/\/.*$/gm, "$1");
const APP = code("../app/boss.js");
const INDEX = code("../app/index.js");
const OFFICE = code("../app/office.js");
const TERMS = code("../app/open_terms.js");
const TURNS = code("../app/turns.js");
const CORE = code("./boss.js");

/** `function <name>(` の中身（引数の丸かっこの後の波かっこの対応・引用の中は数えない＝引数の既定値の { } は中身に数えない）。 */
function body(src, name) {
  const at = src.indexOf(`function ${name}(`);
  assert.ok(at >= 0, `${name} が無い`);
  let p = at + `function ${name}`.length, paren = 0;
  for (; p < src.length; p += 1) {
    if (src[p] === "(") paren += 1;
    else if (src[p] === ")" && --paren === 0) break;
  }
  let i = src.indexOf("{", p), depth = 0, quote = null;
  const start = i;
  for (; i < src.length; i += 1) {
    const ch = src[i];
    if (quote) { if (ch === "\\") i += 1; else if (ch === quote) quote = null; continue; }
    if (ch === '"' || ch === "'" || ch === "`") quote = ch;
    else if (ch === "{") depth += 1;
    else if (ch === "}" && --depth === 0) return src.slice(start, i + 1);
  }
  throw new Error(`${name} の終わりが無い`);
}
const count = (src, needle) => src.split(needle).length - 1;

test("boss の門: 行・ロボ・#boss・通知・キー b は同じ openBoss() に届く", () => {
  for (const via of ["row", "robot", "key"]) assert.equal(count(APP, `openBoss("${via}")`), 1, via);
  const hash = body(APP, "applyHash");
  assert.match(hash, /const via = bossHash\(/, "#boss と #boss=notify（通知から開くリンク）は bossHash の via");
  assert.match(hash, /openBoss\(via\)/);
  assert.match(body(APP, "onKey"), /openBoss\("key"\)/);
  assert.match(INDEX, /onBoss: \(\) => Boolean\(boss\?\.robot\(\)\)/, "部屋のロボは boss.robot（＝openBoss(\"robot\")）");
  assert.match(OFFICE, /onBoss\(\)\) return;/);
});

test("boss の門: AI を走らせるのは［ボスに読ませる］の runBoss() だけ・開く口は AI を呼ばない", () => {
  assert.equal(count(APP, "runBoss("), 2, "定義 1 つと、［ボスに読ませる］の押下 1 つだけ");
  assert.match(body(APP, "paintPanel"), /run\.addEventListener\("click", \(\) => runBoss\(\)\)/);
  for (const name of ["openBoss", "applyHash", "onKey", "loadBrief", "loadReport", "closeBoss"]) {
    assert.doesNotMatch(body(APP, name), /runBoss/, `${name} から runBoss を呼ばない`);
  }
  for (const [file, src] of [["index.js", INDEX], ["office.js", OFFICE]]) assert.doesNotMatch(src, /runBoss/, file);
  assert.doesNotMatch(APP, /\/api\/boss\/run/, "S2a には AI が無い（S3c が runBoss の中にだけ足す）");
});

test("boss の門: 送らない・許さない・雇わない・HTML にしない（textContent だけ）", () => {
  const banned = ["postInstruction", "/api/instruct", "approvalReply", "/api/approval", "delivery.send", "hireSession", "/api/hire",
    "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "/api/seen", "postSeen"];
  for (const [file, src] of [["ui/app/boss.js", APP], ["ui/core/boss.js", CORE]]) {
    for (const word of banned) assert.equal(src.includes(word), false, `${file} に ${word}`);
  }
});

test("boss の門: 開いたら答えた後の自動移動の予約を取り消す・端末を前に出す道でもパネルを閉じる", () => {
  assert.match(body(APP, "openBoss"), /onOpen\?\.\(\);/, "openBoss が onOpen（＝cancelAdvance）を呼ぶ");
  assert.match(INDEX, /onOpen: \(\) => stopAdvance\(\)/);
  assert.match(INDEX, /stopAdvance = cancelAdvance;/, "stopAdvance は createTurnNavigation の cancelAdvance");
  const show = body(TERMS, "show");
  assert.ok(show.includes("closeBoss?.();") && show.indexOf("closeBoss?.();") < show.indexOf("termUi.show("),
    "左の端末の一覧・選び口から前に出す端末（どちらも show）は、出す前にボスの報告パネルを閉じる");
  assert.match(INDEX, /closeBoss: \(\) => boss\?\.close\(\)/);
  assert.match(body(TURNS, "runAdvance"), /dataset\.bossOpen === "1"\) return;/,
    "自動移動は動かす瞬間にもボスの旗を見る（送信中に開いた回）");
});

test("boss の門: 描き直しの鍵に行ごとの押した先が入る・パネルの上のメニューは Esc で先に閉じる", () => {
  const paint = body(APP, "paintPanel");
  assert.match(paint, /const links = panelLinks\(view, /);
  assert.ok(/const key = JSON\.stringify\(\[.*, links\]\);/.test(paint), "名簿が届いた・消えたで押せる行が変わる（鍵に links）");
  assert.match(TURNS, /if \(event\.key === "Escape" && !q\("#app-new-menu"\)\.hidden\) closeNew\(\);/,
    "ボスの旗の間も、新しい会話のメニューは Esc で閉じる（次の Esc でパネル）");
});

// ── R143-S2b: 下書きの門（G5）＝下書きから投函へ人の操作なしに届く道が無い・数える口は送信の成功フックだけ ─────────────────
const DRAFTS = code("../app/boss_drafts.js");
const COMPOSER = code("../app/composer.js");
const SHEET = code("../hud/sheet.js");
const SEND = code("../hud/send.js");

test("boss の通知（12/01・押したら開く）: 引き取れた知らせだけを出す・押すと openBoss(\"notify\")・許すのはパネルのボタンだけ", () => {
  const show = body(APP, "showNotice");
  assert.match(show, /api\("\/api\/boss\/notice", \{ method: "POST", body: \{ id: note\.id \} \}\)/, "引き取りの口へは id だけ");
  assert.ok(show.indexOf("got?.show !== true") > 0 && show.indexOf("got?.show !== true") < show.indexOf("new Notification("),
    "引き取れたと分かる前に通知を出す");
  assert.match(show, /notices\.has\(note\.id\)\) return;\n    notices\.add\(note\.id\);/, "同じ知らせを 2 回試す");
  assert.match(show, /silent: note\.quiet === true/, "音なしの朝を音ありで出す");
  assert.match(show, /openBoss\("notify"\)/, "押しても報告が開かない");
  assert.equal((APP.match(/requestPermission/g) || []).length, 1, "通知の許可を聞く所が 1 か所ではない");
  assert.match(body(APP, "askNotify"), /permission\(\) !== "default"/);
  assert.match(APP, /allow\.addEventListener\("click", askNotify\)/, "許可を聞くのはパネルのボタンだけ");
  assert.match(APP, /const permission = \(\) => \(live && /, "固定時刻・デモの頁でも通知を使う");
  assert.match(APP, /api\(notifyOn\(\) \? "\/api\/boss\/brief\?notify=1" : "\/api\/boss\/brief"\)/);
  assert.match(body(APP, "tick"), /\.hidden && !notifyOn\(\)/, "通知を許した頁が見えていない間に知らせを受けない");
  // 見直し 1 回目: 次の予約はいつも 1 本・開いたままのパネルへ通知から戻った回も数える・見本の下書きは見えていなくても 1 回取る
  assert.match(body(APP, "loadBrief"), /clearTimeout\(timer\); timer = setTimeout\(tick, next\);/, "取り寄せの予約が重なる");
  assert.match(show, /if \(open\) postOpen\("notify"\);\s+if \(!openBoss\("notify"\)\)/, "開いたままのパネルへ通知から戻った回を数えない");
  assert.match(body(APP, "loadBrief"), /\(live && !\S+\.hidden\) \|\| sample === "drafts"\) drafts\.sync/, "見本の下書きを見えていない間に取らない");
});

test("boss の下書きの門: 送る・許す・雇う・送信を押す語がボスの画面と純関数に無い（textContent だけ）", () => {
  const banned = ["postInstruct", "/api/instruct", "approvalReply", "/api/approval", "delivery", ".send(", "requestSubmit", "submit",
    "KeyboardEvent", "app-send", "hireSession", "/api/hire", "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write",
    "/api/seen", "postSeen", "/api/boss/run"];
  for (const [file, src] of [["ui/app/boss_drafts.js", DRAFTS], ["ui/app/boss.js", APP], ["ui/core/boss.js", CORE]]) {
    for (const word of banned) assert.equal(src.includes(word), false, `${file} に ${word}`);
  }
  // 下書きの画面が叩く口は 2 つだけ（下書きの取り寄せ・数える口）
  const calls = [...DRAFTS.matchAll(/api\("([^"]+)"/g)].map((m) => m[1]);
  assert.deepEqual(calls.sort(), ["/api/boss/drafts", "/api/boss/event"]);
  assert.match(body(DRAFTS, "post"), /method: "POST", body: \{ ev, id, \.\.\.numbers \}/, "数える口へは事象と id と数だけ");
});

test("boss の下書きの門: ［入れる］は名簿の中の会話の入力欄に置くだけ・数える口は入力欄の送信の成功フック（composer.js）の 1 か所だけ", () => {
  const insert = body(DRAFTS, "insert");
  assert.doesNotMatch(insert, /onSent|BOSS_DRAFT_EVENTS\.sent/, "［入れる］から送れた扱いにしない");
  assert.match(insert, /const m = memberOf\(d\.session\);\s*if \(!m\) return false;/, "名簿の外・最初の名簿の前は入れない");
  assert.match(insert, /choose\(m\.session\);\s*const input = q\("#app-input"\);/, "その会話を選んで中央の入力欄へ");
  assert.match(insert, /input\.value = d\.text;/);
  assert.match(DRAFTS, /const memberOf = \(sid\) => \(state\.built \? state\.all\.find\(\(a\) => a\.session === sid\) \|\| null : null\);/,
    "最初の名簿が届くまでは誰も名簿に居ない扱い");
  assert.match(DRAFTS, /if \(d\.insert\) buttons\.unshift\(\["insert", "boss_draft_insert"\]\);/, "［入れる］は名簿の中の会話の行だけ");
  // 送信シート（共有部品）は使わない＝1e76b94 の前の形のまま（iso・pixel・cockpit への影響 0）
  for (const word of ["openCompose", "composeinput", "#sheet", "claim"]) assert.equal(DRAFTS.includes(word), false, `boss_drafts.js に ${word}`);
  assert.equal(SHEET.includes("onSent") || SHEET.includes("onSendStart") || SHEET.includes("draft"), false, "sheet.js に下書きの道を足さない");
  assert.equal(count(DRAFTS, "BOSS_DRAFT_EVENTS.sent"), 1);
  assert.match(body(DRAFTS, "onSent"), /post\(BOSS_DRAFT_EVENTS\.sent, bound\.id, sentNumbers\(bound, text, epochNow\(\)\)\)/,
    "送れた後に数だけ（本文を渡さない）");
  assert.equal(count(DRAFTS, "onSent("), 1, "onSent は定義だけ（枠の中から呼ばない）");
  // 成功フックの置き場: 入力欄の submit が届いた後だけ（send.js の送信そのものには置かない＝トレイ・定型は数えない）
  assert.match(COMPOSER, /if \(delivered\) \{\s*onSent\(sid, text\);/);
  assert.equal(count(COMPOSER, "onSent("), 1);
  assert.equal(SEND.includes("onSent"), false);
  assert.equal(count(INDEX, "boss?.onSent("), 1);
  assert.match(INDEX, /onSent: \(sid, text\) => boss\?\.onSent\(sid, text\)/);
  assert.match(APP, /onSent: \(sid, text\) => drafts\.onSent\(sid, text\)/);
  // この頁で隠した id は、保存の返事の後に始めた取り寄せでサーバーの状態へ戻す・保存待ちを解くのは隠し始めた操作の返事だけ
  assert.match(body(DRAFTS, "load"), /hidden = draftsStillHidden\(hidden, mine\);/);
  assert.equal(body(DRAFTS, "post").includes("hidden"), false, "数える口の返事（［コピー］など）で保存待ちを解かない");
  // 押している間は DOM の差し替えだけを遅らせる（行の状態は即時＝離したクリックは今の行から引く）
  assert.match(body(DRAFTS, "paint"), /update\(\);\s*if \(hold\.defer\(draw\)\) return;/);
  assert.match(body(DRAFTS, "run"), /const d = rows\.find\(\(r\) => r\.id === id\);/);
});

test("boss の下書きの門: 押しっぱなしの Enter で送らない（入力欄はリピートの Enter を送らない・枠のキーは持たない）", () => {
  assert.match(COMPOSER, /event\.preventDefault\(\);\s*if \(!event\.repeat\) q\("#app-compose"\)\.requestSubmit\(\);/);
  assert.equal(count(COMPOSER, "requestSubmit("), 1);
  // 枠のキー（d・枠の中の J／K・Enter・x）はやめた（本人の裁定 2026-11-26）＝ボタンはふつうの button
  for (const word of ["addEventListener(\"keydown\"", "addEventListener(\"keyup\"", "keyFor", "tabIndex", "stopImmediatePropagation"]) {
    assert.equal(DRAFTS.includes(word), false, `boss_drafts.js に ${word}`);
  }
  assert.match(APP, /const drafts = createBossDrafts\(\{ q, T, live, state, choose, inputFor, showToast \}\);/);
});

test("boss の門: 報告パネルの旗（bossOpen）を立てるのは開いた時・消すのは閉じた時だけ", () => {
  const raise = 'dataset.bossOpen = "1"', drop = "delete document.documentElement.dataset.bossOpen";
  assert.equal(count(APP, raise), 1);
  assert.equal(count(APP, drop), 1);
  assert.ok(body(APP, "openBoss").includes(raise));
  assert.ok(body(APP, "closeBoss").includes(drop));
  assert.ok(body(APP, "openBoss").includes("inert = true") && body(APP, "closeBoss").includes("inert = false"),
    "会話の列は開いている間だけ inert");
});

// ── 「終わった」の語の門（返事待ち＝ボスの鍵だけ・M3 の「閉じた」と混ぜない＝3 本の間の約束 3 節）──────────────────────
const stringsURL = new URL("../hud/strings.js", import.meta.url);
const source = readFileSync(stringsURL, "utf8").replace(/from "(\.[^"]+)"/g,
  (_, path) => `from "${new URL(path, stringsURL).href}"`);
const { __DICT } = await import("data:text/javascript;base64," + Buffer.from(source + "\nexport { DICT as __DICT };\n").toString("base64"));

test("boss の語: ja の「終わった」はボスの鍵（boss_）だけ・ボスの鍵は ja と en にそろう", () => {
  const hits = Object.entries(__DICT.ja).filter(([, v]) => String(v).includes("終わった")).map(([k]) => k);
  assert.ok(hits.includes("boss_finished") && hits.includes("boss_row_counts"), "前提: ボスの鍵が「終わった」を使っている");
  assert.deepEqual(hits.filter((k) => !k.startsWith("boss_")), [], "ボスの外の鍵に「終わった」");
  const keys = (d) => Object.keys(d).filter((k) => k.startsWith("boss_")).sort();
  assert.deepEqual(keys(__DICT.ja), keys(__DICT.en));
  assert.equal(__DICT.ja.boss_row_counts(2, "—"), "止まった 2 · 終わった —");
  assert.equal(__DICT.en.boss_row_counts(0, 6), "stopped 0 · finished 6");
});
