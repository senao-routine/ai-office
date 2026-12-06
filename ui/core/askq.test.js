import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { answerText, newDraft, nextQuestion, noteTooLong, pickerQuestions, pickOption, unanswered } from "./askq.js";

const cases = JSON.parse(readFileSync(new URL("../../tests/fixtures/answer_text_cases.json", import.meta.url)));
const ask = { tool: "AskUserQuestion", kind: "question" };

for (const c of cases) {
  test(`スマホと同じ回答文を組み立てる（${c.name}）`, () => {
    const questions = pickerQuestions({ ...ask, questions: c.questions });
    const expected = c.text + (c.suffix || "").repeat(c.suffixRepeat || 0);
    assert.deepEqual(answerText(questions, c.picks, c.note.repeat(c.noteRepeat ?? 1)), { text: expected, cut: c.cut });
  });
}

test("問いの順に単一選択を置き換え、複数選択を番号順に付け外しする", () => {
  const questions = pickerQuestions({ ...ask, questions: cases[0].questions });
  const empty = newDraft(questions);
  let d = pickOption(questions, empty, 0, 1);
  assert.equal(unanswered(empty.picks), 3);
  assert.equal(d.current, 1);
  assert.equal(nextQuestion(d.picks, 1), 1);
  for (const i of [2, 0, 2, 2]) d = pickOption(questions, d, 1, i);
  assert.deepEqual(d.picks[1], [0, 2]);
  assert.equal(d.current, 1);
  assert.equal(nextQuestion(d.picks, 1), 2);
  d = pickOption(questions, d, 0, 0);
  d = pickOption(questions, d, 2, 1);
  assert.deepEqual(d.picks, cases[0].picks);
  assert.equal(unanswered(d.picks), 0);
  assert.equal(d.current, 3);
  assert.equal(pickOption(questions, empty, 2, 0).current, 0);
  assert.equal(pickOption(questions, d, 0, 9), d);
});

test("単一選択の一問、許可、計画、選択肢がない問いは対象から外す", () => {
  const questions = cases[0].questions;
  for (const fields of [{ questions: [questions[0]] }, { questions: [] }, {}, { questions, kind: "permission" },
    { questions, tool: "ExitPlanMode" }, { questions: [questions[0], { q: "空", options: [" "] }] }]) {
    assert.equal(pickerQuestions({ ...ask, ...fields }), null);
  }
  assert.equal(pickerQuestions({ ...ask, questions: Array(9).fill(questions[1]) }).length, 8);
});

test("上限を超えたときだけ問いを60文字に縮め、選択肢だけで上限を超えたら本文を返さない", () => {
  const title = "🍃".repeat(200);
  const q = { q: title, options: ["選".repeat(60)], multi: true };
  assert.equal(answerText([q], [[0]]).text, `1. ${title}: ${q.options[0]}`);
  const many = Array(8).fill(q), picks = many.map(() => [0]);
  const lines = many.map((_, i) => `${i + 1}. ${"🍃".repeat(60)}: ${q.options[0]}`);
  assert.deepEqual(answerText(many, picks, " 残す "), { text: lines.join("\n") + "\n補足: 残す", cut: false });
  assert.deepEqual(answerText([{ ...q, options: ["長".repeat(2000)] }], [[0]]), { text: null, cut: false });
  assert.equal(noteTooLong("🍃".repeat(2000)), false);
  assert.equal(noteTooLong("🍃".repeat(2001)), true);
});
