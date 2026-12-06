// スマホと同じ順序で問いと選択肢を読み、番号を回答文に戻す。
const fold = (text) => text.replace(/\s+/g, " ").trim();
export const ANSWER_LIMIT = 2000;

export function pickerQuestions(ask) {
  if (ask?.tool !== "AskUserQuestion" || ask.kind !== "question" || !Array.isArray(ask.questions)) return null;
  const questions = [];
  for (const item of ask.questions.slice(0, 8)) {
    const q = typeof item?.q === "string" ? fold(item.q) : "";
    const options = Array.isArray(item?.options)
      ? item.options.filter((s) => typeof s === "string" && s.trim()).slice(0, 4).map(fold) : [];
    if (!q || !options.length) return null;
    questions.push({ q, options, multi: item.multi === 1 });
  }
  if (!questions.length || (questions.length === 1 && !questions[0].multi && !(ask.qn > 1 || ask.multi === 1))) return null;
  return questions;
}

export function newDraft(questions) {
  return { picks: questions.map(() => []), current: 0, note: "" };
}

export const unanswered = (picks) => picks.filter((row) => !row.length).length;

export function nextQuestion(picks, index) {
  if (!picks[index]?.length) return index;
  if (index + 1 < picks.length) return index + 1;
  const missing = picks.findIndex((row) => !row.length);
  return missing < 0 ? picks.length : missing;
}

export function pickOption(questions, draft, index, option) {
  const question = questions[index];
  if (!question || !Number.isInteger(option) || option < 0 || option >= question.options.length) return draft;
  const picks = draft.picks.slice();
  const row = picks[index];
  if (!question.multi) picks[index] = [option];
  else if (row.includes(option)) picks[index] = row.filter((n) => n !== option);
  else picks[index] = [...row, option].sort((a, b) => a - b);
  return { ...draft, picks, current: question.multi ? index : nextQuestion(picks, index) };
}

export function noteTooLong(note) {
  return Array.from(note.trim()).length > ANSWER_LIMIT;
}

export function answerText(questions, picks, note = "", askId = "") {
  const id8 = /^[0-9a-f]{8}/.test(askId) ? askId.slice(0, 8) : "00000000";
  const length = (text) => Array.from(text).length;
  const excess = (text) => Math.max(length(text) - ANSWER_LIMIT,
    length(JSON.stringify({ aioffice: 1, kind: "answer", ask: id8, text })) - 4000);
  const lines = (short) => questions.map(({ q, options }, i) => {
    const title = short ? Array.from(q).slice(0, 60).join("") : q;
    return `${i + 1}. ${title}: ${picks[i].map((j) => options[j]).join(", ")}`;
  }).join("\n");
  const append = (base, extra) => extra ? `${base}\n補足: ${extra}` : base;
  const extra = String(note || "").trim();
  const full = append(lines(false), extra);
  if (excess(full) <= 0) return { text: full, cut: false };

  // 問いを先に縮め、本文と封筒の両方に収まるまで補足の末尾を削る。
  const base = lines(true), chars = Array.from(extra);
  let text = append(base, extra), end = chars.length;
  let over = excess(text);
  while (end && over > 0) {
    end = Math.max(0, end - over);
    text = append(base, chars.slice(0, end).join("").trim());
    over = excess(text);
  }
  return { text: over <= 0 ? text : null, cut: end < chars.length };
}
