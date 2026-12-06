import test from "node:test";
import assert from "node:assert/strict";
import { listGroups } from "./listgroups.js";
import {
  ANSWER_ADVANCE_MS, ARM_MS, KEY_TABLE, MISALLOW_FIRST, SETTLE_MS, advanceHold, allowPresses, armedFresh, holdShowsNext, keyFor,
  nextAfterAnswer, offerMisallow, permissionAsk, settled, singleChoiceAsk, stepTurn,
} from "./turnnav.js";

test("長さの定数: 答えて 0.7 秒で次へ・カードが出て 0.4 秒は数字を受けない", () => {
  assert.equal(ANSWER_ADVANCE_MS, 700);
  assert.equal(SETTLE_MS, 400);
});

test("数字は形を確認できた単一選択だけに効く / Digits require a confirmed single-choice ask", () => {
  const ask = { tool: "AskUserQuestion", kind: "question" };
  const one = [{ multi: 0 }];
  for (const fields of [{ qn: 1, multi: 0 }, { questions: one }, { questions: one, qn: 1, multi: 0 }]) {
    assert.equal(singleChoiceAsk({ ...ask, ...fields }), true);
  }
  for (const fields of [{}, { qn: 1 }, { qn: 2, multi: 0 }, { qn: 1, multi: 1 },
    { questions: [] }, { questions: [null] }, { questions: [{ multi: 1 }] },
    { questions: one, qn: 2 }, { questions: one, multi: 1 }, { questions: [...one, ...one], qn: 1, multi: 0 },
    { questions: one, kind: "permission" }, { questions: one, tool: "ExitPlanMode" }, { questions: one, tool: "office_ask" }]) {
    assert.equal(singleChoiceAsk({ ...ask, ...fields }), false, JSON.stringify(fields));
  }
});

test("キーの表: 1 つのキーは 1 つの行だけ・行の名前も重ならない・予約の b・d・x を持つ", () => {
  const seen = new Map();
  for (const r of KEY_TABLE) {
    assert.ok(r.keys.length > 0, `${r.act} にキーが無い`);
    for (const k of r.keys) {
      assert.ok(!seen.has(k), `キー ${k} が ${seen.get(k)} と ${r.act} の 2 行にある`);
      seen.set(k, r.act);
    }
  }
  assert.equal(new Set(KEY_TABLE.map((r) => r.act)).size, KEY_TABLE.length, "行の名前が重なった");
  const reserved = KEY_TABLE.filter((r) => r.reserved).map((r) => [r.act, [...r.keys].sort()]);
  assert.deepEqual(reserved, [["boss", ["B", "b"]], ["drafts", ["D", "d"]], ["skip", ["X", "x"]]]);
  assert.ok(Object.isFrozen(KEY_TABLE) && KEY_TABLE.every((r) => Object.isFrozen(r) && Object.isFrozen(r.keys)), "表を書き換えられる");
});

test("keyFor: 数字＝答え（選択肢の順）・J／K＝人・/＝検索・n／w・予約は印つき・近道と表に無いキーは null", () => {
  const cases = [
    ["j", { act: "next", reserved: false }], ["J", { act: "next", reserved: false }],
    ["k", { act: "prev", reserved: false }], ["K", { act: "prev", reserved: false }],
    ["/", { act: "search", reserved: false }],
    ["1", { act: "answer", reserved: false, index: 0 }], ["4", { act: "answer", reserved: false, index: 3 }],
    ["9", { act: "answer", reserved: false, index: 8 }],
    ["n", { act: "refuse", reserved: false }], ["w", { act: "write", reserved: false }],
    ["b", { act: "boss", reserved: true }], ["d", { act: "drafts", reserved: true }], ["x", { act: "skip", reserved: true }],
    ["0", null], ["Enter", null], ["Escape", null], ["?", null], ["a", null], [" ", null], ["", null], [undefined, null],
  ];
  for (const [key, want] of cases) assert.deepEqual(keyFor(key), want, `キー ${JSON.stringify(key)}`);
  for (const mods of [{ meta: true }, { ctrl: true }, { alt: true }]) {
    for (const key of ["j", "k", "/", "1", "n", "b"]) assert.equal(keyFor(key, mods), null, `${key} ${JSON.stringify(mods)}`);
  }
});

test("stepTurn: J は次・K は前・端は回る・番に居なければ J は先頭で K は末尾・1 人だけなら動かない", () => {
  const order = ["q", "p1", "p2"];
  const cases = [
    [order, "q", 1, "p1"], [order, "p1", 1, "p2"], [order, "p2", 1, "q"],
    [order, "q", -1, "p2"], [order, "p2", -1, "p1"], [order, "p1", -1, "q"],
    [order, "idle", 1, "q"], [order, "idle", -1, "p2"], [order, null, 1, "q"],
    [["only"], "only", 1, null], [["only"], "only", -1, null], [["only"], "idle", 1, "only"],
    [[], "q", 1, null], [null, "q", 1, null], [order, "q", 0, null], [order, "q", 2, null],
  ];
  for (const [o, current, delta, want] of cases) assert.equal(stepTurn(o, current, delta), want, `${JSON.stringify(o)} ${current} ${delta}`);
});

test("stepTurn は渡された並びのまま歩く（自分で並べ直さない）＝listGroups().turn の番号の順・番の行の外へは出ない", () => {
  const row = (session, extra) => ({ session, name: session, projectName: "works", cwd: "/projects/works", ...extra });
  const rows = [
    row("perm-old", { attention: true, approvalMin: 9 }), row("question", { attention: true, question: "どちら?" }),
    row("perm-new", { attention: true, approvalMin: 2 }), row("working", { state: "working" }), row("idle", { state: "idle" }),
  ];
  const turn = listGroups(rows).turn.map((m) => m.session);
  assert.deepEqual(turn, ["question", "perm-old", "perm-new"], "前提: 質問が先・許可は待たせた順");
  const walked = [];
  let at = "working";
  for (let i = 0; i < 4; i++) { at = stepTurn(turn, at, 1); walked.push(at); }
  assert.deepEqual(walked, ["question", "perm-old", "perm-new", "question"]);
  assert.ok(!walked.includes("working") && !walked.includes("idle"), "番の行の外へ動いた");
  assert.deepEqual(stepTurn(["c", "a", "b"], "c", 1), "a", "渡した並びを並べ直した");
});

test("nextAfterAnswer: 答えた人の後ろの答えていない人・前へ回る・消えていたら答えた時の位置から・残りが無ければ null", () => {
  const cases = [
    // [今の番, 答えた人, { before, skip }, 進む先, 説明]
    [["a", "b", "c"], "a", {}, "b", "後ろの人"],
    [["a", "b", "c"], "c", {}, "a", "末尾なら先頭へ回る"],
    [["a", "b", "c"], "a", { skip: ["b"] }, "c", "答えた（反映待ち）の人は飛ばす"],
    [["a", "b", "c"], "a", { skip: new Set(["b", "c"]) }, null, "残りが全員答え済み"],
    [["a"], "a", {}, null, "答えた人だけ"],
    [[], "a", { before: ["a", "b"] }, null, "番が空"],
    [["b", "c"], "a", { before: ["x", "a", "c", "b"] }, "c", "答えた人が先に片付いた＝答えた時の並びの次（c）から"],
    [["b", "c"], "a", { before: ["b", "a"] }, "b", "答えた時の並びで後ろに居ない＝前へ回る"],
    [["n"], "a", { before: ["a", "gone"] }, "n", "答えた時の後ろの人も消えた＝今の番の先頭（後から来た人）"],
    [["b", "a", "c"], "a", { before: ["a", "c", "b"] }, "c", "今の番に居れば今の並びで数える"],
    [["a", "b"], "a", { skip: ["a"] }, "b", "答えた人自身が skip に入っていても次へ"],
    [null, "a", {}, null, "番が無い"],
  ];
  for (const [order, answered, opts, want, why] of cases) assert.equal(nextAfterAnswer(order, answered, opts), want, why);
});

test("advanceHold: 固定時刻と本人が動かしたときは何も出さずに止まる・入力欄・下書き・押している間・覆う面は止めて［見る］を出す", () => {
  const cases = [
    [{}, null],
    [{ frozen: true }, "frozen"], [{ frozen: true, typing: true }, "frozen"],
    [{ moved: true }, "moved"], [{ moved: true, typing: true, draft: true }, "moved"],
    [{ typing: true }, "typing"], [{ typing: true, draft: true }, "typing"],
    [{ draft: true }, "draft"], [{ pressing: true }, "press"], [{ overlay: true }, "overlay"],
    [{ pressing: true, overlay: true }, "press"],
  ];
  for (const [state, want] of cases) assert.equal(advanceHold(state), want, JSON.stringify(state));
  assert.equal(advanceHold(), null);
  const shows = ["frozen", "moved", "typing", "draft", "press", "overlay", null].map((r) => [r, holdShowsNext(r)]);
  assert.deepEqual(shows, [["frozen", false], ["moved", false], ["typing", true], ["draft", true], ["press", true], ["overlay", true], [null, false]]);
});

// ── R142-S1-A2: 許可のカードの数字キー ──
test("S1-A2 の長さ: 2 回押しの 2 回目は 5 秒まで・「取り違えた」をいつも出すのは最初の 20 回", () => {
  assert.equal(ARM_MS, 5000);
  assert.equal(MISALLOW_FIRST, 20);
});

test("permissionAsk: 許可の掲示（askId あり）だけ・計画の承認・質問・askId の無い掲示は対象にしない", () => {
  const id = "a".repeat(32);
  assert.equal(permissionAsk({ tool: "Bash", kind: "permission", askId: id }), true);
  assert.equal(permissionAsk({ tool: "Write", kind: "permission", askId: id, level: "mac" }), true);
  for (const ask of [null, undefined, {}, { tool: "Bash", kind: "permission" }, { tool: "Bash", kind: "permission", askId: "" },
    { tool: "Bash", kind: "permission", askId: 7 }, { tool: "ExitPlanMode", kind: "permission", askId: id },
    { tool: "ExitPlanMode", kind: "question", askId: id }, { tool: "AskUserQuestion", kind: "question", askId: id }]) {
    assert.equal(permissionAsk(ask), false, JSON.stringify(ask));
  }
});

test("allowPresses: 既定（全部 1 キー）は remote・review・mac が 1 回・種類が分からない掲示だけ 2 回・危ない種類は 2 回・オフは 0", () => {
  const levels = ["remote", "review", "mac", "unjudged", undefined, null, "", "bogus", "MAC", 1];
  const table = Object.fromEntries(["all", "danger2", "off", undefined, "", "ALL", "bogus"].map((mode) =>
    [String(mode), levels.map((level) => allowPresses(level, mode))]));
  assert.deepEqual(table, {
    all: [1, 1, 1, 2, 2, 2, 2, 2, 2, 2],
    danger2: [1, 1, 2, 2, 2, 2, 2, 2, 2, 2],
    off: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    undefined: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    "": [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    ALL: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    bogus: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
  });
});

test("armedFresh: 1 回目から 5 秒以内（両端を含む）だけ 2 回目として受ける・時計が戻った・数でなければ受けない", () => {
  const cases = [
    [1000, 1000, true], [1000, 3000, true], [1000, 6000, true], [1000, 6001, false], [1000, 7000, false],
    [1000, 999, false], [null, 1000, false], [1000, NaN, false], [undefined, undefined, false], [Infinity, Infinity, false],
  ];
  for (const [at, now, want] of cases) assert.equal(armedFresh(at, now), want, `${at} ${now}`);
  assert.equal(armedFresh(0, 100, 100), true);
  assert.equal(armedFresh(0, 101, 100), false);
});

test("offerMisallow: 危ない種類・種類が分からない許可はいつも・remote と review は最初の 20 回だけ（21 回目は出さない）", () => {
  for (const level of ["mac", "unjudged", undefined, "bogus"]) {
    for (const count of [1, 20, 21, 500]) assert.equal(offerMisallow(level, count), true, `${level} ${count}`);
  }
  for (const level of ["remote", "review"]) {
    assert.deepEqual([1, 2, 19, 20, 21, 22, 100].map((n) => offerMisallow(level, n)), [true, true, true, true, false, false, false], level);
    for (const count of [0, -1, 1.5, NaN, "3", undefined]) assert.equal(offerMisallow(level, count), false, `${level} ${count}`);
  }
});

test("settled（静止の判定）: 時刻は引数・既定 0.4 秒・数でなければ静止していない", () => {
  const cases = [
    [1000, 1000, undefined, false], [1000, 1399, undefined, false], [1000, 1400, undefined, true], [1000, 5000, undefined, true],
    [1000, 1100, 100, true], [1000, 1099, 100, false], [null, 5000, undefined, false], [1000, NaN, undefined, false],
    [undefined, undefined, undefined, false], [2000, 1000, undefined, false],
  ];
  for (const [since, now, ms, want] of cases) assert.equal(settled(since, now, ms), want, `${since} ${now} ${ms}`);
});
